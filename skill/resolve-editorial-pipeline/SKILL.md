---
name: resolve-editorial-pipeline
description: Edit narrative and brand-story real-footage videos in DaVinci Resolve with traceable multicam indexing, declarative native timeline building, post-feedback editorial craft standards, non-destructive packaging/feedback revisions, and layered export QA. Use when turning multi-camera field footage into an editable Resolve project or iterating on review feedback; do not use for FFmpeg-only batch short-video assembly (use batch-shorts-pipeline instead).
---

# Resolve Editorial Pipeline

Use the installed `resolve-editorial-pipeline` CLI (alias `rep`) together with DaVinci Resolve when producing narrative, documentary, or brand-story videos from multi-camera real footage.

## Hard Invariants

1. **Camera originals stay read-only.** Never write indexes, proxies, renders, or reports into a source media root.
2. **Search nominates; original playback decides.** Midpoint stills, contact sheets, transcripts, and vector hits only surface candidates. Watch the original clip before and after each proposed cut to verify action start/end, continuity, audio cleanliness, and what factual claim the shot can support.
3. **Never fake missing footage.** Represent unfilmed or undelivered moments as explicit `placeholder` gaps with empty V1 slots and duration markers until authorized footage arrives.
4. **Bake final-cut craft into pass one.** Apply the editorial, packaging, subtitle, and audio standards from [02-editorial-craft-standards.md](references/02-editorial-craft-standards.md) before laying the first timeline—not only after review rounds.
5. **Non-destructive Resolve operations.** Validate every declarative plan offline (`rep validate-plan`) before touching Resolve. Build into a brand-new unique timeline, preserve existing timelines and project-level settings, read back every track, and keep a SHA-256 verified `.drp` backup.
6. **Preserve approved original audio by default.** Do not re-cut, replace, or alter confirmed dialogue tracks based solely on ASR timestamps or waveform gaps without listening evidence and user confirmation.
7. **Separate technical checks from human sign-off.** `Index Complete`, `Timeline Built`, `Technical Decode Pass`, `1x Normal-Speed Human Audio/Visual Review`, `Stakeholder Approval`, and `Published` are six distinct states—never collapse one into another.

## Workflow Routing

Read only the reference needed for the current phase:

1. **Multicam intake, proxy/PCM dedup, and supplemental search:** read [references/01-intake-and-indexing.md](references/01-intake-and-indexing.md) and run `rep intake`, `rep index`, and `rep search`.
2. **Story structure, pacing, freeze-frames, packaging restraint, subtitles, audio, and factual/privacy boundaries:** read [references/02-editorial-craft-standards.md](references/02-editorial-craft-standards.md) before drafting the cut plan or graphics.
3. **Declarative JSON cut plan, mixed-FPS/TC math, zero-in WAV audio, and Resolve SDK execution:** read [references/03-resolve-plan-and-build.md](references/03-resolve-plan-and-build.md) and run `rep validate-plan` then `rep build-timeline`.
4. **Version-bound feedback revisions, Fusion/AE visual verification traps, and layered export QA:** read [references/04-revision-loop-and-qa.md](references/04-revision-loop-and-qa.md) and run `rep audit-export`.

## Plugging In Brand Packaging Specs

This workflow ships without any company-specific graphics, logos, fonts, or disclaimer copy. When a project requires brand VI rules (corner bugs, safe zones, end-card alpha overlap, compliance small print), load the project's own `packaging_spec` up front and treat it as a separate layer from per-video creative graphics.
