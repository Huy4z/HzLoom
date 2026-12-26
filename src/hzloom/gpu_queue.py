"""Shared single-GPU FIFO task queue for previews, full exports, and scene assembly."""

from __future__ import annotations

import logging
import secrets
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from hzloom.project_models import utc_now

GpuTaskKind = Literal[
    "preview_frame",
    "preview_clip",
    "full_render",
    "encode_only",
    "scene_assembly",
]
GpuTaskStatus = Literal["queued", "running", "cancelling", "completed", "failed", "cancelled"]
TerminalTaskStatuses = frozenset({"completed", "failed", "cancelled"})
DEFAULT_SYNC_QUEUE_TIMEOUT_SEC = 30.0
logger = logging.getLogger(__name__)


class GpuQueueTimeoutError(TimeoutError):
    """Raised when a caller's queue wait exceeds its configured timeout before start."""

    def __init__(
        self,
        task_id: str,
        timeout_sec: float,
        *,
        task_kind: GpuTaskKind | None = None,
    ) -> None:
        self.task_id = task_id
        self.timeout_sec = timeout_sec
        self.task_kind = task_kind
        if task_kind == "scene_assembly":
            msg = (
                f"场景装配排队等待超过 {timeout_sec:g} 秒，已撤回本次同步等待；"
                "当前显卡队列繁忙，请稍后重试。"
            )
        else:
            msg = (
                f"预览排队等待超过 {timeout_sec:g} 秒，已撤回本次同步等待；"
                "当前显卡队列繁忙，请稍后重试或使用异步预览接口。"
            )
        super().__init__(msg)


@dataclass(frozen=True)
class GpuTaskSnapshot:
    """Point-in-time read-only view of a GPU queue task."""

    task_id: str
    project_id: str
    kind: GpuTaskKind
    status: GpuTaskStatus
    queue_position: int | None
    ahead_count: int
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    coalesced_count: int
    result: Any = None
    error: Exception | None = None
    cancel_requested: bool = False


@dataclass(frozen=True)
class GpuSubmission:
    """Handle returned when submitting or coalescing onto a SharedGpuQueue task."""

    task_id: str
    caller_id: str
    coalesced: bool
    snapshot: GpuTaskSnapshot


@dataclass
class _GpuTaskEntry:
    task_id: str
    project_id: str
    kind: GpuTaskKind
    run_fn: Callable[[threading.Event], Any]
    dedupe_key: tuple[object, ...] | None
    on_release: Callable[[], None] | None
    created_at: datetime = field(default_factory=utc_now)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    status: GpuTaskStatus = "queued"
    callers: set[str] = field(default_factory=set)
    cancel_event: threading.Event = field(default_factory=threading.Event)
    result: Any = None
    error: Exception | None = None
    committing: bool = False
    released: bool = False


