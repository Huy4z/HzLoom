"""Phased full-render execution on SharedGpuQueue with stall watchdog and verified publishing."""

from __future__ import annotations

import inspect
import os
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from hzloom.asset_leases import FileLeaseHandle
from hzloom.gpu_queue import SharedGpuQueue
from hzloom.output_verification import OutputVerificationResult, OutputVerifier
from hzloom.process_control import (
    DEFAULT_STALL_TIMEOUT_SEC,
    DEFAULT_TERMINATE_GRACE_SEC,
    ProcessCancelledError,
    ProcessStallTimeoutError,
)
from hzloom.project_models import RenderPresetId, RenderState
from hzloom.project_occupancy import OccupancyHandle
from hzloom.project_store import ProjectStore
from hzloom.published_artifacts import staged_output_path
from hzloom.render_artifacts import cleanup_partial_frames
from hzloom.render_manifest import purge_invalid_and_partial_frames, update_manifest_status
from hzloom.render_speedup_policy import LEGACY_EXECUTION_MODE, RenderExecutionMode
from hzloom.render_state_store import update_render_project
from hzloom.scene_source import (
    PinnedInputChangedError,
    SceneSource,
    collect_pinned_input_hashes,
    verify_pinned_input_hashes,
)
from hzloom.visual_components import VisualComponents

if TYPE_CHECKING:
    from hzloom.render_service import FullRenderRunner


@dataclass(frozen=True)
class RenderExecutionConfig:
    """Configurable timeouts and polling cadence for monitored render execution."""

    stall_timeout_sec: float = DEFAULT_STALL_TIMEOUT_SEC
    terminate_grace_sec: float = DEFAULT_TERMINATE_GRACE_SEC
    watchdog_poll_sec: float = 0.04


@dataclass
class RenderJobPlan:
    """Pinned inputs, runtime events, and handles for a single queued render job."""

    project_id: str
    job_id: str
    template_id: str
    components: VisualComponents
    audio_path: Path
    features_path: Path
    cover_path: Path | None
    bg_path: Path | None
    frames_dir: Path
    render_fingerprint: str
    output_mp4: Path
    output_relpath: str
    output_filename: str
    initial_state: RenderState
    duration_sec: float
    resume: bool
    encode_only: bool
    custom_scene_blend: Path | None
    lease: FileLeaseHandle
    occupancy: OccupancyHandle
    png_compression: int = 15
    execution_mode: RenderExecutionMode = LEGACY_EXECUTION_MODE
    scene_source: SceneSource = "workbench"
    bound_assets_dir: Path | None = None
    pinned_input_hashes: dict[str, str] = field(default_factory=dict)
    stop_event: threading.Event = field(default_factory=threading.Event)
    stall_event: threading.Event = field(default_factory=threading.Event)
    started_execution: threading.Event = field(default_factory=threading.Event)


@dataclass
class _ExecutionTracker:
    plan: RenderJobPlan
    store: ProjectStore
    lock: threading.Lock
    gpu_queue: SharedGpuQueue
    config: RenderExecutionConfig
    now_fn: Callable[[], datetime]
    state: RenderState
    exec_start_mono: float
    last_progress_mono: float
    on_terminal_locked: Callable[[], None] | None = None
    committing: bool = False
    _progress_lock: threading.Lock = field(default_factory=threading.Lock)

    def touch_progress(self) -> datetime:
        now = self.now_fn()
        with self._progress_lock:
            self.last_progress_mono = time.monotonic()
        return now

    def elapsed_exec_sec(self) -> float:
        return round(max(0.0, time.monotonic() - self.exec_start_mono), 3)

    def stalled_seconds(self) -> float:
        with self._progress_lock:
            return time.monotonic() - self.last_progress_mono

    def persist_state(
        self,
        *,
        updates: dict[str, object],
        render_step: Literal["pending", "running", "completed", "failed"] | None = None,
        project_status: Literal["rendered"] | None = None,
        log_level: Literal["info", "warning", "error"] | None = None,
        log_message: str | None = None,
        published_output: tuple[str, RenderPresetId, str] | None = None,
        preserve_cancelling: bool = True,
        terminal: bool = False,
    ) -> None:
        self.state = self.state.model_copy(update=updates)
        update_render_project(
            self.store,
            self.lock,
            self.plan.project_id,
            expected_job_id=self.plan.job_id,
            render_state=self.state,
            render_step=render_step,
            project_status=project_status,
            log_level=log_level,
            log_message=log_message,
            published_output=published_output,
            preserve_cancelling=preserve_cancelling,
            after_locked=self.on_terminal_locked if terminal else None,
        )

    def register_subprocess(self, pid: int) -> Callable[[], None] | None:
        handle = self.store.register_tracked_process(
            self.plan.project_id,
            pid=pid,
            kind="render_process",
            holder=f"全片渲染子进程 {self.plan.job_id} (PID {pid})",
        )
        return handle.release


