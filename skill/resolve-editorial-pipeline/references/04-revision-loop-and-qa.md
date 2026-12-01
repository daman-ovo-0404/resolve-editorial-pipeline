# Phase 4: Feedback Revision Loop & Layered Export QA

## 1. Bind Every Feedback Item to Version + Timecode + File

Review notes often reference an earlier preview whose runtime or shot order differs from the active timeline. Before changing a single frame:

1. **Map feedback to exact coordinates:** record `(source review file, reviewer note, target beat, current active timeline frame range)`. Never apply old timecodes blindly to a newer edit.
2. **Classify every requested change into three buckets:**
   - **Explicit reviewer requirement** (must address and trace).
   - **Active `packaging_spec` requirement** (brand/compliance rule).
   - **Optional editorial polish** (do not bundle silently—propose separately or hold back to avoid over-editing).
3. **Protect confirmed work:**
   - Duplicate or export a `.drp` / `.drt` backup before destructive edits.
   - Keep confirmed original audio untouched unless the feedback specifically targets audio and is backed by actual listening.
   - Isolate visual attributes (`text`, `color`, `position`, `visibility_range`, `z_order`, `shadow`): keeping a color does **not** authorize restoring an outdated visibility range.

## 2. Translate Subjective Notes Into Concrete Shot Actions

Before touching the timeline, rewrite each abstract note into an auditable spec:

| Abstract feedback | Concrete shot-level specification |
| :--- | :--- |
| "Opening feels rushed / confusing" | Verify reading window of on-screen prompt; delay character reaction/response until viewer can read the last prompt line. |
| "Reaction cut feels jarring" | Check entry/exit limb and head posture across shots A -> B -> C; replace B with a pre-action reaction beat so motion never rolls backward. |
| "Character intro feels cramped/cheap" | Remove opaque background slab; keep live location RGB, composite fine alpha matte + cleanplate + editable right-aligned text clear of face. |
| "Text looks fuzzy / doubled" | Remove dialogue subtitles on frames that already carry graphic typography; turn off soft shadow on dark captions over light backgrounds while preserving drop shadow on white captions. |
| "Logo or disclaimer looks wrong" | Check corner bug contrast on light vs. dark frames, confirm presence across end cards (stopping before official slogan/tail), and remove disclaimers from ordinary conversation shots. |

## 3. Technical Export QA (`rep audit-export`)

After rendering a review cut or master file, run deterministic technical verification:

```sh
rep audit-export delivery/cut_v06.mp4 \
  --expected-frames 8841 \
  --compare-audio-with delivery/cut_v03.mp4 \
  --detect-black \
  --report runs/v06_qa_audit.json
```

What `rep audit-export` verifies:

- Full stream decode (`ffmpeg -v error -xerror`) with zero silent frame drops.
- Exact decoded video frame count (`--expected-frames`), resolution, FPS, pixel format, and file SHA-256.
- EBU R128 integrated loudness (LUFS) and true peak (dBFS).
- Optional unplanned black-frame scan (`--detect-black`).
- Optional audio preservation comparison (`--compare-audio-with`): compares both compressed stream SHA-256 and decoded PCM16 SHA-256 plus duration delta. Note that re-encoding AAC can change per-sample hashes even when timeline audio items were untouched—report exact evidence honestly instead of claiming bit-identity when only duration/track state matched.

## 4. Six-Stage Layered Acceptance Model

Always report project status using these six separate gates and **never collapse an earlier gate into a later one**:

| Stage | Proven by | Does NOT prove |
| :--- | :--- | :--- |
| 1. **Intake & Index Complete** | `intake_summary.json` / `complete.json` + SHA-256 checks | Continuity, factual accuracy, usable in/out points |
| 2. **Timeline Built & Backed Up** | `rep build-timeline` readback report + `.drp` SHA-256 | Rendered look, Fusion/Text+ rendering, playback smoothness |
| 3. **Technical Export QA Passed** | `rep audit-export` (`technical_decode_passed: true`) + frame spot-checks | Natural pacing, lip sync, audio mix feel, subtitle timing |
| 4. **1x Normal-Speed Human Review** | Human watched and listened continuously at 1x speed | Stakeholder or compliance approval |
| 5. **Stakeholder / Review Approval** | Explicit sign-off bound to the exact file/version | Live publication |
| 6. **Published** | User confirmation or verified platform release record | — |
