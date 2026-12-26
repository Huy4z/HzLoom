"""Project-store state updates and live queue-status enrichment for full-track renders."""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import datetime
from typing import Literal

from hzloom.gpu_queue import GpuTaskSnapshot
from hzloom.project_models import (
    PipelineLogEntry,
    RenderPresetId,
    RenderState,
    SongProject,
    utc_now,
)
from hzloom.project_store import ProjectStore
from hzloom.published_artifacts import record_published_output


def _merge_render_state(
    latest: RenderState, next_state: RenderState, *, preserve_cancelling: bool
) -> RenderState:
    if (
        preserve_cancelling
        and latest.phase == "cancelling"
        and next_state.status not in {"completed", "cancelled", "failed"}
    ):
        return next_state.model_copy(
            update={
                "phase": "cancelling",
                "cancel_requested_at": latest.cancel_requested_at,
                "stage_message": latest.stage_message,
            }
        )
    return next_state


def update_render_project(
    store: ProjectStore,
    lock: threading.Lock,
    project_id: str,
    *,
    expected_job_id: str | None = None,
    render_state: RenderState | None = None,
    render_step: Literal["pending", "running", "completed", "failed"] | None = None,
    project_status: Literal["rendered"] | None = None,
    log_level: Literal["info", "warning", "error"] | None = None,
    log_message: str | None = None,
    published_output: tuple[str, RenderPresetId, str] | None = None,
    preserve_cancelling: bool = False,
    after_locked: Callable[[], None] | None = None,
) -> SongProject:
    """Atomically apply background render status/logs without bumping edit_version."""

    def _apply(latest: SongProject) -> SongProject:
        if expected_job_id is not None and latest.render_state.job_id != expected_job_id:
            return latest
        base = (
            record_published_output(
                latest,
                job_id=published_output[0],
                preset=published_output[1],
                filename=published_output[2],
            )
            if published_output is not None
            else latest
        )
        updates: dict[str, object] = {}
        if render_state is not None:
            updates["render_state"] = _merge_render_state(
                latest.render_state, render_state, preserve_cancelling=preserve_cancelling
            )
        if render_step is not None:
            updates["steps"] = base.steps.model_copy(update={"render": render_step})
        if project_status is not None:
            updates["status"] = project_status
        if log_message is not None:
            entry = PipelineLogEntry(
                step="render", level=log_level or "info", message=log_message[:950]
            )
            updates["pipeline_logs"] = [*base.pipeline_logs, entry][-80:]
        return base.model_copy(update=updates)

    with lock:
        try:
            return store.update(project_id, _apply, bump_edit_version=False)
        finally:
            if after_locked is not None:
                after_locked()


def enrich_render_state_with_queue(
    state: RenderState,
    snap: GpuTaskSnapshot | None,
    *,
    now_fn: Callable[[], datetime] = utc_now,
) -> RenderState:
    """Overlay live SharedGpuQueue position and split queue/execution durations onto RenderState."""
    if snap is None or state.job_id is None or snap.task_id != state.job_id:
        return state
    now = now_fn()
    updates: dict[str, object] = {}
    if snap.status == "queued" and state.status == "queued":
        updates["queue_position"] = snap.queue_position
        updates["ahead_count"] = snap.ahead_count
        queued_at = state.queued_at or snap.created_at
        updates["queue_wait_sec"] = round(max(0.0, (now - queued_at).total_seconds()), 3)
        updates["execution_elapsed_sec"] = 0.0
    elif snap.status in {"running", "cancelling"}:
        updates["queue_position"] = None
        updates["ahead_count"] = 0
        if state.execution_started_at is not None:
            updates["execution_elapsed_sec"] = round(
                max(0.0, (now - state.execution_started_at).total_seconds()), 3
            )
    return state.model_copy(update=updates) if updates else state
