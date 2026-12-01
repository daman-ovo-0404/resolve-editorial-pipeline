"""Unit and FFmpeg-backed tests for declarative Resolve cut plan validation."""
from __future__ import annotations

import copy
from fractions import Fraction
import json
from pathlib import Path
import subprocess
import sys

import pytest

from resolve_editorial_pipeline.common import PipelineError, timecode_origin_seconds
from resolve_editorial_pipeline.plan_schema import self_test, validate_plan


def _ffmpeg(cmd: list[str]) -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr


def test_builtin_self_test_passes_without_resolve() -> None:
    result = self_test()
    assert result["self_test"] == "passed"
    assert result["resolve_connected"] is False
    assert "DaVinciResolveScript" not in sys.modules


def test_drop_frame_and_nondrop_timecode_math() -> None:
    # 13:11:50;04 at 59.94 fps drop-frame -> exact 47510.0626 seconds
    sec = timecode_origin_seconds("13:11:50;04", Fraction(60000, 1001))
    assert abs(float(sec) - 47510.0626) < 1e-6

    non_drop = timecode_origin_seconds("01:00:00:00", Fraction(30000, 1001))
    assert abs(float(non_drop) - (3600 * 30 / (30000 / 1001))) < 1e-6


def test_dry_run_with_real_ffmpeg_media_and_fail_closed_guards(tmp_path: Path) -> None:
    cam_5994 = tmp_path / "cam_5994.mp4"
    _ffmpeg([
        "ffmpeg", "-v", "error", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=60000/1001:duration=2.5",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(cam_5994),
    ])

    overlay_alpha = tmp_path / "overlay_alpha.mov"
    _ffmpeg([
        "ffmpeg", "-v", "error", "-y",
        "-f", "lavfi", "-i", "color=c=black@0.0:s=320x180:r=30000/1001:d=2.0,format=yuva444p10le",
        "-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le", str(overlay_alpha),
    ])

    dx_wav = tmp_path / "dx_48k_mono.wav"
    _ffmpeg([
        "ffmpeg", "-v", "error", "-y",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2.5",
        "-ac", "1", "-ar", "48000", "-c:a", "pcm_s16le", str(dx_wav),
    ])

    srt = tmp_path / "captions.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:01,500\nSample line.\n", encoding="utf-8")

    plan = {
        "schema_version": 1,
        "project_name": "UnitTestProject",
        "timeline": {
            "name": "Cut_v01",
            "width": 3840,
            "height": 2160,
            "fps": "30000/1001",
            "start_timecode": "00:00:00:00",
        },
        "tracks": {
            "video": [{"index": 1, "name": "V1"}, {"index": 2, "name": "V2"}],
            "audio": [{"index": 1, "name": "A1_DX", "format": "mono"}],
        },
        "clips": [
            {
                "id": "C01",
                "kind": "video",
                "path": str(cam_5994),
                "source_in_frame": 10,
                "source_fps": "60000/1001",
                "duration_frames": 45,
                "record_frame": 0,
                "track": 1,
            },
            {
                "id": "O01",
                "kind": "overlay",
                "path": str(overlay_alpha),
                "source_in_frame": 0,
                "source_fps": "30000/1001",
                "duration_frames": 30,
                "record_frame": 5,
                "track": 2,
                "alpha_mode": "Premultiplied",
            },
            {
                "id": "A01",
                "kind": "audio",
                "path": str(dx_wav),
                "source_in_frame": 0,
                "source_fps": "30000/1001",
                "duration_frames": 45,
                "record_frame": 0,
                "track": 1,
            },
            {
                "id": "G01",
                "kind": "placeholder",
                "path": None,
                "source_in_frame": 0,
                "source_fps": "30000/1001",
                "duration_frames": 30,
                "record_frame": 45,
                "track": 1,
                "status": "user_authorized_placeholder",
            },
        ],
        "subtitle_srt": str(srt),
    }

    report = validate_plan(plan, verify_files=True)
    assert report["validation"] == "passed"
    assert report["calibrated_profile"] is True
    assert report["placeholder_count"] == 1
    assert report["planned_duration_frames"] == 75
    assert report["clips"][0]["source_frame_count"] == 90
    assert report["clips"][0]["source_end_frame_exclusive"] == 100

    # Reject overlay without alpha channel
    no_alpha = copy.deepcopy(plan)
    no_alpha["clips"][1]["path"] = str(cam_5994)
    no_alpha["clips"][1]["source_fps"] = "60000/1001"
    with pytest.raises(PipelineError, match="alpha channel"):
        validate_plan(no_alpha, verify_files=True)

    # Reject still kind
    bad_still = copy.deepcopy(plan)
    bad_still["clips"][0]["kind"] = "still"
    with pytest.raises(PipelineError, match="still"):
        validate_plan(bad_still, verify_files=False)

    # Reject non-zero audio source_in_frame
    bad_audio_in = copy.deepcopy(plan)
    bad_audio_in["clips"][2]["source_in_frame"] = 1
    with pytest.raises(PipelineError, match="source_in_frame=0"):
        validate_plan(bad_audio_in, verify_files=True)

    # Reject channel-to-track mismatch (mono WAV on stereo track)
    bad_ch = copy.deepcopy(plan)
    bad_ch["tracks"]["audio"][0]["format"] = "stereo"
    with pytest.raises(PipelineError, match="mismatches track format"):
        validate_plan(bad_ch, verify_files=True)

    # Reject LUT on overlay
    bad_lut = copy.deepcopy(plan)
    bad_lut["clips"][1]["lut"] = {"path": "look.cube", "node": 1}
    with pytest.raises(PipelineError, match="LUT/CDL"):
        validate_plan(bad_lut, verify_files=False)

    # Reject unauthorized placeholder
    bad_gap = copy.deepcopy(plan)
    bad_gap["clips"][3]["status"] = "guess"
    with pytest.raises(PipelineError, match="user_authorized_placeholder"):
        validate_plan(bad_gap, verify_files=False)
