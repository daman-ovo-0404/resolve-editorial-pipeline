"""Tests for multicam intake, proxy/PCM dedup, contact sheets, and multi-collection vector search."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import threading

import pytest

from resolve_editorial_pipeline.common import PipelineError
from resolve_editorial_pipeline.indexer import build_index, run_intake, search_indexes


def _ffmpeg(cmd: list[str]) -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr


class _MockEmbeddingHandler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        inputs = body.get("inputs", [])
        vecs = []
        for item in inputs:
            text = json.dumps(item, sort_keys=True, ensure_ascii=False)
            h = hashlib.sha256(text.encode("utf-8")).digest()
            # Deterministic 4-dim vector; bias toward keywords for query testing.
            v = [
                1.0 if "workshop" in text.lower() or "cam_a" in text.lower() else 0.1,
                1.0 if "supplement" in text.lower() or "extra" in text.lower() else 0.1,
                (h[0] / 255.0) + 0.05,
                (h[1] / 255.0) + 0.05,
            ]
            vecs.append(v)
        payload = json.dumps({"embeddings": vecs}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return


def test_multicam_intake_proxy_and_pcm_dedup_and_joint_search(tmp_path: Path) -> None:
    base_src = tmp_path / "footage_base"
    (base_src / "CamA").mkdir(parents=True)
    (base_src / "CamB").mkdir(parents=True)

    # CamA: video + dual-mono identical channels + matching .LRF proxy
    cam_a = base_src / "CamA" / "cam_a_clip.mp4"
    _ffmpeg([
        "ffmpeg", "-v", "error", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25:duration=2.0",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2.0",
        "-filter_complex", "[1:a]pan=stereo|c0=c0|c1=c0[aout]",
        "-map", "0:v", "-map", "[aout]",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "pcm_s16le",
        str(cam_a),
    ])
    shutil.copyfile(cam_a, base_src / "CamA" / "cam_a_clip.LRF")

    # CamB: video + ch0 tone + ch1 exact digital silence
    cam_b = base_src / "CamB" / "cam_b_clip.mp4"
    _ffmpeg([
        "ffmpeg", "-v", "error", "-y",
        "-f", "lavfi", "-i", "smptebars=size=320x180:rate=25:duration=2.0",
        "-f", "lavfi", "-i", "sine=frequency=660:sample_rate=48000:duration=2.0",
        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono",
        "-filter_complex", "[1:a][2:a]amerge=inputs=2[aout]",
        "-map", "0:v", "-map", "[aout]", "-shortest",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "pcm_s16le",
        str(cam_b),
    ])

    # Guard: output inside source root must fail closed
    with pytest.raises(PipelineError, match="outside protected"):
        run_intake(base_src, base_src / "bad_out")

    # Pluggable mock ASR command writing deterministic transcript JSON
    asr_script = tmp_path / "mock_asr.py"
    asr_script.write_text(
        "import json, sys\n"
        "wav, out = sys.argv[1], sys.argv[2]\n"
        "text = 'workshop arrival check' if 'CamA' in wav or True else 'clip'\n"
        "open(out, 'w').write(json.dumps({'complete': True, 'text': text, 'segments': [{'start': 0.1, 'end': 1.2, 'text': text}]}))\n",
        encoding="utf-8",
    )

    intake_base = tmp_path / "runs" / "intake_base"
    summary = run_intake(
        base_src,
        intake_base,
        full_decode=True,
        asr_backend="cmd",
        asr_cmd=f"python3 {asr_script} {{wav}} {{output}}",
    )
    assert summary["status"] == "complete"
    assert summary["primary_video_count"] == 2
    assert summary["proxy_count"] == 1
    assert summary["human_review_completed"] is False
    assert (intake_base / "review.html").is_file()
    assert (intake_base / "dialogue_all.csv").is_file()

    catalog = json.loads((intake_base / "source_catalog.json").read_text(encoding="utf-8"))
    by_rel = {item["relative_path"]: item for item in catalog}

    # Proxy linked to parent video and holds zero sampled frames
    proxy_entry = by_rel["CamA/cam_a_clip.LRF"]
    assert proxy_entry["is_proxy"] is True
    assert proxy_entry["primary_original_path"] == str(cam_a.resolve())
    assert proxy_entry["frames"] == []

    # CamA ch1 detected as bit-identical duplicate_pcm of ch0
    cam_a_tracks = by_rel["CamA/cam_a_clip.mp4"]["audio_tracks"]
    assert len(cam_a_tracks) == 2
    assert cam_a_tracks[0]["analysis_status"] == "machine_transcript_not_human_verified"
    assert cam_a_tracks[1]["analysis_status"] == "duplicate_pcm"

    # CamB ch1 detected as true digital_silence
    cam_b_tracks = by_rel["CamB/cam_b_clip.mp4"]["audio_tracks"]
    assert len(cam_b_tracks) == 2
    assert cam_b_tracks[0]["analysis_status"] == "machine_transcript_not_human_verified"
    assert cam_b_tracks[1]["analysis_status"] == "digital_silence"

    # Supplemental footage in a separate collection (non-destructive)
    supp_src = tmp_path / "footage_supplement"
    supp_src.mkdir()
    supp_clip = supp_src / "extra_insert.mp4"
    _ffmpeg([
        "ffmpeg", "-v", "error", "-y",
        "-f", "lavfi", "-i", "color=c=blue:s=320x180:r=25:d=1.5",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(supp_clip),
    ])
    intake_supp = tmp_path / "runs" / "intake_supp"
    supp_summary = run_intake(supp_src, intake_supp)
    assert supp_summary["status"] == "complete"

    # Spin up local mock embedding server to test indexing + joint search across base & supplement
    server = HTTPServer(("127.0.0.1", 0), _MockEmbeddingHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        endpoint = f"http://127.0.0.1:{port}"
        idx_base = tmp_path / "runs" / "index_base"
        idx_supp = tmp_path / "runs" / "index_supp"
        res_base = build_index(intake_base, idx_base, endpoint=endpoint, api_style="multimodal")
        res_supp = build_index(intake_supp, idx_supp, endpoint=endpoint, api_style="multimodal")
        assert res_base["status"] == "complete"
        assert res_base["records_by_modality"]["image"] >= 2
        assert res_base["records_by_modality"]["speech_text"] >= 2
        assert res_supp["records_by_modality"]["image"] >= 1

        # Search jointly without altering base index
        hits = search_indexes(
            [idx_base, idx_supp],
            "supplement extra",
            endpoint=endpoint,
            api_style="multimodal",
            modality="image",
            top_k=5,
        )
        assert hits["hit_count"] == 3
        collections = {h["index_collection"] for h in hits["hits"]}
        assert collections == {"index_base", "index_supp"}
        assert all(h["embedding_modality"] == "image" for h in hits["hits"])

        # Tampering with vectors triggers integrity error
        (idx_supp / "vectors.npy").write_bytes(b"corrupted")
        with pytest.raises(PipelineError, match="SHA-256 mismatch"):
            search_indexes([idx_base, idx_supp], "workshop", endpoint=endpoint)
    finally:
        server.shutdown()
        server.server_close()
