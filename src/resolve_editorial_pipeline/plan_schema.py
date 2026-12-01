"""Offline validation for declarative DaVinci Resolve cut plans.

This module never imports DaVinciResolveScript and never connects to Resolve.
"""
from __future__ import annotations

from fractions import Fraction
import json
import math
from pathlib import Path
import re
from typing import Any, Callable

from .common import (
    PipelineError,
    api_number,
    need,
    normalize_fps,
    parse_fraction,
    parse_integer,
    probe_media,
    timecode_origin_seconds,
)

DEFAULT_WIDTH = 3840
DEFAULT_HEIGHT = 2160
DEFAULT_TIMELINE_FPS = Fraction(30000, 1001)

CALIBRATED_TIMELINE_FPS = {Fraction(30000, 1001)}
CALIBRATED_FPS_RATIOS = {Fraction(1, 1), Fraction(2, 1)}

SUPPORTED_TIMELINE_FPS = {
    Fraction(24000, 1001),
    Fraction(24, 1),
    Fraction(25, 1),
    Fraction(30000, 1001),
    Fraction(30, 1),
    Fraction(50, 1),
    Fraction(60000, 1001),
    Fraction(60, 1),
}

CLIP_KINDS = {"video", "audio", "overlay", "still", "placeholder"}

STATIC_TRANSFORM_KEYS = {
    "Pan",
    "Tilt",
    "ZoomX",
    "ZoomY",
    "ZoomGang",
    "RotationAngle",
    "AnchorPointX",
    "AnchorPointY",
    "FlipX",
    "FlipY",
    "CropLeft",
    "CropRight",
    "CropTop",
    "CropBottom",
    "CropSoftness",
    "CropRetain",
    "Opacity",
    "Scaling",
    "ResizeFilter",
    "RetimeProcess",
}

MARKER_COLORS = {
    "Blue",
    "Cyan",
    "Green",
    "Yellow",
    "Red",
    "Pink",
    "Purple",
    "Fuchsia",
    "Rose",
    "Lavender",
    "Sky",
    "Mint",
    "Lemon",
    "Sand",
    "Cocoa",
    "Cream",
}

ALPHA_PIX_FMT_TAGS = ("yuva", "rgba", "argb", "bgra", "abgr", "gbrap")


def _absolute_existing_file(value: Any, label: str) -> Path:
    need(isinstance(value, str) and Path(value).is_absolute(), f"{label}: absolute path required")
    path = Path(value).resolve()
    need(path.is_file(), f"{label}: file not found: {path}")
    need(path.stat().st_size > 0, f"{label}: empty file: {path}")
    return path


def _stream_seconds(stream: dict[str, Any], info: dict[str, Any]) -> Fraction | None:
    try:
        if stream.get("duration_ts") is not None and stream.get("time_base"):
            return parse_fraction(stream["duration_ts"]) * parse_fraction(stream["time_base"])
        if stream.get("duration") not in (None, "N/A"):
            return parse_fraction(stream["duration"])
        fmt_duration = info.get("format", {}).get("duration")
        if fmt_duration not in (None, "N/A"):
            return parse_fraction(fmt_duration)
    except PipelineError:
        return None
    return None


def compute_source_range(
    clip: dict[str, Any],
    timeline_fps: Fraction,
) -> tuple[Fraction, Fraction, Fraction]:
    """Return (source_start_frame, source_end_frame_exclusive, source_frame_count) in source frames."""
    start = parse_fraction(clip["source_in_frame"], f"{clip['id']}.source_in_frame")
    count = Fraction(clip["duration_frames"]) * normalize_fps(clip["source_fps"]) / timeline_fps
    return start, start + count, count


def _validate_marker(marker: dict[str, Any], duration: int, label: str) -> None:
    need(isinstance(marker, dict), f"{label}: marker must be an object")
    offset = parse_integer(marker.get("offset_frames", 0), f"{label}.offset_frames")
    length = parse_integer(marker.get("duration_frames", 1), f"{label}.duration_frames", 1)
    need(offset + length <= duration, f"{label}: marker extends beyond clip duration")
    need(marker.get("color", "Blue") in MARKER_COLORS, f"{label}: unsupported marker color")