@contextmanager
def _watchdog_scope(
    tracker: _ExecutionTracker, queue_cancel_event: threading.Event
) -> Iterator[None]:
    done_event = threading.Event()

    def _watch() -> None:
        stall_limit = tracker.config.stall_timeout_sec
        while not done_event.wait(timeout=tracker.config.watchdog_poll_sec):
            if queue_cancel_event.is_set():
                tracker.plan.stop_event.set()
                continue
            if tracker.committing or tracker.plan.stall_event.is_set():
                continue
            if stall_limit > 0 and tracker.stalled_seconds() >= stall_limit:
                tracker.plan.stall_event.set()
                tracker.plan.stop_event.set()
                msg = f"超过 {stall_limit:g} 秒无实质进展，正在强制停止子进程..."
                tracker.persist_state(
                    updates={
                        "phase": "cancelling",
                        "cancel_requested_at": tracker.now_fn(),
                        "stage_message": msg,
                    },
                    preserve_cancelling=False,
                )
                return

    thread = threading.Thread(
        target=_watch, name=f"hzloom-render-watch-{tracker.plan.job_id}", daemon=True
    )
    thread.start()
    try:
        yield
    finally:
        done_event.set()
        thread.join(timeout=2.0)


def _check_aborted(tracker: _ExecutionTracker, queue_cancel_event: threading.Event) -> None:
    if tracker.plan.stall_event.is_set():
        raise ProcessStallTimeoutError(
            f"任务超过 {tracker.config.stall_timeout_sec:g} 秒无实质进展，已强制停止"
        )
    if queue_cancel_event.is_set() or tracker.plan.stop_event.is_set():
        raise ProcessCancelledError("Render cancelled by user")


