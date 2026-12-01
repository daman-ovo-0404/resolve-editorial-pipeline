#!/usr/bin/env python3
"""Generate a small offline multicam demo workspace using FFmpeg.

Creates:
- footage/CameraA/shot_01_5994.mp4   (60000/1001 fps video + dual-mono identical audio)
- footage/CameraA/shot_01_5994.LRF   (camera proxy linked to shot_01_5994.mp4)
- footage/CameraB/shot_02_2997.mp4   (30000/1001 fps video + ch0 tone + ch1 digital silence)
- graphics/card_2997_alpha.mov       (30000/1001 fps transparent ProRes 4444 alpha overlay)
- audio/clean_dx_01.wav              (48 kHz mono pre-trimmed WAV)
- audio/music_bed.wav                (48 kHz stereo pre-trimmed WAV)
- captions/verified.srt              (UTF-8 SRT)
- plan.json                          (ready for `rep validate-plan`)
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import subprocess


def _run(cmd: list[str]) -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"FFmpeg failed ({proc.returncode}): {proc.stderr[-1200:]}")


def build_demo(target_dir: Path) -> Path:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg is required on PATH to generate the offline demo")

    root = target_dir.expanduser().resolve()
    cam_a_dir = root / "footage" / "CameraA"
    cam_b_dir = root / "footage" / "CameraB"
    gfx_dir = root / "graphics"
    audio_dir = root / "audio"
    cap_dir = root / "captions"
    for d in (cam_a_dir, cam_b_dir, gfx_dir, audio_dir, cap_dir):
        d.mkdir(parents=True, exist_ok=True)

    cam_a = cam_a_dir / "shot_01_5994.mp4"
    _run([
        ffmpeg, "-v", "error", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=60000/1001:duration=3.0",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=3.0",
        "-filter_complex", "[1:a]pan=stereo|c0=c0|c1=c0[aout]",
        "-map", "0:v", "-map", "[aout]",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-ar", "48000",
        str(cam_a),
    ])

    proxy_a = cam_a_dir / "shot_01_5994.LRF"
    shutil.copyfile(cam_a, proxy_a)

    cam_b = cam_b_dir / "shot_02_2997.mp4"
    _run([
        ffmpeg, "-v", "error", "-y",
        "-f", "lavfi", "-i", "smptebars=size=640x360:rate=30000/1001:duration=3.0",
        "-f", "lavfi", "-i", "sine=frequency=660:sample_rate=48000:duration=3.0",
        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono",
        "-filter_complex", "[1:a][2:a]amerge=inputs=2[aout]",
        "-map", "0:v", "-map", "[aout]", "-shortest",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-ar", "48000",
        str(cam_b),
    ])

    overlay = gfx_dir / "card_2997_alpha.mov"
    _run([
        ffmpeg, "-v", "error", "-y",
        "-f", "lavfi", "-i", "color=c=black@0.0:s=640x360:r=30000/1001:d=2.0,format=yuva444p10le",
        "-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le",
        str(overlay),
    ])

    dx_wav = audio_dir / "clean_dx_01.wav"
    _run([
        ffmpeg, "-v", "error", "-y",
        "-f", "lavfi", "-i", "sine=frequency=520:sample_rate=48000:duration=2.1",
        "-ac", "1", "-ar", "48000", "-c:a", "pcm_s16le",
        str(dx_wav),
    ])

    music_wav = audio_dir / "music_bed.wav"
    _run([
        ffmpeg, "-v", "error", "-y",
        "-f", "lavfi", "-i", "sine=frequency=220:sample_rate=48000:duration=5.0",
        "-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le",
        str(music_wav),
    ])

    srt = cap_dir / "verified.srt"
    srt.write_text(
        "1\n00:00:00,000 --> 00:00:02,000\nWelcome to the studio workshop.\n\n",
        encoding="utf-8",
    )

    plan = {
        "schema_version": 1,
        "project_name": "Sample_Studio_Story",
        "timeline": {
            "name": "StoryCut_v01_Demo",
            "width": 3840,
            "height": 2160,
            "fps": "30000/1001",
            "start_timecode": "00:00:00:00",
        },
        "default_bin": [],
        "grade_mode": "defer",
        "tracks": {
            "video": [
                {"index": 1, "name": "V1_Main"},
                {"index": 2, "name": "V2_Overlays"},
            ],
            "audio": [
                {"index": 1, "name": "A1_Dialogue", "format": "mono"},
                {"index": 2, "name": "A2_Music", "format": "stereo"},
            ],
        },
        "clips": [
            {
                "id": "S01_camA_5994",
                "kind": "video",
                "path": str(cam_a),
                "source_in_frame": 12,
                "source_fps": "60000/1001",
                "duration_frames": 60,
                "record_frame": 0,
                "track": 1,
                "marker": {"name": "Beat 1", "note": "Verified entry/exit action", "color": "Blue"},
            },
            {
                "id": "S01_overlay",
                "kind": "overlay",
                "path": str(overlay),
                "source_in_frame": 0,
                "source_fps": "30000/1001",
                "duration_frames": 45,
                "record_frame": 10,
                "track": 2,
                "alpha_mode": "Premultiplied",
            },
            {
                "id": "S02_authorized_gap",
                "kind": "placeholder",
                "path": None,
                "source_in_frame": 0,
                "source_fps": "30000/1001",
                "duration_frames": 30,
                "record_frame": 60,
                "track": 1,
                "status": "user_authorized_placeholder",
                "label": "Pending exterior B-roll insert",
            },
            {
                "id": "S03_camB_2997",
                "kind": "video",
                "path": str(cam_b),
                "source_in_frame": 0,
                "source_fps": "30000/1001",
                "duration_frames": 45,
                "record_frame": 90,
                "track": 1,
            },
            {
                "id": "S01_clean_dx",
                "kind": "audio",
                "path": str(dx_wav),
                "source_in_frame": 0,
                "source_fps": "30000/1001",
                "duration_frames": 60,
                "record_frame": 0,
                "track": 1,
            },
            {
                "id": "M01_bed",
                "kind": "audio",
                "path": str(music_wav),
                "source_in_frame": 0,
                "source_fps": "30000/1001",
                "duration_frames": 135,
                "record_frame": 0,
                "track": 2,
            },
        ],
        "subtitle_srt": str(srt),
    }

    plan_path = root / "plan.json"
    plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return root


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", help="Output directory for synthetic multicam demo")
    args = parser.parse_args()
    out = build_demo(Path(args.target))
    print(f"Created offline multicam demo at {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