def validate_plan(
    plan: dict[str, Any],
    *,
    verify_files: bool = True,
    probe: Callable[[Path], dict[str, Any]] = probe_media,
) -> dict[str, Any]:
    """Validate a declarative Resolve cut plan offline without connecting to Resolve."""
    need(isinstance(plan, dict), "Plan root must be a JSON object")
    need(plan.get("schema_version") == 1, "schema_version must be 1")
    need(
        isinstance(plan.get("project_name"), str) and bool(plan["project_name"].strip()),
        "project_name is required",
    )

    timeline = plan.get("timeline", {})
    need(isinstance(timeline, dict), "timeline must be an object")
    need(
        isinstance(timeline.get("name"), str) and bool(timeline["name"].strip()),
        "timeline.name is required",
    )
    width = parse_integer(timeline.get("width", DEFAULT_WIDTH), "timeline.width", 2)
    height = parse_integer(timeline.get("height", DEFAULT_HEIGHT), "timeline.height", 2)
    need(width % 2 == 0 and height % 2 == 0, "timeline width and height must be even integers")

    timeline_fps = normalize_fps(timeline.get("fps", str(DEFAULT_TIMELINE_FPS)), "timeline.fps")
    need(
        timeline_fps in SUPPORTED_TIMELINE_FPS,
        f"Unsupported timeline.fps {timeline_fps}; use standard broadcast/film rate",
    )

    tc = timeline.get("start_timecode", "00:00:00:00")
    need(bool(re.fullmatch(r"\d{2}:\d{2}:\d{2}:\d{2}", str(tc))), "Use non-drop HH:MM:SS:FF start_timecode")
    hh, mm, ss, ff = map(int, str(tc).split(":"))
    nominal_fps = round(float(timeline_fps))
    need(hh < 24 and mm < 60 and ss < 60 and ff < nominal_fps, f"Invalid start_timecode {tc!r}")

    tracks = plan.get("tracks", {})
    need(isinstance(tracks, dict), "tracks must be an object")
    track_map: dict[tuple[str, int], dict[str, Any]] = {}
    for track_type in ("video", "audio"):
        specs = tracks.get(track_type, [])
        need(isinstance(specs, list), f"tracks.{track_type} must be a list")
        for idx, spec in enumerate(specs, 1):
            need(
                isinstance(spec, dict) and spec.get("index") == idx,
                f"tracks.{track_type} indexes must be contiguous 1..N",
            )
            need(
                isinstance(spec.get("name"), str) and bool(spec["name"].strip()),
                f"{track_type} track {idx} requires a non-empty name",
            )
            if track_type == "audio":
                need(spec.get("format") in ("mono", "stereo"), "Audio tracks must declare mono or stereo")
            track_map[(track_type, idx)] = spec
    need(("video", 1) in track_map, "V1 must be explicitly declared in tracks.video")

    grade_mode = plan.get("grade_mode", "defer")
    need(grade_mode in ("defer", "apply"), "grade_mode must be 'defer' or 'apply'")

    clips = plan.get("clips")
    need(isinstance(clips, list) and len(clips) > 0, "clips must be a non-empty list")

    seen_ids: set[str] = set()
    track_spans: dict[tuple[str, int], list[tuple[int, int, str]]] = {}
    prepared: list[dict[str, Any]] = []
    probe_cache: dict[str, dict[str, Any]] = {}
    uncalibrated_ratios: set[str] = set()

    for clip in clips:
        need(isinstance(clip, dict), "Each clip entry must be an object")
        mandatory = (
            "id",
            "kind",
            "path",
            "source_in_frame",
            "source_fps",
            "duration_frames",
            "record_frame",
            "track",
        )
        need(all(key in clip for key in mandatory), f"Clip missing mandatory keys: {clip.get('id', '?')}")
        ident = clip["id"]
        need(isinstance(ident, str) and bool(ident.strip()) and ident not in seen_ids, f"Duplicate/invalid clip id: {ident!r}")
        seen_ids.add(ident)

        kind = clip["kind"]
        need(kind in CLIP_KINDS, f"{ident}: unsupported kind {kind!r}")
        need(
            not clip.get("keyframes"),
            f"{ident}: dynamic keyframes are unsupported by this builder; use fusion_comp_path or pre-rendered media",
        )
        need(
            not clip.get("speed") and not clip.get("retime"),
            f"{ident}: automatic retime/speed is unsupported; supply rendered derivative media",
        )
        if kind == "still":
            raise PipelineError(
                f"{ident}: Resolve ignores still append ranges and applies default hold; "
                "render the graphic as a timeline-FPS video carrier and import as video or overlay"
            )

        duration = parse_integer(clip["duration_frames"], f"{ident}.duration_frames", 1)
        record = parse_integer(clip["record_frame"], f"{ident}.record_frame", 0)
        track = parse_integer(clip["track"], f"{ident}.track", 1)
        track_type = "audio" if kind == "audio" else "video"
        need((track_type, track) in track_map, f"{ident}: undeclared {track_type} track {track}")

        source_rate = normalize_fps(clip["source_fps"], f"{ident}.source_fps")
        start, end, count = compute_source_range(clip, timeline_fps)
        need(start >= 0 and count >= 1, f"{ident}: invalid source range")

        if kind in ("video", "overlay"):
            need(
                start.denominator == 1 and count.denominator == 1,
                f"{ident}: normal-speed video requires integral source frames; supply a matching-FPS derivative",
            )
            ratio = source_rate / timeline_fps
            if ratio not in CALIBRATED_FPS_RATIOS:
                uncalibrated_ratios.add(str(ratio))

        if kind == "overlay":
            need(track >= 2, f"{ident}: overlay must be placed on V2 or higher")
            need(
                clip.get("alpha_mode", "Premultiplied") in ("Premultiplied", "Straight"),
                f"{ident}: alpha_mode must be Premultiplied or Straight",
            )
            need(
                not clip.get("lut") and not clip.get("cdl"),
                f"{ident}: do not apply camera LUT/CDL to Rec.709 alpha overlays",
            )

        if kind == "placeholder":
            need(
                clip["path"] is None and track == 1 and start == 0,
                f"{ident}: placeholder requires path=null, track=1 (V1), and source_in_frame=0",
            )
            need(
                clip.get("status") == "user_authorized_placeholder",
                f"{ident}: placeholder requires status='user_authorized_placeholder'",
            )
            need(source_rate == timeline_fps, f"{ident}: placeholder must declare timeline FPS")
            need(
                not any(clip.get(k) for k in ("lut", "cdl", "transform", "fusion_comp_path")),
                f"{ident}: placeholder cannot carry image effects",
            )

        if clip.get("marker"):
            _validate_marker(clip["marker"], duration, ident)

        transform = clip.get("transform", {})
        need(
            isinstance(transform, dict) and set(transform).issubset(STATIC_TRANSFORM_KEYS),
            f"{ident}: unsupported static transform key",
        )
        for key, value in transform.items():
            need(
                isinstance(value, (int, float, bool)) and math.isfinite(float(value)),
                f"{ident}.transform.{key}: invalid value",
            )
        if "Opacity" in transform:
            need(0 <= float(transform["Opacity"]) <= 100, f"{ident}: Opacity must be within 0..100")

        if kind == "audio":
            need(
                start == 0 and source_rate == timeline_fps,
                f"{ident}: pre-trim 48 kHz WAV to exact sample range with source_in_frame=0 and "
                f"source_fps={timeline_fps}; non-zero/fractional audio in-points quantize in Resolve SDK",
            )
            need(
                not transform and not clip.get("lut") and not clip.get("cdl") and not clip.get("fusion_comp_path"),
                f"{ident}: image effects are not valid on audio clips",
            )

        if clip.get("lut"):
            lut = clip["lut"]
            need(isinstance(lut, dict) and isinstance(lut.get("path"), str), f"{ident}: lut.path required")
            parse_integer(lut.get("node", 1), f"{ident}.lut.node", 1)
            need(".." not in Path(lut["path"]).parts, f"{ident}: parent path traversal not allowed in lut.path")
            if verify_files and Path(lut["path"]).is_absolute():
                _absolute_existing_file(lut["path"], f"{ident}.lut.path")

        if clip.get("cdl"):
            cdl = clip["cdl"]
            need(isinstance(cdl, dict), f"{ident}: cdl must be an object")
            parse_integer(cdl.get("node", 1), f"{ident}.cdl.node", 1)
            for field in ("slope", "offset", "power"):
                need(
                    isinstance(cdl.get(field), list) and len(cdl[field]) == 3,
                    f"{ident}.cdl.{field}: RGB triplet required",
                )
                for value in cdl[field]:
                    parse_fraction(value, f"{ident}.cdl.{field}")
            need(parse_fraction(cdl.get("saturation", 1), f"{ident}.cdl.saturation") >= 0, f"{ident}: invalid CDL saturation")

        bin_path = clip.get("bin", plan.get("default_bin", []))
        need(
            isinstance(bin_path, list) and all(isinstance(part, str) and bool(part) for part in bin_path),
            f"{ident}: bin must be an array of existing folder names",
        )

        row: dict[str, Any] = {
            "id": ident,
            "kind": kind,
            "track_type": track_type,
            "track": track,
            "media_type": 2 if kind == "audio" else 1,
            "record_frame_relative": record,
            "duration_frames": duration,
            "source_fps": str(source_rate),
            "source_start_frame": api_number(start),
            "source_end_frame_exclusive": api_number(end),
            "source_frame_count": api_number(count),
            "bin": bin_path,
            "path": clip["path"],
        }

        if kind != "placeholder" and verify_files:
            resolved_path = _absolute_existing_file(clip["path"], f"{ident}.path")
            row["path"] = str(resolved_path)
            if str(resolved_path) not in probe_cache:
                probe_cache[str(resolved_path)] = probe(resolved_path)
            info = probe_cache[str(resolved_path)]
            streams = [s for s in info.get("streams", []) if s.get("codec_type") == track_type]
            need(bool(streams), f"{ident}: no {track_type} stream in {resolved_path}")
            stream = streams[0]

            if kind == "overlay":
                pix_fmt = str(stream.get("pix_fmt", ""))
                need(
                    any(tag in pix_fmt for tag in ALPHA_PIX_FMT_TAGS),
                    f"{ident}: overlay stream must contain an alpha channel; got pix_fmt={pix_fmt!r}",
                )

            seconds = _stream_seconds(stream, info)
            need(seconds is not None, f"{ident}: media duration unavailable")

            if kind == "audio":
                audios = [s for s in info.get("streams", []) if s.get("codec_type") == "audio"]
                videos = [s for s in info.get("streams", []) if s.get("codec_type") == "video"]
                need(
                    resolved_path.suffix.lower() == ".wav" and len(audios) == 1 and not videos,
                    f"{ident}: audio clips must be single-stream 48 kHz WAVs, not multi-track camera media",
                )
                need(
                    int(stream.get("sample_rate", 0)) == 48000 and stream.get("channels") in (1, 2),
                    f"{ident}: audio must be 48 kHz mono or stereo WAV",
                )
                expected_format = "mono" if stream["channels"] == 1 else "stereo"
                need(
                    track_map[("audio", track)]["format"] == expected_format,
                    f"{ident}: WAV channel count ({expected_format}) mismatches track format",
                )
            else:
                actual_fps = normalize_fps(stream.get("avg_frame_rate") or stream.get("r_frame_rate"))
                need(
                    abs(float(actual_fps - source_rate)) <= 0.002,
                    f"{ident}: declared source_fps ({source_rate}) differs from ffprobe ({actual_fps})",
                )
                need(
                    stream.get("field_order") not in ("tt", "bb", "tb", "bt"),
                    f"{ident}: interlaced source is unsupported",
                )
                if stream.get("nb_frames") not in (None, "N/A"):
                    need(
                        start + count <= int(stream["nb_frames"]),
                        f"{ident}: requested source range exceeds video frame count",
                    )

            requested_end_seconds = (start + count) / source_rate
            tolerance = Fraction(1, 48000) if kind == "audio" else Fraction(1, 1000)
            need(
                requested_end_seconds <= seconds + tolerance,
                f"{ident}: requested source range ({float(requested_end_seconds):.4f}s) exceeds media duration ({float(seconds):.4f}s)",
            )
            row["probe"] = {
                "codec": stream.get("codec_name"),
                "channels": stream.get("channels"),
                "sample_rate": stream.get("sample_rate"),
                "pix_fmt": stream.get("pix_fmt"),
                "duration_seconds": float(seconds),
                "nb_frames": stream.get("nb_frames"),
            }

        if clip.get("fusion_comp_path") and verify_files:
            _absolute_existing_file(clip["fusion_comp_path"], f"{ident}.fusion_comp_path")

        track_spans.setdefault((track_type, track), []).append((record, record + duration, ident))
        prepared.append(row)

    for track_key, intervals in track_spans.items():
        intervals.sort()
        for left, right in zip(intervals, intervals[1:]):
            need(
                left[1] <= right[0],
                f"{track_key}: {left[2]} overlaps {right[2]}; place J/L overlaps on separate tracks",
            )

    if plan.get("subtitle_srt") and verify_files:
        srt = _absolute_existing_file(plan["subtitle_srt"], "subtitle_srt")
        need(srt.suffix.lower() == ".srt", "subtitle_srt must end with .srt")
        text = srt.read_text(encoding="utf-8-sig")
        need("-->" in text, "subtitle_srt does not contain any SRT timecode cues")

    warnings = [
        "Dry-run checks files and frame arithmetic offline; Media Pool FPS and SDK readback are verified during --execute.",
        "External SRT remains a manual Resolve UI subtitle import; undocumented subtitle APIs are never called.",
        "Static properties only; dynamic keyframes and automatic retime are rejected. grade_mode defaults to defer.",
    ]
    calibrated = timeline_fps in CALIBRATED_TIMELINE_FPS and not uncalibrated_ratios
    if not calibrated:
        warnings.append(
            f"Uncalibrated timeline_fps={timeline_fps} or source/timeline ratios={sorted(uncalibrated_ratios)}: "
            "run a single-clip calibration render on your Resolve build before full execution."
        )

    return {
        "validation": "passed",
        "resolve_connected": False,
        "calibrated_profile": calibrated,
        "timeline": {
            "name": timeline["name"],
            "width": width,
            "height": height,
            "fps": str(timeline_fps),
            "start_timecode": str(tc),
        },
        "timeline_fps_exact": str(timeline_fps),
        "clip_count": len(clips),
        "placeholder_count": sum(1 for c in clips if c["kind"] == "placeholder"),
        "planned_duration_frames": max(c["record_frame"] + c["duration_frames"] for c in clips),
        "clips": prepared,
        "warnings": warnings,
    }


