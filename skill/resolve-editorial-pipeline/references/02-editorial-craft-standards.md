# Phase 2: Editorial, Packaging, Subtitle, and Audio Craft Standards

These standards come from real multi-round narrative edits—the concrete changes that turned rough AI-assembled timelines into clean, watchable final cuts. Apply them on **pass one** instead of waiting for review rounds to catch them.

---

## 1. Narrative Causality & Pacing

- **Prefer comprehension over gimmicky structure.** Do not force a cold-open flash-forward or non-linear teaser if linear cause-and-effect makes the story land cleaner.
- **Honor reading windows.** Whenever on-screen text, comments, callouts, or title cards drive a character's reaction, follow the strict sequence: **context action -> text/card appears -> hold long enough to read -> character notices -> spoken response -> next action**. Never cut to the verbal response before a viewer can finish reading the prompt.
- **Show processes as real action chains, not static filler.** When depicting a workflow or service, cut the actual steps in order (for example: *ticket -> fetch part -> handoff -> hands-on work*, or *connect nozzle -> hold -> detach and clear*). Never pad a process beat with a static wide shot of shelves or walls.
- **Respect real UI state order on screen recordings.** Sequence app/software recordings strictly as *entry -> selection -> confirmation*. Never show a "submitted" state during the selection beat.
- **Progress shot scales and eliminate action rollback.**
  - Build visual momentum across beats (*establish wide -> key detail/close-up -> hands-on operation*). Never repeat near-identical wide shots just to hit a clip count.
  - Before inserting a reaction shot, record the entry and exit posture of the surrounding shots so limbs, props, or turns never jump backward (e.g., hand extended in shot A, reaction cut, hand back at the waist in shot C).
- **Cut dead air with J/L overlaps.** Let the tail of a line lead into the subject's turn or next movement instead of holding an empty pause before cutting.

---

## 2. Packaging, Compositing & Visual Restraint

- **Preserve the live location in freeze-frame character intros.**
  - Avoid slapping opaque full-height black slabs over the footage—that destroys spatial continuity.
  - Keep original camera RGB for the subject and background. Build layered intros from: *(1) live background/cleanplate + (2) fine high-res alpha matte around the subject + (3) independent editable typography aligned clear of faces and hands*.
  - If an image generator assists with the alpha matte or background cleanplate, record its actual output dimensions, inspect 1:1 edges for bright/cyan halos, and never claim it is raw camera footage.
- **Control motion weight and spatial clearance.**
  - Favor measured ease-in / grounded motion over frantic fast fly-ins.
  - Keep cards, bubbles, and callouts clear of faces, eyes, and critical UI buttons. Stagger competing left/right callout groups sequentially rather than crowding the frame.
  - When a title sits on a frosted-glass or darkened adjustment backdrop, lock the backdrop's duration **frame-for-frame** to the title's expand, hold, and exit—and check start, mid, and end frames.
  - Clear the previous title or lower-third completely before starting the next item (no trailing overlap).
  - Never let lower-layer slogans or end-cards bleed through during a preceding card's fade-out.
- **Strictly separate camera footage from graphics.**
  - Apply per-clip stabilization and camera Log-to-Rec.709 LUTs **only** to raw camera clips—never to screen recordings, stills, or Rec.709 alpha overlays.
  - Official camera combo LUTs (e.g., Log3-to-Rec.709 creative looks) already include the technical transform; never stack a second Log-to-709 transform underneath them.
  - When archival footage carries a baked-in legacy logo or slogan, reframe/crop it cleanly out of frame instead of stacking a new corner bug on top.
- **Treat brand/compliance packaging as an explicit spec slot.**
  - Confirm the active `packaging_spec` version before starting.
  - Match dark vs. light corner logos to actual underlying luminance frame by frame (invert to dark on light screens, light on dark cards).
  - Place compliance disclaimers only on shots where the depicted action warrants them (e.g., active riding, professional tool operation, or AI-generated visual)—never blanket-paste disclaimers onto ordinary indoor dialogue, and shift disclaimer anchors away from any active corner badge.
- **Run a single-clip real-footage overlay test before batch derivation.**
  - Before exporting or rescaling a batch of motion templates (e.g., 1080p to 4K in After Effects/Fusion), run one nested module containing text and alpha all the way through *derive -> export -> overlay on live footage -> check light & dark backgrounds -> 1x playback*. This catches silent nested-comp anchor double-scaling before it ruins a full batch.

---

## 3. Subtitles & Audio Discipline

- **Never double-stack captions.** Suppress ordinary dialogue subtitles whenever the screen already displays stylized graphic/packaging typography for the same words.
- **Keep subtitles consolidated, editable, and attribute-isolated.**
  - Keep captions on minimal, inspectable tracks rather than scattering dozens of one-off tracks.
  - Treat `text`, `color`, `position`, `visibility_range`, `z_order`, and `shadow` as independent attributes. Modifying one must never silently alter another.
  - Match shadow treatment to text polarity: white captions over mixed live footage benefit from drop shadow for legibility; **black captions on light backgrounds should disable soft drop shadow** to avoid muddy haloing.
  - Preserve natural spoken phrasing and authoritative proper nouns (correct ASR typos from the script). Do not mechanically shatter short utterances on punctuation; split only on deliberate parallel enumerations.
- **Preserve confirmed original audio by default.**
  - Once the user has confirmed an audio track or voiceover cut, treat it as read-only unless real listening evidence and explicit user approval require an edit. Never re-cut dialogue solely because ASR timestamps or waveform plots look gapped.
  - Select one clean mono/stereo track per voice—never stack duplicate multi-track camera audio, and mute camera-crew/director cues on B-roll clips.
  - Vary background music sections across distinct story acts so a long cut does not feel loop-fatigued; duck and fade music cleanly into transitions and official end-card audio.
  - Sync SFX tightly to physical actions or typewriter text beats, and verify that newly placed cues never collide with older prompt sounds.

---

## 4. Factual Honesty & Privacy Redlines

- **Footage only supports what it literally shows.** Do not cut staff demonstrations as customer self-service, generic warehouse activity as a specific order's fulfillment, or unrelated clips as proof of a concrete claim. Label archival, external example, illustrative, and AI-assisted clips clearly; leave authorized `placeholder` gaps when real shots are missing.
- **Scrub private and operational metadata before lock.** Crop or mask serial numbers, order/ticket IDs, phone numbers, street addresses, and internal test dates on screen recordings and location signage, then re-verify on the actual rendered export.
