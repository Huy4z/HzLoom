"""Unit tests for monitored subprocess execution, real cancellation, and stall timeout."""

from __future__ import annotations

import os
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from hzloom.process_control import (
    DEFAULT_STALL_TIMEOUT_SEC,
    DEFAULT_TERMINATE_GRACE_SEC,
    ProcessCancelledError,
    ProcessStallTimeoutError,
    run_monitored_subprocess,
)
from hzloom.project_occupancy import is_process_alive


def _record_pid(sink: list[int]) -> Callable[[int], None]:
    def _on_started(pid: int) -> None:
        sink.append(pid)

    return _on_started


def test_default_timeout_constants_match_spec() -> None:
    assert DEFAULT_STALL_TIMEOUT_SEC == 180.0
    assert DEFAULT_TERMINATE_GRACE_SEC == 10.0


def test_cancel_silent_subprocess_terminates_and_confirms_exit() -> None:
    cancel_event = threading.Event()
    started_pids: list[int] = []
    released_states: list[bool] = []

    def _on_started(pid: int) -> object:
        started_pids.append(pid)

        def _release() -> None:
            released_states.append(is_process_alive(pid))

        return _release

    def _trigger_cancel() -> None:
        deadline = time.monotonic() + 3.0
        while not started_pids and time.monotonic() < deadline:
            time.sleep(0.01)
        time.sleep(0.05)
        cancel_event.set()

    canceller = threading.Thread(target=_trigger_cancel, daemon=True)
    canceller.start()
    try:
        # Completely silent process: emits zero stdout/stderr bytes
        with pytest.raises(ProcessCancelledError):
            run_monitored_subprocess(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                cancel_event=cancel_event,
                stall_timeout_sec=10.0,
                terminate_grace_sec=1.0,
                on_process_started=_on_started,  # type: ignore[arg-type]
            )
    finally:
        canceller.join(timeout=2.0)

    assert len(started_pids) == 1
    assert not is_process_alive(started_pids[0])
    # Release callback must run AFTER the OS process has actually exited
    assert released_states == [False]


def test_cancel_sigterm_ignoring_process_escalates_to_sigkill_and_confirms_exit(
    tmp_path: Path,
) -> None:
    ready_file = tmp_path / "ready.txt"
    cancel_event = threading.Event()
    started_pids: list[int] = []
    cancelling_called = threading.Event()

    script = (
        "import pathlib, signal, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        f"pathlib.Path({str(ready_file)!r}).write_text('ready', encoding='utf-8')\n"
        "time.sleep(30)\n"
    )

    def _trigger_cancel() -> None:
        deadline = time.monotonic() + 3.0
        while not ready_file.is_file() and time.monotonic() < deadline:
            time.sleep(0.01)
        cancel_event.set()

    canceller = threading.Thread(target=_trigger_cancel, daemon=True)
    canceller.start()
    t0 = time.monotonic()
    try:
        with pytest.raises(ProcessCancelledError):
            run_monitored_subprocess(
                [sys.executable, "-c", script],
                cancel_event=cancel_event,
                stall_timeout_sec=10.0,
                terminate_grace_sec=0.2,
                on_process_started=_record_pid(started_pids),
                on_cancelling=cancelling_called.set,
            )
    finally:
        canceller.join(timeout=2.0)

    elapsed = time.monotonic() - t0
    assert cancelling_called.is_set()
    assert len(started_pids) == 1
    assert not is_process_alive(started_pids[0])
    # Waited for grace period before SIGKILL escalation
    assert elapsed >= 0.18


def test_progress_stall_timeout_kills_non_progressing_process_ignoring_noise() -> None:
    started_pids: list[int] = []
    script = (
        "import sys, time\n"
        "for _ in range(50):\n"
        "    print('NOISE_HEARTBEAT', flush=True)\n"
        "    time.sleep(0.03)\n"
    )

    with pytest.raises(ProcessStallTimeoutError):
        run_monitored_subprocess(
            [sys.executable, "-c", script],
            stall_timeout_sec=0.18,
            terminate_grace_sec=0.2,
            on_output_line=lambda line: line.startswith("PROGRESS:"),
            on_process_started=_record_pid(started_pids),
        )

    assert len(started_pids) == 1
    assert not is_process_alive(started_pids[0])


