"""End-to-end mocked DaVinci Resolve SDK tests for resolve_builder."""
from __future__ import annotations

from fractions import Fraction
from pathlib import Path
import subprocess
from typing import Any

import pytest

from resolve_editorial_pipeline.common import PipelineError, timecode_origin_seconds
from resolve_editorial_pipeline.plan_schema import validate_plan
from resolve_editorial_pipeline.resolve_builder import execute_plan


def _ffmpeg(cmd: list[str]) -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr


class FakeMediaPoolItem:
    def __init__(self, path: str, fps_str: str, frames: int, start_tc: str = "00:00:00:00", uid: str = "u1") -> None:
        self._uid = uid
        self._props: dict[str, Any] = {
            "File Path": path,
            "FPS": fps_str,
            "Frames": str(frames),
            "Start TC": start_tc,
            "Alpha mode": "None",
        }

    def GetUniqueId(self) -> str:
        return self._uid

    def GetClipProperty(self, key: str | None = None) -> Any:
        if key is None:
            return dict(self._props)
        return self._props.get(key)

    def SetClipProperty(self, key: str, value: Any) -> bool:
        self._props[key] = value
        return True


class FakeTimelineItem:
    def __init__(
        self,
        pool_item: FakeMediaPoolItem,
        start: int,
        duration: int,
        src_start: int,
        src_end_excl: int,
        media_type: int,
        timeline_fps: Fraction,
    ) -> None:
        self._pool = pool_item
        self._start = start
        self._duration = duration
        self._src_start = src_start
        self._src_end = src_end_excl
        self._media_type = media_type
        self._timeline_fps = timeline_fps
        self._name = ""
        self._props: dict[str, Any] = {}
        self._markers: list[Any] = []

    def SetName(self, name: str) -> bool:
        self._name = name
        return True

    def SetProperty(self, key: str, value: Any) -> bool:
        self._props[key] = value
        return True

    def GetProperty(self, key: str) -> Any:
        return self._props.get(key)

    def AddMarker(self, frame_id: int, color: str, name: str, note: str, duration: int, custom: str = "") -> bool:
        self._markers.append((frame_id, color, name, note, duration, custom))
        return True

    def GetStart(self, sub: bool = True) -> int:
        return self._start

    def GetEnd(self, sub: bool = True) -> int:
        return self._start + self._duration

    def GetDuration(self, sub: bool = True) -> int:
        return self._duration

    def GetMediaPoolItem(self) -> FakeMediaPoolItem:
        return self._pool

    def GetSourceStartFrame(self) -> int:
        return self._src_start

    def GetSourceEndFrame(self) -> int:
        return self._src_end

    def GetSourceStartTime(self) -> float:
        rate = Fraction(60000, 1001) if self._pool.GetClipProperty("FPS") == "59.94" else self._timeline_fps
        origin = timecode_origin_seconds(self._pool.GetClipProperty("Start TC"), rate)
        return float(origin + Fraction(self._src_start, 1) / rate)

    def GetSourceEndTime(self) -> float:
        rate = Fraction(60000, 1001) if self._pool.GetClipProperty("FPS") == "59.94" else self._timeline_fps
        origin = timecode_origin_seconds(self._pool.GetClipProperty("Start TC"), rate)
        # Replicate Resolve 20.3 behavior: 2x camera reports inclusive last frame, 1x reports exclusive boundary.
        ratio = rate / self._timeline_fps
        end_frame = self._src_end - 1 if (self._media_type == 1 and ratio == 2) else self._src_end
        return float(origin + Fraction(end_frame, 1) / rate)

    def GetLeftOffset(self, sub: bool = True) -> int:
        return 0

    def GetRightOffset(self, sub: bool = True) -> int:
        return 0


