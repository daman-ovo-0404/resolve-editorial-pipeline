"""Read-only multicam media intake, proxy/PCM dedup, contact sheets, and resumable vector search."""
from __future__ import annotations

import csv
import hashlib
import html
import json
import math
from pathlib import Path
import struct
import time
import urllib.error
import urllib.request
import wave
from typing import Any

from PIL import Image, ImageDraw

from .common import (
    PipelineError,
    atomic_json,
    directory_lock,
    ensure_outside_protected,
    find_binary,
    need,
    normalize_fps,
    probe_media,
    read_json,
    run_command,
    sha256_file,
)

VIDEO_EXTS = {".mov", ".mp4", ".m4v", ".mxf", ".mkv", ".avi", ".mts", ".m2ts", ".webm"}
PROXY_EXTS = {".lrf"}
AUDIO_EXTS = {".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}
TEMP_EXTS = {".part", ".tmp", ".download", ".downloading", ".crdownload", ".aria2"}


def classify_media(path: Path) -> str | None:
    suffix = path.suffix.lower()
    if suffix in PROXY_EXTS:
        return "proxy"
    if suffix in VIDEO_EXTS:
        return "video"
    if suffix in AUDIO_EXTS:
        return "audio"
    if suffix in IMAGE_EXTS:
        return "image"
    return None


def discover_sources(
    source_root: Path,
    *,
    manifest: Path | None = None,
) -> tuple[Path, list[Path], list[str], list[str], dict[str, str]]:
    root = source_root.expanduser().resolve()
    need(root.is_dir(), f"Source root not found: {root}")
    expected_hashes: dict[str, str] = {}
    if manifest is not None:
        raw = read_json(manifest, "manifest")
        entries = raw if isinstance(raw, list) else raw.get("files", [])
        need(isinstance(entries, list), "Manifest must be a list or an object containing a 'files' list")
        paths: list[Path] = []
        for entry in entries:
            item_path = entry if isinstance(entry, str) else entry.get("path") or entry.get("source_path")
            need(bool(item_path), "Every manifest entry requires 'path' or 'source_path'")
            candidate = Path(item_path).expanduser()
            resolved = (candidate if candidate.is_absolute() else root / candidate).resolve()
            need(resolved.is_relative_to(root), f"Manifest file escapes source root: {resolved}")
            need(resolved.is_file(), f"Manifest file missing: {resolved}")
            paths.append(resolved)
            if isinstance(entry, dict) and entry.get("sha256"):
                expected_hashes[str(resolved)] = str(entry["sha256"]).lower()
    else:
        paths = sorted(p.resolve() for p in root.rglob("*") if p.is_file() and not p.name.startswith("."))

    paths = sorted(set(paths))
    for p in paths:
        need(p.is_relative_to(root), f"Symlink escapes authorized source root: {p}")

    temporary = [str(p) for p in paths if p.suffix.lower() in TEMP_EXTS or "downloading" in p.name.lower()]
    supported = [p for p in paths if classify_media(p) is not None and str(p) not in temporary]
    unsupported = [str(p) for p in paths if classify_media(p) is None and str(p) not in temporary]
    return root, supported, temporary, unsupported, expected_hashes


def _find_parent_for_proxy(proxy_path: Path, all_videos: set[Path]) -> Path | None:
    stem = proxy_path.stem.lower()
    for candidate in sorted(all_videos):
        if candidate.parent == proxy_path.parent and candidate.stem.lower() == stem:
            return candidate
    return None


def _pcm16_metrics(wav_path: Path) -> tuple[float, float, float, bool, bytes]:
    with wave.open(str(wav_path), "rb") as handle:
        channels = handle.getnchannels()
        rate = handle.getframerate()
        width = handle.getsampwidth()
        nframes = handle.getnframes()
        need(channels == 1 and width == 2 and rate > 0, f"Expected mono 16-bit PCM WAV: {wav_path}")
        raw = handle.readframes(nframes)
    duration = nframes / float(rate)
    if not raw:
        return duration, -96.0, -96.0, True, raw
    samples = struct.unpack(f"<{nframes}h", raw)
    peak = max(abs(s) for s in samples)
    if peak == 0:
        return duration, -96.0, -96.0, True, raw
    rms = math.sqrt(sum(s * s for s in samples) / float(nframes))
    peak_dbfs = 20.0 * math.log10(peak / 32768.0)
    rms_dbfs = 20.0 * math.log10(max(rms, 1e-10) / 32768.0)
    return duration, peak_dbfs, rms_dbfs, False, raw


def _build_contact_sheet(
    frames: list[dict[str, Any]],
    output_path: Path,
    *,
    title: str,
    columns: int = 4,
    thumb_width: int = 320,
) -> Path | None:
    if not frames:
        return None
    loaded: list[tuple[Image.Image, str]] = []
    for entry in frames:
        img_path = Path(entry["frame_path"])
        if not img_path.is_file():
            continue
        with Image.open(img_path) as raw:
            rgb = raw.convert("RGB")
            ratio = thumb_width / max(1, rgb.width)
            thumb_h = max(1, int(round(rgb.height * ratio)))
            resized = rgb.resize((thumb_width, thumb_h), Image.Resampling.LANCZOS)
        label = f"{entry['sample_seconds']:.2f}s"
        loaded.append((resized, label))
    if not loaded:
        return None

    cell_h = max(img.height for img, _ in loaded)
    label_h = 22
    header_h = 28
    pad = 8
    cols = min(columns, len(loaded))
    rows = math.ceil(len(loaded) / cols)
    canvas_w = cols * (thumb_width + pad) + pad
    canvas_h = header_h + rows * (cell_h + label_h + pad) + pad

    sheet = Image.new("RGB", (canvas_w, canvas_h), (24, 24, 28))
    draw = ImageDraw.Draw(sheet)
    draw.text((pad, 6), title[:110], fill=(235, 235, 240))

    for idx, (thumb, label) in enumerate(loaded):
        col = idx % cols
        row = idx // cols
        x = pad + col * (thumb_width + pad)
        y = header_h + pad + row * (cell_h + label_h + pad)
        sheet.paste(thumb, (x, y))
        draw.rectangle([x, y + cell_h, x + thumb_width, y + cell_h + label_h], fill=(38, 38, 44))
        draw.text((x + 6, y + cell_h + 4), label, fill=(220, 220, 225))

    output_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(output_path, quality=88)
    return output_path


def _transcribe_wav(
    wav_path: Path,
    *,
    backend: str,
    model_name: str | None = None,
    language: str | None = None,
    asr_cmd: str | None = None,
) -> dict[str, Any]:
    if backend == "cmd":
        need(bool(asr_cmd), "--asr-cmd is required when --asr-backend=cmd")
        out_json = wav_path.with_suffix(".transcript.json")
        formatted = asr_cmd.format(wav=str(wav_path), output=str(out_json))
        run_command(["/bin/sh", "-c", formatted], timeout=600)
        data = read_json(out_json, "ASR output")
        need(isinstance(data, dict) and isinstance(data.get("segments"), list), "ASR command output must contain 'segments'")
        return data

    if backend == "faster":
        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:
            raise PipelineError("faster-whisper is not installed; install with pip install '.[faster]'") from exc
        model = WhisperModel(model_name or "small", device="auto", compute_type="int8")
        seg_iter, _ = model.transcribe(str(wav_path), language=language, word_timestamps=False)
        segments = [
            {"start": round(float(s.start), 4), "end": round(float(s.end), 4), "text": s.text.strip()}
            for s in seg_iter
            if s.text.strip()
        ]
        return {
            "complete": True,
            "status": "machine_transcript_not_human_verified",
            "backend": "faster-whisper",
            "text": " ".join(s["text"] for s in segments),
            "segments": segments,
        }

    if backend == "mlx":
        try:
            import mlx_whisper
        except ImportError as exc:
            raise PipelineError("mlx-whisper is not installed; install with pip install '.[mlx]'") from exc
        kwargs: dict[str, Any] = {}
        if model_name:
            kwargs["path_or_hf_repo"] = model_name
        if language:
            kwargs["language"] = language
        raw = mlx_whisper.transcribe(str(wav_path), **kwargs)
        segments = [
            {"start": round(float(s["start"]), 4), "end": round(float(s["end"]), 4), "text": str(s["text"]).strip()}
            for s in raw.get("segments", [])
            if str(s.get("text", "")).strip()
        ]
        return {
            "complete": True,
            "status": "machine_transcript_not_human_verified",
            "backend": "mlx-whisper",
            "text": str(raw.get("text", "")).strip(),
            "segments": segments,
        }

    raise PipelineError(f"Unsupported ASR backend: {backend!r}")


def _write_review_html(catalog: list[dict[str, Any]], output_dir: Path) -> Path:
    parts = [
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>",
        "<title>Multicam Intake Review</title>",
        "<style>body{font-family:system-ui,sans-serif;background:#111;color:#eee;margin:24px;}"
        ".card{background:#1b1b20;border:1px solid #2e2e36;border-radius:10px;padding:16px;margin-bottom:18px;}"
        ".meta{color:#a8a8b3;font-size:13px;margin:4px 0 10px;}img{max-width:100%;border-radius:6px;}"
        "code{background:#26262e;padding:2px 6px;border-radius:4px;}pre{white-space:pre-wrap;font-size:12px;color:#d6d6df;}</style>",
        "</head><body><h1>Multicam Intake Review (Candidates Only — Watch Originals Before Locking Cuts)</h1>",
    ]
    for item in catalog:
        rel = html.escape(item["relative_path"])
        kind = html.escape(item["media_kind"])
        dur = item.get("duration_seconds")
        dur_label = f"{dur:.2f}s" if isinstance(dur, (int, float)) else "n/a"
        parts.append(f"<div class='card'><h3>{rel}</h3>")
        parts.append(f"<div class='meta'>kind={kind} | duration={dur_label} | sha256={item['source_sha256'][:12]}</div>")
        sheet = item.get("contact_sheet_path")
        if sheet:
            rel_sheet = Path(sheet).relative_to(output_dir)
            parts.append(f"<img src='{html.escape(rel_sheet.as_posix())}' loading='lazy' alt='{rel}'/>")
        for tr in item.get("audio_tracks", []):
            status = html.escape(str(tr.get("analysis_status", "")))
            txt = html.escape(str(tr.get("text", ""))[:500])
            parts.append(
                f"<div class='meta'>stream {tr['stream_index']} ch {tr['channel_index']}: "
                f"{status} (peak={tr['peak_dbfs']:.1f} dBFS, rms={tr['rms_dbfs']:.1f} dBFS)</div>"
            )
            if txt:
                parts.append(f"<pre>{txt}</pre>")
        parts.append("</div>")
    parts.append("</body></html>")
    target = output_dir / "review.html"
    target.write_text("\n".join(parts), encoding="utf-8")
    return target


def run_intake(
    source_root: Path,
    output_dir: Path,
    *,
    manifest: Path | None = None,
    step_short: float = 6.0,
    step_long: float = 3.0,
    long_threshold: float = 18.0,
    full_decode: bool = False,
    asr_backend: str = "off",
    asr_model: str | None = None,
    asr_language: str | None = None,
    asr_cmd: str | None = None,
    ffmpeg: Path | str | None = None,
    ffprobe: Path | str | None = None,
    protected_roots: list[Path] | None = None,
) -> dict[str, Any]:
    """Scan read-only multicam footage, dedup proxies and PCM tracks, sample midpoint frames, and build review assets."""
    need(step_short > 0 and step_long > 0 and long_threshold > 0, "Sampling intervals must be positive")
    root, supported, temporary, unsupported, expected_hashes = discover_sources(source_root, manifest=manifest)
    out = output_dir.expanduser().resolve()
    ensure_outside_protected(out, [root, *(protected_roots or [])])

    ffmpeg_bin = find_binary("ffmpeg", ffmpeg)
    ffprobe_bin = find_binary("ffprobe", ffprobe)

    all_videos = {p for p in supported if classify_media(p) == "video"}
    catalog: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    dialogue_rows: list[dict[str, Any]] = []
    started = time.time()

    with directory_lock(out, ".intake.lock"):
        for path in supported:
            rel = path.relative_to(root).as_posix()
            media_kind = classify_media(path) or "unknown"
            try:
                before = path.stat()
                digest = sha256_file(path)
                if str(path) in expected_hashes:
                    need(digest == expected_hashes[str(path)], f"SHA-256 mismatch against manifest for {path}")

                cache_key = hashlib.sha256(
                    f"{path}|{digest}|{step_short}|{step_long}|{long_threshold}|{full_decode}|{asr_backend}".encode()
                ).hexdigest()[:24]
                src_dir = out / "sources" / cache_key
                src_dir.mkdir(parents=True, exist_ok=True)
                marker = src_dir / "prepared.json"

                if marker.exists():
                    cached = read_json(marker, "cached source state")
                    if (
                        cached.get("source_mtime_ns") == before.st_mtime_ns
                        and cached.get("source_bytes") == before.st_size
                        and cached.get("source_sha256") == digest
                        and all(Path(f["frame_path"]).is_file() for f in cached.get("frames", []))
                        and all(Path(t["wav_path"]).is_file() for t in cached.get("audio_tracks", []))
                    ):
                        catalog.append(cached)
                        for tr in cached.get("audio_tracks", []):
                            for seg in tr.get("segments", []):
                                dialogue_rows.append(
                                    {
                                        "relative_path": rel,
                                        "source_path": str(path),
                                        "stream_index": tr["stream_index"],
                                        "channel_index": tr["channel_index"],
                                        "start_seconds": seg["start"],
                                        "end_seconds": seg["end"],
                                        "text": seg["text"],
                                    }
                                )
                        continue

                if media_kind == "proxy":
                    parent = _find_parent_for_proxy(path, all_videos)
                    if full_decode:
                        run_command(
                            [ffmpeg_bin, "-v", "error", "-xerror", "-nostdin", "-i", path, "-map", "0:v?", "-map", "0:a?", "-f", "null", "-"],
                            timeout=300,
                        )
                    entry: dict[str, Any] = {
                        "source_path": str(path),
                        "relative_path": rel,
                        "camera_group": path.parent.name,
                        "media_kind": "proxy",
                        "is_proxy": True,
                        "primary_original_path": str(parent) if parent else None,
                        "source_sha256": digest,
                        "source_bytes": before.st_size,
                        "source_mtime_ns": before.st_mtime_ns,
                        "source_dir": str(src_dir),
                        "duration_seconds": None,
                        "full_decode_completed": full_decode,
                        "frames": [],
                        "audio_tracks": [],
                        "contact_sheet_path": None,
                    }
                    atomic_json(marker, entry)
                    catalog.append(entry)
                    continue

                if media_kind == "image":
                    frame_copy = src_dir / f"image{path.suffix.lower()}"
                    frame_copy.write_bytes(path.read_bytes())
                    frames = [
                        {
                            "frame_path": str(frame_copy),
                            "frame_sha256": sha256_file(frame_copy),
                            "interval_start_seconds": 0.0,
                            "interval_end_seconds": 0.0,
                            "sample_seconds": 0.0,
                        }
                    ]
                    entry = {
                        "source_path": str(path),
                        "relative_path": rel,
                        "camera_group": path.parent.name,
                        "media_kind": "image",
                        "is_proxy": False,
                        "primary_original_path": None,
                        "source_sha256": digest,
                        "source_bytes": before.st_size,
                        "source_mtime_ns": before.st_mtime_ns,
                        "source_dir": str(src_dir),
                        "duration_seconds": 0.0,
                        "full_decode_completed": True,
                        "frames": frames,
                        "audio_tracks": [],
                        "contact_sheet_path": None,
                    }
                    atomic_json(marker, entry)
                    catalog.append(entry)
                    continue

                info = probe_media(path, ffprobe=ffprobe_bin)
                atomic_json(src_dir / "ffprobe.json", info)
                streams = info.get("streams", [])
                video = next(
                    (s for s in streams if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")),
                    None,
                )
                audio_streams = [s for s in streams if s.get("codec_type") == "audio"]
                fmt_dur = info.get("format", {}).get("duration")
                raw_dur = fmt_dur if fmt_dur not in (None, "N/A") else (video or (audio_streams[0] if audio_streams else {})).get("duration")
                duration = float(raw_dur) if raw_dur not in (None, "N/A") else 0.0
                need(math.isfinite(duration) and duration > 0, f"Invalid or missing duration for {path}")

                if full_decode:
                    run_command(
                        [ffmpeg_bin, "-v", "error", "-xerror", "-nostdin", "-i", path, "-map", "0:v?", "-map", "0:a?", "-f", "null", "-"],
                        timeout=max(300.0, duration * 6.0),
                    )

                frames = []
                if video is not None:
                    step = step_long if duration > long_threshold else step_short
                    count = max(1, math.ceil(duration / step))
                    fps_val = float(normalize_fps(video.get("r_frame_rate") or video.get("avg_frame_rate") or "25"))
                    for i in range(count):
                        start_s = i * duration / count
                        end_s = (i + 1) * duration / count
                        midpoint = round(round(((start_s + end_s) / 2.0) * fps_val) / fps_val, 6)
                        midpoint = min(max(0.0, midpoint), max(0.0, duration - 1.0 / max(fps_val, 1.0)))
                        frame_path = src_dir / f"frame_{i + 1:05d}.jpg"
                        run_command(
                            [
                                ffmpeg_bin,
                                "-v",
                                "error",
                                "-nostdin",
                                "-y",
                                "-ss",
                                f"{midpoint:.6f}",
                                "-i",
                                path,
                                "-map",
                                f"0:{video['index']}",
                                "-frames:v",
                                "1",
                                "-vf",
                                "scale=640:-2",
                                "-q:v",
                                "3",
                                frame_path,
                            ],
                            timeout=120,
                        )
                        need(frame_path.is_file() and frame_path.stat().st_size >= 100, f"Empty extracted frame: {frame_path}")
                        frames.append(
                            {
                                "frame_path": str(frame_path),
                                "frame_sha256": sha256_file(frame_path),
                                "interval_start_seconds": round(start_s, 6),
                                "interval_end_seconds": round(end_s, 6),
                                "sample_seconds": midpoint,
                            }
                        )

                audio_tracks: list[dict[str, Any]] = []
                canonical_pcm: list[tuple[dict[str, Any], bytes]] = []
                for a_stream in audio_streams:
                    ch_count = int(a_stream.get("channels") or 1)
                    for ch_idx in range(ch_count):
                        wav_path = src_dir / f"audio_s{a_stream['index']}_c{ch_idx}.wav"
                        run_command(
                            [
                                ffmpeg_bin,
                                "-v",
                                "error",
                                "-nostdin",
                                "-y",
                                "-i",
                                path,
                                "-map",
                                f"0:{a_stream['index']}",
                                "-vn",
                                "-af",
                                f"pan=mono|c0=c{ch_idx}",
                                "-ar",
                                "16000",
                                "-c:a",
                                "pcm_s16le",
                                wav_path,
                            ],
                            timeout=max(180.0, duration * 4.0),
                        )
                        wav_dur, peak_db, rms_db, is_silence, raw_pcm = _pcm16_metrics(wav_path)
                        track_info: dict[str, Any] = {
                            "stream_index": int(a_stream["index"]),
                            "channel_index": ch_idx,
                            "original_codec": a_stream.get("codec_name"),
                            "wav_path": str(wav_path),
                            "wav_sha256": sha256_file(wav_path),
                            "duration_seconds": round(wav_dur, 6),
                            "peak_dbfs": round(peak_db, 3),
                            "rms_dbfs": round(rms_db, 3),
                            "analysis_status": "pending_asr",
                            "segments": [],
                            "text": "",
                        }
                        if is_silence:
                            track_info["analysis_status"] = "digital_silence"
                        else:
                            dup = next((old for old, old_pcm in canonical_pcm if old_pcm == raw_pcm), None)
                            if dup is not None:
                                track_info["analysis_status"] = "duplicate_pcm"
                                track_info["duplicate_of_wav_path"] = dup["wav_path"]
                            else:
                                canonical_pcm.append((track_info, raw_pcm))
                                if asr_backend != "off":
                                    asr_data = _transcribe_wav(
                                        wav_path,
                                        backend=asr_backend,
                                        model_name=asr_model,
                                        language=asr_language,
                                        asr_cmd=asr_cmd,
                                    )
                                    t_path = wav_path.with_suffix(".transcript.json")
                                    atomic_json(t_path, asr_data)
                                    segs = asr_data.get("segments", [])
                                    track_info["transcript_path"] = str(t_path)
                                    track_info["transcript_sha256"] = sha256_file(t_path)
                                    track_info["segments"] = segs
                                    track_info["text"] = str(asr_data.get("text", "")).strip()
                                    track_info["analysis_status"] = (
                                        "machine_transcript_not_human_verified"
                                        if track_info["text"]
                                        else "full_audio_processed_no_recognized_text"
                                    )
                                    for seg in segs:
                                        dialogue_rows.append(
                                            {
                                                "relative_path": rel,
                                                "source_path": str(path),
                                                "stream_index": track_info["stream_index"],
                                                "channel_index": ch_idx,
                                                "start_seconds": seg["start"],
                                                "end_seconds": seg["end"],
                                                "text": seg["text"],
                                            }
                                        )
                                else:
                                    track_info["analysis_status"] = "asr_disabled"
                        audio_tracks.append(track_info)

                after = path.stat()
                need(
                    (before.st_size, before.st_mtime_ns) == (after.st_size, after.st_mtime_ns),
                    f"Source file changed during intake: {path}",
                )

                sheet_path = None
                if frames:
                    safe_name = hashlib.sha256(rel.encode()).hexdigest()[:12] + "_" + path.stem[:40] + ".jpg"
                    sheet_out = out / "contact_sheets" / safe_name
                    built = _build_contact_sheet(frames, sheet_out, title=f"{rel} ({duration:.1f}s)")
                    sheet_path = str(built) if built else None

                entry = {
                    "source_path": str(path),
                    "relative_path": rel,
                    "camera_group": path.parent.name,
                    "media_kind": media_kind,
                    "is_proxy": False,
                    "primary_original_path": None,
                    "source_sha256": digest,
                    "source_bytes": before.st_size,
                    "source_mtime_ns": before.st_mtime_ns,
                    "source_dir": str(src_dir),
                    "duration_seconds": round(duration, 6),
                    "video_fps": video.get("r_frame_rate") if video else None,
                    "color_transfer": video.get("color_transfer") if video else None,
                    "full_decode_completed": full_decode,
                    "frames": frames,
                    "audio_tracks": audio_tracks,
                    "contact_sheet_path": sheet_path,
                }
                atomic_json(marker, entry)
                catalog.append(entry)
            except Exception as exc:
                errors.append({"source_path": str(path), "error": f"{type(exc).__name__}: {exc}"})

        atomic_json(out / "source_catalog.json", catalog)
        atomic_json(out / "errors.json", errors)

        dialogue_csv = out / "dialogue_all.csv"
        with dialogue_csv.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(
                handle,
                fieldnames=["relative_path", "source_path", "stream_index", "channel_index", "start_seconds", "end_seconds", "text"],
            )
            writer.writeheader()
            writer.writerows(dialogue_rows)

        review_html = _write_review_html(catalog, out)
        summary = {
            "status": "complete" if not errors and not temporary else "incomplete",
            "source_root": str(root),
            "output_dir": str(out),
            "supported_count": len(supported),
            "catalog_count": len(catalog),
            "primary_video_count": sum(1 for c in catalog if c["media_kind"] == "video"),
            "proxy_count": sum(1 for c in catalog if c["is_proxy"]),
            "audio_file_count": sum(1 for c in catalog if c["media_kind"] == "audio"),
            "image_count": sum(1 for c in catalog if c["media_kind"] == "image"),
            "frame_count": sum(len(c["frames"]) for c in catalog),
            "audio_track_count": sum(len(c["audio_tracks"]) for c in catalog),
            "dialogue_segment_count": len(dialogue_rows),
            "temporary_files": temporary,
            "unsupported_files": unsupported,
            "errors": errors,
            "elapsed_seconds": round(time.time() - started, 3),
            "review_html": str(review_html),
            "source_catalog_sha256": sha256_file(out / "source_catalog.json"),
            "human_review_completed": False,
            "scope": "Midpoint stills and machine transcripts are candidate discovery aids only; watch and listen to original clips before selecting cuts.",
        }
        atomic_json(out / "intake_summary.json", summary)
        return summary


def _post_json(url: str, payload: dict[str, Any], *, timeout: float = 180.0) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:800]
        raise PipelineError(f"Embedding endpoint HTTP {exc.code}: {body}") from exc
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise PipelineError(f"Embedding endpoint error ({url}): {exc}") from exc


def _embed_batch(
    endpoint: str,
    inputs: list[Any],
    *,
    api_style: str,
    model: str | None,
    dimensions: int | None,
    role: str = "raw",
    batch_size: int = 8,
):
    try:
        import numpy as np
    except ImportError as exc:
        raise PipelineError("numpy is required for vector indexing/search; install with pip install '.[semantic]'") from exc

    base = endpoint.rstrip("/")
    vectors: list[Any] = []
    for start in range(0, len(inputs), batch_size):
        chunk = inputs[start : start + batch_size]
        if api_style == "multimodal":
            payload: dict[str, Any] = {"inputs": chunk, "role": role}
            if dimensions is not None:
                payload["dimensions"] = dimensions
            if model:
                payload["model"] = model
            resp = _post_json(f"{base}/embed", payload)
            raw_vecs = resp.get("embeddings")
            need(isinstance(raw_vecs, list), "Multimodal embedding response missing 'embeddings' list")
        elif api_style == "openai":
            text_inputs = [item if isinstance(item, str) else json.dumps(item, ensure_ascii=False) for item in chunk]
            payload = {"input": text_inputs}
            if model:
                payload["model"] = model
            if dimensions is not None:
                payload["dimensions"] = dimensions
            resp = _post_json(f"{base}/v1/embeddings", payload)
            data = resp.get("data")
            need(isinstance(data, list), "OpenAI-compatible embedding response missing 'data' list")
            raw_vecs = [row["embedding"] for row in sorted(data, key=lambda r: r.get("index", 0))]
        else:
            raise PipelineError(f"Unsupported api_style: {api_style!r}")

        arr = np.asarray(raw_vecs, dtype=np.float32)
        need(arr.ndim == 2 and arr.shape[0] == len(chunk), f"Unexpected embedding shape: {arr.shape}")
        need(bool(np.isfinite(arr).all()), "Embedding endpoint returned non-finite values")
        norms = np.linalg.norm(arr, axis=1, keepdims=True)
        need(bool((norms > 0).all()), "Embedding endpoint returned a zero-norm vector")
        arr = arr / norms
        vectors.append(arr)

    if not vectors:
        dim = dimensions or 0
        return np.empty((0, dim), dtype=np.float32)
    return np.concatenate(vectors, axis=0)


def build_index(
    intake_dir: Path,
    output_dir: Path,
    *,
    endpoint: str,
    api_style: str = "multimodal",
    model: str | None = None,
    dimensions: int | None = None,
    include_modalities: tuple[str, ...] = ("image", "speech_text"),
) -> dict[str, Any]:
    """Build a verifiable vector index from an intake directory using a pluggable HTTP embedding endpoint."""
    try:
        import numpy as np
    except ImportError as exc:
        raise PipelineError("numpy is required for vector indexing; install with pip install '.[semantic]'") from exc

    intake_path = intake_dir.expanduser().resolve()
    catalog_file = intake_path / "source_catalog.json"
    need(catalog_file.is_file(), f"source_catalog.json not found in {intake_path}; run 'rep intake' first")
    catalog = read_json(catalog_file, "source catalog")
    need(isinstance(catalog, list), "source_catalog.json must be a list")

    out = output_dir.expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)

    rows: list[dict[str, Any]] = []
    inputs: list[Any] = []
    for item in catalog:
        if item.get("is_proxy"):
            continue
        base = {
            "source_path": item["source_path"],
            "relative_path": item["relative_path"],
            "camera_group": item.get("camera_group"),
            "source_sha256": item["source_sha256"],
            "duration_seconds": item.get("duration_seconds"),
            "human_verified": False,
        }
        if "image" in include_modalities and api_style == "multimodal":
            for frame in item.get("frames", []):
                rec_id = hashlib.sha256(
                    f"{item['source_sha256']}|image|{frame['sample_seconds']}|{len(rows)}".encode()
                ).hexdigest()[:24]
                rows.append(
                    {
                        **base,
                        "id": rec_id,
                        "embedding_modality": "image",
                        "frame_path": frame["frame_path"],
                        "interval_start_seconds": frame["interval_start_seconds"],
                        "interval_end_seconds": frame["interval_end_seconds"],
                        "sample_seconds": frame["sample_seconds"],
                    }
                )
                inputs.append({"image": frame["frame_path"]})
        if "speech_text" in include_modalities:
            for tr in item.get("audio_tracks", []):
                for seg in tr.get("segments", []):
                    rec_id = hashlib.sha256(
                        f"{item['source_sha256']}|speech|{tr['stream_index']}|{tr['channel_index']}|{seg['start']}|{len(rows)}".encode()
                    ).hexdigest()[:24]
                    rows.append(
                        {
                            **base,
                            "id": rec_id,
                            "embedding_modality": "speech_text",
                            "stream_index": tr["stream_index"],
                            "channel_index": tr["channel_index"],
                            "interval_start_seconds": seg["start"],
                            "interval_end_seconds": seg["end"],
                            "sample_seconds": round((float(seg["start"]) + float(seg["end"])) / 2.0, 4),
                            "text": seg["text"],
                        }
                    )
                    inputs.append(f"title: transcript | text: {seg['text']}")

    need(len(rows) > 0, "No indexable records found for the requested modalities and api_style")

    with directory_lock(out, ".index.lock"):
        matrix = _embed_batch(
            endpoint,
            inputs,
            api_style=api_style,
            model=model,
            dimensions=dimensions,
            role="raw",
        )
        dim = int(matrix.shape[1])
        vec_tmp = out / "vectors.next.npy"
        np.save(vec_tmp, matrix, allow_pickle=False)
        vec_path = out / "vectors.npy"
        vec_tmp.replace(vec_path)
        meta_path = atomic_json(out / "metadata.json", rows)

        counts: dict[str, int] = {}
        for row in rows:
            mod = row["embedding_modality"]
            counts[mod] = counts.get(mod, 0) + 1

        complete = {
            "status": "complete",
            "intake_dir": str(intake_path),
            "api_style": api_style,
            "model": model,
            "dimensions": dim,
            "record_count": len(rows),
            "records_by_modality": counts,
            "vectors_sha256": sha256_file(vec_path),
            "metadata_sha256": sha256_file(meta_path),
            "human_review_completed": False,
            "scope": "Similarity candidates only; watch and listen to original clips before selecting cuts.",
        }
        atomic_json(out / "complete.json", complete)
        return complete