def _make_frame_progress_handler(tracker: _ExecutionTracker) -> Callable[[int, int, int], None]:
    last_saved = [-1]

    def _on_progress(completed: int, total: int, skipped: int) -> None:
        prog_now = tracker.touch_progress()
        pct = round((completed / max(1, total)) * 85.0, 1)
        msg = f"渲染帧序列 {completed}/{total}" + (
            f"（断点续渲已跳过 {skipped} 帧）" if skipped > 0 else ""
        )
        updates: dict[str, object] = {
            "status": "rendering_frames",
            "phase": "rendering_frames",
            "total_frames": total,
            "completed_frames": completed,
            "skipped_frames": skipped,
            "resumed": skipped > 0,
            "progress_pct": pct,
            "last_progress_at": prog_now,
            "execution_elapsed_sec": tracker.elapsed_exec_sec(),
            "stage_message": msg,
        }
        tracker.state = tracker.state.model_copy(update=updates)
        if completed == total or completed - last_saved[0] >= max(1, total // 30):
            last_saved[0] = completed
            tracker.persist_state(updates=updates)
            tracker.touch_progress()

    return _on_progress


def _run_frame_phase(
    tracker: _ExecutionTracker,
    runner: FullRenderRunner,
    queue_cancel_event: threading.Event,
) -> None:
    plan = tracker.plan
    now = tracker.touch_progress()
    tracker.persist_state(
        updates={
            "status": "rendering_frames",
            "phase": "rendering_frames",
            "last_progress_at": now,
            "execution_elapsed_sec": tracker.elapsed_exec_sec(),
            "stage_message": "正在渲染 PNG 帧序列...",
        }
    )
    completed, skipped = runner.render_frames(
        project_id=plan.project_id,
        template_id=plan.template_id,
        components=plan.components,
        audio_path=plan.audio_path,
        audio_features_path=plan.features_path,
        cover_path=plan.cover_path,
        background_path=plan.bg_path,
        frames_dir=plan.frames_dir,
        width=tracker.state.width,
        height=tracker.state.height,
        fps=tracker.state.fps,
        duration_sec=plan.duration_sec,
        resume=plan.resume,
        cancel_event=plan.stop_event,
        on_progress=_make_frame_progress_handler(tracker),
        custom_scene_blend=plan.custom_scene_blend,
    )
    _check_aborted(tracker, queue_cancel_event)
    updates: dict[str, object] = {
        "completed_frames": completed,
        "skipped_frames": skipped,
        "resumed": skipped > 0,
        "progress_pct": 85.0,
        "execution_elapsed_sec": tracker.elapsed_exec_sec(),
    }
    if skipped > 0:
        tracker.persist_state(
            updates=updates,
            log_level="info",
            log_message=f"帧序列渲染完成，断点续渲共跳过 {skipped} 帧已落盘帧",
        )
    else:
        tracker.state = tracker.state.model_copy(update=updates)


def _run_encode_stage(
    tracker: _ExecutionTracker,
    runner: FullRenderRunner,
    staged_mp4: Path,
    queue_cancel_event: threading.Event,
) -> None:
    plan = tracker.plan
    now = tracker.touch_progress()
    tracker.persist_state(
        updates={
            "status": "encoding",
            "phase": "encoding",
            "progress_pct": 90.0,
            "last_progress_at": now,
            "execution_elapsed_sec": tracker.elapsed_exec_sec(),
            "stage_message": "正在使用 FFmpeg NVENC 封装 BT.709 MP4...",
        },
        log_level="info",
        log_message="开始 FFmpeg NVENC 封装（BT.709 + 原曲 AAC 音频）",
    )
    runner.encode_mp4(
        frames_dir=plan.frames_dir,
        audio_path=plan.audio_path,
        output_mp4=staged_mp4,
        fps=tracker.state.fps,
        duration_sec=plan.duration_sec,
        cancel_event=plan.stop_event,
    )
    _check_aborted(tracker, queue_cancel_event)


def _run_encode_verify_publish(
    tracker: _ExecutionTracker,
    runner: FullRenderRunner,
    verifier: OutputVerifier,
    queue_cancel_event: threading.Event,
) -> OutputVerificationResult:
    plan = tracker.plan
    staged_mp4 = staged_output_path(plan.output_mp4, plan.job_id)
    plan.output_mp4.parent.mkdir(parents=True, exist_ok=True)
    try:
        _run_encode_stage(tracker, runner, staged_mp4, queue_cancel_event)
        verify_now = tracker.touch_progress()
        tracker.persist_state(
            updates={
                "status": "encoding",
                "phase": "verifying",
                "progress_pct": 96.0,
                "last_progress_at": verify_now,
                "execution_elapsed_sec": tracker.elapsed_exec_sec(),
                "stage_message": "正在校验成片 MP4 容器、音画流与可解码性...",
            }
        )
        verification = _verify_staged_mp4(verifier, tracker, staged_mp4)
        _check_aborted(tracker, queue_cancel_event)
        if not tracker.gpu_queue.begin_commit(plan.job_id):
            raise ProcessCancelledError("Render cancelled before publishing MP4")
        tracker.committing = True
        os.replace(staged_mp4, plan.output_mp4)
        return verification
    except Exception:
        staged_mp4.unlink(missing_ok=True)
        raise


def _verify_staged_mp4(
    verifier: OutputVerifier, tracker: _ExecutionTracker, staged_mp4: Path
) -> OutputVerificationResult:
    kwargs: dict[str, object] = {
        "mp4_path": staged_mp4,
        "expected_width": tracker.state.width,
        "expected_height": tracker.state.height,
        "expected_fps": tracker.state.fps,
        "expected_duration_sec": tracker.plan.duration_sec,
        "cancel_event": tracker.plan.stop_event,
    }
    method = verifier.verify_mp4
    params = inspect.signature(method).parameters
    if "on_process_started" in params or any(
        param.kind is inspect.Parameter.VAR_KEYWORD for param in params.values()
    ):
        kwargs["on_process_started"] = tracker.register_subprocess
    return method(**kwargs)  # type: ignore[arg-type]


def _runner_context(
    runner: FullRenderRunner, tracker: _ExecutionTracker
) -> AbstractContextManager[None]:
    ctx_factory = getattr(runner, "execution_context", None)
    if callable(ctx_factory):
        mode = tracker.plan.execution_mode
        return ctx_factory(
            **({"execution_mode": mode} if mode != LEGACY_EXECUTION_MODE else {}),
            stall_timeout_sec=tracker.config.stall_timeout_sec,
            terminate_grace_sec=tracker.config.terminate_grace_sec,
            on_process_started=tracker.register_subprocess,
            on_encode_progress=lambda _frame, _sec: tracker.touch_progress(),
            png_compression=tracker.plan.png_compression,
        )
    return nullcontext()


def _persist_completed(
    tracker: _ExecutionTracker, verification: OutputVerificationResult
) -> RenderState:
    plan = tracker.plan
    update_manifest_status(plan.frames_dir, "completed", now_fn=tracker.now_fn)
    output_url = f"/api/projects/{plan.project_id}/output/{plan.output_filename}?job={plan.job_id}"
    tracker.persist_state(
        updates={
            "status": "completed",
            "phase": "completed",
            "completed_frames": tracker.state.total_frames,
            "progress_pct": 100.0,
            "stage_message": "全片 MP4 渲染完成",
            "output_relpath": plan.output_relpath,
            "output_url": output_url,
            "verification_summary": verification.summary,
            "execution_elapsed_sec": tracker.elapsed_exec_sec(),
            "finished_at": tracker.now_fn(),
        },
        render_step="completed",
        project_status="rendered",
        log_level="info",
        log_message=f"全片 MP4 导出成功：{plan.output_relpath}（{verification.summary}）",
        published_output=(plan.job_id, tracker.state.preset, plan.output_filename),
        preserve_cancelling=False,
        terminal=True,
    )
    return tracker.state


def _persist_cancelled(tracker: _ExecutionTracker) -> RenderState:
    cleanup_partial_frames(tracker.plan.frames_dir)
    update_manifest_status(tracker.plan.frames_dir, "cancelled", now_fn=tracker.now_fn)
    tracker.persist_state(
        updates={
            "status": "cancelled",
            "phase": "cancelled",
            "queue_position": None,
            "ahead_count": 0,
            "stage_message": "渲染任务已取消（已落盘帧已保留，可断点续渲）",
            "execution_elapsed_sec": tracker.elapsed_exec_sec(),
            "finished_at": tracker.now_fn(),
        },
        render_step="pending",
        log_level="warning",
        log_message="渲染任务已取消，已完成的 PNG 帧已保留用于下次断点续渲",
        preserve_cancelling=False,
        terminal=True,
    )
    return tracker.state


def _persist_failed(
    tracker: _ExecutionTracker,
    exc: Exception,
    *,
    prefix: str,
    phase: Literal["failed", "needs_resubmit"] = "failed",
) -> None:
    cleanup_partial_frames(tracker.plan.frames_dir)
    update_manifest_status(tracker.plan.frames_dir, "failed", now_fn=tracker.now_fn)
    updates: dict[str, object] = {
        "status": "failed",
        "phase": phase,
        "queue_position": None,
        "ahead_count": 0,
        "error": str(exc),
        "stage_message": f"{prefix}：{exc}",
        "execution_elapsed_sec": tracker.elapsed_exec_sec(),
        "finished_at": tracker.now_fn(),
    }
    if phase == "needs_resubmit":
        updates["recovery_status"] = "needs_resubmit"
        updates["resume_reason"] = str(exc)
    tracker.persist_state(
        updates=updates,
        render_step="failed",
        log_level="error",
        log_message=f"全片{prefix}：{exc}",
        preserve_cancelling=False,
        terminal=True,
    )


def _verify_queued_render_inputs(plan: RenderJobPlan) -> None:
    if not plan.pinned_input_hashes:
        return
    if plan.encode_only:
        current = {
            "audio": collect_pinned_input_hashes(
                scene_source="workbench",
                audio_path=plan.audio_path,
                features_path=None,
                cover_path=None,
                background_path=None,
                custom_scene_blend=None,
                bound_assets_dir=None,
            )["audio"]
        }
        verify_pinned_input_hashes(
            {"audio": plan.pinned_input_hashes["audio"]},
            current,
            operation_label="重编码任务",
        )
        return
    current = collect_pinned_input_hashes(
        scene_source=plan.scene_source,
        audio_path=plan.audio_path,
        features_path=plan.features_path,
        cover_path=plan.cover_path,
        background_path=plan.bg_path,
        custom_scene_blend=plan.custom_scene_blend,
        bound_assets_dir=plan.bound_assets_dir,
    )
    verify_pinned_input_hashes(plan.pinned_input_hashes, current, operation_label="全片渲染任务")


def _run_preparing_and_phases(
    tracker: _ExecutionTracker,
    runner: FullRenderRunner,
    verifier: OutputVerifier,
    queue_cancel_event: threading.Event,
    exec_start: datetime,
    queue_wait_sec: float,
) -> OutputVerificationResult:
    plan = tracker.plan
    _check_aborted(tracker, queue_cancel_event)
    _verify_queued_render_inputs(plan)
    tracker.touch_progress()
    tracker.persist_state(
        updates={
            "status": "encoding" if plan.encode_only else "rendering_frames",
            "phase": "preparing",
            "queue_position": None,
            "ahead_count": 0,
            "execution_started_at": exec_start,
            "queue_wait_sec": queue_wait_sec,
            "execution_elapsed_sec": 0.0,
            "last_progress_at": exec_start,
            "stage_message": (
                "正在准备重新封装 MP4..." if plan.encode_only else "正在准备渲染场景与帧目录..."
            ),
        }
    )
    if not plan.encode_only:
        plan.frames_dir.mkdir(parents=True, exist_ok=True)
        purge_invalid_and_partial_frames(
            plan.frames_dir,
            tracker.state.total_frames,
            expected_size=(tracker.state.width, tracker.state.height),
        )
    _check_aborted(tracker, queue_cancel_event)
    with _runner_context(runner, tracker):
        if not plan.encode_only:
            _run_frame_phase(tracker, runner, queue_cancel_event)
        return _run_encode_verify_publish(tracker, runner, verifier, queue_cancel_event)


def execute_render_plan(
    *,
    plan: RenderJobPlan,
    store: ProjectStore,
    lock: threading.Lock,
    gpu_queue: SharedGpuQueue,
    runner: FullRenderRunner,
    verifier: OutputVerifier,
    config: RenderExecutionConfig,
    now_fn: Callable[[], datetime],
    queue_cancel_event: threading.Event,
    on_terminal_locked: Callable[[], None] | None = None,
) -> RenderState:
    """Execute one full-render or encode-only plan inside the SharedGpuQueue worker."""
    plan.started_execution.set()
    exec_start = now_fn()
    queued_at = plan.initial_state.queued_at or exec_start
    queue_wait_sec = round(max(0.0, (exec_start - queued_at).total_seconds()), 3)
    start_mono = time.monotonic()
    tracker = _ExecutionTracker(
        plan=plan,
        store=store,
        lock=lock,
        gpu_queue=gpu_queue,
        config=config,
        now_fn=now_fn,
        state=plan.initial_state,
        exec_start_mono=start_mono,
        last_progress_mono=start_mono,
        on_terminal_locked=on_terminal_locked,
    )
    try:
        with _watchdog_scope(tracker, queue_cancel_event):
            verification = _run_preparing_and_phases(
                tracker, runner, verifier, queue_cancel_event, exec_start, queue_wait_sec
            )
        return _persist_completed(tracker, verification)
    except PinnedInputChangedError as exc:
        _persist_failed(tracker, exc, prefix="输入已变更，请重新提交", phase="needs_resubmit")
        raise
    except ProcessStallTimeoutError as exc:
        _persist_failed(tracker, exc, prefix="渲染超时")
        raise
    except InterruptedError:
        if plan.stall_event.is_set():
            err = ProcessStallTimeoutError(
                f"任务超过 {config.stall_timeout_sec:g} 秒无实质进展，已强制停止"
            )
            _persist_failed(tracker, err, prefix="渲染超时")
            raise err from None
        return _persist_cancelled(tracker)
    except Exception as exc:
        _persist_failed(tracker, exc, prefix="渲染失败")
        raise