class FakeTimeline:
    def __init__(self, name: str) -> None:
        self._name = name
        self._settings = {
            "timelineResolutionWidth": "1920",
            "timelineResolutionHeight": "1080",
            "timelineFrameRate": "24",
            "useCustomSettings": "0",
        }
        self._start_tc = "00:00:00:00"
        self._video_tracks: list[dict[str, Any]] = [{"name": "Video 1", "items": [], "enabled": True}]
        self._audio_tracks: list[dict[str, Any]] = [{"name": "Audio 1", "format": "stereo", "items": [], "enabled": True}]
        self._markers: dict[int, dict[str, Any]] = {}

    def GetName(self) -> str:
        return self._name

    def GetSetting(self, key: str) -> Any:
        return self._settings.get(key)

    def SetSetting(self, key: str, value: str) -> bool:
        self._settings[key] = value
        return True

    def SetStartTimecode(self, tc: str) -> bool:
        self._start_tc = tc
        return True

    def GetStartFrame(self) -> int:
        return 0

    def GetEndFrame(self) -> int:
        all_items = [it for tr in self._video_tracks + self._audio_tracks for it in tr["items"]]
        return max((it.GetEnd(True) for it in all_items), default=0)

    def GetTrackCount(self, track_type: str) -> int:
        return len(self._video_tracks if track_type == "video" else self._audio_tracks)

    def GetItemListInTrack(self, track_type: str, index: int) -> list[FakeTimelineItem]:
        tracks = self._video_tracks if track_type == "video" else self._audio_tracks
        return list(tracks[index - 1]["items"])

    def AddTrack(self, track_type: str, sub_type: str = "mono") -> bool:
        if track_type == "video":
            self._video_tracks.append({"name": "", "items": [], "enabled": True})
        else:
            self._audio_tracks.append({"name": "", "format": sub_type, "items": [], "enabled": True})
        return True

    def DeleteTrack(self, track_type: str, index: int) -> bool:
        tracks = self._video_tracks if track_type == "video" else self._audio_tracks
        if len(tracks) <= 1:
            return False
        tracks.pop(index - 1)
        return True

    def SetTrackName(self, track_type: str, index: int, name: str) -> bool:
        tracks = self._video_tracks if track_type == "video" else self._audio_tracks
        tracks[index - 1]["name"] = name
        return True

    def GetTrackSubType(self, track_type: str, index: int) -> str:
        return self._audio_tracks[index - 1]["format"]

    def SetTrackEnable(self, track_type: str, index: int, enabled: bool) -> bool:
        tracks = self._video_tracks if track_type == "video" else self._audio_tracks
        tracks[index - 1]["enabled"] = enabled
        return True

    def AddMarker(self, frame_id: int, color: str, name: str, note: str, duration: int, custom: str = "") -> bool:
        self._markers[frame_id] = {"color": color, "name": name, "note": note, "duration": duration, "customData": custom}
        return True

    def GetMarkers(self) -> dict[int, dict[str, Any]]:
        return dict(self._markers)


class FakeFolder:
    def __init__(self, name: str) -> None:
        self._name = name
        self._clips: list[FakeMediaPoolItem] = []
        self._subfolders: list[FakeFolder] = []

    def GetName(self) -> str:
        return self._name

    def GetClipList(self) -> list[FakeMediaPoolItem]:
        return list(self._clips)

    def GetSubFolderList(self) -> list[FakeFolder]:
        return list(self._subfolders)


class FakeMediaPool:
    def __init__(self, project: FakeProject, fps_map: dict[str, tuple[str, int, str]]) -> None:
        self._project = project
        self._root = FakeFolder("Master")
        self._current_folder = self._root
        self._fps_map = fps_map

    def GetRootFolder(self) -> FakeFolder:
        return self._root

    def GetCurrentFolder(self) -> FakeFolder:
        return self._current_folder

    def SetCurrentFolder(self, folder: FakeFolder) -> bool:
        self._current_folder = folder
        return True

    def CreateEmptyTimeline(self, name: str) -> FakeTimeline:
        tl = FakeTimeline(name)
        self._project._timelines.append(tl)
        return tl

    def ImportMedia(self, paths: list[str]) -> list[FakeMediaPoolItem]:
        items = []
        for idx, p in enumerate(paths):
            fps_str, frames, tc = self._fps_map[p]
            item = FakeMediaPoolItem(p, fps_str, frames, start_tc=tc, uid=f"imp-{idx}-{Path(p).name}")
            self._current_folder._clips.append(item)
            items.append(item)
        return items

    def AppendToTimeline(self, clip_infos: list[dict[str, Any]]) -> list[FakeTimelineItem]:
        tl = self._project._current_timeline
        assert tl is not None
        out = []
        tl_fps = Fraction(30000, 1001)
        for info in clip_infos:
            pool_item = info["mediaPoolItem"]
            start = int(info["recordFrame"])
            src_start = int(info["startFrame"])
            src_end = int(info["endFrame"])
            media_type = int(info["mediaType"])
            track_idx = int(info["trackIndex"])
            rate = Fraction(60000, 1001) if pool_item.GetClipProperty("FPS") == "59.94" else tl_fps
            dur = int(Fraction(src_end - src_start, 1) * tl_fps / rate)
            tl_item = FakeTimelineItem(pool_item, start, dur, src_start, src_end, media_type, tl_fps)
            if media_type == 1:
                tl._video_tracks[track_idx - 1]["items"].append(tl_item)
            else:
                tl._audio_tracks[track_idx - 1]["items"].append(tl_item)
            out.append(tl_item)
        return out


class FakeProject:
    def __init__(self, name: str, fps_map: dict[str, tuple[str, int, str]]) -> None:
        self._name = name
        self._timelines: list[FakeTimeline] = [FakeTimeline("Existing_Baseline")]
        self._current_timeline: FakeTimeline | None = self._timelines[0]
        self._pool = FakeMediaPool(self, fps_map)

    def GetName(self) -> str:
        return self._name

    def GetTimelineCount(self) -> int:
        return len(self._timelines)

    def GetTimelineByIndex(self, idx: int) -> FakeTimeline:
        return self._timelines[idx - 1]

    def SetCurrentTimeline(self, tl: FakeTimeline) -> bool:
        self._current_timeline = tl
        return True

    def GetMediaPool(self) -> FakeMediaPool:
        return self._pool