def search_indexes(
    index_dirs: list[Path],
    query: str,
    *,
    endpoint: str,
    api_style: str = "multimodal",
    model: str | None = None,
    modality: str | None = None,
    top_k: int = 8,
) -> dict[str, Any]:
    """Jointly search one or more immutable index collections without merging or overwriting base corpora."""
    try:
        import numpy as np
    except ImportError as exc:
        raise PipelineError("numpy is required for vector search; install with pip install '.[semantic]'") from exc

    need(len(index_dirs) > 0, "At least one --index directory is required")
    need(bool(query.strip()), "Query cannot be empty")

    all_rows: list[dict[str, Any]] = []
    matrices: list[Any] = []
    expected_dim: int | None = None

    for raw_dir in index_dirs:
        idx_dir = raw_dir.expanduser().resolve()
        complete = read_json(idx_dir / "complete.json", "index complete.json")
        need(complete.get("status") == "complete", f"Index is incomplete: {idx_dir}")
        vec_path = idx_dir / "vectors.npy"
        meta_path = idx_dir / "metadata.json"
        need(sha256_file(vec_path) == complete.get("vectors_sha256"), f"Vector SHA-256 mismatch in {idx_dir}")
        need(sha256_file(meta_path) == complete.get("metadata_sha256"), f"Metadata SHA-256 mismatch in {idx_dir}")
        rows = read_json(meta_path, "index metadata.json")
        mat = np.load(vec_path, allow_pickle=False)
        need(mat.shape[0] == len(rows), f"Row/vector count mismatch in {idx_dir}")
        if expected_dim is None:
            expected_dim = int(mat.shape[1])
        else:
            need(int(mat.shape[1]) == expected_dim, f"Dimension mismatch across indexes: {idx_dir}")
        for row in rows:
            all_rows.append({**row, "index_collection": idx_dir.name})
        matrices.append(mat)

    merged = np.concatenate(matrices, axis=0)
    query_vec = _embed_batch(
        endpoint,
        [query],
        api_style=api_style,
        model=model,
        dimensions=expected_dim,
        role="query",
    )[0]
    scores = merged @ query_vec
    order = [
        int(i)
        for i in np.argsort(-scores)
        if modality is None or all_rows[int(i)].get("embedding_modality") == modality
    ]
    hits = [{**all_rows[i], "score": round(float(scores[i]), 6)} for i in order[:top_k]]
    return {
        "query": query,
        "modality": modality,
        "collections_searched": [str(p.expanduser().resolve()) for p in index_dirs],
        "hit_count": len(hits),
        "hits": hits,
        "scope": "Similarity candidates only; watch and listen to original clips before selecting cuts.",
    }
