"""Command-line entrypoint for resolve-editorial-pipeline (alias: rep)."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Sequence

from .common import PipelineError, atomic_json, ensure_new_file, read_json
from .indexer import build_index, run_intake, search_indexes
from .plan_schema import self_test, validate_plan
from .qa_audit import audit_export
from .resolve_builder import execute_plan


def _print_json(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _cmd_intake(args: argparse.Namespace) -> int:
    result = run_intake(
        Path(args.source),
        Path(args.output),
        manifest=Path(args.manifest) if args.manifest else None,
        step_short=args.step_short,
        step_long=args.step_long,
        long_threshold=args.long_threshold,
        full_decode=args.full_decode,
        asr_backend=args.asr_backend,
        asr_model=args.asr_model,
        asr_language=args.asr_language,
        asr_cmd=args.asr_cmd,
        ffmpeg=args.ffmpeg,
        ffprobe=args.ffprobe,
        protected_roots=[Path(p) for p in (args.protect or [])],
    )
    _print_json(result)
    return 0 if result["status"] == "complete" else 2


def _cmd_index(args: argparse.Namespace) -> int:
    modalities = tuple(m.strip() for m in args.modalities.split(",") if m.strip())
    result = build_index(
        Path(args.intake),
        Path(args.output),
        endpoint=args.endpoint,
        api_style=args.api_style,
        model=args.model,
        dimensions=args.dimensions,
        include_modalities=modalities,
    )
    _print_json(result)
    return 0


def _cmd_search(args: argparse.Namespace) -> int:
    result = search_indexes(
        [Path(p) for p in args.index],
        args.query,
        endpoint=args.endpoint,
        api_style=args.api_style,
        model=args.model,
        modality=args.modality,
        top_k=args.top,
    )
    _print_json(result)
    return 0


def _cmd_validate_plan(args: argparse.Namespace) -> int:
    if args.self_test:
        result = self_test()
        _print_json(result)
        return 0
    if not args.plan:
        raise PipelineError("Provide --plan <path> or --self-test")
    plan = read_json(Path(args.plan), "cut plan")
    result = validate_plan(plan, verify_files=not args.skip_file_checks)
    if args.report:
        out_report = ensure_new_file(Path(args.report), "validation report")
        atomic_json(out_report, result)
    _print_json(result)
    return 0


def _cmd_build_timeline(args: argparse.Namespace) -> int:
    plan = read_json(Path(args.plan), "cut plan")
    validation = validate_plan(plan, verify_files=True)
    report_path = ensure_new_file(Path(args.report), "build report")
    if not args.execute:
        atomic_json(report_path, validation)
        _print_json(validation)
        return 0
    report = execute_plan(
        plan,
        validation,
        backup_dir=Path(args.backup_dir),
        sdk_root=Path(args.sdk_root) if args.sdk_root else None,
        allow_uncalibrated=args.allow_uncalibrated,
    )
    atomic_json(report_path, report)
    _print_json(report)
    return 0


def _cmd_audit_export(args: argparse.Namespace) -> int:
    result = audit_export(
        Path(args.file),
        expected_frames=args.expected_frames,
        compare_audio_with=Path(args.compare_audio_with) if args.compare_audio_with else None,
        detect_black=args.detect_black,
        ffmpeg=args.ffmpeg,
        ffprobe=args.ffprobe,
    )
    if args.report:
        out_report = ensure_new_file(Path(args.report), "QA audit report")
        atomic_json(out_report, result)
    _print_json(result)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rep",
        description="Multicam field-footage indexing, declarative DaVinci Resolve timeline building, and layered export QA.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_intake = sub.add_parser("intake", help="Read-only multicam inventory, proxy/PCM dedup, contact sheets, and optional ASR")
    p_intake.add_argument("--source", required=True, help="Read-only camera footage root")
    p_intake.add_argument("--output", required=True, help="Output directory (must be outside --source)")
    p_intake.add_argument("--manifest", help="Optional JSON manifest listing authorized files and optional SHA-256 hashes")
    p_intake.add_argument("--step-short", type=float, default=6.0, help="Max sampling interval (seconds) for shorter clips")
    p_intake.add_argument("--step-long", type=float, default=3.0, help="Max sampling interval (seconds) for clips longer than --long-threshold")
    p_intake.add_argument("--long-threshold", type=float, default=18.0, help="Clip duration threshold (seconds) for denser sampling")
    p_intake.add_argument("--full-decode", action="store_true", help="Run full FFmpeg stream decode (-xerror) on every source")
    p_intake.add_argument("--asr-backend", choices=["off", "faster", "mlx", "cmd"], default="off", help="Optional ASR backend")
    p_intake.add_argument("--asr-model", help="ASR model identifier or local path")
    p_intake.add_argument("--asr-language", help="Optional ISO language code for ASR")
    p_intake.add_argument("--asr-cmd", help="Shell template for --asr-backend=cmd using {wav} and {output}")
    p_intake.add_argument("--ffmpeg", help="Explicit ffmpeg binary path")
    p_intake.add_argument("--ffprobe", help="Explicit ffprobe binary path")
    p_intake.add_argument("--protect", action="append", help="Additional read-only roots that --output cannot overlap")
    p_intake.set_defaults(func=_cmd_intake)

    p_index = sub.add_parser("index", help="Encode intake frames and speech transcripts into a verifiable vector index")
    p_index.add_argument("--intake", required=True, help="Intake directory containing source_catalog.json")
    p_index.add_argument("--output", required=True, help="New index collection directory")
    p_index.add_argument("--endpoint", required=True, help="Local or OpenAI-compatible HTTP embedding server URL")
    p_index.add_argument("--api-style", choices=["multimodal", "openai"], default="multimodal", help="Embedding HTTP payload style")
    p_index.add_argument("--model", help="Optional model name sent to the embedding endpoint")
    p_index.add_argument("--dimensions", type=int, help="Optional embedding dimension hint")
    p_index.add_argument("--modalities", default="image,speech_text", help="Comma-separated modalities to index")
    p_index.set_defaults(func=_cmd_index)

    p_search = sub.add_parser("search", help="Jointly search one or more immutable index collections")
    p_search.add_argument("--index", action="append", required=True, help="Index directory (pass multiple times for base + supplement)")
    p_search.add_argument("--query", required=True, help="Natural language search query")
    p_search.add_argument("--endpoint", required=True, help="Embedding server URL matching the index")
    p_search.add_argument("--api-style", choices=["multimodal", "openai"], default="multimodal", help="Embedding HTTP payload style")
    p_search.add_argument("--model", help="Optional model name")
    p_search.add_argument("--modality", choices=["image", "speech_text"], help="Filter and rank a single modality")
    p_search.add_argument("--top", type=int, default=8, help="Number of top candidates to return")
    p_search.set_defaults(func=_cmd_search)

    p_val = sub.add_parser("validate-plan", help="Offline dry-run validation of a Resolve JSON cut plan (zero Resolve import)")
    p_val.add_argument("--plan", help="Path to declarative cut plan JSON")
    p_val.add_argument("--report", help="Optional new JSON path to write validation output")
    p_val.add_argument("--skip-file-checks", action="store_true", help="Validate schema and frame math only without probing files")
    p_val.add_argument("--self-test", action="store_true", help="Run built-in in-memory contract checks")
    p_val.set_defaults(func=_cmd_validate_plan)

    p_build = sub.add_parser("build-timeline", help="Create a new editable timeline in DaVinci Resolve from a validated plan")
    p_build.add_argument("--plan", required=True, help="Path to declarative cut plan JSON")
    p_build.add_argument("--report", required=True, help="New JSON path for build/dry-run audit report (never overwrites)")
    p_build.add_argument("--backup-dir", default="backups", help="Directory for exported SHA-256 verified .drp project backup")
    p_build.add_argument("--execute", action="store_true", help="Actually connect to Resolve and create the timeline (omit for dry-run)")
    p_build.add_argument("--sdk-root", help="Explicit DaVinci Resolve Developer/Scripting path")
    p_build.add_argument("--allow-uncalibrated", action="store_true", help="Allow running on Resolve versions or FPS ratios outside the calibrated 20.3 + 29.97 profile")
    p_build.set_defaults(func=_cmd_build_timeline)

    p_audit = sub.add_parser("audit-export", help="Verify exported video decode, frame count, loudness, black frames, and audio preservation")
    p_audit.add_argument("file", help="Path to exported MP4/MOV file")
    p_audit.add_argument("--expected-frames", type=int, help="Fail if decoded frame count differs from this value")
    p_audit.add_argument("--compare-audio-with", help="Optional baseline video/audio file to check audio preservation")
    p_audit.add_argument("--detect-black", action="store_true", help="Scan for unexpected black segments")
    p_audit.add_argument("--report", help="Optional new JSON path to save QA audit report")
    p_audit.add_argument("--ffmpeg", help="Explicit ffmpeg binary path")
    p_audit.add_argument("--ffprobe", help="Explicit ffprobe binary path")
    p_audit.set_defaults(func=_cmd_audit_export)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except PipelineError as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
