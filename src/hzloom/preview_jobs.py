"""Asynchronous preview job orchestration on top of the shared single-GPU FIFO queue."""

from __future__ import annotations

import inspect
import os
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from hzloom.cache_cleanup import DEFAULT_PREVIEW_RETENTION_DAYS, cleanup_expired_previews
from hzloom.gpu_queue import (
    DEFAULT_SYNC_QUEUE_TIMEOUT_SEC as DEFAULT_SYNC_QUEUE_TIMEOUT_SEC,
)
from hzloom.gpu_queue import GpuTaskKind, GpuTaskSnapshot, SharedGpuQueue
from hzloom.preview_cache import PreviewKind
from hzloom.preview_models import (
    ClipPreviewRequest,
    FramePreviewRequest,
    PreviewArtifactResponse,
    PreviewJobCancelledError,
    PreviewJobListResponse,
    PreviewJobNotFoundError,
    PreviewJobResponse,
    PreviewRenderError,
    PreviewRunner,
    PreviewSceneSource,
)
from hzloom.preview_planning import (
    PreparedPreviewPlan,
    prepare_clip_plan,
    prepare_frame_plan,
    verify_pinned_inputs,
)
from hzloom.process_control import DEFAULT_STALL_TIMEOUT_SEC, ProcessCancelledError
from hzloom.project_models import SongProject, utc_now
from hzloom.project_store_contract import ProjectStore
from hzloom.published_artifacts import record_published_preview, staged_preview_path


@dataclass
class _PreviewJobMeta:
    job_id: str
    project_id: str
    kind: PreviewKind
    cache_key: str
    force: bool
    source_edit_version: int
    scene_source: PreviewSceneSource
    use_custom_scene: bool
    width: int
    height: int
    fps: int | None
    frame_time_sec: float | None
    start_sec: float | None
    duration_sec: float | None
    created_at: datetime
    cached_artifact: PreviewArtifactResponse | None = None