class FakeProjectManager:
    def __init__(self, project: FakeProject) -> None:
        self._project = project
        self.saved = False

    def GetCurrentProject(self) -> FakeProject:
        return self._project

    def SaveProject(self) -> bool:
        self.saved = True
        return True

    def ExportProject(self, name: str, path: str, withStillsAndLUTs: bool = True) -> bool:
        Path(path).write_bytes(f"FAKE-DRP-{name}-{withStillsAndLUTs}".encode("utf-8"))
        return True


class FakeResolve:
    def __init__(self, project: FakeProject, version: str = "20.3.0.10") -> None:
        self._manager = FakeProjectManager(project)
        self._version = version

    def GetProjectManager(self) -> FakeProjectManager:
        return self._manager

    def GetVersionString(self) -> str:
        return self._version


def test_resolve_builder_executes_and_verifies_full_readback(tmp_path: Path) -> None:
    cam_5994 = tmp_path / "cam_5994.mp4"
    _ffmpeg([
        "ffmpeg", "-v", "error", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=60000/1001:duration=3.0",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(cam_5994),
    ])

    overlay = tmp_path / "card_alpha.mov"
    _ffmpeg([
        "ffmpeg", "-v", "error", "-y",
        "-f", "lavfi", "-i", "color=c=black@0.0:s=320x180:r=30000/1001:d=2.0,format=yuva444p10le",
        "-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le", str(overlay),
    ])

    dx = tmp_path / "dx.wav"
    _ffmpeg([
        "ffmpeg", "-v", "error", "-y",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2.5",
        "-ac", "1", "-ar", "48000", "-c:a", "pcm_s16le", str(dx),
    ])

    plan = {
        "schema_version": 1,
        "project_name": "NarrativeStory",
        "timeline": {
            "name": "Story_v01",
            "width": 3840,
            "height": 2160,
            "fps": "30000/1001",
            "start_timecode": "00:00:00:00",
        },
        "tracks": {
            "video": [{"index": 1, "name": "V1_Main"}, {"index": 2, "name": "V2_Gfx"}],
            "audio": [{"index": 1, "name": "A1_DX", "format": "mono"}],
        },
        "clips": [
            {
                "id": "S01",
                "kind": "video",
                "path": str(cam_5994),
                "source_in_frame": 12,
                "source_fps": "60000/1001",
                "duration_frames": 60,
                "record_frame": 0,
                "track": 1,
                "transform": {"ZoomX": 1.03, "ZoomY": 1.03, "Opacity": 100},
                "marker": {"name": "Beat 1", "note": "Verified", "color": "Blue"},
            },
            {
                "id": "O01",
                "kind": "overlay",
                "path": str(overlay),
                "source_in_frame": 0,
                "source_fps": "30000/1001",
                "duration_frames": 30,
                "record_frame": 15,
                "track": 2,
                "alpha_mode": "Premultiplied",
            },
            {
                "id": "A01",
                "kind": "audio",
                "path": str(dx),
                "source_in_frame": 0,
                "source_fps": "30000/1001",
                "duration_frames": 60,
                "record_frame": 0,
                "track": 1,
            },
            {
                "id": "GAP01",
                "kind": "placeholder",
                "path": None,
                "source_in_frame": 0,
                "source_fps": "30000/1001",
                "duration_frames": 30,
                "record_frame": 60,
                "track": 1,
                "status": "user_authorized_placeholder",
                "label": "Pending exterior shot",
            },
        ],
    }

    validation = validate_plan(plan, verify_files=True)
    fps_map = {
        str(cam_5994.resolve()): ("59.94", 180, "13:11:50;04"),
        str(overlay.resolve()): ("29.97", 60, "00:00:00:00"),
        str(dx.resolve()): ("29.97", 75, "00:00:00:00"),
    }
    project = FakeProject("NarrativeStory", fps_map)
    fake_resolve = FakeResolve(project, version="20.3.0.10")

    report = execute_plan(
        plan,
        validation,
        backup_dir=tmp_path / "backups",
        resolve_override=fake_resolve,
    )
    assert report["status"] == "built_and_verified_saved_backed_up"
    assert report["human_normal_speed_review_completed"] is False
    assert len(report["items"]) == 3
    assert len(report["placeholders"]) == 1
    assert Path(report["drp_backup_path"]).is_file()
    assert len(report["drp_sha256"]) == 64

    # Existing timeline name must be rejected
    with pytest.raises(PipelineError, match="already exists"):
        execute_plan(plan, validation, backup_dir=tmp_path / "backups2", resolve_override=fake_resolve)

    # Uncalibrated Resolve build blocked unless --allow-uncalibrated
    project2 = FakeProject("NarrativeStory", fps_map)
    resolve_21 = FakeResolve(project2, version="21.0.0.1")
    with pytest.raises(PipelineError, match="allow-uncalibrated"):
        execute_plan(plan, validation, backup_dir=tmp_path / "backups3", resolve_override=resolve_21)

    report_21 = execute_plan(
        plan,
        validation,
        backup_dir=tmp_path / "backups4",
        allow_uncalibrated=True,
        resolve_override=resolve_21,
    )
    assert report_21["status"] == "built_and_verified_saved_backed_up"