def self_test() -> dict[str, Any]:
    """Run an in-memory contract self-test without touching disk or DaVinci Resolve."""
    base = {
        "schema_version": 1,
        "project_name": "MEMORY_TEST_ONLY",
        "timeline": {"name": "MEMORY_TEST_ONLY", "width": 3840, "height": 2160, "fps": "30000/1001"},
        "tracks": {
            "video": [{"index": 1, "name": "V1_Main"}, {"index": 2, "name": "V2_Graphics"}],
            "audio": [{"index": 1, "name": "A1_Dialogue", "format": "mono"}],
        },
        "clips": [
            {
                "id": "cam_59p_to_29p",
                "kind": "video",
                "path": "/not-opened.mp4",
                "source_in_frame": 120,
                "source_fps": "60000/1001",
                "duration_frames": 90,
                "record_frame": 0,
                "track": 1,
            },
            {
                "id": "clean_dx_wav",
                "kind": "audio",
                "path": "/not-opened.wav",
                "source_in_frame": 0,
                "source_fps": "30000/1001",
                "duration_frames": 30,
                "record_frame": 0,
                "track": 1,
            },
            {
                "id": "authorized_gap",
                "kind": "placeholder",
                "path": None,
                "source_in_frame": 0,
                "source_fps": "30000/1001",
                "duration_frames": 60,
                "record_frame": 90,
                "track": 1,
                "status": "user_authorized_placeholder",
            },
        ],
    }
    result = validate_plan(base, verify_files=False)
    first, audio, gap = result["clips"]
    assert first["source_frame_count"] == 180 and first["source_end_frame_exclusive"] == 300
    assert audio["source_frame_count"] == 30 and audio["source_end_frame_exclusive"] == 30
    assert timecode_origin_seconds("13:11:50;04", Fraction(60000, 1001)) == parse_fraction("47510.0626")
    assert gap["record_frame_relative"] == 90 and result["planned_duration_frames"] == 150

    bad_audio = json.loads(json.dumps(base))
    bad_audio["clips"][1]["source_in_frame"] = 0.25
    try:
        validate_plan(bad_audio, verify_files=False)
    except PipelineError:
        pass
    else:
        raise AssertionError("Fractional non-zero audio in-point was not rejected")

    overlap = json.loads(json.dumps(base))
    overlap["clips"][2]["record_frame"] = 89
    try:
        validate_plan(overlap, verify_files=False)
    except PipelineError:
        pass
    else:
        raise AssertionError("Same-track overlap was not rejected")

    keyframes = json.loads(json.dumps(base))
    keyframes["clips"][0]["keyframes"] = {"ZoomX": [[0, 1.0], [90, 1.1]]}
    try:
        validate_plan(keyframes, verify_files=False)
    except PipelineError:
        pass
    else:
        raise AssertionError("Unsupported keyframes were not rejected")

    return {
        "self_test": "passed",
        "resolve_connected": False,
        "media_files_created": False,
        "checks": [
            "59.94->29.97 exact 2x source count",
            "exclusive endFrame boundary",
            "pre-trimmed zero-in 29.97 WAV enforcement",
            "drop-frame SMPTE TC normalization",
            "authorized empty V1 placeholder",
            "same-track overlap rejection",
            "unsupported keyframes rejection",
        ],
    }
