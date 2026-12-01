"""DaVinci Resolve Scripting API builder for declarative cut plans.

Never modifies existing timelines or project-level settings. Verifies every appended
item and track count post-build, saves the project, and exports a SHA-256 verified .drp backup.
"""
from __future__ import annotations

from datetime import datetime, timezone
from fractions import Fraction
import importlib
import json
from pathlib import Path
import platform
import re
import sys
from typing import Any

from .common import (
    PipelineError,
    close,
    need,
    normalize_fps,
    parse_fraction,
    sha256_file,
    timecode_origin_seconds,
)
from .plan_schema import CALIBRATED_FPS_RATIOS, CALIBRATED_TIMELINE_FPS


def default_sdk_root() -> Path:
    system = platform.system()
    if system == "Darwin":
        return Path("/Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting")
    if system == "Windows":
        return Path("C:/ProgramData/Blackmagic Design/DaVinci Resolve/Support/Developer/Scripting")
    return Path("/opt/resolve/Developer/Scripting")


def connect_resolve(sdk_root: Path | None = None) -> Any:
    root = (sdk_root or default_sdk_root()).expanduser()
    modules = root / "Modules"
    need(modules.is_dir(), f"DaVinci Resolve Scripting Modules directory not found: {modules}")
    if str(modules) not in sys.path:
        sys.path.insert(0, str(modules))
    api = importlib.import_module("DaVinciResolveScript")
    resolve = api.scriptapp("Resolve")
    need(resolve is not None, "DaVinci Resolve is not running or external scripting is unavailable")
    return resolve


def _as_list(value: Any) -> list[Any]:
    return list(value.values()) if isinstance(value, dict) else list(value or [])


def _pool_snapshot(media_pool: Any) -> tuple[dict[str, list[tuple[Any, dict[str, Any], tuple[str, ...]]]], list[tuple[tuple[str, ...], Any]]]:
    by_path: dict[str, list[tuple[Any, dict[str, Any], tuple[str, ...]]]] = {}
    folders: list[tuple[tuple[str, ...], Any]] = []

    def walk(folder: Any, parts: list[str]) -> None:
        folders.append((tuple(parts), folder))
        for item in _as_list(folder.GetClipList()):
            props = item.GetClipProperty() or {}
            file_path = props.get("File Path")
            if file_path:
                by_path.setdefault(str(Path(file_path).resolve()), []).append((item, props, tuple(parts)))
        for child in _as_list(folder.GetSubFolderList()):
            walk(child, [*parts, str(child.GetName())])

    walk(media_pool.GetRootFolder(), [])
    return by_path, folders


def _existing_folder(folder_rows: list[tuple[tuple[str, ...], Any]], parts: list[str]) -> Any:
    found = [folder for path, folder in folder_rows if path == tuple(parts)]
    need(len(found) == 1, f"Existing bin not uniquely found: {parts!r}; builder never creates or renames bins")
    return found[0]


def _pool_fps(props: dict[str, Any], ident: str) -> Fraction:
    value = props.get("FPS") or props.get("Video Frame Rate") or props.get("Frame Rate")
    need(value not in (None, ""), f"{ident}: Media Pool FPS unavailable; inspect GetClipProperty()")
    return normalize_fps(str(value).split()[0], f"{ident}.pool_fps")


def _offline_evidence(item: Any, props: dict[str, Any], path: str) -> dict[str, Any]:
    explicit = {k: v for k, v in props.items() if k.lower() in ("offline", "media offline", "online")}
    for key, value in explicit.items():
        text = str(value).strip().lower()
        is_offline = (
            text in ("1", "true", "yes", "offline")
            if key.lower() != "online"
            else text in ("0", "false", "no", "offline")
        )
        need(not is_offline, f"Media Pool item explicitly offline: {path}")
    need(Path(path).is_file(), f"Source file missing after import: {path}")
    need(
        props.get("File Path") and Path(props["File Path"]).resolve() == Path(path).resolve(),
        f"Media Pool File Path disagrees with plan: {path}",
    )
    return {
        "source_file_exists": True,
        "media_pool_item_attached": item is not None,
        "file_path_matches": True,
        "explicit_status_properties": explicit,
        "note": "Resolve SDK exposes no universal IsOnline method; file existence, path match, and exposed properties are checked. Pixel/audio acceptance still requires normal-speed playback.",
    }


