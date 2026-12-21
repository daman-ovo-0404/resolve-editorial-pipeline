# resolve-editorial-pipeline

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](LICENSE)

Turn multi-camera real-world footage and a narrative script into a **native, editable DaVinci Resolve timeline**—with traceable intake, battle-tested editorial craft rules, non-destructive feedback rounds, and layered export QA.

`resolve-editorial-pipeline` (CLI alias: `rep`) is a local Python CLI and an [AI Agent Skill](skill/resolve-editorial-pipeline/SKILL.md) for Codex, Claude Code, Cursor, and Cindy. It pairs with [batch-shorts-pipeline](https://github.com/daman-ovo-0404/batch-shorts-pipeline) (which targets FFmpeg batch shorts) by covering **story-driven, multi-round NLE editing in DaVinci Resolve**.

[简体中文](README.zh-CN.md) · [Editorial Craft Standards](skill/resolve-editorial-pipeline/references/02-editorial-craft-standards.md) · [Resolve Plan Contract](skill/resolve-editorial-pipeline/references/03-resolve-plan-and-build.md) · [Revision Loop & QA](skill/resolve-editorial-pipeline/references/04-revision-loop-and-qa.md)

---

## Why this exists

Generic Resolve MCP wrappers expose raw API calls, which is fine for moving a playhead—and brutal when you are actually cutting a multi-camera story across ten review rounds:

- **Camera drives get noisy fast.** A real shoot mixes 59.94 fps A-cams, 29.97 fps B-cams, `.LRF` proxy files, dual-mono camera mics, and silent channels. Blindly indexing everything pollutes search with proxies and burns ASR time on duplicate or dead channels.
- **Resolve's Scripting API has sharp edges.** Mixed-FPS `endFrame` boundaries are exclusive, drop-frame SMPTE `Start TC` breaks naive frame getters, non-zero audio in-points quantize by ~96 samples, still appends ignore requested duration, and `timeline.duplicate()` silently switches the active timeline pointer.
- **Early AI rough cuts fail on editorial craft, not syntax.** They slap opaque black slabs behind character intros, cut to a verbal response before viewers can read an on-screen prompt, double-stack subtitles on top of graphic titles, re-cut confirmed dialogue off Whisper gaps, or fake missing scenes with generic B-roll.

`resolve-editorial-pipeline` splits the job cleanly between deterministic code and front-loaded editorial standards:

- **Read-only multicam intake & supplemental search (`rep intake` / `index` / `search`).** Associates `.LRF` proxies to their parent video without indexing duplicates, splits every audio stream/channel to 16 kHz PCM, skips true digital silence, deduplicates bit-identical PCM channels, renders time-coded contact sheets + `review.html`, and supports searching base + supplemental shoot collections jointly without touching the base index.
- **Offline-validated declarative Resolve timeline builder (`rep validate-plan` / `build-timeline`).** Validates files, exact rational mixed-FPS math (`59.94 -> 29.97`), zero-in 48 kHz WAV audio, overlay alpha channels, same-track overlaps, and authorized empty `placeholder` gaps **without importing Resolve**. When executed, it creates a brand-new unique timeline, verifies every item and track post-append, saves the project, and exports a SHA-256 verified `.drp` backup.
- **Post-feedback editorial craft built into pass one.** The bundled Skill encodes concrete rules learned across real review cycles—reading-window causality, real action chains, live-location layered freeze-frames, camera-vs-graphics LUT/stabilization separation, isolated subtitle attributes, original-audio preservation, and factual/privacy redlines.
- **Layered export QA (`rep audit-export`).** Runs full FFmpeg `-xerror` decode, frame-count checks, EBU R128 loudness (LUFS / true peak), black-frame detection, and baseline audio comparison—while keeping technical checks strictly separate from 1× human review and sign-off.

```mermaid
flowchart LR
  Script[Existing Script / Revision] --> Plan[JSON Cut Plan + Craft Standards]
  Raw[Read-only Multicam Footage] --> Intake[rep intake<br/>proxy + PCM dedup + contact sheets]
  Intake --> Index[Optional: rep index / search<br/>separate image & speech collections]
  Intake --> Plan
  Index --> Plan

  Plan --> Validate[rep validate-plan<br/>offline math + media dry-run]
  Validate --> Build[rep build-timeline --execute<br/>new Resolve timeline + DRP backup]
  Build --> Revise[Feedback Rounds in Resolve/Fusion/AE]
  Revise --> Audit[rep audit-export<br/>decode + loudness + audio check]
```

---

## Starting Point & Expected Inputs

This pipeline starts **post-shoot**—once you already have a **narrative script** and a **read-only folder of raw multi-camera footage**. It intentionally does not cover pre-production ideation, topic brainstorming, or shoot planning.

Before starting a cut, bring:

1. **Read-only raw footage root (`--source`)** — camera originals (`.mp4`, `.mov`, `.mxf`, etc.), optional `.LRF` proxies, standalone recorder audio, and images (plus an optional `--manifest` with file list / SHA-256 hashes if transfers are staged).
2. **An existing script (with revision)** — used to break down story beats, verify what each shot literally depicts, and flag unfilmed gaps explicitly.
3. **Target delivery spec** — resolution, timeline frame rate (calibrated out of the box for 4K `30000/1001` / `29.97 fps`), and start timecode.
4. **Optional project `packaging_spec`** — your own brand corner bugs, end cards, safe zones, or compliance disclaimers if the video requires them (none are bundled in this repo).

At the CLI level, step one (`rep intake`) only requires `--source` and an `--output` directory outside `--source`.

---

## 60-Second Offline Demo (No Resolve Required)

Requires **Python 3.10+** and **FFmpeg / FFprobe** on `PATH`. Core install only requires `Pillow`.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .

# 1. Verify Resolve plan math & fail-closed contracts in memory
rep validate-plan --self-test

# 2. Generate synthetic 59.94/29.97 multicam clips, .LRF proxy, alpha overlay, and 48 kHz WAVs
python examples/sample-multicam/make_demo.py demo
cd demo

# 3. Read-only intake: links proxy, skips silent channel, dedups dual-mono PCM, builds review.html
rep intake --source footage --output runs/intake --full-decode

# 4. Offline dry-run validation of plan.json (checks mixed-FPS math, alpha, WAV channels, gaps)
rep validate-plan --plan plan.json --report runs/dryrun.json

# 5. Technical QA audit on an exported video
rep audit-export footage/CameraA/shot_01_5994.mp4 --detect-black --report runs/qa.json
```

Open `demo/runs/intake/review.html` to browse sampled contact sheets, and inspect `demo/runs/dryrun.json` to see the computed `59.94 -> 29.97` exclusive source frame ranges (`60` timeline frames -> `120` source frames).

When you have DaVinci Resolve open with a matching project, materialize the plan into a fresh timeline:

```sh
rep build-timeline \
  --plan plan.json \
  --report runs/build.json \
  --backup-dir backups \
  --execute
```

---

## What a Declarative Cut Plan Looks Like

```json
{
  "schema_version": 1,
  "project_name": "Sample_Studio_Story",
  "timeline": {
    "name": "StoryCut_v01_Demo",
    "width": 3840,
    "height": 2160,
    "fps": "30000/1001",
    "start_timecode": "00:00:00:00"
  },
  "grade_mode": "defer",
  "tracks": {
    "video": [
      {"index": 1, "name": "V1_Main"},
      {"index": 2, "name": "V2_Overlays"}
    ],
    "audio": [
      {"index": 1, "name": "A1_Dialogue", "format": "mono"},
      {"index": 2, "name": "A2_Music", "format": "stereo"}
    ]
  },
  "clips": [
    {
      "id": "S01_camA_5994",
      "kind": "video",
      "path": "/abs/path/shot_01_5994.mp4",
      "source_in_frame": 12,
      "source_fps": "60000/1001",
      "duration_frames": 60,
      "record_frame": 0,
      "track": 1
    },
    {
      "id": "S02_authorized_gap",
      "kind": "placeholder",
      "path": null,
      "source_in_frame": 0,
      "source_fps": "30000/1001",
      "duration_frames": 30,
      "record_frame": 60,
      "track": 1,
      "status": "user_authorized_placeholder",
      "label": "Pending exterior B-roll insert"
    }
  ]
}
```

---

## Commands

Run `rep <command> --help` for full options.

| Command | What it does | Key outputs |
| :--- | :--- | :--- |
| `rep intake` | Read-only multicam scan, `.LRF` proxy linking, per-channel PCM split/dedup, digital-silence skip, contact sheets, optional ASR | `source_catalog.json`, `contact_sheets/`, `dialogue_all.csv`, `review.html` |
| `rep index` | Encodes intake frames and transcripts via any local multimodal or OpenAI-compatible HTTP embedding server | `vectors.npy`, `metadata.json`, `complete.json` (SHA-256 verified) |
| `rep search` | Jointly searches one or more immutable index collections (e.g., base + supplemental shoot) by modality | Ranked candidate JSON on `stdout` |
| `rep validate-plan` | Offline dry-run validation of Resolve cut plan JSON (`--self-test` runs in-memory checks without Resolve) | Validation JSON report |
| `rep build-timeline` | Creates a brand-new Resolve timeline, sets tracks/alpha/markers, audits every item post-append, saves & exports `.drp` | Build audit JSON + SHA-256 `.drp` backup |
| `rep audit-export` | Full FFmpeg `-xerror` decode, frame-count check, EBU R128 loudness, optional black-frame scan & baseline audio comparison | `qa-audit.json` with explicit acceptance boundaries |

### Optional dependencies

```sh
python -m pip install '.[semantic]'  # numpy for rep index / rep search
python -m pip install '.[faster]'    # faster-whisper local ASR
python -m pip install '.[mlx]'       # mlx-whisper local ASR on Apple Silicon
```

---

## Use with an AI Agent (Install the Skill)

The repo ships a ready-to-use Agent Skill in `skill/resolve-editorial-pipeline/`, including `SKILL.md` and four progressive-disclosure guides (intake, post-feedback editorial craft standards, Resolve SDK contracts, and revision QA).

```sh
# Codex / Cindy (global)
mkdir -p ~/.agents/skills && cp -R skill/resolve-editorial-pipeline ~/.agents/skills/

# Claude Code (project)
mkdir -p .claude/skills && cp -R skill/resolve-editorial-pipeline .claude/skills/

# Cursor (project)
mkdir -p .cursor/skills && cp -R skill/resolve-editorial-pipeline .cursor/skills/
```

Start a new session and ask:

> "Use `resolve-editorial-pipeline` to run read-only intake on `./raw_footage`, draft a narrative cut plan following the editorial craft standards, and validate it before we build in DaVinci Resolve."

---

## Honest boundaries

- **No blind auto-editing.** Stills, transcripts, and vector hits are candidates only. You (or your agent inspecting source clips) still verify action start/end, continuity, and factual accuracy before locking cuts.
- **Calibrated Resolve profile.** Exclusive `endFrame` and absolute `Start TC` readback are live-calibrated on DaVinci Resolve `20.3` at `30000/1001` (`29.97 fps`) with `1x`/`2x` source ratios. Other versions or FPS ratios are gated behind `--allow-uncalibrated` until you verify a single-clip calibration render.
- **No brand lock-in.** Brand logos, fonts, corner bugs, and compliance disclaimers are intentionally omitted; plug in your own `packaging_spec` per project.
- **Technical checks are not sign-off.** `rep audit-export` proves decoding integrity and measures loudness/audio hashes—it never replaces watching and listening straight through at 1× speed.

---

## Development

```sh
python -m pip install -e '.[test]'
python -m pytest -q
```

The test suite synthesizes real multi-camera FFmpeg clips (59.94/29.97, `.LRF` proxy, duplicate PCM channels, silent channels, ProRes 4444 alpha overlay, 48 kHz WAVs), runs a mock HTTP embedding server for multi-collection search, exercises the full Resolve builder lifecycle against an in-memory Resolve SDK mock, and tests export QA end-to-end.

---

## License

This version uses [MITNC-1.0](LICENSE). Previously released MIT versions remain under their original license. Third-party materials retain their own licenses.
