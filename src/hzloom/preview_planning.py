"""Input pinning, cache-key planning, and fingerprint verification for TruePreview jobs."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from hzloom.asset_leases import ResolvedProjectInputs, acquire_analyzed_project_inputs
from hzloom.escape_hatch_service import SCENE_BLEND_RELPATH, EscapeHatchService
from hzloom.gpu_queue import GpuTaskSnapshot
from hzloom.media_assets import MediaValidationError
from hzloom.preview_cache import PreviewKind, compute_preview_cache_key, file_fingerprint
from hzloom.preview_models import ClipPreviewRequest, FramePreviewRequest, PreviewRenderError
from hzloom.project_errors import ProjectEditConflictError
from hzloom.project_models import SongProject
from hzloom.project_occupancy import OccupancyHandle
from hzloom.project_store_contract import ProjectStore

StatusReader = Callable[[], GpuTaskSnapshot | None]


@dataclass
class PreparedPreviewPlan:
    """Leased, version-pinned execution plan for a single TruePreview task."""

    project_id: str
    kind: PreviewKind
    inputs: ResolvedProjectInputs
    occupancy: OccupancyHandle
    status_box: list[StatusReader]
    cache_key: str
    filename: str
    output_path: Path
    url: str
    width: int
    height: int
    fps: int | None
    frame_time_sec: float | None
    start_sec: float | None
    duration_sec: float | None
    custom_scene_blend: Path | None
    pinned_fingerprints: dict[str, str]
    force: bool
    source_edit_version: int
    use_custom_scene: bool
    _released: bool = field(default=False, init=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False)

    def release(self) -> None:
        with self._lock:
            if self._released:
                return
            self._released = True
        self.inputs.lease.release()
        self.occupancy.release()


def occupancy_label(status_box: list[StatusReader]) -> str:
    """Return dynamic occupancy description reflecting queued vs running vs cancelling state."""
    if not status_box:
        return "局部真渲染预览"
    snap = status_box[0]()
    if snap is None or snap.status == "queued":
        return "局部真渲染预览（排队中）"
    if snap.status == "cancelling":
        return "局部真渲染预览（正在停止）"
    return "局部真渲染预览（渲染中）"


def compute_frame_time(project: SongProject, requested: float | None) -> float:
    """Clamp requested or default climax frame timestamp into the track duration."""
    duration = (
        project.audio_overview.duration_sec
        if project.audio_overview is not None
        else (project.track.duration_sec or 10.0)
    )
    default_time = (
        project.audio_overview.climax.start_sec + project.audio_overview.climax.duration_sec * 0.45
        if project.audio_overview is not None
        else duration * 0.5
    )
    raw_time = requested if requested is not None else default_time
    return round(min(max(0.0, raw_time), max(0.0, duration - 0.05)), 3)


def compute_clip_window(
    project: SongProject, start_sec: float | None, duration_sec: float
) -> tuple[float, float]:
    """Clamp requested or default climax clip start and effective duration."""
    duration = (
        project.audio_overview.duration_sec
        if project.audio_overview is not None
        else (project.track.duration_sec or 10.0)
    )
    default_start = (
        project.audio_overview.climax.start_sec if project.audio_overview is not None else 0.0
    )
    raw_start = start_sec if start_sec is not None else default_start
    clamped_start = round(min(max(0.0, raw_start), max(0.0, duration - 0.5)), 3)
    effective_dur = round(min(duration_sec, max(0.5, duration - clamped_start)), 3)
    return clamped_start, effective_dur


def collect_fingerprints(
    inputs: ResolvedProjectInputs, custom_scene_blend: Path | None
) -> dict[str, str]:
    """Snapshot file fingerprints for all inputs pinned at submission time."""
    return {
        "audio": file_fingerprint(inputs.audio_path),
        "features": file_fingerprint(inputs.features_path),
        "cover": file_fingerprint(inputs.cover_path),
        "background": file_fingerprint(inputs.background_path),
        "custom_scene_blend": file_fingerprint(custom_scene_blend),
    }


def verify_pinned_inputs(plan: PreparedPreviewPlan) -> None:
    """Ensure pinned inputs were not externally modified or removed while queued."""
    current = collect_fingerprints(plan.inputs, plan.custom_scene_blend)
    if current != plan.pinned_fingerprints:
        raise PreviewRenderError("输入文件在排队期间已变更或失效，请重新提交预览")


def _resolve_custom_scene(
    store: ProjectStore, project_id: str, use_custom_scene: bool | None
) -> tuple[SongProject, Path | None]:
    project, blend_path = EscapeHatchService(store).sync_custom_edit_state(project_id)
    if use_custom_scene is True:
        if blend_path is None or not blend_path.is_file():
            raise MediaValidationError("尚未导出 scene.blend，无法基于手改工程渲染预览")
        return project, blend_path
    if use_custom_scene is False:
        return project, None
    if (
        project.escape_hatch.is_custom_edited
        and project.escape_hatch.use_custom_scene_for_render
        and blend_path is not None
        and blend_path.is_file()
    ):
        return project, blend_path
    return project, None


def _acquire_pinned_resources(
    store: ProjectStore,
    project_id: str,
    *,
    use_custom_scene: bool | None,
    expected_edit_version: int | None,
) -> tuple[ResolvedProjectInputs, OccupancyHandle, list[StatusReader], Path | None]:
    _, custom_scene_blend = _resolve_custom_scene(store, project_id, use_custom_scene)
    status_box: list[StatusReader] = []
    occupancy = store.acquire_project_occupancy(
        project_id,
        kind="preview_job",
        holder="局部真渲染预览（排队中）",
        holder_fn=lambda: occupancy_label(status_box),
    )
    try:
        inputs = acquire_analyzed_project_inputs(
            store,
            project_id,
            holder="局部真渲染预览",
            audio_missing_msg="Upload an audio file before generating previews",
            features_missing_msg="Run audio analysis before generating previews",
            files_missing_msg="Required audio or analysis file is missing on disk",
            custom_scene_relpath=SCENE_BLEND_RELPATH if custom_scene_blend else None,
        )
    except Exception:
        occupancy.release()
        raise
    if expected_edit_version is not None and inputs.project.edit_version != expected_edit_version:
        inputs.lease.release()
        occupancy.release()
        raise ProjectEditConflictError(expected_edit_version, inputs.project)
    return inputs, occupancy, status_box, custom_scene_blend


def prepare_frame_plan(
    store: ProjectStore, project_id: str, req: FramePreviewRequest | None
) -> PreparedPreviewPlan:
    """Acquire occupancy + file leases and build a pinned single-frame preview plan."""
    request = req or FramePreviewRequest()
    inputs, occupancy, status_box, custom_scene = _acquire_pinned_resources(
        store,
        project_id,
        use_custom_scene=request.use_custom_scene,
        expected_edit_version=request.expected_edit_version,
    )
    try:
        frame_time = compute_frame_time(inputs.project, request.frame_time_sec)
        cache_key = compute_preview_cache_key(
            kind="frame",
            project=inputs.project,
            audio_path=inputs.audio_path,
            cover_path=inputs.cover_path,
            background_path=inputs.background_path,
            params={
                "frame_time_sec": frame_time,
                "width": request.width,
                "height": request.height,
                "custom_scene_blend": file_fingerprint(custom_scene),
            },
        )
        filename = f"frame_{cache_key}.png"
        output_path = store.resolve_asset_path(project_id, f"previews/{filename}")
        return PreparedPreviewPlan(
            project_id=project_id,
            kind="frame",
            inputs=inputs,
            occupancy=occupancy,
            status_box=status_box,
            cache_key=cache_key,
            filename=filename,
            output_path=output_path,
            url=f"/api/projects/{project_id}/previews/{filename}",
            width=request.width,
            height=request.height,
            fps=None,
            frame_time_sec=frame_time,
            start_sec=None,
            duration_sec=None,
            custom_scene_blend=custom_scene,
            pinned_fingerprints=collect_fingerprints(inputs, custom_scene),
            force=request.force,
            source_edit_version=inputs.project.edit_version,
            use_custom_scene=custom_scene is not None,
        )
    except Exception:
        inputs.lease.release()
        occupancy.release()
        raise


def prepare_clip_plan(
    store: ProjectStore, project_id: str, req: ClipPreviewRequest | None
) -> PreparedPreviewPlan:
    """Acquire occupancy + file leases and build a pinned clip preview plan."""
    request = req or ClipPreviewRequest()
    inputs, occupancy, status_box, custom_scene = _acquire_pinned_resources(
        store,
        project_id,
        use_custom_scene=request.use_custom_scene,
        expected_edit_version=request.expected_edit_version,
    )
    try:
        start_sec, effective_dur = compute_clip_window(
            inputs.project, request.start_sec, request.duration_sec
        )
        cache_key = compute_preview_cache_key(
            kind="clip",
            project=inputs.project,
            audio_path=inputs.audio_path,
            cover_path=inputs.cover_path,
            background_path=inputs.background_path,
            params={
                "start_sec": start_sec,
                "duration_sec": effective_dur,
                "width": request.width,
                "height": request.height,
                "fps": request.fps,
                "custom_scene_blend": file_fingerprint(custom_scene),
            },
        )
        filename = f"clip_{cache_key}.mp4"
        output_path = store.resolve_asset_path(project_id, f"previews/{filename}")
        return PreparedPreviewPlan(
            project_id=project_id,
            kind="clip",
            inputs=inputs,
            occupancy=occupancy,
            status_box=status_box,
            cache_key=cache_key,
            filename=filename,
            output_path=output_path,
            url=f"/api/projects/{project_id}/previews/{filename}",
            width=request.width,
            height=request.height,
            fps=request.fps,
            frame_time_sec=None,
            start_sec=start_sec,
            duration_sec=effective_dur,
            custom_scene_blend=custom_scene,
            pinned_fingerprints=collect_fingerprints(inputs, custom_scene),
            force=request.force,
            source_edit_version=inputs.project.edit_version,
            use_custom_scene=custom_scene is not None,
        )
    except Exception:
        inputs.lease.release()
        occupancy.release()
        raise