def _fps_setting_string(rate: Fraction) -> str:
    if rate == Fraction(24000, 1001):
        return "23.976"
    if rate == Fraction(30000, 1001):
        return "29.97"
    if rate == Fraction(60000, 1001):
        return "59.94"
    return str(int(rate)) if rate.denominator == 1 else f"{float(rate):.3f}"


def _ensure_timeline_settings(timeline: Any, spec: dict[str, Any], target_fps: Fraction) -> dict[str, Any]:
    targets = {
        "timelineResolutionWidth": str(spec["width"]),
        "timelineResolutionHeight": str(spec["height"]),
        "timelineFrameRate": _fps_setting_string(target_fps),
    }

    def matches(key: str, value: Any) -> bool:
        try:
            return normalize_fps(value) == target_fps if key == "timelineFrameRate" else int(value) == int(targets[key])
        except (PipelineError, ValueError, TypeError):
            return False

    current = {key: timeline.GetSetting(key) for key in targets}
    if not all(matches(key, value) for key, value in current.items()):
        need(
            timeline.SetSetting("useCustomSettings", "1"),
            "New timeline custom settings unavailable; configure target resolution/FPS in Resolve Project Settings before creating a new timeline",
        )
        for key, value in targets.items():
            if not matches(key, timeline.GetSetting(key)):
                need(timeline.SetSetting(key, value), f"Cannot set new timeline {key}={value}")
    after = {key: timeline.GetSetting(key) for key in targets}
    need(all(matches(key, value) for key, value in after.items()), f"Timeline settings readback mismatch: {after}")
    need(timeline.SetStartTimecode(spec.get("start_timecode", "00:00:00:00")), "SetStartTimecode failed")
    return after


def _ensure_tracks(timeline: Any, plan: dict[str, Any]) -> None:
    """Create target tracks on a brand-new empty timeline without deleting Resolve's last audio track."""
    for track_type in ("video", "audio"):
        specs = plan["tracks"].get(track_type, [])
        if track_type == "audio":
            existing_count = timeline.GetTrackCount("audio")
            for idx in range(1, existing_count + 1):
                need(not timeline.GetItemListInTrack("audio", idx), "Unexpected audio item in brand-new timeline")
            if specs:
                for spec in specs:
                    need(timeline.AddTrack("audio", spec["format"]), f"Cannot add {spec['format']} audio track")
                for idx in range(existing_count, 0, -1):
                    need(timeline.DeleteTrack("audio", idx), "Cannot remove empty default audio track")
        else:
            for idx in range(timeline.GetTrackCount("video"), 1, -1):
                need(not timeline.GetItemListInTrack("video", idx), "Unexpected video item in brand-new timeline")
                need(timeline.DeleteTrack("video", idx), "Cannot remove empty default video track")
        for spec in specs:
            idx = spec["index"]
            if idx > timeline.GetTrackCount(track_type):
                need(timeline.AddTrack("video"), f"Cannot add video track {idx}")
            need(timeline.SetTrackName(track_type, idx, spec["name"]), f"Cannot name {track_type} track {idx}")
            if track_type == "audio":
                need(timeline.GetTrackSubType("audio", idx) == spec["format"], f"Audio track {idx} format mismatch")
            if "enabled" in spec:
                need(timeline.SetTrackEnable(track_type, idx, bool(spec["enabled"])), f"Cannot set track {idx} enabled state")


