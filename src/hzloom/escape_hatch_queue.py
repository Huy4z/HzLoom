"""Queued Blender scene assembly orchestration on SharedGpuQueue."""

from __future__ import annotations

import hashlib
import os
import secrets
import threading
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from hzloom.asset_leases import ResolvedProjectInputs, acquire_analyzed_project_inputs
from hzloom.gpu_queue import GpuSubmission, GpuTaskSnapshot, SharedGpuQueue
from hzloom.project_errors import AssetInUseError
from hzloom.project_models import EscapeHatchState, PipelineLogEntry, SongProject, utc_now
from hzloom.project_occupancy import OccupancyHandle
from hzloom.project_store_contract import ProjectStore

if TYPE_CHECKING:
    from hzloom.escape_hatch_service import EscapeHatchRunner

SCENE_BLEND_RELPATH = "scene.blend"
ESCAPE_HATCH_HUD_RELPATH = "escape_hatch/hud"
StatusReader = Callable[[], GpuTaskSnapshot | None]


def _sha256_or_none(path: Path | None) -> str:
    if path is None or not path.is_file():
        return "none"
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _pin_assembly_inputs(inputs: ResolvedProjectInputs) -> dict[str, str]:
    return {
        "audio": _sha256_or_none(inputs.audio_path),
        "features": _sha256_or_none(inputs.features_path),
        "cover": _sha256_or_none(inputs.cover_path),
        "background": _sha256_or_none(inputs.background_path),
    }


def _occupancy_label(status_box: list[StatusReader]) -> str:
    if not status_box:
        return "Blender 场景装配"
    snap = status_box[0]()
    if snap is None or snap.status == "queued":
        return "Blender 场景装配（排队中）"
    if snap.status == "cancelling":
        return "Blender 场景装配（正在停止）"
    return "Blender 场景装配（执行中）"


@dataclass
class _AssemblyPlan:
    project_id: str
    job_id: str
    inputs: ResolvedProjectInputs
    occupancy: OccupancyHandle
    status_box: list[StatusReader]
    preview_time_sec: float
    output_blend: Path
    hud_dir: Path
    force_reassemble: bool
    pinned_hashes: dict[str, str]
    _released: bool = field(default=False, init=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False)

    def release(self) -> None:
        with self._lock:
            if self._released:
                return
            self._released = True
        self.inputs.lease.release()
        self.occupancy.release()


def _runner_context(
    runner: EscapeHatchRunner,
    store: ProjectStore,
    plan: _AssemblyPlan,
    cancel_event: threading.Event,
) -> AbstractContextManager[None]:
    ctx_factory = getattr(runner, "execution_context", None)
    if not callable(ctx_factory):
        return nullcontext()

    def _register_pid(pid: int) -> Callable[[], None]:
        handle = store.register_tracked_process(
            plan.project_id,
            pid=pid,
            kind="scene_assembly_process",
            holder=f"Blender 场景装配子进程 {plan.job_id} (PID {pid})",
        )
        return handle.release

    return ctx_factory(cancel_event=cancel_event, on_process_started=_register_pid)


def _prepare_assembly_plan(
    store: ProjectStore,
    project_id: str,
    *,
    force_reassemble: bool,
) -> _AssemblyPlan:
    job_id = f"eh_{secrets.token_hex(6)}"
    status_box: list[StatusReader] = []
    occupancy = store.acquire_project_occupancy(
        project_id,
        kind="scene_assembly",
        holder="Blender 场景装配（排队中）",
        holder_fn=lambda: _occupancy_label(status_box),
    )
    try:
        inputs = acquire_analyzed_project_inputs(
            store,
            project_id,
            holder="Blender 场景装配",
            audio_missing_msg="请先上传音频文件后再导出 Blender 工程",
            features_missing_msg="请先完成音频特征分析后再导出 Blender 工程",
            files_missing_msg="音频或特征分析文件缺失，无法导出 Blender 工程",
            custom_scene_relpath=SCENE_BLEND_RELPATH,
        )
    except Exception:
        occupancy.release()
        raise
    project = inputs.project
    preview_time = (
        project.audio_overview.climax.start_sec + project.audio_overview.climax.duration_sec * 0.45
        if project.audio_overview is not None
        else (project.track.duration_sec or 10.0) * 0.5
    )
    return _AssemblyPlan(
        project_id=project_id,
        job_id=job_id,
        inputs=inputs,
        occupancy=occupancy,
        status_box=status_box,
        preview_time_sec=float(preview_time),
        output_blend=store.resolve_asset_path(project_id, SCENE_BLEND_RELPATH),
        hud_dir=store.resolve_asset_path(project_id, ESCAPE_HATCH_HUD_RELPATH),
        force_reassemble=force_reassemble,
        pinned_hashes=_pin_assembly_inputs(inputs),
    )


