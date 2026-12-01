"""Post-export technical QA audit (decode, specs, loudness, black frames, audio comparison).

Technical QA proves file integrity only; it never substitutes for 1x normal-speed human review.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import re
import subprocess
from typing import Any

from .common import PipelineError, find_binary, need, probe_media, run_command, sha256_file


def _stream_hash(ffmpeg_bin: str, media_path: Path, map_spec: str, *, decoded_pcm: bool = False) -> str:
    cmd = [ffmpeg_bin, "-v", "error", "-nostdin", "-i", str(media_path), "-map", map_spec]
    if decoded_pcm:
        cmd += ["-c:a", "pcm_s16le", "-f", "hash", "-hash", "sha256", "-"]
    else:
        cmd += ["-c", "copy", "-f", "hash", "-hash", "sha256", "-"]
    proc = run_command(cmd, timeout=300)
    match = re.search(r"SHA256=([0-9a-fA-F]{64})", proc.stdout)
    need(match is not None, f"Could not extract stream SHA-256 for {media_path} ({map_spec})")
    return match.group(1).lower()


def _measure_loudness(ffmpeg_bin: str, media_path: Path) -> dict[str, float | None]:
    cmd = [
        ffmpeg_bin,
        "-hide_banner",
        "-nostdin",
        "-i",
        str(media_path),
        "-vn",
        "-af",
        "ebur128=peak=true",
        "-f",
        "null",
        "-",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=300)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PipelineError(f"Loudness measurement failed: {exc}") from exc
    if proc.returncode != 0:
        raise PipelineError(f"ebur128 failed: {proc.stderr[-1000:]}")
    text = proc.stderr
    lufs_matches = re.findall(r"^\s*I:\s*(-?\d+(?:\.\d+)?)\s*LUFS", text, flags=re.MULTILINE)
    peak_matches = re.findall(r"^\s*Peak:\s*(-?\d+(?:\.\d+)?)\s*dBFS", text, flags=re.MULTILINE)
    return {
        "integrated_lufs": float(lufs_matches[-1]) if lufs_matches else None,
        "true_peak_dbfs": float(peak_matches[-1]) if peak_matches else None,
    }


def _detect_black_segments(ffmpeg_bin: str, media_path: Path, min_duration: float = 0.1) -> list[dict[str, float]]:
    cmd = [
        ffmpeg_bin,
        "-hide_banner",
        "-nostdin",
        "-i",
        str(media_path),
        "-an",
        "-vf",
        f"blackdetect=d={min_duration}:pix_th=0.05",
        "-f",
        "null",
        "-",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=300)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PipelineError(f"blackdetect failed: {exc}") from exc
    if proc.returncode != 0:
        raise PipelineError(f"blackdetect exited {proc.returncode}: {proc.stderr[-1000:]}")
    segments: list[dict[str, float]] = []
    pattern = re.compile(
        r"black_start:([0-9.]+)\s+black_end:([0-9.]+)\s+black_duration:([0-9.]+)"
    )
    for m in pattern.finditer(proc.stderr):
        segments.append(
            {
                "start_seconds": float(m.group(1)),
                "end_seconds": float(m.group(2)),
                "duration_seconds": float(m.group(3)),
            }
        )
    return segments


def audit_export(
    media_path: Path,
    *,
    expected_frames: int | None = None,
    compare_audio_with: Path | None = None,
    detect_black: bool = False,
    ffmpeg: Path | str | None = None,
    ffprobe: Path | str | None = None,
) -> dict[str, Any]:
    """Run deterministic technical QA on an exported video file."""
    target = media_path.expanduser().resolve()
    need(target.is_file() and target.stat().st_size > 0, f"Export file missing or empty: {target}")
    ffmpeg_bin = find_binary("ffmpeg", ffmpeg)
    ffprobe_bin = find_binary("ffprobe", ffprobe)

    info = probe_media(target, ffprobe=ffprobe_bin)
    streams = info.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    need(video is not None, f"No video stream found in {target}")

    # Full decode verification with -xerror.
    run_command(
        [ffmpeg_bin, "-v", "error", "-xerror", "-nostdin", "-i", str(target), "-map", "0:v?", "-map", "0:a?", "-f", "null", "-"],
        timeout=600,
    )

    # Exact frame count via ffprobe count_packets if nb_frames is missing.
    nb_frames: int | None = None
    if video.get("nb_frames") not in (None, "N/A"):
        nb_frames = int(video["nb_frames"])
    else:
        pkt_proc = run_command(
            [
                ffprobe_bin,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-count_frames",
                "-show_entries",
                "stream=nb_read_frames",
                "-of",
                "default=nokey=1:noprint_wrappers=1",
                str(target),
            ],
            timeout=180,
        )
        raw_count = pkt_proc.stdout.strip()
        if raw_count.isdigit():
            nb_frames = int(raw_count)

    frame_match: bool | None = None
    if expected_frames is not None:
        need(nb_frames is not None, "Could not determine decoded video frame count")
        frame_match = nb_frames == expected_frames
        need(frame_match, f"Frame count mismatch: expected {expected_frames}, got {nb_frames}")

    loudness = _measure_loudness(ffmpeg_bin, target) if audio is not None else None
    black_segments = _detect_black_segments(ffmpeg_bin, target) if detect_black else None

    audio_comparison: dict[str, Any] | None = None
    if compare_audio_with is not None:
        baseline = compare_audio_with.expanduser().resolve()
        need(baseline.is_file(), f"Audio comparison baseline not found: {baseline}")
        need(audio is not None, f"Target export has no audio stream: {target}")
        base_info = probe_media(baseline, ffprobe=ffprobe_bin)
        base_audio = next((s for s in base_info.get("streams", []) if s.get("codec_type") == "audio"), None)
        need(base_audio is not None, f"Baseline file has no audio stream: {baseline}")

        target_stream_hash = _stream_hash(ffmpeg_bin, target, "0:a:0", decoded_pcm=False)
        base_stream_hash = _stream_hash(ffmpeg_bin, baseline, "0:a:0", decoded_pcm=False)
        target_pcm_hash = _stream_hash(ffmpeg_bin, target, "0:a:0", decoded_pcm=True)
        base_pcm_hash = _stream_hash(ffmpeg_bin, baseline, "0:a:0", decoded_pcm=True)

        target_dur = float(audio.get("duration") or info.get("format", {}).get("duration") or 0.0)
        base_dur = float(base_audio.get("duration") or base_info.get("format", {}).get("duration") or 0.0)
        audio_comparison = {
            "baseline_path": str(baseline),
            "encoded_stream_identical": target_stream_hash == base_stream_hash,
            "decoded_pcm16_identical": target_pcm_hash == base_pcm_hash,
            "duration_delta_seconds": round(target_dur - base_dur, 6),
            "target_stream_sha256": target_stream_hash,
            "baseline_stream_sha256": base_stream_hash,
            "target_pcm16_sha256": target_pcm_hash,
            "baseline_pcm16_sha256": base_pcm_hash,
            "note": "Re-encoding AAC can change per-sample hashes even when timeline audio tracks are untouched; inspect decoded_pcm16_identical and duration_delta_seconds alongside human listening.",
        }

    return {
        "file_path": str(target),
        "file_bytes": target.stat().st_size,
        "file_sha256": sha256_file(target),
        "technical_decode_passed": True,
        "video": {
            "codec": video.get("codec_name"),
            "width": video.get("width"),
            "height": video.get("height"),
            "r_frame_rate": video.get("r_frame_rate"),
            "avg_frame_rate": video.get("avg_frame_rate"),
            "pix_fmt": video.get("pix_fmt"),
            "nb_frames": nb_frames,
            "expected_frames": expected_frames,
            "frame_count_matches": frame_match,
            "duration_seconds": float(info.get("format", {}).get("duration") or 0.0),
        },
        "audio": (
            {
                "codec": audio.get("codec_name"),
                "sample_rate": int(audio.get("sample_rate") or 0),
                "channels": audio.get("channels"),
                "loudness": loudness,
            }
            if audio is not None
            else None
        ),
        "black_segments": black_segments,
        "audio_comparison": audio_comparison,
        "acceptance_boundaries": {
            "technical_decode_passed": True,
            "human_normal_speed_review_completed": False,
            "stakeholder_approval": False,
            "published": False,
        },
    }