def _apply_item_options(item: Any, clip: dict[str, Any], plan: dict[str, Any], project: Any) -> dict[str, Any]:
    result: dict[str, Any] = {"grade_mode": plan.get("grade_mode", "defer")}
    for key, value in clip.get("transform", {}).items():
        need(item.SetProperty(key, value), f"{clip['id']}: SetProperty failed for {key}")
        need(close(item.GetProperty(key), value), f"{clip['id']}: transform readback mismatch for {key}")
    if clip.get("fusion_comp_path"):
        need(item.ImportFusionComp(clip["fusion_comp_path"]), f"{clip['id']}: ImportFusionComp failed")
        result["fusion_comp_imported"] = clip["fusion_comp_path"]
    marker = clip.get("marker")
    if marker:
        need(
            item.AddMarker(
                marker.get("offset_frames", 0),
                marker.get("color", "Blue"),
                marker.get("name", clip["id"]),
                marker.get("note", ""),
                marker.get("duration_frames", 1),
                json.dumps({"clip_id": clip["id"]}, ensure_ascii=False),
            ),
            f"{clip['id']}: AddMarker failed",
        )
    if plan.get("grade_mode", "defer") == "apply" and (clip.get("lut") or clip.get("cdl")):
        if clip.get("lut"):
            lut = clip["lut"]
            node_idx = lut.get("node", 1)
            graph = item.GetNodeGraph()
            need(graph and graph.GetNumNodes() >= node_idx, f"{clip['id']}: LUT node {node_idx} does not exist")
            need(project.RefreshLUTList(), "RefreshLUTList failed")
            need(graph.SetLUT(node_idx, lut["path"]), f"{clip['id']}: SetLUT failed")
            got = graph.GetLUT(node_idx)
            need(
                bool(got) and Path(str(got)).name.lower() == Path(lut["path"]).name.lower(),
                f"{clip['id']}: GetLUT readback mismatch: {got!r}",
            )
            result["lut_readback"] = got
        if clip.get("cdl"):
            cdl = clip["cdl"]
            node_idx = cdl.get("node", 1)
            graph = item.GetNodeGraph()
            need(graph and graph.GetNumNodes() >= node_idx, f"{clip['id']}: CDL node {node_idx} does not exist")
            mapping = {
                "NodeIndex": str(node_idx),
                "Slope": " ".join(map(str, cdl["slope"])),
                "Offset": " ".join(map(str, cdl["offset"])),
                "Power": " ".join(map(str, cdl["power"])),
                "Saturation": str(cdl.get("saturation", 1)),
            }
            need(item.SetCDL(mapping), f"{clip['id']}: SetCDL failed")
            result["cdl_applied"] = mapping
    elif clip.get("lut") or clip.get("cdl"):
        result["deferred_grade"] = {"lut": clip.get("lut"), "cdl": clip.get("cdl")}
    return result


