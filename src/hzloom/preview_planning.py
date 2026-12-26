"""Input pinning, cache-key planning, and fingerprint verification for TruePreview jobs."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from hzloom.asset_leases import ResolvedProjectInputs, acquire_analyzed_project_inputs
from hzloom.gpu_queue import GpuTaskSnapshot
from hzloom.preview_cache import PreviewKind, compute_preview_cache_key
from hzloom.preview_models import ClipPreviewRequest, FramePreviewRequest, PreviewRenderError
from hzloom.project_errors import ProjectEditConflictError
from hzloom.project_models import SongProject
from hzloom.project_occupancy import OccupancyHandle
from hzloom.project_store_contract import ProjectStore
from hzloom.scene_source import (
    PinnedInputChangedError,
    ResolvedSceneBinding,
    SceneSource,
    collect_pinned_input_hashes,
    custom_scene_relpath_for_binding,
    hash_directory_contents,
    resolve_project_scene_binding,
    sha256_file_or_none,
    verify_pinned_input_hashes,
)
from hzloom.visual_components import VisualComponents

StatusReader = Callable[[], GpuTaskSnapshot | None]


def acquire_preview_occupancy(
    store: ProjectStore,
    project_id: str,
    *,
    holder: str,
    holder_fn: Callable[[], str],
) -> OccupancyHandle:
    """Acquire preview occupancy while excluding concurrent cache cleanup."""
    guarded = getattr(store, "acquire_guarded_project_occupancy", None)
    if callable(guarded):
        result: OccupancyHandle = guarded(
            project_id,
            kind="preview_job",
            holder=holder,
            holder_fn=holder_fn,
            blocking_kinds=("cache_cleanup",),
        )
        return result
    return store.acquire_project_occupancy(
        project_id, kind="preview_job", holder=holder, holder_fn=holder_fn
    )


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
    scene_source: SceneSource
    use_custom_scene: bool
    effective_template_id: str
    effective_components: VisualComponents
    bound_assets_dir: Path | None = None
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
    inputs: ResolvedProjectInputs,
    binding: ResolvedSceneBinding,
) -> dict[str, str]:
    """Snapshot content hashes for all inputs pinned at submission time."""
    return collect_pinned_input_hashes(
        scene_source=binding.scene_source,
        audio_path=inputs.audio_path,
        features_path=inputs.features_path,
        cover_path=inputs.cover_path,
        background_path=inputs.background_path,
        custom_scene_blend=binding.custom_scene_blend,
        bound_assets_dir=binding.bound_assets_dir,
    )


def verify_pinned_inputs(plan: PreparedPreviewPlan) -> None:
    """Ensure pinned inputs were not externally modified or removed while queued."""
    current = collect_pinned_input_hashes(
        scene_source=plan.scene_source,
        audio_path=plan.inputs.audio_path,
        features_path=plan.inputs.features_path,
        cover_path=plan.inputs.cover_path,
        background_path=plan.inputs.background_path,
        custom_scene_blend=plan.custom_scene_blend,
        bound_assets_dir=plan.bound_assets_dir,
    )
    try:
        verify_pinned_input_hashes(plan.pinned_fingerprints, current, operation_label="预览")
    except PinnedInputChangedError as exc:
        raise PreviewRenderError(str(exc)) from exc


def _acquire_pinned_resources(
    store: ProjectStore,
    project_id: str,
    *,
    scene_source: SceneSource | None,
    use_custom_scene: bool | None,
    expected_edit_version: int | None,
) -> tuple[ResolvedProjectInputs, OccupancyHandle, list[StatusReader], ResolvedSceneBinding]:
    _, binding = resolve_project_scene_binding(
        store,
        project_id,
        scene_source=scene_source,
        use_custom_scene=use_custom_scene,
        missing_scene_msg="尚未导出 scene.blend，无法基于手改工程渲染预览",
    )
    status_box: list[StatusReader] = []
    occupancy = acquire_preview_occupancy(
        store,
        project_id,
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
            custom_scene_relpath=custom_scene_relpath_for_binding(binding),
        )
    except Exception:
        occupancy.release()
        raise
    if expected_edit_version is not None and inputs.project.edit_version != expected_edit_version:
        inputs.lease.release()
        occupancy.release()
        raise ProjectEditConflictError(expected_edit_version, inputs.project)
    return inputs, occupancy, status_box, binding


def _assemble_preview_plan(
    store: ProjectStore,
    *,
    project_id: str,
    kind: PreviewKind,
    inputs: ResolvedProjectInputs,
    occupancy: OccupancyHandle,
    status_box: list[StatusReader],
    binding: ResolvedSceneBinding,
    params: dict[str, object],
    width: int,
    height: int,
    fps: int | None,
    frame_time_sec: float | None,
    start_sec: float | None,
    duration_sec: float | None,
    force: bool,
) -> PreparedPreviewPlan:
    cache_key = compute_preview_cache_key(
        kind=kind,
        project=inputs.project,
        audio_path=inputs.audio_path,
        cover_path=inputs.cover_path,
        background_path=inputs.background_path,
        scene_source=binding.scene_source,
        effective_template_id=binding.template_id,
        effective_components=binding.components,
        features_path=inputs.features_path,
        bound_assets_sha256=hash_directory_contents(binding.bound_assets_dir),
        params={**params, "custom_scene_blend": sha256_file_or_none(binding.custom_scene_blend)},
    )
    ext = "png" if kind == "frame" else "mp4"
    filename = f"{kind}_{cache_key}.{ext}"
    return PreparedPreviewPlan(
        project_id=project_id,
        kind=kind,
        inputs=inputs,
        occupancy=occupancy,
        status_box=status_box,
        cache_key=cache_key,
        filename=filename,
        output_path=store.resolve_asset_path(project_id, f"previews/{filename}"),
        url=f"/api/projects/{project_id}/previews/{filename}",
        width=width,
        height=height,
        fps=fps,
        frame_time_sec=frame_time_sec,
        start_sec=start_sec,
        duration_sec=duration_sec,
        custom_scene_blend=binding.custom_scene_blend,
        pinned_fingerprints=collect_fingerprints(inputs, binding),
        force=force,
        source_edit_version=inputs.project.edit_version,
        scene_source=binding.scene_source,
        use_custom_scene=binding.use_custom_scene,
        effective_template_id=binding.template_id,
        effective_components=binding.components,
        bound_assets_dir=binding.bound_assets_dir,
    )


def prepare_frame_plan(
    store: ProjectStore, project_id: str, req: FramePreviewRequest | None
) -> PreparedPreviewPlan:
    """Acquire occupancy + file leases and build a pinned single-frame preview plan."""
    request = req or FramePreviewRequest()
    inputs, occupancy, status_box, binding = _acquire_pinned_resources(
        store,
        project_id,
        scene_source=request.scene_source,
        use_custom_scene=request.use_custom_scene,
        expected_edit_version=request.expected_edit_version,
    )
    try:
        frame_time = compute_frame_time(inputs.project, request.frame_time_sec)
        return _assemble_preview_plan(
            store,
            project_id=project_id,
            kind="frame",
            inputs=inputs,
            occupancy=occupancy,
            status_box=status_box,
            binding=binding,
            params={"frame_time_sec": frame_time, "width": request.width, "height": request.height},
            width=request.width,
            height=request.height,
            fps=None,
            frame_time_sec=frame_time,
            start_sec=None,
            duration_sec=None,
            force=request.force,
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
    inputs, occupancy, status_box, binding = _acquire_pinned_resources(
        store,
        project_id,
        scene_source=request.scene_source,
        use_custom_scene=request.use_custom_scene,
        expected_edit_version=request.expected_edit_version,
    )
    try:
        start_sec, effective_dur = compute_clip_window(
            inputs.project, request.start_sec, request.duration_sec
        )
        return _assemble_preview_plan(
            store,
            project_id=project_id,
            kind="clip",
            inputs=inputs,
            occupancy=occupancy,
            status_box=status_box,
            binding=binding,
            params={
                "start_sec": start_sec,
                "duration_sec": effective_dur,
                "width": request.width,
                "height": request.height,
                "fps": request.fps,
            },
            width=request.width,
            height=request.height,
            fps=request.fps,
            frame_time_sec=None,
            start_sec=start_sec,
            duration_sec=effective_dur,
            force=request.force,
        )
    except Exception:
        inputs.lease.release()
        occupancy.release()
        raise