class PreviewJobService:
    """Queues, coalesces, tracks, and cancels TruePreview jobs on SharedGpuQueue."""

    def __init__(
        self,
        store: ProjectStore,
        *,
        runner: PreviewRunner,
        gpu_queue: SharedGpuQueue | None = None,
        now_fn: Callable[[], datetime] | None = None,
        retention_days: int = DEFAULT_PREVIEW_RETENTION_DAYS,
        sync_queue_timeout_sec: float = DEFAULT_SYNC_QUEUE_TIMEOUT_SEC,
        stall_timeout_sec: float = DEFAULT_STALL_TIMEOUT_SEC,
    ) -> None:
        self._store = store
        self._runner = runner
        self._now_fn: Callable[[], datetime] = now_fn or utc_now
        self._queue = gpu_queue or SharedGpuQueue(now_fn=self._now_fn)
        self._retention_days = retention_days
        self._sync_queue_timeout_sec = sync_queue_timeout_sec
        self._stall_timeout_sec = stall_timeout_sec
        self._meta_lock = threading.RLock()
        self._meta_by_id: dict[str, _PreviewJobMeta] = {}

    @property
    def gpu_queue(self) -> SharedGpuQueue:
        return self._queue

    def _is_cache_hit(self, plan: PreparedPreviewPlan) -> bool:
        if plan.force or not plan.output_path.is_file():
            return False
        return any(rec.filename == plan.filename for rec in plan.inputs.project.published_previews)

    def _publish_preview_record(self, plan: PreparedPreviewPlan, *, mark_ready: bool) -> None:
        now = self._now_fn()

        def _apply(latest: SongProject) -> SongProject:
            is_current_version = latest.edit_version == plan.source_edit_version
            updated = record_published_preview(
                latest,
                kind=plan.kind,
                cache_key=plan.cache_key,
                filename=plan.filename,
                now=now,
                update_current=is_current_version,
            )
            if not mark_ready or not is_current_version:
                return updated
            return updated.model_copy(
                update={
                    "status": updated.status if updated.status == "rendered" else "preview_ready",
                    "steps": updated.steps.model_copy(update={"preview": "completed"}),
                }
            )

        self._store.update(plan.project_id, _apply, bump_edit_version=False)
        if mark_ready:
            cleanup_expired_previews(
                self._store, plan.project_id, now=now, retention_days=self._retention_days
            )

    def _build_artifact(
        self, plan: PreparedPreviewPlan, *, cache_hit: bool, elapsed_sec: float
    ) -> PreviewArtifactResponse:
        return PreviewArtifactResponse(
            kind=plan.kind,
            cache_key=plan.cache_key,
            cache_hit=cache_hit,
            filename=plan.filename,
            url=plan.url,
            width=plan.width,
            height=plan.height,
            fps=plan.fps,
            frame_time_sec=plan.frame_time_sec,
            start_sec=plan.start_sec,
            duration_sec=plan.duration_sec,
            scene_source=plan.scene_source,
            elapsed_sec=elapsed_sec,
            created_at=self._now_fn(),
        )

    def _process_started_callback(
        self, plan: PreparedPreviewPlan, job_id: str
    ) -> Callable[[int], Callable[[], None] | None]:
        def _on_started(pid: int) -> Callable[[], None] | None:
            handle = self._store.register_tracked_process(
                plan.project_id,
                pid=pid,
                kind="preview_process",
                holder=f"局部真渲染预览子进程 {job_id} (PID {pid})",
            )
            return handle.release

        return _on_started

    @staticmethod
    def _filter_runner_kwargs(
        method: Callable[..., object], kwargs: dict[str, object]
    ) -> dict[str, object]:
        params = inspect.signature(method).parameters
        if any(param.kind is inspect.Parameter.VAR_KEYWORD for param in params.values()):
            return kwargs
        return {key: value for key, value in kwargs.items() if key in params}

    def _invoke_runner(
        self,
        plan: PreparedPreviewPlan,
        staged_path: Path,
        *,
        cancel_event: threading.Event,
        job_id: str,
    ) -> None:
        cover = None if plan.use_custom_scene else plan.inputs.cover_path
        background = None if plan.use_custom_scene else plan.inputs.background_path
        common: dict[str, object] = {
            "project_id": plan.project_id,
            "template_id": plan.effective_template_id,
            "components": plan.effective_components,
            "audio_path": plan.inputs.audio_path,
            "audio_features_path": plan.inputs.features_path,
            "cover_path": cover,
            "background_path": background,
            "width": plan.width,
            "height": plan.height,
            "custom_scene_blend": plan.custom_scene_blend,
            "cancel_event": cancel_event,
            "stall_timeout_sec": self._stall_timeout_sec,
            "on_process_started": self._process_started_callback(plan, job_id),
        }
        if plan.kind == "frame":
            assert plan.frame_time_sec is not None
            frame_kwargs = {
                **common,
                "output_png": staged_path,
                "frame_time_sec": plan.frame_time_sec,
            }
            filtered = self._filter_runner_kwargs(self._runner.render_frame, frame_kwargs)
            cast(Any, self._runner).render_frame(**filtered)
            return
        assert plan.start_sec is not None and plan.duration_sec is not None
        assert plan.fps is not None
        clip_kwargs = {
            **common,
            "output_mp4": staged_path,
            "start_sec": plan.start_sec,
            "duration_sec": plan.duration_sec,
            "fps": plan.fps,
        }
        filtered = self._filter_runner_kwargs(self._runner.render_clip, clip_kwargs)
        cast(Any, self._runner).render_clip(**filtered)

    def _render_plan(
        self, plan: PreparedPreviewPlan, job_id: str, cancel_event: threading.Event
    ) -> PreviewArtifactResponse | None:
        verify_pinned_inputs(plan)
        if cancel_event.is_set():
            return None
        t0 = time.perf_counter()
        staged_path = staged_preview_path(plan.output_path)
        try:
            plan.output_path.parent.mkdir(parents=True, exist_ok=True)
            self._invoke_runner(plan, staged_path, cancel_event=cancel_event, job_id=job_id)
            if not self._queue.begin_commit(job_id):
                staged_path.unlink(missing_ok=True)
                return None
            os.replace(staged_path, plan.output_path)
        except (PreviewRenderError, ProcessCancelledError):
            staged_path.unlink(missing_ok=True)
            raise
        except Exception as exc:
            staged_path.unlink(missing_ok=True)
            label = "Single-frame preview" if plan.kind == "frame" else "Clip preview"
            raise PreviewRenderError(f"{label} render failed: {exc}") from exc
        elapsed = round(time.perf_counter() - t0, 3)
        self._publish_preview_record(plan, mark_ready=True)
        return self._build_artifact(plan, cache_hit=False, elapsed_sec=elapsed)

    def _meta_to_response(
        self,
        meta: _PreviewJobMeta,
        snap: GpuTaskSnapshot | None,
        *,
        coalesced: bool = False,
    ) -> PreviewJobResponse:
        shared: dict[str, object] = {
            "job_id": meta.job_id,
            "project_id": meta.project_id,
            "kind": meta.kind,
            "cache_key": meta.cache_key,
            "force": meta.force,
            "source_edit_version": meta.source_edit_version,
            "scene_source": meta.scene_source,
            "use_custom_scene": meta.use_custom_scene,
            "frame_time_sec": meta.frame_time_sec,
            "start_sec": meta.start_sec,
            "duration_sec": meta.duration_sec,
            "width": meta.width,
            "height": meta.height,
            "fps": meta.fps,
        }
        if meta.cached_artifact is not None:
            return PreviewJobResponse.model_validate(
                {
                    **shared,
                    "status": "completed",
                    "queue_position": None,
                    "ahead_count": 0,
                    "cache_hit": True,
                    "coalesced": False,
                    "artifact": meta.cached_artifact,
                    "created_at": meta.created_at,
                    "started_at": meta.created_at,
                    "finished_at": meta.created_at,
                }
            )
        assert snap is not None
        artifact = snap.result if isinstance(snap.result, PreviewArtifactResponse) else None
        return PreviewJobResponse.model_validate(
            {
                **shared,
                "status": snap.status,
                "queue_position": snap.queue_position,
                "ahead_count": snap.ahead_count,
                "cache_hit": False,
                "coalesced": coalesced,
                "artifact": artifact,
                "error": str(snap.error) if snap.error is not None else None,
                "created_at": snap.created_at,
                "started_at": snap.started_at,
                "finished_at": snap.finished_at,
            }
        )

    def _build_meta(
        self,
        plan: PreparedPreviewPlan,
        job_id: str,
        *,
        cached_artifact: PreviewArtifactResponse | None = None,
    ) -> _PreviewJobMeta:
        return _PreviewJobMeta(
            job_id=job_id,
            project_id=plan.project_id,
            kind=plan.kind,
            cache_key=plan.cache_key,
            force=plan.force,
            source_edit_version=plan.source_edit_version,
            scene_source=plan.scene_source,
            use_custom_scene=plan.use_custom_scene,
            width=plan.width,
            height=plan.height,
            fps=plan.fps,
            frame_time_sec=plan.frame_time_sec,
            start_sec=plan.start_sec,
            duration_sec=plan.duration_sec,
            created_at=self._now_fn(),
            cached_artifact=cached_artifact,
        )

    def _submit_cache_hit(self, plan: PreparedPreviewPlan) -> tuple[PreviewJobResponse, None]:
        try:
            self._publish_preview_record(plan, mark_ready=False)
            artifact = self._build_artifact(plan, cache_hit=True, elapsed_sec=0.0)
        finally:
            plan.release()
        job_id = f"pj_{secrets.token_hex(6)}"
        meta = self._build_meta(plan, job_id, cached_artifact=artifact)
        with self._meta_lock:
            self._meta_by_id[job_id] = meta
        return self._meta_to_response(meta, None), None

    def _submit_plan(self, plan: PreparedPreviewPlan) -> tuple[PreviewJobResponse, str | None]:
        if self._is_cache_hit(plan):
            return self._submit_cache_hit(plan)
        job_id = f"pj_{secrets.token_hex(6)}"
        gpu_kind: GpuTaskKind = "preview_frame" if plan.kind == "frame" else "preview_clip"
        dedupe_key: tuple[object, ...] = (plan.project_id, plan.kind, plan.cache_key)
        meta = self._build_meta(plan, job_id)
        plan.status_box.append(lambda: self._queue.get_snapshot(job_id))
        with self._meta_lock:
            self._meta_by_id[job_id] = meta
        try:
            submission = self._queue.submit(
                plan.project_id,
                gpu_kind,
                lambda cancel_event: self._render_plan(plan, job_id, cancel_event),
                dedupe_key=dedupe_key,
                on_release=plan.release,
                task_id=job_id,
            )
        except Exception:
            with self._meta_lock:
                self._meta_by_id.pop(job_id, None)
            plan.release()
            raise
        if submission.coalesced:
            with self._meta_lock:
                self._meta_by_id.pop(job_id, None)
                existing_meta = self._meta_by_id.get(submission.task_id) or meta
            plan.release()
            return self._meta_to_response(existing_meta, submission.snapshot, coalesced=True), (
                submission.caller_id
            )
        return self._meta_to_response(meta, submission.snapshot, coalesced=False), (
            submission.caller_id
        )

    def submit_frame_job(
        self, project_id: str, req: FramePreviewRequest | None = None
    ) -> tuple[PreviewJobResponse, str | None]:
        plan = prepare_frame_plan(self._store, project_id, req)
        return self._submit_plan(plan)

    def submit_clip_job(
        self, project_id: str, req: ClipPreviewRequest | None = None
    ) -> tuple[PreviewJobResponse, str | None]:
        plan = prepare_clip_plan(self._store, project_id, req)
        return self._submit_plan(plan)

    def get_job(self, project_id: str, job_id: str) -> PreviewJobResponse:
        with self._meta_lock:
            meta = self._meta_by_id.get(job_id)
        if meta is None or meta.project_id != project_id:
            raise PreviewJobNotFoundError(f"Preview job not found: {job_id}")
        snap = None if meta.cached_artifact is not None else self._queue.get_snapshot(job_id)
        return self._meta_to_response(meta, snap)

    def list_jobs(self, project_id: str, *, active_only: bool = False) -> PreviewJobListResponse:
        self._store.get(project_id)
        with self._meta_lock:
            metas = [m for m in self._meta_by_id.values() if m.project_id == project_id]
        items: list[PreviewJobResponse] = []
        for meta in metas:
            snap = (
                None if meta.cached_artifact is not None else self._queue.get_snapshot(meta.job_id)
            )
            resp = self._meta_to_response(meta, snap)
            if active_only and resp.status in ("completed", "failed", "cancelled"):
                continue
            items.append(resp)
        items.sort(key=lambda item: item.created_at, reverse=True)
        return PreviewJobListResponse(items=items)

    def cancel_job(self, project_id: str, job_id: str) -> PreviewJobResponse:
        with self._meta_lock:
            meta = self._meta_by_id.get(job_id)
        if meta is None or meta.project_id != project_id:
            raise PreviewJobNotFoundError(f"Preview job not found: {job_id}")
        if meta.cached_artifact is not None:
            return self._meta_to_response(meta, None)
        snap = self._queue.cancel_task(job_id)
        if snap is None:
            raise PreviewJobNotFoundError(f"Preview job not found: {job_id}")
        return self._meta_to_response(meta, snap)

    def _wait_sync_submission(
        self, resp: PreviewJobResponse, caller_id: str | None
    ) -> PreviewArtifactResponse:
        if resp.artifact is not None and caller_id is None:
            return resp.artifact
        assert caller_id is not None
        snap = self._queue.wait_with_queue_timeout(
            resp.job_id,
            caller_id,
            queue_timeout_sec=self._sync_queue_timeout_sec,
        )
        if snap.status == "completed" and isinstance(snap.result, PreviewArtifactResponse):
            return snap.result
        if snap.status == "cancelled":
            raise PreviewJobCancelledError("预览任务已取消")
        if isinstance(snap.error, PreviewRenderError):
            raise snap.error
        raise PreviewRenderError(str(snap.error or "Preview render failed"))

    def render_frame_sync(
        self, project_id: str, req: FramePreviewRequest | None = None
    ) -> PreviewArtifactResponse:
        resp, caller_id = self.submit_frame_job(project_id, req)
        return self._wait_sync_submission(resp, caller_id)

    def render_clip_sync(
        self, project_id: str, req: ClipPreviewRequest | None = None
    ) -> PreviewArtifactResponse:
        resp, caller_id = self.submit_clip_job(project_id, req)
        return self._wait_sync_submission(resp, caller_id)
