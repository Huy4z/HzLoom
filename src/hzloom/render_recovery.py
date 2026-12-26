"""Startup recovery reconciliation for queued and interrupted full-track render jobs."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from hzloom.project_models import (
    PipelineLogEntry,
    RenderState,
    SongProject,
    utc_now,
)
from hzloom.project_occupancy import has_live_tracked_process_kind
from hzloom.project_store_contract import ProjectStore
from hzloom.render_artifacts import cleanup_partial_frames
from hzloom.render_inspection import ResumabilityInspection, inspect_project_resumability
from hzloom.render_manifest import (
    RenderEnvironmentSignature,
    update_manifest_status,
)

_INFLIGHT_STATUSES = frozenset({"rendering_frames", "encoding"})
_INFLIGHT_PHASES = frozenset(
    {"preparing", "rendering_frames", "encoding", "verifying", "cancelling"}
)


def _project_root_dir(store: ProjectStore, project_id: str) -> Path | None:
    try:
        return store.resolve_asset_path(project_id, "project.json").parent
    except Exception:
        return None


def _cleanup_project_render_partials(project_dir: Path) -> None:
    render_root = project_dir / "render"
    if render_root.is_dir():
        for child in render_root.iterdir():
            if child.is_dir() and child.name.startswith("frames_"):
                cleanup_partial_frames(child)
    output_dir = project_dir / "output"
    if output_dir.is_dir():
        for entry in output_dir.iterdir():
            if entry.is_file() and entry.name.startswith(".tmp_"):
                entry.unlink(missing_ok=True)


def _build_interrupted_message(rs: RenderState, insp: ResumabilityInspection) -> str:
    total = rs.total_frames or (insp.valid_frames + insp.missing_frames)
    if insp.recovery_status == "encode_ready":
        return f"上次渲染中断，帧已齐全（{insp.valid_frames}/{total} 帧），可直接仅重编码 MP4"
    if insp.recovery_status == "resumable":
        return (
            f"上次渲染中断，可续渲（已有效落盘 {insp.valid_frames}/{total} 帧，"
            f"缺 {insp.missing_frames} 帧）"
        )
    reason = insp.resume_reason or "输入或帧状态无法校验"
    return f"上次渲染中断，不可直接续渲：{reason}"


def _reconcile_live_process(store: ProjectStore, project: SongProject) -> str:
    rs = project.render_state
    if rs.recovery_status == "running_external":
        return "running_external"
    next_rs = rs.model_copy(
        update={
            "recovery_status": "running_external",
            "can_resume": False,
            "can_encode_only": False,
            "resume_reason": "检测到上一次渲染子进程仍在运行，请等待其退出后再继续操作",
            "stage_message": "检测到上一次渲染子进程仍在运行，已保留进程与工程占用保护",
        }
    )
    store.update(
        project.project_id,
        lambda latest: latest.model_copy(update={"render_state": next_rs}),
        bump_edit_version=False,
    )
    return "running_external"


def _reconcile_queued_job(
    store: ProjectStore,
    project: SongProject,
    insp: ResumabilityInspection,
    now: datetime,
) -> str:
    rs = project.render_state
    reason = insp.resume_reason or "服务重启时任务仍在排队尚未开始，请重新提交"
    msg = "服务重启时该任务仍在排队，未自动重跑，请重新提交"
    next_rs = rs.model_copy(
        update={
            "status": "cancelled",
            "phase": "needs_resubmit",
            "recovery_status": "needs_resubmit",
            "queue_position": None,
            "ahead_count": 0,
            "can_resume": insp.can_resume,
            "can_encode_only": insp.can_encode_only,
            "valid_frames": insp.valid_frames,
            "missing_frames": insp.missing_frames,
            "invalid_frames": insp.invalid_frames,
            "resume_reason": reason,
            "recoverable_jobs": insp.recoverable_jobs,
            "stage_message": msg,
            "finished_at": now,
        }
    )
    entry = PipelineLogEntry(step="render", level="warning", message=msg)
    store.update(
        project.project_id,
        lambda latest: latest.model_copy(
            update={
                "render_state": next_rs,
                "steps": latest.steps.model_copy(update={"render": "pending"}),
                "pipeline_logs": [*latest.pipeline_logs, entry][-80:],
            }
        ),
        bump_edit_version=False,
    )
    return "needs_resubmit"


def _reconcile_interrupted_job(
    store: ProjectStore,
    project: SongProject,
    insp: ResumabilityInspection,
    now: datetime,
) -> str:
    rs = project.render_state
    total = rs.total_frames or (insp.valid_frames + insp.missing_frames)
    pct = round((insp.valid_frames / max(1, total)) * 85.0, 1) if total > 0 else 0.0
    msg = _build_interrupted_message(rs, insp)
    next_rs = _build_interrupted_state(rs, insp, now, pct=pct)
    entry = PipelineLogEntry(step="render", level="warning", message=msg)
    store.update(
        project.project_id,
        lambda latest: latest.model_copy(
            update={
                "render_state": next_rs,
                "steps": latest.steps.model_copy(update={"render": "pending"}),
                "pipeline_logs": [*latest.pipeline_logs, entry][-80:],
            }
        ),
        bump_edit_version=False,
    )
    return "interrupted"


def _build_interrupted_state(
    rs: RenderState, insp: ResumabilityInspection, now: datetime, *, pct: float | None = None
) -> RenderState:
    total = rs.total_frames or (insp.valid_frames + insp.missing_frames)
    computed_pct = pct if pct is not None else round((insp.valid_frames / max(1, total)) * 85.0, 1)
    return rs.model_copy(
        update={
            "status": "cancelled",
            "phase": "interrupted",
            "recovery_status": insp.recovery_status,
            "queue_position": None,
            "ahead_count": 0,
            "completed_frames": insp.valid_frames,
            "progress_pct": computed_pct if total > 0 else 0.0,
            "can_resume": insp.can_resume,
            "can_encode_only": insp.can_encode_only,
            "valid_frames": insp.valid_frames,
            "missing_frames": insp.missing_frames,
            "invalid_frames": insp.invalid_frames,
            "resume_reason": insp.resume_reason,
            "recoverable_jobs": insp.recoverable_jobs,
            "stage_message": _build_interrupted_message(rs, insp),
            "finished_at": now,
        }
    )


def _is_inflight(rs: RenderState) -> bool:
    return rs.status in _INFLIGHT_STATUSES or rs.phase in _INFLIGHT_PHASES


def reconcile_render_startup(
    store: ProjectStore,
    *,
    render_env: RenderEnvironmentSignature,
    templates_root: str | Path | None = None,
    now_fn: Callable[[], datetime] = utc_now,
) -> dict[str, str]:
    """Reconcile persisted render states against live OS processes without auto-rerunning."""
    outcomes: dict[str, str] = {}
    projects = store.list_projects(include_archived=True, limit=1000, offset=0)
    now = now_fn()
    for project in projects:
        rs = project.render_state
        is_queued = rs.status == "queued" or rs.phase == "queued"
        is_inflight = _is_inflight(rs)
        if not is_queued and not is_inflight:
            continue
        project_dir = _project_root_dir(store, project.project_id)
        if project_dir is not None and has_live_tracked_process_kind(project_dir, "render_process"):
            outcomes[project.project_id] = _reconcile_live_process(store, project)
            continue
        if project_dir is not None:
            _cleanup_project_render_partials(project_dir)
            if rs.frames_dir_relpath:
                fdir = project_dir / rs.frames_dir_relpath
                if fdir.is_dir():
                    update_manifest_status(fdir, "interrupted", now_fn=now_fn)
        insp = inspect_project_resumability(
            store, project, render_env=render_env, templates_root=templates_root
        )
        if is_queued:
            outcomes[project.project_id] = _reconcile_queued_job(store, project, insp, now)
        else:
            outcomes[project.project_id] = _reconcile_interrupted_job(store, project, insp, now)
    return outcomes


def enrich_idle_render_state(
    store: ProjectStore,
    project: SongProject,
    *,
    render_env: RenderEnvironmentSignature,
    templates_root: str | Path | None = None,
    now_fn: Callable[[], datetime] = utc_now,
) -> RenderState:
    """Attach live resumability and recoverable older jobs onto a non-active RenderState."""
    rs = project.render_state
    project_dir = _project_root_dir(store, project.project_id)
    if project_dir is not None and has_live_tracked_process_kind(project_dir, "render_process"):
        return rs.model_copy(
            update={
                "recovery_status": "running_external",
                "can_resume": False,
                "can_encode_only": False,
                "resume_reason": "检测到上一次渲染子进程仍在运行，请等待其退出后再继续操作",
            }
        )
    insp = inspect_project_resumability(
        store, project, render_env=render_env, templates_root=templates_root
    )
    if _is_inflight(rs):
        return _transition_dead_orphan(store, project, insp, now_fn())
    recovery_status = "needs_resubmit" if rs.phase == "needs_resubmit" else insp.recovery_status
    resume_reason = (
        rs.resume_reason
        if rs.phase == "needs_resubmit" and rs.resume_reason and not insp.resume_reason
        else insp.resume_reason
    )
    return rs.model_copy(
        update={
            "recovery_status": recovery_status,
            "can_resume": insp.can_resume,
            "can_encode_only": insp.can_encode_only,
            "valid_frames": insp.valid_frames,
            "missing_frames": insp.missing_frames,
            "invalid_frames": insp.invalid_frames,
            "resume_reason": resume_reason,
            "recoverable_jobs": insp.recoverable_jobs,
        }
    )


def _transition_dead_orphan(
    store: ProjectStore,
    project: SongProject,
    insp: ResumabilityInspection,
    now: datetime,
) -> RenderState:
    rs = project.render_state
    next_rs = _build_interrupted_state(rs, insp, now)
    msg = _build_interrupted_message(rs, insp)
    entry = PipelineLogEntry(step="render", level="warning", message=msg)
    project_dir = _project_root_dir(store, project.project_id)
    transitioned = False

    def _apply(latest: SongProject) -> SongProject:
        nonlocal transitioned
        current = latest.render_state
        if current.job_id != rs.job_id or not _is_inflight(current):
            return latest
        transitioned = True
        return latest.model_copy(
            update={
                "render_state": next_rs,
                "steps": latest.steps.model_copy(update={"render": "pending"}),
                "pipeline_logs": [*latest.pipeline_logs, entry][-80:],
            }
        )

    updated = store.update(project.project_id, _apply, bump_edit_version=False)
    if transitioned and project_dir is not None and rs.frames_dir_relpath:
        frames_dir = project_dir / rs.frames_dir_relpath
        if frames_dir.is_dir():
            update_manifest_status(frames_dir, "interrupted", now_fn=lambda: now)
    return updated.render_state