def test_continuous_substantive_progress_exceeding_stall_timeout_completes() -> None:
    seen_progress: list[str] = []
    script = (
        "import time\n"
        "for i in range(1, 6):\n"
        "    time.sleep(0.06)\n"
        "    print(f'PROGRESS:{i}', flush=True)\n"
    )

    def _on_line(line: str) -> bool:
        if line.startswith("PROGRESS:"):
            seen_progress.append(line.strip())
            return True
        return False

    result = run_monitored_subprocess(
        [sys.executable, "-c", script],
        stall_timeout_sec=0.18,
        terminate_grace_sec=0.2,
        on_output_line=_on_line,
    )

    assert result.returncode == 0
    assert seen_progress == [f"PROGRESS:{i}" for i in range(1, 6)]


def test_cancel_kills_spawned_child_process_group(tmp_path: Path) -> None:
    child_pid_file = tmp_path / "child.pid"
    cancel_event = threading.Event()
    script = (
        "import pathlib, subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
        f"pathlib.Path({str(child_pid_file)!r}).write_text(str(child.pid), encoding='utf-8')\n"
        "time.sleep(30)\n"
    )

    def _trigger_cancel() -> None:
        deadline = time.monotonic() + 3.0
        while not child_pid_file.is_file() and time.monotonic() < deadline:
            time.sleep(0.01)
        cancel_event.set()

    canceller = threading.Thread(target=_trigger_cancel, daemon=True)
    canceller.start()
    try:
        with pytest.raises(ProcessCancelledError):
            run_monitored_subprocess(
                [sys.executable, "-c", script],
                cancel_event=cancel_event,
                stall_timeout_sec=10.0,
                terminate_grace_sec=0.2,
            )
    finally:
        canceller.join(timeout=2.0)

    child_pid = int(child_pid_file.read_text(encoding="utf-8").strip())
    # Give OS brief moment if reaping child process group
    deadline = time.monotonic() + 1.0
    while is_process_alive(child_pid) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not is_process_alive(child_pid)
    assert child_pid != os.getpid()


def test_ffmpeg_progress_parser_counts_only_advancing_progress() -> None:
    from hzloom.ffmpeg_encoder import make_ffmpeg_progress_parser

    reported: list[tuple[int, float]] = []
    parser = make_ffmpeg_progress_parser(lambda frame, sec: reported.append((frame, sec)))

    assert parser("bitrate=N/A\n") is False
    assert parser("frame=10\n") is True
    assert parser("frame=10\n") is False
    assert parser("out_time_us=500000\n") is True
    assert parser("out_time_us=500000\n") is False
    assert parser("progress=continue\n") is False
    assert parser("frame=25\n") is True
    assert parser("out_time_us=1000000\n") is True
    assert parser("progress=end\n") is True
    assert reported[-1] == (25, 1.0)


def test_blender_runner_cancels_silent_fake_blender_executable(tmp_path: Path) -> None:
    from hzloom.renderer import _run_blender_job, load_template_pack

    fake_blender = tmp_path / "fake_blender.py"
    ready_file = tmp_path / "blender_ready.txt"
    fake_blender.write_text(
        "#!/usr/bin/env python3\n"
        "import pathlib, signal, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        f"pathlib.Path({str(ready_file)!r}).write_text('started', encoding='utf-8')\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    fake_blender.chmod(0o755)

    custom_blend = tmp_path / "scene.blend"
    custom_blend.write_bytes(b"BLENDER-test")
    pack = load_template_pack("cyber-hud")
    cancel_event = threading.Event()
    started_pids: list[int] = []

    def _trigger_cancel() -> None:
        deadline = time.monotonic() + 3.0
        while not ready_file.is_file() and time.monotonic() < deadline:
            time.sleep(0.01)
        cancel_event.set()

    canceller = threading.Thread(target=_trigger_cancel, daemon=True)
    canceller.start()
    try:
        with pytest.raises(ProcessCancelledError):
            _run_blender_job(
                pack=pack,
                job_payload={"mode": "clip"},
                job_json_path=tmp_path / "job.json",
                custom_scene_blend=custom_blend,
                blender_path=str(fake_blender),
                cancel_event=cancel_event,
                stall_timeout_sec=10.0,
                terminate_grace_sec=0.2,
                on_process_started=_record_pid(started_pids),
            )
    finally:
        canceller.join(timeout=2.0)

    assert len(started_pids) == 1
    assert not is_process_alive(started_pids[0])


def test_output_error_stops_running_process_before_returning() -> None:
    pids: list[int] = []

    def report(line: str) -> bool:
        raise RuntimeError(line.strip())

    with pytest.raises(RuntimeError, match="PNG write failed"):
        run_monitored_subprocess(
            [
                sys.executable,
                "-c",
                "import time; print('PNG write failed', flush=True); time.sleep(5)",
            ],
            on_output_line=report,
            on_process_started=_record_pid(pids),
            timeout_sec=2,
        )
    assert not is_process_alive(pids[0])
