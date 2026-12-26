"""Environment metadata, peak disk sampling, and media verification for export experiments."""

from __future__ import annotations

import hashlib
import os
import platform
import subprocess
import sys
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any

_BENCH_DIR = str(Path(__file__).resolve().parent)
if _BENCH_DIR not in sys.path:
    sys.path.insert(0, _BENCH_DIR)

from check_audio import compare_audio, decode_audio  # noqa: E402

from hzloom.blender_env import find_blender_executable  # noqa: E402
from hzloom.ffmpeg_encoder import (  # noqa: E402
    probe_media,
    validate_mp4_spec,
    verify_mp4_decoded_frames,
)


def sha256_file(path: Path) -> str:
    """Compute SHA-256 hex digest of a file."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _scan_one_dir(directory: Path, subdirs: list[Path]) -> int:
    subtotal = 0
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return 0
    for entry in entries:
        try:
            if entry.is_dir(follow_symlinks=False):
                subdirs.append(Path(entry.path))
            elif entry.is_file(follow_symlinks=False):
                subtotal += entry.stat(follow_symlinks=False).st_size
        except OSError:
            continue
    return subtotal


def measure_directory_bytes(path: Path) -> int:
    """Recursively sum file byte sizes under a directory, tolerating transient renames."""
    if not path.exists():
        return 0
    total = 0
    stack: list[Path] = [path]
    while stack:
        total += _scan_one_dir(stack.pop(), stack)
    return total


class PeakDiskSampler:
    """Background daemon sampling peak combined bytes across watched directories."""

    def __init__(self, directories: Sequence[Path], *, interval_sec: float = 0.2) -> None:
        self._directories = tuple(directories)
        self._interval = max(0.005, float(interval_sec))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._peak_bytes = 0
        self._samples = 0

    @property
    def peak_bytes(self) -> int:
        return self._peak_bytes

    @property
    def samples(self) -> int:
        return self._samples

    def sample_once(self) -> int:
        total = sum(measure_directory_bytes(d) for d in self._directories)
        if total > self._peak_bytes:
            self._peak_bytes = total
        self._samples += 1
        return total

    def _run(self) -> None:
        while not self._stop.is_set():
            self.sample_once()
            self._stop.wait(self._interval)
        self.sample_once()

    def __enter__(self) -> PeakDiskSampler:
        self.sample_once()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        self.sample_once()


def _run_cmd_line(cmd: Sequence[str], *, cwd: Path | None = None) -> str:
    try:
        out = subprocess.check_output(cmd, cwd=cwd, text=True, stderr=subprocess.STDOUT, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    lines = [line.strip() for line in out.splitlines() if line.strip()]
    return lines[0] if lines else "unknown"


def _read_cpu_model() -> str:
    cpuinfo = Path("/proc/cpuinfo")
    if not cpuinfo.is_file():
        return platform.processor() or "unknown"
    for line in cpuinfo.read_text(encoding="utf-8", errors="ignore").splitlines():
        if line.startswith("model name"):
            return line.split(":", 1)[1].strip()
    return platform.processor() or "unknown"


def _read_ram_gib() -> float:
    meminfo = Path("/proc/meminfo")
    if not meminfo.is_file():
        return 0.0
    for line in meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
        if line.startswith("MemTotal:"):
            kb = int(line.split()[1])
            return round(kb / (1024 * 1024), 2)
    return 0.0


def _read_storage_df(storage_path: Path) -> str:
    try:
        result = subprocess.run(
            ["df", "-T", str(storage_path)], capture_output=True, text=True, check=False
        )
    except OSError:
        return "unknown"
    lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    if len(lines) > 1:
        return lines[1]
    return lines[0] if lines else "unknown"


def collect_environment_metadata(repo_root: Path, storage_path: Path) -> dict[str, Any]:
    """Capture git revision, hardware, driver, Blender, FFmpeg, and filesystem details."""
    blender_bin = find_blender_executable()
    return {
        "git_commit": _run_cmd_line(["git", "rev-parse", "HEAD"], cwd=repo_root),
        "git_branch": _run_cmd_line(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=repo_root),
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "cpu": _read_cpu_model(),
        "ram_gib": _read_ram_gib(),
        "gpu": _run_cmd_line(
            [
                "nvidia-smi",
                "--query-gpu=name,driver_version,memory.total",
                "--format=csv,noheader",
            ]
        ),
        "blender_path": blender_bin,
        "blender_version": _run_cmd_line([blender_bin, "--version"]),
        "ffmpeg_version": _run_cmd_line(["ffmpeg", "-version"]),
        "storage_path": str(storage_path.resolve()),
        "storage_df": _read_storage_df(storage_path),
    }


def verify_mp4_and_audio(
    mp4_path: Path,
    source_wav: Path,
    *,
    width: int,
    height: int,
    fps: int,
    duration_sec: float,
    audio_positions: list[float],
) -> dict[str, Any]:
    """Verify MP4 media spec, decoded motion frames, and source audio alignment."""
    media = probe_media(mp4_path)
    validate_mp4_spec(
        media,
        expected_width=width,
        expected_height=height,
        expected_fps=fps,
        expected_duration_sec=duration_sec,
    )
    quality = verify_mp4_decoded_frames(
        mp4_path, expected_size=(width, height), duration_sec=duration_sec
    )
    audio_checks = compare_audio(decode_audio(source_wav), decode_audio(mp4_path), audio_positions)
    max_offset = max(abs(item["audio_offset_ms"]) for item in audio_checks)
    return {
        "media": media.model_dump(mode="json"),
        "quality": quality,
        "audio_alignment": audio_checks,
        "audio_max_offset_ms": round(max_offset, 4),
        "mp4_valid": True,
    }
