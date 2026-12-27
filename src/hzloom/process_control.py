"""Monitored subprocess execution with real cancellation and progress-stall timeout."""

from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import IO

DEFAULT_STALL_TIMEOUT_SEC = 180.0
DEFAULT_TERMINATE_GRACE_SEC = 10.0


class ProcessCancelledError(InterruptedError):
    """Raised when a monitored subprocess is cancelled and confirmed exited."""


class ProcessStallTimeoutError(TimeoutError):
    """Raised when a monitored subprocess makes no substantive progress before timeout."""


class ProcessTimeoutError(TimeoutError):
    """Raised when a monitored subprocess exceeds its overall wall-clock timeout."""


@dataclass(frozen=True)
class MonitoredProcessResult:
    """Captured return code and output streams from a completed subprocess."""

    returncode: int
    stdout: str
    stderr: str


def _signal_process_group(proc: subprocess.Popen[str], sig: signal.Signals) -> None:
    try:
        os.killpg(proc.pid, sig)
        return
    except (ProcessLookupError, PermissionError, OSError):
        pass
    try:
        if sig == signal.SIGKILL:
            proc.kill()
        else:
            proc.terminate()
    except OSError:
        pass


def terminate_process_tree(
    proc: subprocess.Popen[str],
    *,
    grace_sec: float = DEFAULT_TERMINATE_GRACE_SEC,
) -> None:
    """Gracefully terminate a process group (SIGTERM -> grace -> SIGKILL) and confirm exit."""
    if proc.poll() is not None:
        return
    _signal_process_group(proc, signal.SIGTERM)
    try:
        proc.wait(timeout=max(0.0, grace_sec))
        return
    except subprocess.TimeoutExpired:
        pass
    _signal_process_group(proc, signal.SIGKILL)
    proc.wait()


def _spawn_reader(
    stream: IO[str] | None,
    sink: list[str],
    *,
    on_line: Callable[[str], bool] | None,
    touch_progress: Callable[[], None],
) -> threading.Thread | None:
    if stream is None:
        return None

    def _drain() -> None:
        try:
            for line in stream:
                sink.append(line)
                if on_line is not None and on_line(line):
                    touch_progress()
        except ValueError:
            pass

    thread = threading.Thread(target=_drain, daemon=True)
    thread.start()
    return thread


def _monitor_until_exit(
    proc: subprocess.Popen[str],
    *,
    cancel_event: threading.Event | None,
    stall_timeout_sec: float | None,
    timeout_sec: float | None,
    started_mono: float,
    terminate_grace_sec: float,
    poll_interval_sec: float,
    last_progress_fn: Callable[[], float],
    output_errors: list[Exception],
    on_cancelling: Callable[[], None] | None,
) -> int:
    while True:
        if output_errors:
            raise output_errors[0]
        rc = proc.poll()
        if rc is not None:
            return rc
        if cancel_event is not None and cancel_event.is_set():
            if on_cancelling is not None:
                on_cancelling()
            terminate_process_tree(proc, grace_sec=terminate_grace_sec)
            raise ProcessCancelledError("Subprocess cancelled and confirmed exited")
        if timeout_sec is not None and time.monotonic() - started_mono >= timeout_sec:
            if on_cancelling is not None:
                on_cancelling()
            terminate_process_tree(proc, grace_sec=terminate_grace_sec)
            raise ProcessTimeoutError(f"子进程超过 {timeout_sec:g} 秒总时限，已强制停止")
        if stall_timeout_sec is not None:
            stalled_for = time.monotonic() - last_progress_fn()
            if stalled_for >= stall_timeout_sec:
                if on_cancelling is not None:
                    on_cancelling()
                terminate_process_tree(proc, grace_sec=terminate_grace_sec)
                raise ProcessStallTimeoutError(
                    f"子进程超过 {stall_timeout_sec:g} 秒无实质进展，已强制停止"
                )
        if cancel_event is not None:
            cancel_event.wait(timeout=poll_interval_sec)
        else:
            time.sleep(poll_interval_sec)


def _cleanup_monitored_process(
    proc: subprocess.Popen[str],
    readers: tuple[threading.Thread | None, ...],
    release_tracked: Callable[[], None] | None,
    *,
    terminate_grace_sec: float,
) -> None:
    if proc.poll() is None:
        terminate_process_tree(proc, grace_sec=terminate_grace_sec)
    for reader in readers:
        if reader is not None:
            reader.join(timeout=2.0)
    for pipe in (proc.stdout, proc.stderr):
        if pipe is not None:
            try:
                pipe.close()
            except OSError:
                pass
    if release_tracked is not None:
        try:
            release_tracked()
        except Exception:
            pass


