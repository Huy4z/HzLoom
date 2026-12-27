"""Benchmark-only sampling of process RSS, staging bytes and GPU utilization."""

from __future__ import annotations

import contextlib
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

PAGE_SIZE = os.sysconf("SC_PAGE_SIZE")
IDLE_PCT = 5.0
GPU_COMMAND = (
    "nvidia-smi",
    "--id=0",
    "--query-gpu=utilization.gpu",
    "--format=csv,noheader,nounits",
    "-lms",
    "200",
)


def _read_stat(pid: int) -> tuple[int, int] | None:
    """Return (ppid, rss_bytes) for a pid, or None when it is gone or unreadable."""
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    fields = raw[raw.rfind(")") + 2 :].split()
    if len(fields) < 22:
        return None
    try:
        return int(fields[1]), int(fields[21]) * PAGE_SIZE
    except ValueError:
        return None


def aggregate_rss_bytes(root_pid: int) -> int:
    """Sum resident set size of a pid and every descendant found in /proc."""
    children: dict[int, list[int]] = {}
    rss: dict[int, int] = {}
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        pid = int(name)
        stat = _read_stat(pid)
        if stat is None:
            continue
        ppid, rss_bytes = stat
        children.setdefault(ppid, []).append(pid)
        rss[pid] = rss_bytes
    total = 0
    seen: set[int] = set()
    stack = [root_pid]
    while stack:
        pid = stack.pop()
        if pid in seen:
            continue
        seen.add(pid)
        total += rss.get(pid, 0)
        stack.extend(children.get(pid, ()))
    return total


def staging_bytes(root: Path) -> tuple[int, int]:
    """Measure raw staging and all partial outputs separately."""
    total = raw = 0
    for dirpath, _dirnames, filenames in os.walk(root, onerror=lambda _error: None):
        for name in filenames:
            # The monitored tree may predate the host cleanup helper.
            if not (name.endswith((".part.tga", ".part.png")) or name.startswith(".tmp_")):
                continue
            try:
                size = os.stat(os.path.join(dirpath, name)).st_size
                total += size
                if name.endswith(".part.tga"):
                    raw += size
            except OSError:
                continue
    return raw, total


class ResourceMonitor:
    """Sample aggregate RSS, ``*.part.tga`` staging bytes and GPU utilization."""

    def __init__(self, root: Path, *, interval_sec: float = 0.2) -> None:
        self.root = Path(root)
        self._interval = max(0.01, float(interval_sec))
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._sampler: threading.Thread | None = None
        self._gpu_reader: threading.Thread | None = None
        self._gpu_proc: subprocess.Popen[str] | None = None
        self._peak_rss_bytes = 0
        self._peak_staging_bytes = 0
        self._peak_partial_bytes = 0
        self._gpu_samples: list[list[float]] = []
        self._gpu_note: str | None = None

    def sample_once(self) -> None:
        """Record one RSS and staging sample, keeping the running peaks."""
        rss = aggregate_rss_bytes(os.getpid())
        staging, partial = staging_bytes(self.root)
        with self._lock:
            self._peak_rss_bytes = max(self._peak_rss_bytes, rss)
            self._peak_partial_bytes = max(self._peak_partial_bytes, partial)
            self._peak_staging_bytes = max(self._peak_staging_bytes, staging)

    def _run_sampler(self) -> None:
        while not self._stop.is_set():
            self.sample_once()
            self._stop.wait(self._interval)

    def _read_gpu(self) -> None:
        proc = self._gpu_proc
        if proc is None or proc.stdout is None:
            return
        for line in proc.stdout:
            token = line.strip().split(",")[0].strip()
            try:
                util = float(token)
            except ValueError:
                continue
            with self._lock:
                self._gpu_samples.append([time.perf_counter(), util])
        if proc.stderr is not None and not self._gpu_samples:
            detail = proc.stderr.read().strip()
            if detail:
                self._gpu_note = detail.splitlines()[0]

    def _start_gpu(self) -> None:
        try:
            self._gpu_proc = subprocess.Popen(
                list(GPU_COMMAND),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )
        except OSError as exc:
            self._gpu_note = f"nvidia-smi unavailable: {exc}"
            return
        self._gpu_reader = threading.Thread(target=self._read_gpu, daemon=True)
        self._gpu_reader.start()

    def _stop_gpu(self) -> None:
        proc, reader = self._gpu_proc, self._gpu_reader
        self._gpu_proc = self._gpu_reader = None
        if proc is None:
            return
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=2.0)
        if reader is not None:
            reader.join(timeout=2.0)
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                with contextlib.suppress(OSError):
                    stream.close()
        if not self._gpu_samples and self._gpu_note is None:
            self._gpu_note = "nvidia-smi produced no utilization samples"

    def __enter__(self) -> ResourceMonitor:
        self.sample_once()
        self._start_gpu()
        self._sampler = threading.Thread(target=self._run_sampler, daemon=True)
        self._sampler.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        if self._sampler is not None:
            self._sampler.join(timeout=5.0)
            self._sampler = None
        self._stop_gpu()
        self.sample_once()

    def summary(self) -> dict[str, Any]:
        """Report peaks and GPU idle statistics; GPU fields are None without samples."""
        with self._lock:
            samples = [list(item) for item in self._gpu_samples]
            note = self._gpu_note
            peak_rss, peak_staging = self._peak_rss_bytes, self._peak_staging_bytes
        measured = bool(samples)
        return {
            "peak_rss_bytes": peak_rss,
            "peak_staging_bytes": peak_staging,
            "peak_partial_bytes": self._peak_partial_bytes,
            "gpu_available": measured,
            "gpu_note": note,
            "gpu_samples": samples,
            **gpu_statistics(samples),
        }


def gpu_statistics(samples: list[list[float]]) -> dict[str, float | None]:
    idle_seconds = 0.0
    max_idle_gap = gap_duration = 0.0
    for (prev_time, prev_util), (cur_time, cur_util) in zip(samples, samples[1:], strict=False):
        if prev_util <= IDLE_PCT and cur_util <= IDLE_PCT:
            gap = max(0.0, cur_time - prev_time)
            idle_seconds += gap
            gap_duration += gap
            max_idle_gap = max(max_idle_gap, gap_duration)
        else:
            gap_duration = 0.0
    measured = bool(samples)
    mean_pct = sum(util for _time, util in samples) / len(samples) if measured else None
    return {
        "gpu_mean_pct": round(mean_pct, 3) if mean_pct is not None else None,
        "gpu_idle_seconds": round(idle_seconds, 3) if measured else None,
        "gpu_max_idle_gap_seconds": round(max_idle_gap, 3) if measured else None,
    }
