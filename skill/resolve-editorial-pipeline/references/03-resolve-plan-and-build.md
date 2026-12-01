# Phase 3: Declarative Cut Plan & DaVinci Resolve Timeline Building

## 1. Why Build Declaratively

Driving an NLE via ad-hoc GUI clicks or unverified scripting calls makes multi-round edits fragile. Instead, write a human- and agent-auditable JSON cut plan, validate it offline with `rep validate-plan`, and materialize it into a **brand-new unique timeline** via `rep build-timeline --execute`.

## 2. Minimal Cut Plan Contract

```json
{
  "schema_version": 1,
  "project_name": "Exact Active Resolve Project Name",
  "timeline": {
    "name": "StoryCut_v01_UniqueName",
    "width": 3840,
    "height": 2160,
    "fps": "30000/1001",
    "start_timecode": "00:00:00:00"
  },
  "default_bin": [],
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
      "id": "S01_camA",
      "kind": "video",
      "path": "/abs/path/camA_5994.mp4",
      "source_in_frame": 120,
      "source_fps": "60000/1001",
      "duration_frames": 90,
      "record_frame": 0,
      "track": 1,
      "bin": ["Camera_A"],
      "marker": {"name": "Beat 1", "note": "Verified entry/exit action", "color": "Blue"}
    },
    {
      "id": "S01_dx",
      "kind": "audio",
      "path": "/abs/path/S01_clean_48k_mono.wav",
      "source_in_frame": 0,
      "source_fps": "30000/1001",
      "duration_frames": 90,
      "record_frame": 0,
      "track": 1
    },
    {
      "id": "S02_overlay",
      "kind": "overlay",
      "path": "/abs/path/card_2997_alpha.mov",
      "source_in_frame": 0,
      "source_fps": "30000/1001",
      "duration_frames": 90,
      "record_frame": 0,
      "track": 2,
      "alpha_mode": "Premultiplied"
    },
    {
      "id": "S03_gap",
      "kind": "placeholder",
      "path": null,
      "source_in_frame": 0,
      "source_fps": "30000/1001",
      "duration_frames": 60,
      "record_frame": 90,
      "track": 1,
      "status": "user_authorized_placeholder",
      "label": "Exterior insert pending delivery"
    }
  ],
  "subtitle_srt": "/abs/path/verified_captions.srt"
}
```

## 3. Non-Obvious Resolve SDK Invariants Enforced by `rep`

1. **Exact rational frame math & exclusive `endFrame`:**
   - `source_count = duration_frames * source_fps / timeline_fps`.
   - For a `59.94 fps` (`60000/1001`) clip placed for `90` frames on a `29.97 fps` (`30000/1001`) timeline starting at `source_in_frame = 120`, `source_count = 180` and Resolve receives `startFrame = 120, endFrame = 300` (end-exclusive—never subtract 1).
   - Video/overlay clips must yield exact integer source frames; if a source FPS is not an integral ratio of the timeline FPS, supply a pre-rendered constant-frame-rate derivative.
2. **Pre-trimmed zero-in 48 kHz WAVs for audio:**
   - Resolve's Scripting API quantizes non-zero or fractional audio `startFrame` requests (measured ~96 samples late on 2-second offsets).
   - Always pre-trim clean dialogue/music/SFX clips in the sample domain to 48 kHz mono/stereo WAV and append with `source_in_frame: 0` and `source_fps == timeline_fps`.
   - Always append camera visuals with `mediaType: 1` (video-only) and selected clean WAVs with `mediaType: 2` (audio-only) so multi-track camera noise never sneaks onto the timeline.
3. **Drop-frame SMPTE `Start TC` normalization:**
   - `GetSourceStartTime()` / `GetSourceEndTime()` return absolute source-timecode seconds, and `GetSourceStartFrame()` can round by +/-1 frame at non-zero camera timecodes. `rep build-timeline` normalizes against the clip's Media Pool `Start TC` (both `:` non-drop and `;` drop-frame).
4. **Fail-closed on unsupported SDK features:**
   - `kind: "still"` is rejected because Resolve ignores still append durations and forces default hold duration; render stills to a timeline-FPS video carrier first.
   - `keyframes`, `speed`, and `retime` are rejected; pass a `.comp` via `fusion_comp_path` or a pre-rendered derivative.
   - `grade_mode` defaults to `"defer"` so timeline structure locks before LUT/CDL grading.
   - `subtitle_srt` is validated offline and reported for manual Resolve UI subtitle-track import; undocumented subtitle APIs and lazy `ExportSubtitle` flags are never trusted.

## 4. Dry-Run First, Execute Second

```sh
# 1. Offline contract & media validation (never imports DaVinciResolveScript)
rep validate-plan --plan plans/cut_v01.json --report runs/v01_dryrun.json

# 2. Build into a new unique timeline and export a SHA-256 verified .drp backup
rep build-timeline \
  --plan plans/cut_v01.json \
  --report runs/v01_build.json \
  --backup-dir backups/v01 \
  --execute
```

If an execution fails partway through, `rep build-timeline` **never deletes or overwrites any existing timeline**; it preserves the partial new timeline, attempts a save + `.drp` backup, and marks the report `failed_partial_new_timeline_preserved`. Fix the plan and retry with a fresh timeline name.

## 5. Resolve Operational Traps During Interactive Edits

- **`timeline.duplicate` silently switches the active timeline pointer.** Always record the original timeline ID and explicitly read back `GetCurrentTimeline()` before every write.
- **Bulk summaries and `verification: unverified` are not visual proof.** Always read back target item/track properties individually and verify actual rendered frames (`timeline_frame.capture` or a short local render) before and after edits.
- **Single-test before bulk Fusion/Text+ edits.** When fixing a Fusion Text+ property (such as disabling soft shadow `Enabled3=0` on dark captions), test on one clip, inspect before/after rendered frames, and only then apply to matched items in that specific caption group.
- **One native Resolve subtitle track displays at a time.** Do not assume two native subtitle tracks will render simultaneously; merge verified cues into one track or use editable Text+ items on consolidated video tracks.
- **Never share one live Resolve instance across concurrent editing agents.** Serialize Resolve operations or work on independent copies so playhead and active-timeline state never collide.
