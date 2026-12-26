"""Unit tests for the shared single-GPU FIFO task queue."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

import pytest

from hzloom.gpu_queue import GpuQueueTimeoutError, SharedGpuQueue


def test_gpu_queue_runs_tasks_strictly_fifo_with_single_concurrency() -> None:
    queue = SharedGpuQueue()
    started: list[str] = []
    active = 0
    max_active = 0
    gate = threading.Event()
    first_started = threading.Event()
    lock = threading.Lock()

    def _make_task(label: str, wait_gate: bool = False) -> Callable[[threading.Event], str]:
        def _run(_cancel: threading.Event) -> str:
            nonlocal active, max_active
            with lock:
                active += 1
                max_active = max(max_active, active)
                started.append(label)
            if wait_gate:
                first_started.set()
                assert gate.wait(timeout=5.0)
            time.sleep(0.01)
            with lock:
                active -= 1
            return f"done:{label}"

        return _run

    try:
        sub1 = queue.submit("proj-a", "preview_frame", _make_task("first", wait_gate=True))
        assert first_started.wait(timeout=5.0)
        sub2 = queue.submit("proj-b", "preview_clip", _make_task("second"))
        sub3 = queue.submit("proj-c", "preview_frame", _make_task("third"))

        assert sub2.snapshot.status == "queued"
        assert sub2.snapshot.queue_position == 1
        assert sub2.snapshot.ahead_count == 1
        assert sub3.snapshot.status == "queued"
        assert sub3.snapshot.queue_position == 2
        assert sub3.snapshot.ahead_count == 2

        gate.set()
        snap1 = queue.wait_for_result(sub1.task_id, timeout_sec=5.0)
        snap2 = queue.wait_for_result(sub2.task_id, timeout_sec=5.0)
        snap3 = queue.wait_for_result(sub3.task_id, timeout_sec=5.0)

        assert [snap1.result, snap2.result, snap3.result] == [
            "done:first",
            "done:second",
            "done:third",
        ]
        assert started == ["first", "second", "third"]
        assert max_active == 1
    finally:
        gate.set()
        queue.shutdown()


def test_gpu_queue_coalesces_identical_in_flight_dedupe_keys() -> None:
    queue = SharedGpuQueue()
    gate = threading.Event()
    running = threading.Event()
    calls = 0
    released: list[str] = []

    def _run(_cancel: threading.Event) -> str:
        nonlocal calls
        calls += 1
        running.set()
        assert gate.wait(timeout=5.0)
        return "shared-artifact"

    try:
        sub1 = queue.submit(
            "proj-a",
            "preview_frame",
            _run,
            dedupe_key=("proj-a", "frame", "k1"),
            on_release=lambda: released.append("t1"),
        )
        assert running.wait(timeout=5.0)
        sub2 = queue.submit(
            "proj-a",
            "preview_frame",
            _run,
            dedupe_key=("proj-a", "frame", "k1"),
            on_release=lambda: released.append("should-not-run"),
        )
        assert sub1.coalesced is False
        assert sub2.coalesced is True
        assert sub2.task_id == sub1.task_id
        assert sub2.caller_id != sub1.caller_id

        gate.set()
        snap = queue.wait_for_result(sub2.task_id, timeout_sec=5.0)
        assert snap.status == "completed"
        assert snap.result == "shared-artifact"
        assert calls == 1
        assert released == ["t1"]
    finally:
        gate.set()
        queue.shutdown()


def test_gpu_queue_cancel_queued_task_does_not_affect_running_or_other_queued() -> None:
    queue = SharedGpuQueue()
    gate = threading.Event()
    first_running = threading.Event()
    ran: list[str] = []
    released: list[str] = []

    def _blocker(_cancel: threading.Event) -> str:
        ran.append("first")
        first_running.set()
        assert gate.wait(timeout=5.0)
        return "r1"

    def _other(label: str) -> Callable[[threading.Event], str]:
        def _run(_cancel: threading.Event) -> str:
            ran.append(label)
            return f"r:{label}"

        return _run

    try:
        s1 = queue.submit("proj-a", "preview_frame", _blocker)
        assert first_running.wait(timeout=5.0)
        s2 = queue.submit(
            "proj-b",
            "preview_clip",
            _other("second"),
            on_release=lambda: released.append("second"),
        )
        s3 = queue.submit("proj-c", "preview_frame", _other("third"))

        cancelled = queue.cancel_task(s2.task_id)
        assert cancelled is not None
        assert cancelled.status == "cancelled"
        assert cancelled.queue_position is None
        assert cancelled.ahead_count == 0
        assert released == ["second"]

        snap3_before = queue.get_snapshot(s3.task_id)
        assert snap3_before is not None
        assert snap3_before.queue_position == 1
        assert snap3_before.ahead_count == 1

        gate.set()
        assert queue.wait_for_result(s1.task_id, timeout_sec=5.0).result == "r1"
        assert queue.wait_for_result(s3.task_id, timeout_sec=5.0).result == "r:third"
        assert ran == ["first", "third"]
    finally:
        gate.set()
        queue.shutdown()


def test_gpu_queue_wait_timeout_cancels_unshared_queued_task() -> None:
    queue = SharedGpuQueue()
    gate = threading.Event()
    blocker_running = threading.Event()
    released: list[str] = []

    def _blocker(_cancel: threading.Event) -> str:
        blocker_running.set()
        assert gate.wait(timeout=5.0)
        return "done-blocker"

    try:
        s_block = queue.submit("proj-a", "preview_frame", _blocker)
        assert blocker_running.wait(timeout=5.0)

        s_unshared = queue.submit(
            "proj-b",
            "preview_frame",
            lambda _cancel: "unshared",
            on_release=lambda: released.append("unshared"),
        )
        with pytest.raises(GpuQueueTimeoutError):
            queue.wait_with_queue_timeout(
                s_unshared.task_id, s_unshared.caller_id, queue_timeout_sec=0.05
            )
        unshared_snap = queue.get_snapshot(s_unshared.task_id)
        assert unshared_snap is not None
        assert unshared_snap.status == "cancelled"
        assert released == ["unshared"]

        gate.set()
        assert queue.wait_for_result(s_block.task_id, timeout_sec=5.0).status == "completed"
    finally:
        gate.set()
        queue.shutdown()


def test_gpu_queue_wait_timeout_preserves_shared_queued_task() -> None:
    queue = SharedGpuQueue()
    gate = threading.Event()
    blocker_running = threading.Event()
    ran: list[str] = []

    def _blocker(_cancel: threading.Event) -> str:
        blocker_running.set()
        assert gate.wait(timeout=5.0)
        return "done-blocker"

    def _run_shared(_cancel: threading.Event) -> str:
        ran.append("shared")
        return "shared-ok"

    try:
        s_block = queue.submit("proj-a", "preview_frame", _blocker)
        assert blocker_running.wait(timeout=5.0)

        s_shared_1 = queue.submit(
            "proj-c",
            "preview_clip",
            _run_shared,
            dedupe_key=("proj-c", "clip", "shared-k"),
        )
        s_shared_2 = queue.submit(
            "proj-c",
            "preview_clip",
            _run_shared,
            dedupe_key=("proj-c", "clip", "shared-k"),
        )
        assert s_shared_2.coalesced is True
        with pytest.raises(GpuQueueTimeoutError):
            queue.wait_with_queue_timeout(
                s_shared_2.task_id, s_shared_2.caller_id, queue_timeout_sec=0.05
            )
        shared_snap = queue.get_snapshot(s_shared_1.task_id)
        assert shared_snap is not None
        assert shared_snap.status == "queued"

        gate.set()
        assert queue.wait_for_result(s_block.task_id, timeout_sec=5.0).status == "completed"
        final_shared = queue.wait_for_result(s_shared_1.task_id, timeout_sec=5.0)
        assert final_shared.status == "completed"
        assert final_shared.result == "shared-ok"
        assert ran == ["shared"]
    finally:
        gate.set()
        queue.shutdown()


def test_gpu_queue_wait_timeout_does_not_cancel_already_started_task() -> None:
    queue = SharedGpuQueue()

    def _slow_running(_cancel: threading.Event) -> str:
        time.sleep(0.12)
        return "finished-after-start"

    try:
        sub = queue.submit("proj-a", "preview_frame", _slow_running)
        snap = queue.wait_with_queue_timeout(sub.task_id, sub.caller_id, queue_timeout_sec=0.05)
        assert snap.status == "completed"
        assert snap.result == "finished-after-start"
    finally:
        queue.shutdown()


def test_gpu_queue_release_callback_exception_does_not_strand_following_jobs() -> None:
    queue = SharedGpuQueue()

    def _boom() -> None:
        raise RuntimeError("callback failed")

    try:
        first = queue.submit("proj-a", "preview_frame", lambda _c: "first", on_release=_boom)
        snap1 = queue.wait_for_result(first.task_id, timeout_sec=5.0)
        assert snap1.status == "completed" and snap1.result == "first"
        second = queue.submit("proj-b", "preview_frame", lambda _c: "second")
        snap2 = queue.wait_for_result(second.task_id, timeout_sec=5.0)
        assert snap2.status == "completed" and snap2.result == "second"
    finally:
        queue.shutdown()


def test_gpu_queue_cancel_release_callback_exception_still_returns_cancelled() -> None:
    queue = SharedGpuQueue()
    running = threading.Event()
    gate = threading.Event()

    def _blocker(_cancel: threading.Event) -> str:
        running.set()
        assert gate.wait(timeout=5.0)
        return "done"

    def _boom() -> None:
        raise RuntimeError("release failed")

    try:
        blocker = queue.submit("proj-a", "preview_frame", _blocker)
        assert running.wait(timeout=5.0)
        queued = queue.submit("proj-b", "preview_clip", lambda _c: "x", on_release=_boom)
        cancelled = queue.cancel_task(queued.task_id)
        assert cancelled is not None and cancelled.status == "cancelled"
        gate.set()
        assert queue.wait_for_result(blocker.task_id, timeout_sec=5.0).status == "completed"
    finally:
        gate.set()
        queue.shutdown()