def _build_bound_exported_state(
    output_blend: Path,
    source_project: SongProject,
    *,
    now: datetime,
) -> EscapeHatchState:
    stat = output_blend.stat()
    sha = _sha256_or_none(output_blend)
    return EscapeHatchState(
        scene_blend_relpath=SCENE_BLEND_RELPATH,
        is_custom_edited=False,
        exported_sha256=sha,
        exported_mtime_ns=stat.st_mtime_ns,
        exported_size_bytes=stat.st_size,
        exported_at=now,
        last_detected_sha256=sha,
        last_detected_mtime_ns=stat.st_mtime_ns,
        last_detected_at=now,
        use_custom_scene_for_render=False,
        bound_template_id=source_project.template_id,
        bound_visual_components=source_project.visual_components.model_copy(deep=True),
    )


def _execute_assembly_plan(
    *,
    store: ProjectStore,
    runner: EscapeHatchRunner,
    gpu_queue: SharedGpuQueue,
    plan: _AssemblyPlan,
    cancel_event: threading.Event,
    guard_custom_edit: Callable[[str], None],
    now_fn: Callable[[], datetime],
) -> tuple[SongProject, Path]:
    if _pin_assembly_inputs(plan.inputs) != plan.pinned_hashes:
        raise RuntimeError("输入素材在排队期间已变更或缺失，请重新提交场景装配")
    if not plan.force_reassemble:
        guard_custom_edit(plan.project_id)
    if cancel_event.is_set():
        raise InterruptedError("场景装配任务已取消")
    staged_blend = plan.output_blend.parent / f".tmp_scene_{plan.job_id}.blend"
    try:
        with _runner_context(runner, store, plan, cancel_event):
            runner.export_scene(
                project_id=plan.project_id,
                template_id=plan.inputs.project.template_id,
                components=plan.inputs.project.visual_components,
                audio_path=plan.inputs.audio_path,
                audio_features_path=plan.inputs.features_path,
                cover_path=plan.inputs.cover_path,
                background_path=plan.inputs.background_path,
                output_blend=staged_blend,
                hud_dir=plan.hud_dir,
                preview_time_sec=plan.preview_time_sec,
            )
        if not staged_blend.is_file():
            raise RuntimeError(f"Blender export did not produce {plan.output_blend}")
        if not gpu_queue.begin_commit(plan.job_id):
            raise InterruptedError("场景装配任务已取消")
        os.replace(staged_blend, plan.output_blend)
    except Exception:
        staged_blend.unlink(missing_ok=True)
        raise
    next_eh = _build_bound_exported_state(plan.output_blend, plan.inputs.project, now=now_fn())
    action_label = "按 Web 参数重新装配" if plan.force_reassemble else "导出独立 Blender 工程"
    entry = PipelineLogEntry(
        step="escape_hatch",
        level="info",
        message=f"已完成{action_label}：{SCENE_BLEND_RELPATH}",
    )
    saved = store.update(
        plan.project_id,
        lambda latest: latest.model_copy(
            update={
                "escape_hatch": next_eh,
                "pipeline_logs": [*latest.pipeline_logs, entry][-80:],
            }
        ),
        bump_edit_version=False,
    )
    return saved, plan.output_blend


