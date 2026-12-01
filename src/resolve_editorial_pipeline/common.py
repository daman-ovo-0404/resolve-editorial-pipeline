"""Shared utilities for atomic I/O, hashing, FFmpeg/FFprobe, and rational frame math."""
from __future__ import annotations

from contextlib import contextmanager
from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any


class PipelineError(RuntimeError):
    """Raised when an invariant, input contract, or external command fails."""


STANDARD_NTSC_RATES: tuple[tuple[str, Fraction], ...] = (
    ("23.976", Fraction(24000, 1001)),
    ("29.97", Fraction(30000, 1001)),
    ("59.94", Fraction(60000, 1001)),
    ("119.88", Fraction(120000, 1001)),
)


def need(condition: Any, message: str) -> None:
    if not condition:
        raise PipelineError(message)


def atomic_json(path: Path | str, value: Any) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    with tmp.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    tmp.replace(target)
    return target


def read_json(path: Path | str, label: str = "JSON") -> Any:
    target = Path(path)
    try:
        return json.loads(target.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise PipelineError(f"Cannot read {label} {target}: {exc}") from exc


def sha256_file(path: Path | str) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def find_binary(name: str, override: Path | str | None = None) -> str:
    if override is not None:
        candidate = Path(override).expanduser()
        need(candidate.is_file(), f"Executable not found: {candidate}")
        return str(candidate)
    resolved = shutil.which(name)
    need(resolved is not None, f"Required executable {name!r} not found on PATH")
    return str(resolved)


def run_command(argv: list[Any], *, timeout: float = 300) -> subprocess.CompletedProcess[str]:
    cmd = [str(part) for part in argv]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PipelineError(f"Command failed ({cmd[0]}): {exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[-1800:]
        raise PipelineError(f"{Path(cmd[0]).name} exited with {proc.returncode}: {detail}")
    return proc


def probe_media(path: Path | str, *, ffprobe: Path | str | None = None) -> dict[str, Any]:
    binary = find_binary("ffprobe", ffprobe)
    proc = run_command(
        [binary, "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
        timeout=90,
    )
    try:
        data = json.loads(proc.stdout)
    except ValueError as exc:
        raise PipelineError(f"Invalid ffprobe JSON for {path}") from exc
    need(isinstance(data, dict), f"Unexpected ffprobe output for {path}")
    return data


def parse_fraction(value: Any, label: str = "number") -> Fraction:
    need(not isinstance(value, bool), f"{label}: boolean is not a number")
    try:
        result = Fraction(str(value).strip())
    except (ValueError, ZeroDivisionError, TypeError) as exc:
        raise PipelineError(f"{label}: invalid rational number {value!r}") from exc
    need(math.isfinite(float(result)), f"{label}: non-finite value")
    return result


def normalize_fps(value: Any, label: str = "FPS") -> Fraction:
    result = parse_fraction(value, label)
    need(result > 0, f"{label}: must be positive")
    for decimal, exact in STANDARD_NTSC_RATES:
        if abs(float(result) - float(decimal)) < 0.0005:
            return exact
    return result


def parse_integer(value: Any, label: str, minimum: int = 0) -> int:
    need(
        isinstance(value, int) and not isinstance(value, bool) and value >= minimum,
        f"{label} must be an integer >= {minimum}",
    )
    return value


def api_number(value: Fraction | int) -> int | float:
    rational = Fraction(value)
    return int(rational) if rational.denominator == 1 else float(rational)


def close(actual: Any, expected: Any, tolerance: float = 0.00001) -> bool:
    try:
        return abs(float(actual) - float(expected)) <= tolerance
    except (TypeError, ValueError):
        return False


def timecode_origin_seconds(text: str, rate: Fraction) -> Fraction:
    """Convert SMPTE drop-frame (;) or non-drop (:) timecode to exact seconds."""
    match = re.fullmatch(r"(\d{2}):(\d{2}):(\d{2})([:;])(\d{2})", str(text).strip())
    need(match is not None, f"Uncalibrated source Start TC: {text!r}")
    hours, minutes_part, seconds_part, separator, frames = (
        int(match[1]),
        int(match[2]),
        int(match[3]),
        match[4],
        int(match[5]),
    )
    nominal = round(float(rate))
    need(nominal > 0 and frames < nominal, f"Invalid frame field in timecode {text!r} for FPS {rate}")
    total_frames = ((hours * 3600 + minutes_part * 60 + seconds_part) * nominal) + frames
    if separator == ";":
        need(
            rate in (Fraction(30000, 1001), Fraction(60000, 1001)),
            f"Drop-frame timecode unsupported for rate {rate}",
        )
        drop = 2 if nominal == 30 else 4
        total_minutes = hours * 60 + minutes_part
        total_frames -= drop * (total_minutes - total_minutes // 10)
    return Fraction(total_frames, 1) / rate


def ensure_outside_protected(output_path: Path, protected_roots: list[Path]) -> None:
    resolved_out = output_path.expanduser().resolve()
    for root in protected_roots:
        resolved_root = root.expanduser().resolve()
        if resolved_out == resolved_root or resolved_out.is_relative_to(resolved_root):
            raise PipelineError(
                f"Output path {resolved_out} must stay outside protected read-only root {resolved_root}"
            )


def ensure_new_file(path: Path, label: str = "output file") -> Path:
    resolved = path.expanduser().resolve()
    need(not resolved.exists(), f"Refusing to overwrite existing {label}: {resolved}")
    return resolved


@contextmanager
def directory_lock(directory: Path, lock_name: str = ".pipeline.lock"):
    """Advisory non-blocking exclusive lock for resumable run directories."""
    directory.mkdir(parents=True, exist_ok=True)
    lock_path = directory / lock_name
    with lock_path.open("a", encoding="utf-8") as handle:
        try:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except ImportError:
            yield
            return
        except BlockingIOError as exc:
            raise PipelineError(f"Another process holds lock {lock_path}") from exc
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