def _verify_item(
    item: Any,
    row: dict[str, Any],
    start_frame: int,
    timeline_fps: Fraction,
    *,
    allow_uncalibrated: bool,
) -> dict[str, Any]:
    ident = row["id"]
    expected_start = start_frame + row["record_frame_relative"]
    duration = row["duration_frames"]
    actual_start = item.GetStart(True)
    actual_end = item.GetEnd(True)
    actual_duration = item.GetDuration(True)
    need(close(actual_start, expected_start), f"{ident}: timeline start mismatch ({actual_start} != {expected_start})")
    need(close(actual_duration, duration), f"{ident}: duration mismatch ({actual_duration} != {duration})")
    need(close(actual_end, expected_start + duration), f"{ident}: timeline end-exclusive mismatch ({actual_end})")

    pool_item = item.GetMediaPoolItem()
    need(pool_item is not None, f"{ident}: detached Media Pool item")
    props = pool_item.GetClipProperty() or {}
    evidence = _offline_evidence(pool_item, props, row["path"])

    ss = item.GetSourceStartFrame()
    se = item.GetSourceEndFrame()
    st = item.GetSourceStartTime()
    et = item.GetSourceEndTime()
    rate = normalize_fps(row["source_fps"])
    begin = parse_fraction(row["source_start_frame"])
    boundary = parse_fraction(row["source_end_frame_exclusive"])
    origin = timecode_origin_seconds(props.get("Start TC", "00:00:00:00"), rate)
    expected_time_start = float(origin + begin / rate)
    need(
        close(st, expected_time_start, 0.0001),
        f"{ident}: source start time/TC mismatch ({st} != {expected_time_start})",
    )

    if row["kind"] == "audio":
        need(begin == 0 and rate == timeline_fps, f"{ident}: audio clip must be pre-trimmed zero-in at timeline FPS")
        expected_time_end = float(origin + boundary / rate)
        source_check = "zero-in pre-trimmed WAV: source seconds and timeline duration verified; sample alignment requires PCM check on render"
    else:
        ratio = rate / timeline_fps
        if ratio not in CALIBRATED_FPS_RATIOS and not allow_uncalibrated:
            raise PipelineError(
                f"{ident}: source/timeline FPS ratio {ratio} is not live-calibrated; "
                "run a single-clip calibration sample and pass --allow-uncalibrated to proceed"
            )
        # In Resolve 20.x, 2x camera clips report inclusive last-frame GetSourceEndTime while 1x clips report exclusive boundary.
        expected_time_end = float(origin + (boundary - 1 if ratio == 2 else boundary) / rate)
        source_check = f"absolute source-TC seconds normalized (ratio={ratio})"

    need(
        close(et, expected_time_end, 0.0001),
        f"{ident}: calibrated source end time mismatch ({et} != {expected_time_end})",
    )
    return {
        "id": ident,
        "start": actual_start,
        "end_exclusive": actual_end,
        "duration": actual_duration,
        "source_start_frame_raw": ss,
        "source_end_frame_raw": se,
        "source_start_time_absolute_tc_seconds": st,
        "source_end_time_absolute_tc_seconds": et,
        "source_tc_origin_seconds": float(origin),
        "source_start_file_relative_seconds": float(st) - float(origin),
        "source_range_check": source_check,
        "audio_sample_accurate_claim": False,
        "left_offset_timeline_frames_raw": item.GetLeftOffset(True),
        "right_offset_timeline_frames_raw": item.GetRightOffset(True),
        "online_evidence": evidence,
        "media_pool_fps": props.get("FPS"),
        "media_pool_frames": props.get("Frames"),
    }