def _assembly_dedupe_key(
    project: SongProject, *, force_reassemble: bool, pinned_hashes: dict[str, str]
) -> tuple[object, ...]:
    return (
        project.project_id,
        "scene_assembly",
        force_reassemble,
        project.edit_version,
        tuple(sorted(pinned_hashes.items())),
    )


def _preview_dedupe_key(
    store: ProjectStore, project_id: str, *, force_reassemble: bool
) -> tuple[object, ...] | None:
    project = store.get(project_id)
    if not project.assets.audio_relpath or not project.audio_features_relpath:
        return None
    audio = store.resolve_asset_path(project_id, project.assets.audio_relpath)
    features = store.resolve_asset_path(project_id, project.audio_features_relpath)
    cover = (
        store.resolve_asset_path(project_id, project.assets.cover_relpath)
        if project.assets.cover_relpath
        else None
    )
    bg_rel = project.assets.effective_background_relpath
    background = store.resolve_asset_path(project_id, bg_rel) if bg_rel else None
    hashes = {
        "audio": _sha256_or_none(audio),
        "features": _sha256_or_none(features),
        "cover": _sha256_or_none(cover),
        "background": _sha256_or_none(background),
    }
    return _assembly_dedupe_key(project, force_reassemble=force_reassemble, pinned_hashes=hashes)


def _wait_assembly_submission(
    gpu_queue: SharedGpuQueue,
    submission: GpuSubmission,
    *,
    sync_queue_timeout_sec: float,
) -> tuple[SongProject, Path]:
    snap = gpu_queue.wait_with_queue_timeout(
        submission.task_id,
        submission.caller_id,
        queue_timeout_sec=sync_queue_timeout_sec,
    )
    if snap.status == "completed" and isinstance(snap.result, tuple):
        saved, blend_path = snap.result
        return saved, blend_path
    if snap.error is not None:
        raise snap.error
    raise RuntimeError("场景装配任务未完成")


def run_queued_scene_assembly(
    *,
    store: ProjectStore,
    runner: EscapeHatchRunner,
    gpu_queue: SharedGpuQueue,
    project_id: str,
    force_reassemble: bool,
    sync_queue_timeout_sec: float,
    guard_custom_edit: Callable[[str], None],
    now_fn: Callable[[], datetime] = utc_now,
) -> tuple[SongProject, Path]:
    """Queue scene assembly on SharedGpuQueue, enforce occupancy, and wait with timeout."""
    quick_key = _preview_dedupe_key(store, project_id, force_reassemble=force_reassemble)
    if quick_key is not None:
        existing = gpu_queue.try_coalesce(quick_key)
        if existing is not None:
            return _wait_assembly_submission(
                gpu_queue, existing, sync_queue_timeout_sec=sync_queue_timeout_sec
            )
    active_scene_holder = store.blocking_lease_holder(project_id, [SCENE_BLEND_RELPATH])
    if active_scene_holder is not None:
        raise AssetInUseError(
            f"scene.blend 正被「{active_scene_holder}」使用，请等待任务完成后再覆盖"
        )
    plan = _prepare_assembly_plan(store, project_id, force_reassemble=force_reassemble)
    dedupe_key = _assembly_dedupe_key(
        plan.inputs.project, force_reassemble=force_reassemble, pinned_hashes=plan.pinned_hashes
    )
    plan.status_box.append(lambda: gpu_queue.get_snapshot(plan.job_id))
    try:
        submission = gpu_queue.submit(
            project_id,
            "scene_assembly",
            lambda cancel_event: _execute_assembly_plan(
                store=store,
                runner=runner,
                gpu_queue=gpu_queue,
                plan=plan,
                cancel_event=cancel_event,
                guard_custom_edit=guard_custom_edit,
                now_fn=now_fn,
            ),
            dedupe_key=dedupe_key,
            on_release=plan.release,
            task_id=plan.job_id,
        )
    except Exception:
        plan.release()
        raise
    if submission.coalesced:
        plan.release()
    return _wait_assembly_submission(
        gpu_queue, submission, sync_queue_timeout_sec=sync_queue_timeout_sec
    )