class SharedGpuQueue:
    """Single-worker FIFO executor guaranteeing at most one active GPU task at a time."""

    def __init__(self, *, now_fn: Callable[[], datetime] | None = None) -> None:
        self._now_fn: Callable[[], datetime] = now_fn or utc_now
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._queue: deque[_GpuTaskEntry] = deque()
        self._tasks: dict[str, _GpuTaskEntry] = {}
        self._dedupe_index: dict[tuple[object, ...], str] = {}
        self._running_task_id: str | None = None
        self._stopped = False
        self._worker = threading.Thread(
            target=self._worker_loop,
            name="hzloom-shared-gpu-queue",
            daemon=True,
        )
        self._worker.start()

    def _snapshot_locked(self, entry: _GpuTaskEntry) -> GpuTaskSnapshot:
        queue_pos: int | None = None
        ahead = 0
        if entry.status == "queued":
            for idx, queued in enumerate(self._queue):
                if queued.task_id == entry.task_id:
                    queue_pos = idx + 1
                    ahead = idx + (1 if self._running_task_id is not None else 0)
                    break
        return GpuTaskSnapshot(
            task_id=entry.task_id,
            project_id=entry.project_id,
            kind=entry.kind,
            status=entry.status,
            queue_position=queue_pos,
            ahead_count=ahead,
            created_at=entry.created_at,
            started_at=entry.started_at,
            finished_at=entry.finished_at,
            coalesced_count=len(entry.callers),
            result=entry.result,
            error=entry.error,
            cancel_requested=entry.cancel_event.is_set(),
        )

    def _claim_release_locked(self, entry: _GpuTaskEntry) -> Callable[[], None] | None:
        if entry.released:
            return None
        entry.released = True
        callback = entry.on_release
        entry.on_release = None
        return callback

    def _detach_dedupe_locked(self, entry: _GpuTaskEntry) -> None:
        if (
            entry.dedupe_key is not None
            and self._dedupe_index.get(entry.dedupe_key) == entry.task_id
        ):
            self._dedupe_index.pop(entry.dedupe_key, None)

    def _cancel_queued_entry_locked(self, entry: _GpuTaskEntry) -> Callable[[], None] | None:
        try:
            self._queue.remove(entry)
        except ValueError:
            pass
        entry.status = "cancelled"
        entry.cancel_event.set()
        entry.finished_at = self._now_fn()
        self._detach_dedupe_locked(entry)
        callback = self._claim_release_locked(entry)
        self._cond.notify_all()
        return callback

    def try_coalesce(self, dedupe_key: tuple[object, ...]) -> GpuSubmission | None:
        """Join an existing queued/running task matching dedupe_key without creating a new one."""
        caller_id = secrets.token_hex(6)
        with self._cond:
            if self._stopped:
                raise RuntimeError("SharedGpuQueue has been shut down")
            existing_id = self._dedupe_index.get(dedupe_key)
            existing = self._tasks.get(existing_id) if existing_id else None
            if existing is None or existing.status not in ("queued", "running"):
                return None
            existing.callers.add(caller_id)
            return GpuSubmission(
                task_id=existing.task_id,
                caller_id=caller_id,
                coalesced=True,
                snapshot=self._snapshot_locked(existing),
            )

    def submit(
        self,
        project_id: str,
        kind: GpuTaskKind,
        run_fn: Callable[[threading.Event], Any],
        *,
        dedupe_key: tuple[object, ...] | None = None,
        on_release: Callable[[], None] | None = None,
        task_id: str | None = None,
    ) -> GpuSubmission:
        """Enqueue a GPU task in FIFO order or coalesce onto an identical active task."""
        caller_id = secrets.token_hex(6)
        with self._cond:
            if self._stopped:
                raise RuntimeError("SharedGpuQueue has been shut down")
            if dedupe_key is not None:
                existing_id = self._dedupe_index.get(dedupe_key)
                existing = self._tasks.get(existing_id) if existing_id else None
                if existing is not None and existing.status in ("queued", "running"):
                    existing.callers.add(caller_id)
                    return GpuSubmission(
                        task_id=existing.task_id,
                        caller_id=caller_id,
                        coalesced=True,
                        snapshot=self._snapshot_locked(existing),
                    )
            resolved_id = task_id or f"gpu_{secrets.token_hex(6)}"
            entry = _GpuTaskEntry(
                task_id=resolved_id,
                project_id=project_id,
                kind=kind,
                run_fn=run_fn,
                dedupe_key=dedupe_key,
                on_release=on_release,
                created_at=self._now_fn(),
                callers={caller_id},
            )
            self._tasks[resolved_id] = entry
            self._queue.append(entry)
            if dedupe_key is not None:
                self._dedupe_index[dedupe_key] = resolved_id
            snap = self._snapshot_locked(entry)
            self._cond.notify_all()
            return GpuSubmission(
                task_id=resolved_id,
                caller_id=caller_id,
                coalesced=False,
                snapshot=snap,
            )

    def get_snapshot(self, task_id: str) -> GpuTaskSnapshot | None:
        with self._cond:
            entry = self._tasks.get(task_id)
            return self._snapshot_locked(entry) if entry is not None else None

    def list_project_tasks(
        self, project_id: str, *, active_only: bool = False
    ) -> list[GpuTaskSnapshot]:
        with self._cond:
            snaps = [
                self._snapshot_locked(entry)
                for entry in self._tasks.values()
                if entry.project_id == project_id
                and (not active_only or entry.status not in TerminalTaskStatuses)
            ]
        snaps.sort(key=lambda item: item.created_at, reverse=True)
        return snaps

    def cancel_task(self, task_id: str) -> GpuTaskSnapshot | None:
        """Cancel a queued task immediately or mark a running task as cancelling."""
        release_cb: Callable[[], None] | None = None
        with self._cond:
            entry = self._tasks.get(task_id)
            if entry is None:
                return None
            if entry.status == "queued":
                release_cb = self._cancel_queued_entry_locked(entry)
            elif entry.status == "running" and not entry.committing:
                entry.cancel_event.set()
                entry.status = "cancelling"
                self._detach_dedupe_locked(entry)
                self._cond.notify_all()
            snap = self._snapshot_locked(entry)
        if release_cb is not None:
            self._invoke_release_safely(release_cb)
        return snap

    def begin_commit(self, task_id: str) -> bool:
        """Atomically claim publication right for a running task unless already cancelled."""
        with self._cond:
            entry = self._tasks.get(task_id)
            if entry is None or entry.cancel_event.is_set() or entry.status != "running":
                return False
            entry.committing = True
            return True

    def wait_for_result(self, task_id: str, *, timeout_sec: float | None = None) -> GpuTaskSnapshot:
        """Wait until task_id reaches a terminal status."""
        deadline = (time.monotonic() + timeout_sec) if timeout_sec is not None else None
        with self._cond:
            entry = self._tasks.get(task_id)
            if entry is None:
                raise KeyError(f"Unknown GPU task: {task_id}")
            while entry.status not in TerminalTaskStatuses:
                remaining = (deadline - time.monotonic()) if deadline is not None else None
                if remaining is not None and remaining <= 0:
                    raise TimeoutError(f"Timed out waiting for GPU task {task_id}")
                self._cond.wait(timeout=remaining)
            return self._snapshot_locked(entry)

    def wait_with_queue_timeout(
        self,
        task_id: str,
        caller_id: str,
        *,
        queue_timeout_sec: float,
    ) -> GpuTaskSnapshot:
        """Wait for a task; if still queued past queue_timeout_sec, withdraw only caller_id."""
        deadline = time.monotonic() + max(0.0, queue_timeout_sec)
        release_cb: Callable[[], None] | None = None
        timed_out = False
        task_kind: GpuTaskKind | None = None
        with self._cond:
            entry = self._tasks.get(task_id)
            if entry is None:
                raise KeyError(f"Unknown GPU task: {task_id}")
            task_kind = entry.kind
            while entry.status == "queued":
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    entry.callers.discard(caller_id)
                    if not entry.callers:
                        release_cb = self._cancel_queued_entry_locked(entry)
                    timed_out = True
                    break
                self._cond.wait(timeout=remaining)
            if not timed_out:
                while entry.status not in TerminalTaskStatuses:
                    self._cond.wait()
                return self._snapshot_locked(entry)
        if release_cb is not None:
            self._invoke_release_safely(release_cb)
        raise GpuQueueTimeoutError(task_id, queue_timeout_sec, task_kind=task_kind)

    def _pop_next_locked(self) -> _GpuTaskEntry | None:
        while not self._stopped and not self._queue:
            self._cond.wait()
        if self._stopped and not self._queue:
            return None
        entry = self._queue.popleft()
        entry.status = "running"
        entry.started_at = self._now_fn()
        self._running_task_id = entry.task_id
        self._cond.notify_all()
        return entry

    def _complete_entry(self, entry: _GpuTaskEntry, result: Any, error: Exception | None) -> None:
        with self._cond:
            entry.committing = True
            if entry.cancel_event.is_set():
                final_status: GpuTaskStatus = "cancelled"
                final_result: Any = None
                final_error: Exception | None = None
            elif error is not None:
                final_status = "failed"
                final_result = None
                final_error = error
            else:
                final_status = "completed"
                final_result = result
                final_error = None
            self._detach_dedupe_locked(entry)
            release_cb = self._claim_release_locked(entry)
        if release_cb is not None:
            self._invoke_release_safely(release_cb)
        with self._cond:
            self._running_task_id = None
            entry.finished_at = self._now_fn()
            entry.status = final_status
            entry.result = final_result
            entry.error = final_error
            self._cond.notify_all()

    @staticmethod
    def _invoke_release_safely(callback: Callable[[], None]) -> None:
        try:
            callback()
        except Exception:
            logger.exception("GPU queue release callback failed")

    def _worker_loop(self) -> None:
        while True:
            with self._cond:
                entry = self._pop_next_locked()
            if entry is None:
                return
            result: Any = None
            error: Exception | None = None
            try:
                result = entry.run_fn(entry.cancel_event)
            except Exception as exc:
                error = exc
            try:
                self._complete_entry(entry, result, error)
            except Exception:
                logger.exception("GPU queue failed to complete task %s", entry.task_id)

    def shutdown(self, *, wait: bool = False) -> None:
        """Stop accepting new tasks, cancel remaining queued tasks, and stop the worker."""
        callbacks: list[Callable[[], None]] = []
        with self._cond:
            self._stopped = True
            while self._queue:
                entry = self._queue.popleft()
                entry.status = "cancelled"
                entry.cancel_event.set()
                entry.finished_at = self._now_fn()
                self._detach_dedupe_locked(entry)
                cb = self._claim_release_locked(entry)
                if cb is not None:
                    callbacks.append(cb)
            self._cond.notify_all()
        for cb in callbacks:
            self._invoke_release_safely(cb)
        if wait and self._worker.is_alive():
            self._worker.join(timeout=5.0)