def execute_plan(
    plan: dict[str, Any],
    validation: dict[str, Any],
    *,
    backup_dir: Path,
    sdk_root: Path | None = None,
    allow_uncalibrated: bool = False,
    resolve_override: Any | None = None,
) -> dict[str, Any]:
    """Build a brand-new Resolve timeline from a validated plan and return an audit report."""
    report: dict[str, Any] = {
        "resolve_connected": False,
        "new_timeline_created": False,
        "items": [],
        "placeholders": [],
    }
    resolve = resolve_override if resolve_override is not None else connect_resolve(sdk_root=sdk_root)
    report["resolve_connected"] = True

    manager = resolve.GetProjectManager()
    project = manager.GetCurrentProject()
    need(
        project is not None and project.GetName() == plan["project_name"],
        f"Active Resolve project must match {plan['project_name']!r}; builder never switches projects",
    )

    version_str = str(resolve.GetVersionString())
    timeline_fps = normalize_fps(validation["timeline_fps_exact"])
    is_calibrated = version_str.startswith("20.3") and timeline_fps in CALIBRATED_TIMELINE_FPS and validation.get("calibrated_profile", False)
    if not is_calibrated and not allow_uncalibrated:
        raise PipelineError(
            f"Resolve build {version_str!r} / profile fps={timeline_fps} is outside the calibrated 20.3 + 29.97 profile. "
            "Verify a single-clip calibration render first, then re-run with --allow-uncalibrated."
        )

    timeline_name = plan["timeline"]["name"]
    existing_names = [
        project.GetTimelineByIndex(i).GetName()
        for i in range(1, int(project.GetTimelineCount()) + 1)
    ]
    need(
        timeline_name not in existing_names,
        f"Timeline {timeline_name!r} already exists; pick a new unique timeline name",
    )

    pool = project.GetMediaPool()
    by_path, folder_rows = _pool_snapshot(pool)
    selected: dict[str, Any] = {}
    original_folder = pool.GetCurrentFolder()

    for clip, row in zip(plan["clips"], validation["clips"]):
        if clip["kind"] == "placeholder":
            continue
        _existing_folder(folder_rows, row["bin"])
        candidates = by_path.get(row["path"], [])
        matches = [
            (item, props, folder)
            for item, props, folder in candidates
            if abs(float(_pool_fps(props, row["id"]) - normalize_fps(row["source_fps"]))) <= 0.002
        ]
        if candidates:
            need(matches, f"{row['id']}: existing Media Pool FPS disagrees with plan; never reinterpret source FPS")
        if matches:
            matches.sort(key=lambda v: (v[2] != tuple(row["bin"]), str(v[0].GetUniqueId())))
            selected[row["path"]] = matches[0][0]

    backup_root = backup_dir.expanduser().resolve()
    backup_root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    safe_name = re.sub(r"[^\w.-]+", "_", timeline_name, flags=re.UNICODE)
    drp_path = backup_root / f"{safe_name}_{stamp}.drp"
    need(not drp_path.exists(), f"Backup path already exists: {drp_path}")

    report["project_name"] = project.GetName()
    report["resolve_version"] = version_str
    report["new_timeline_name"] = timeline_name
    report["drp_backup_path"] = str(drp_path)

    timeline = pool.CreateEmptyTimeline(timeline_name)
    need(timeline is not None, "CreateEmptyTimeline failed")
    report["new_timeline_created"] = True

    try:
        need(project.SetCurrentTimeline(timeline), "SetCurrentTimeline failed")
        report["timeline_settings"] = _ensure_timeline_settings(timeline, validation["timeline"], timeline_fps)
        _ensure_tracks(timeline, plan)
        timeline_start = int(timeline.GetStartFrame())
        report["timeline_start_frame"] = timeline_start

        for clip, row in zip(plan["clips"], validation["clips"]):
            if clip["kind"] == "placeholder":
                continue
            if row["path"] not in selected:
                folder = _existing_folder(folder_rows, row["bin"])
                need(pool.SetCurrentFolder(folder), f"{clip['id']}: SetCurrentFolder failed")
                imported = _as_list(pool.ImportMedia([row["path"]]))
                need(len(imported) == 1, f"{clip['id']}: expected 1 imported Media Pool item, got {len(imported)}")
                selected[row["path"]] = imported[0]

            pool_item = selected[row["path"]]
            props = pool_item.GetClipProperty() or {}
            actual_fps = _pool_fps(props, clip["id"])
            need(
                abs(float(actual_fps - normalize_fps(row["source_fps"]))) <= 0.002,
                f"{clip['id']}: Media Pool FPS {actual_fps} disagrees with source_fps {row['source_fps']}",
            )
            _offline_evidence(pool_item, props, row["path"])

            if row["kind"] == "overlay":
                wanted_alpha = clip.get("alpha_mode", "Premultiplied")
                need(pool_item.SetClipProperty("Alpha mode", wanted_alpha), f"{clip['id']}: SetClipProperty('Alpha mode') failed")
                need(pool_item.GetClipProperty("Alpha mode") == wanted_alpha, f"{clip['id']}: Alpha mode readback mismatch")

            raw_frames = str(props.get("Frames", "")).replace(",", "")
            if row["kind"] != "audio" and raw_frames.isdigit():
                need(
                    row["source_start_frame"] + row["source_frame_count"] <= int(raw_frames),
                    f"{clip['id']}: requested source range exceeds Media Pool frame count ({raw_frames})",
                )

        ordered_pairs = sorted(
            zip(plan["clips"], validation["clips"]),
            key=lambda pair: (
                pair[1]["record_frame_relative"],
                pair[1]["media_type"],
                pair[1]["track"],
                pair[1]["id"],
            ),
        )
        for clip, row in ordered_pairs:
            if clip["kind"] == "placeholder":
                marker = clip.get("marker", {})
                need(
                    timeline.AddMarker(
                        row["record_frame_relative"],
                        marker.get("color", "Red"),
                        marker.get("name", f"GAP {clip['id']}"),
                        marker.get("note", clip.get("label", "Authorized placeholder gap")),
                        row["duration_frames"],
                        json.dumps({"status": "user_authorized_placeholder", "clip_id": clip["id"]}, ensure_ascii=False),
                    ),
                    f"{clip['id']}: placeholder duration marker failed",
                )
                report["placeholders"].append(row)
                continue

            clip_info = {
                "mediaPoolItem": selected[row["path"]],
                "startFrame": row["source_start_frame"],
                "endFrame": row["source_end_frame_exclusive"],
                "recordFrame": timeline_start + row["record_frame_relative"],
                "mediaType": row["media_type"],
                "trackIndex": row["track"],
            }
            appended = _as_list(pool.AppendToTimeline([clip_info]))
            need(len(appended) == 1, f"{clip['id']}: AppendToTimeline returned {len(appended)} items")
            tl_item = appended[0]
            need(tl_item.SetName(clip.get("name", clip["id"])), f"{clip['id']}: SetName failed")
            options = _apply_item_options(tl_item, clip, plan, project)
            readback = _verify_item(
                tl_item,
                row,
                timeline_start,
                timeline_fps,
                allow_uncalibrated=allow_uncalibrated,
            )
            readback["options"] = options
            report["items"].append(readback)

        # Full post-append track audit to catch silent ripple or overwrite side effects.
        for kind in ("video", "audio"):
            for spec in plan["tracks"].get(kind, []):
                actual_items = _as_list(timeline.GetItemListInTrack(kind, spec["index"]))
                expected_rows = [
                    r
                    for r in validation["clips"]
                    if r["kind"] != "placeholder" and r["track_type"] == kind and r["track"] == spec["index"]
                ]
                need(
                    len(actual_items) == len(expected_rows),
                    f"{kind} track {spec['index']}: expected {len(expected_rows)} items, got {len(actual_items)}",
                )
                remaining = list(actual_items)
                for row in expected_rows:
                    matches = [
                        it
                        for it in remaining
                        if close(it.GetStart(True), timeline_start + row["record_frame_relative"])
                        and close(it.GetDuration(True), row["duration_frames"])
                    ]
                    need(len(matches) == 1, f"{row['id']}: post-build track timing readback not unique")
                    _verify_item(
                        matches[0],
                        row,
                        timeline_start,
                        timeline_fps,
                        allow_uncalibrated=allow_uncalibrated,
                    )
                    remaining.remove(matches[0])

        markers = timeline.GetMarkers() or {}
        for row in report["placeholders"]:
            mark = markers.get(row["record_frame_relative"]) or markers.get(float(row["record_frame_relative"]))
            need(
                mark and close(mark.get("duration"), row["duration_frames"]),
                f"{row['id']}: placeholder marker duration readback failed",
            )

        report["timeline_end_frame_raw"] = timeline.GetEndFrame()
        report["planned_end_frame_exclusive"] = timeline_start + validation["planned_duration_frames"]
        report["trailing_blank_note"] = (
            "A trailing empty V1 placeholder may not extend Resolve export extent; set explicit out-point or use a V2 review carrier."
        )
        if plan.get("subtitle_srt"):
            report["subtitle_manual_import"] = {
                "path": plan["subtitle_srt"],
                "start_timecode": validation["timeline"]["start_timecode"],
                "status": "external_srt_not_imported",
                "step": "Import SRT via Resolve UI onto a subtitle track of this new timeline and inspect timing.",
            }

        need(manager.SaveProject(), "SaveProject failed")
        need(manager.ExportProject(project.GetName(), str(drp_path), withStillsAndLUTs=True), "ExportProject (.drp) failed")
        need(drp_path.is_file() and drp_path.stat().st_size > 0, f"Exported DRP backup missing or empty: {drp_path}")
        report["drp_bytes"] = drp_path.stat().st_size
        report["drp_sha256"] = sha256_file(drp_path)
        report["status"] = "built_and_verified_saved_backed_up"
        report["human_normal_speed_review_completed"] = False
        return report
    except Exception:
        report["status"] = "failed_partial_new_timeline_preserved"
        report["partial_save_result"] = bool(manager.SaveProject())
        try:
            report["partial_backup_result"] = bool(
                manager.ExportProject(project.GetName(), str(drp_path), withStillsAndLUTs=True)
            )
        except Exception as backup_err:
            report["partial_backup_error"] = str(backup_err)
        raise
    finally:
        if original_folder is not None:
            pool.SetCurrentFolder(original_folder)
