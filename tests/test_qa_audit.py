"""Tests for post-export QA auditing and unified CLI entrypoint."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest

from resolve_editorial_pipeline.cli import main as cli_main
from resolve_editorial_pipeline.common import PipelineError
from resolve_editorial_pipeline.qa_audit import audit_export


def _ffmpeg(cmd: list[str]) -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr


def test_audit_export_decode_loudness_black_and_audio_compare(tmp_path: Path) -> None:
    base_mp4 = tmp_path / "review_v01.mp4"
    _ffmpeg([
        "ffmpeg", "-v", "error", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25:duration=2.0",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2.0",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-ar", "48000",
        str(base_mp4),
    ])

    # Picture revised (different color) while copying original audio stream untouched
    revised_mp4 = tmp_path / "review_v02.mp4"
    _ffmpeg([
        "ffmpeg", "-v", "error", "-y",
        "-f", "lavfi", "-i", "smptebars=size=320x180:rate=25:duration=2.0",
        "-i", str(base_mp4),
        "-map", "0:v:0", "-map", "1:a:0",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "copy",
        str(revised_mp4),
    ])

    result = audit_export(
        revised_mp4,
        expected_frames=50,
        compare_audio_with=base_mp4,
        detect_black=True,
    )
    assert result["technical_decode_passed"] is True
    assert result["video"]["nb_frames"] == 50
    assert result["video"]["frame_count_matches"] is True
    assert result["audio"]["loudness"]["integrated_lufs"] is not None
    assert result["audio_comparison"]["encoded_stream_identical"] is True
    assert result["audio_comparison"]["decoded_pcm16_identical"] is True
    assert result["black_segments"] == []
    assert result["acceptance_boundaries"]["human_normal_speed_review_completed"] is False

    # Frame count mismatch fails closed
    with pytest.raises(PipelineError, match="Frame count mismatch"):
        audit_export(revised_mp4, expected_frames=49)


def test_cli_self_test_and_audit_report_no_overwrite(tmp_path: Path, capsys) -> None:
    rc = cli_main(["validate-plan", "--self-test"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["self_test"] == "passed"

    clip = tmp_path / "clip.mp4"
    _ffmpeg([
        "ffmpeg", "-v", "error", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=25:duration=1.0",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(clip),
    ])
    report = tmp_path / "qa.json"
    assert cli_main(["audit-export", str(clip), "--expected-frames", "25", "--report", str(report)]) == 0
    assert report.is_file()

    # Refusing to overwrite existing report
    assert cli_main(["audit-export", str(clip), "--report", str(report)]) == 2