def _spawn_tracked_process(
    cmd: Sequence[str],
    *,
    env: Mapping[str, str] | None,
    merge_stderr: bool,
    on_process_started: Callable[[int], Callable[[], None] | None] | None,
    terminate_grace_sec: float,
) -> tuple[subprocess.Popen[str], Callable[[], None] | None]:
    proc = subprocess.Popen(
        list(cmd),
        env=dict(env) if env is not None else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT if merge_stderr else subprocess.PIPE,
        text=True,
        bufsize=1,
        start_new_session=True,
    )
    try:
        release_tracked = on_process_started(proc.pid) if on_process_started is not None else None
    except BaseException:
        terminate_process_tree(proc, grace_sec=terminate_grace_sec)
        for pipe in (proc.stdout, proc.stderr):
            if pipe is not None:
                pipe.close()
        raise
    return proc, release_tracked


def _start_readers(
    proc: subprocess.Popen[str],
    *,
    merge_stderr: bool,
    output_errors: list[Exception],
    on_output_line: Callable[[str], bool] | None,
    touch_progress: Callable[[], None],
) -> tuple[tuple[threading.Thread | None, threading.Thread | None], list[str], list[str]]:
    stdout_lines: list[str] = []
    stderr_lines: list[str] = []

    def _handle_line(line: str) -> bool:
        if not on_output_line or output_errors:
            return False
        try:
            return on_output_line(line)
        except Exception as exc:
            output_errors.append(exc)
            return False

    readers = (
        _spawn_reader(
            proc.stdout, stdout_lines, on_line=_handle_line, touch_progress=touch_progress
        ),
        _spawn_reader(
            None if merge_stderr else proc.stderr,
            stderr_lines,
            on_line=None,
            touch_progress=touch_progress,
        ),
    )
    return readers, stdout_lines, stderr_lines


def run_monitored_subprocess(
    cmd: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
    cancel_event: threading.Event | None = None,
    stall_timeout_sec: float | None = DEFAULT_STALL_TIMEOUT_SEC,
    timeout_sec: float | None = None,
    terminate_grace_sec: float = DEFAULT_TERMINATE_GRACE_SEC,
    poll_interval_sec: float = 0.05,
    merge_stderr: bool = True,
    on_output_line: Callable[[str], bool] | None = None,
    on_process_started: Callable[[int], Callable[[], None] | None] | None = None,
    on_cancelling: Callable[[], None] | None = None,
) -> MonitoredProcessResult:
    """Run a subprocess in its own process group with non-blocking cancel & stall monitoring."""
    if cancel_event is not None and cancel_event.is_set():
        raise ProcessCancelledError("Subprocess cancelled before start")
    started_mono = time.monotonic()
    proc, release_tracked = _spawn_tracked_process(
        cmd,
        env=env,
        merge_stderr=merge_stderr,
        on_process_started=on_process_started,
        terminate_grace_sec=terminate_grace_sec,
    )
    progress_lock = threading.Lock()
    last_progress = [time.monotonic()]

    def _touch() -> None:
        with progress_lock:
            last_progress[0] = time.monotonic()

    output_errors: list[Exception] = []
    readers, stdout_lines, stderr_lines = _start_readers(
        proc,
        merge_stderr=merge_stderr,
        on_output_line=on_output_line,
        output_errors=output_errors,
        touch_progress=_touch,
    )
    try:
        rc = _monitor_until_exit(
            proc,
            cancel_event=cancel_event,
            stall_timeout_sec=stall_timeout_sec,
            timeout_sec=timeout_sec,
            started_mono=started_mono,
            terminate_grace_sec=terminate_grace_sec,
            poll_interval_sec=poll_interval_sec,
            output_errors=output_errors,
            last_progress_fn=lambda: last_progress[0],
            on_cancelling=on_cancelling,
        )
    finally:
        _cleanup_monitored_process(
            proc, readers, release_tracked, terminate_grace_sec=terminate_grace_sec
        )
    if output_errors:
        raise output_errors[0]
    return MonitoredProcessResult(rc, "".join(stdout_lines), "".join(stderr_lines))
