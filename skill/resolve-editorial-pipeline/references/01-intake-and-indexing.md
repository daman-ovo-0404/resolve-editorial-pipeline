# Phase 1: Multicam Intake, Deduplication, and Indexing

## 1. Establish the Read-Only Boundary First

Before touching any footage:

- Record the exact authorized source root(s), script revision, delivery resolution/FPS, and any project-supplied `packaging_spec`.
- Never write derived files, logs, or caches inside the camera backup directory. Pass `--protect` if extra source drives exist.
- If a download or camera offload is still in progress (`.part`, `.tmp`, `.downloading`), wait or pass an explicit `--manifest` listing verified files and SHA-256 hashes.

## 2. Run Read-Only Multicam Intake

```sh
rep intake \
  --source /path/to/camera_originals \
  --output runs/intake_base \
  --full-decode \
  --asr-backend off
```

What `rep intake` guarantees:

- **Proxy association without search pollution:** `.LRF` camera proxies are verified and linked to their parent video file, then excluded from frame/vector indexing so duplicate hits do not flood search results.
- **Adaptive midpoint sampling:** samples midpoint frames at `<= 6s` intervals (`<= 3s` for clips longer than `18s`) and renders time-coded `contact_sheets/` plus an offline `review.html`.
- **Multi-stream, multi-channel audio hygiene:** splits every audio stream and channel to 16 kHz mono PCM, skips true digital silence (`peak == 0`), and deduplicates bit-identical PCM channels (common on dual-mono camera tracks) before ASR.
- **Pluggable ASR:** pass `--asr-backend faster` (`faster-whisper`), `--asr-backend mlx` (`mlx-whisper`), or `--asr-backend cmd --asr-cmd "..."` to run any local recognizer. Machine transcripts are always tagged `machine_transcript_not_human_verified`.

## 3. Optional Multimodal Vector Indexing & Supplemental Shoots

When footage volume exceeds quick visual browsing, encode frames and speech segments against any local multimodal embedding server (such as an EmbeddingGemma 2 HTTP server) or OpenAI-compatible `/v1/embeddings` endpoint:

```sh
rep index \
  --intake runs/intake_base \
  --output runs/index_base \
  --endpoint http://127.0.0.1:8769 \
  --api-style multimodal
```

**Supplemental footage rule:** When reshoot or external B-roll arrives later, never overwrite or rebuild `index_base`. Run `rep intake` and `rep index` into a separate `runs/index_supplement` folder, then search both collections together:

```sh
rep search \
  --index runs/index_base \
  --index runs/index_supplement \
  --endpoint http://127.0.0.1:8769 \
  --modality image \
  --query "technician inspecting tire tread close-up"
```

Keep `--modality image` and `--modality speech_text` ranked separately so visual similarity and dialogue similarity are inspected independently.

## 4. Script-to-Footage Verification Table

Before writing a cut plan, break the script into beats and build an audit ledger with two mandatory columns:

1. **Literally depicted action:** what actually happens on camera from start to finish (do not trust filenames or single thumbnails—e.g., verify whether a person actually pushes a door open or walks through an already-open doorway).
2. **Supported claim & provenance:** what statement the clip can truthfully back up, tagged as `live_shoot`, `archival`, `external_demo`, `illustrative_graphic`, or `ai_assisted`.

If a required beat has no real footage, mark it as an explicit gap and confirm with the user whether to hold an empty `placeholder` slot or use a clearly labeled illustrative shot.
