"""Full-track MP4 render service routed through SharedGpuQueue with real cancellation."""

from __future__ import annotations

import secrets
import shutil
import tempfile
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal, Protocol

from pydantic import BaseModel, Field

from hzloom.asset_leases import ResolvedProjectInputs, acquire_analyzed_project_inputs
from hzloom.escape_hatch_service import SCENE_BLEND_RELPATH, EscapeHatchService
from hzloom.ffmpeg_encoder import encode_frames_nvenc
from hzloom.gpu_queue import GpuTaskKind, SharedGpuQueue
from hzloom.hud import CyberHudAssets
from hzloom.media_assets import MediaValidationError
from hzloom.models import AudioFeatures, PreviewRenderConfig
from hzloom.output_verification import (
    BasicContainerOutputVerifier,
    FfprobeOutputVerifier,
    OutputVerifier,
)
from hzloom.overlay import build_overlay_assets
from hzloom.process_control import DEFAULT_STALL_TIMEOUT_SEC, DEFAULT_TERMINATE_GRACE_SEC
from hzloom.project_models import (
    PipelineLogEntry,
    ProjectDetailResponse,
    ProjectPipelineSteps,
    RenderPresetId,
    RenderState,
    SongProject,
    utc_now,
)
from hzloom.project_occupancy import OccupancyHandle
from hzloom.project_store import ProjectStore
from hzloom.published_artifacts import open_published_output
from hzloom.render_artifacts import (
    RENDER_PRESETS as RENDER_PRESETS,
)
from hzloom.render_artifacts import (
    compute_render_fingerprint as compute_render_fingerprint,
)
from hzloom.render_artifacts import (
    is_valid_png_frame as is_valid_png_frame,
)
from hzloom.render_artifacts import (
    validate_encode_only_frames,
)
from hzloom.render_queue_runner import (
    RenderExecutionConfig,
    RenderJobPlan,
    execute_render_plan,
)
from hzloom.render_state_store import (
    enrich_render_state_with_queue,
    update_render_project,
)
from hzloom.renderer import load_template_pack, render_frame_sequence
from hzloom.visual_components import VisualComponents

RerunStepName = Literal["analyze", "ai_kickstart", "preview", "render", "encode"]


class RenderConflictError(RuntimeError):
    """Raised when a full-track render job is already active for the project."""


class FullRenderRequest(BaseModel):
    """Payload to start or resume a full-track MP4 render."""

    preset: RenderPresetId = "1080p60"
    width: int | None = Field(default=None, ge=320, le=3840)
    height: int | None = Field(default=None, ge=180, le=2160)
    fps: int | None = Field(default=None, ge=15, le=120)
    resume: bool = True
    encode_only: bool = False
    use_custom_scene: bool | None = None


class RenderJobResponse(BaseModel):
    """Live render progress, pipeline step states, and structured logs."""

    project_id: str
    render_state: RenderState
    steps: ProjectPipelineSteps
    pipeline_logs: list[PipelineLogEntry] = Field(default_factory=list)


class StepRerunRequest(BaseModel):
    """Optional parameters when rerunning a specific pipeline step."""

    preset: RenderPresetId = "1080p60"
    width: int | None = Field(default=None, ge=320, le=3840)
    height: int | None = Field(default=None, ge=180, le=2160)
    fps: int | None = Field(default=None, ge=15, le=120)
    resume: bool = True


class StepRerunResponse(BaseModel):
    """Outcome of a single-step rerun request."""

    step: RerunStepName
    status: str
    message: str
    render_job: RenderJobResponse | None = None
    project: ProjectDetailResponse | None = None


class FullRenderRunner(Protocol):
    """External boundary for full-track frame rendering and NVENC MP4 encoding."""

    def render_frames(
        self,
        *,
        project_id: str,
        template_id: str,
        components: VisualComponents,
        audio_path: Path,
        audio_features_path: Path,
        cover_path: Path | None,
        background_path: Path | None,
        frames_dir: Path,
        width: int,
        height: int,
        fps: int,
        duration_sec: float,
        resume: bool,
        cancel_event: threading.Event,
        on_progress: Callable[[int, int, int], None],
        custom_scene_blend: Path | None = None,
    ) -> tuple[int, int]: ...

    def encode_mp4(
        self,
        *,
        frames_dir: Path,
        audio_path: Path,
        output_mp4: Path,
        fps: int,
        duration_sec: float,
        cancel_event: threading.Event,
    ) -> None: ...


@dataclass(frozen=True)
class _RunnerExecHooks:
    stall_timeout_sec: float = DEFAULT_STALL_TIMEOUT_SEC
    terminate_grace_sec: float = DEFAULT_TERMINATE_GRACE_SEC
    on_process_started: Callable[[int], Callable[[], None] | None] | None = None
    on_encode_progress: Callable[[int, float], None] | None = None


class BlenderFullRenderRunner:
    """Real Ubuntu Blender 5.x RTX 4060 EEVEE + FFmpeg NVENC full-track runner."""

    def __init__(self) -> None:
        self._tls = threading.local()

    @contextmanager
    def execution_context(
        self,
        *,
        stall_timeout_sec: float = DEFAULT_STALL_TIMEOUT_SEC,
        terminate_grace_sec: float = DEFAULT_TERMINATE_GRACE_SEC,
        on_process_started: Callable[[int], Callable[[], None] | None] | None = None,
        on_encode_progress: Callable[[int, float], None] | None = None,
    ) -> Iterator[None]:
        prev = getattr(self._tls, "hooks", None)
        self._tls.hooks = _RunnerExecHooks(
            stall_timeout_sec=stall_timeout_sec,
            terminate_grace_sec=terminate_grace_sec,
            on_process_started=on_process_started,
            on_encode_progress=on_encode_progress,
        )
        try:
            yield
        finally:
            self._tls.hooks = prev

    def _current_hooks(self) -> _RunnerExecHooks:
        hooks = getattr(self._tls, "hooks", None)
        return hooks if isinstance(hooks, _RunnerExecHooks) else _RunnerExecHooks()

    def _prepare_overlay(
        self,
        *,
        work_dir: Path,
        template_id: str,
        audio_features_path: Path,
        cfg: PreviewRenderConfig,
        components: VisualComponents,
    ) -> tuple[AudioFeatures, CyberHudAssets]:
        pack = load_template_pack(template_id)
        features = AudioFeatures.model_validate_json(
            audio_features_path.read_text(encoding="utf-8")
        )
        hud_assets = build_overlay_assets(
            output_dir=work_dir / "hud",
            metadata=features.metadata,
            bpm=features.bpm,
            config=cfg,
            components=components,
            layout=pack.manifest.layout,
            custom_fonts=pack.resolved_fonts,
            custom_vectors=pack.resolved_vectors,
        )
        return features, hud_assets

    def render_frames(
        self,
        *,
        project_id: str,
        template_id: str,
        components: VisualComponents,
        audio_path: Path,
        audio_features_path: Path,
        cover_path: Path | None,
        background_path: Path | None,
        frames_dir: Path,
        width: int,
        height: int,
        fps: int,
        duration_sec: float,
        resume: bool,
        cancel_event: threading.Event,
        on_progress: Callable[[int, int, int], None],
        custom_scene_blend: Path | None = None,
    ) -> tuple[int, int]:
        del project_id, audio_path
        hooks = self._current_hooks()
        cfg = PreviewRenderConfig(
            template_id=template_id,
            width=width,
            height=height,
            fps=fps,
            start_sec=0.0,
            duration_sec=duration_sec,
            cover_path=str(cover_path) if cover_path else None,
            background_path=str(background_path) if background_path else None,
        )
        frames_dir.mkdir(parents=True, exist_ok=True)
        work_dir = Path(tempfile.mkdtemp(prefix="hzloom_full_hud_", dir=str(frames_dir.parent)))
        counts = [0, 0]

        def _capture(completed: int, total: int, skipped: int) -> None:
            counts[0], counts[1] = completed, skipped
            on_progress(completed, total, skipped)

        try:
            features, hud_assets = self._prepare_overlay(
                work_dir=work_dir,
                template_id=template_id,
                audio_features_path=audio_features_path,
                cfg=cfg,
                components=components,
            )
            frames, _ = render_frame_sequence(
                features=features,
                audio_features_json=audio_features_path,
                hud_assets=hud_assets,
                frames_dir=frames_dir,
                config=cfg,
                components=components,
                custom_scene_blend=custom_scene_blend,
                resume=resume,
                cancel_event=cancel_event,
                on_progress=_capture,
                stall_timeout_sec=hooks.stall_timeout_sec,
                terminate_grace_sec=hooks.terminate_grace_sec,
                on_process_started=hooks.on_process_started,
            )
            total = len(frames)
            if counts[0] < total:
                counts[0] = total
                on_progress(total, total, counts[1])
            return counts[0], counts[1]
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

    def encode_mp4(
        self,
        *,
        frames_dir: Path,
        audio_path: Path,
        output_mp4: Path,
        fps: int,
        duration_sec: float,
        cancel_event: threading.Event,
    ) -> None:
        if cancel_event.is_set():
            raise InterruptedError("Render cancelled before encoding")
        hooks = self._current_hooks()
        encode_frames_nvenc(
            frames_dir=frames_dir,
            audio_path=audio_path,
            output_mp4=output_mp4,
            fps=fps,
            start_sec=0.0,
            duration_sec=duration_sec,
            cancel_event=cancel_event,
            stall_timeout_sec=hooks.stall_timeout_sec,
            terminate_grace_sec=hooks.terminate_grace_sec,
            on_progress=hooks.on_encode_progress,
            on_process_started=hooks.on_process_started,
        )


def _resolve_verifier(
    runner: FullRenderRunner,
    explicit: OutputVerifier | None,
    *,
    stall_timeout_sec: float,
    terminate_grace_sec: float,
) -> OutputVerifier:
    if explicit is not None:
        return explicit
    if isinstance(runner, BlenderFullRenderRunner):
        return FfprobeOutputVerifier(
            stall_timeout_sec=stall_timeout_sec,
            terminate_grace_sec=terminate_grace_sec,
        )
    return BasicContainerOutputVerifier()


class RenderService:
    """Coordinates full-track rendering and encode-only jobs on the shared single-GPU queue."""

    def __init__(
        self,
        store: ProjectStore,
        *,
        runner: FullRenderRunner | None = None,
        gpu_queue: SharedGpuQueue | None = None,
        output_verifier: OutputVerifier | None = None,
        stall_timeout_sec: float = DEFAULT_STALL_TIMEOUT_SEC,
        terminate_grace_sec: float = DEFAULT_TERMINATE_GRACE_SEC,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._store = store
        self._runner: FullRenderRunner = runner or BlenderFullRenderRunner()
        self._now_fn: Callable[[], datetime] = now_fn or utc_now
        self._gpu_queue: SharedGpuQueue = gpu_queue or SharedGpuQueue(now_fn=self._now_fn)
        self._config = RenderExecutionConfig(
            stall_timeout_sec=stall_timeout_sec,
            terminate_grace_sec=terminate_grace_sec,
        )
        self._verifier: OutputVerifier = _resolve_verifier(
            self._runner,
            output_verifier,
            stall_timeout_sec=stall_timeout_sec,
            terminate_grace_sec=terminate_grace_sec,
        )
        self._lock = threading.Lock()
        self._active_jobs: dict[str, RenderJobPlan] = {}

    @property
    def gpu_queue(self) -> SharedGpuQueue:
        return self._gpu_queue

    def _acquire_render_inputs(
        self,
        project_id: str,
        job_id: str,
        custom_scene_blend: Path | None,
        stop_event: threading.Event,
    ) -> tuple[ResolvedProjectInputs, float, OccupancyHandle]:
        occupancy = self._store.acquire_project_occupancy(
            project_id,
            kind="render",
            holder=f"全片渲染任务 {job_id}",
            holder_fn=lambda: (
                f"全片渲染取消中（任务 {job_id} 等待进程退出）"
                if stop_event.is_set()
                else f"全片渲染任务 {job_id}"
            ),
        )
        try:
            inputs = acquire_analyzed_project_inputs(
                self._store,
                project_id,
                holder=f"全片渲染任务 {job_id}",
                audio_missing_msg="Upload an audio file before starting full render",
                features_missing_msg="Run audio analysis before starting full render",
                files_missing_msg="Required audio or analysis file is missing on disk",
                custom_scene_relpath=SCENE_BLEND_RELPATH if custom_scene_blend else None,
            )
        except Exception:
            occupancy.release()
            raise
        project = inputs.project
        duration_sec = (
            project.audio_overview.duration_sec
            if project.audio_overview is not None
            else (project.track.duration_sec or 5.0)
        )
        return inputs, float(duration_sec), occupancy

    def _build_response(self, project: SongProject) -> RenderJobResponse:
        job_id = project.render_state.job_id
        snap = self._gpu_queue.get_snapshot(job_id) if job_id else None
        enriched = enrich_render_state_with_queue(project.render_state, snap, now_fn=self._now_fn)
        return RenderJobResponse(
            project_id=project.project_id,
            render_state=enriched,
            steps=project.steps,
            pipeline_logs=project.pipeline_logs,
        )

    def _resolve_custom_scene(self, project_id: str, use_custom_scene: bool | None) -> Path | None:
        project, blend_path = EscapeHatchService(self._store).sync_custom_edit_state(project_id)
        if use_custom_scene is True:
            if blend_path is None or not blend_path.is_file():
                raise MediaValidationError("尚未导出 scene.blend，无法基于手改工程渲染 MP4")
            return blend_path
        if use_custom_scene is False:
            return None
        if (
            project.escape_hatch.is_custom_edited
            and project.escape_hatch.use_custom_scene_for_render
            and blend_path is not None
            and blend_path.is_file()
        ):
            return blend_path
        return None

    def _release_plan(self, plan: RenderJobPlan) -> None:
        if not plan.started_execution.is_set():
            now = self._now_fn()
            queued_at = plan.initial_state.queued_at or now
            wait_sec = round(max(0.0, (now - queued_at).total_seconds()), 3)
            cancelled_state = plan.initial_state.model_copy(
                update={
                    "status": "cancelled",
                    "phase": "cancelled",
                    "queue_position": None,
                    "ahead_count": 0,
                    "queue_wait_sec": wait_sec,
                    "execution_elapsed_sec": 0.0,
                    "stage_message": "排队中的渲染任务已取消",
                    "finished_at": now,
                }
            )
            update_render_project(
                self._store,
                self._lock,
                plan.project_id,
                expected_job_id=plan.job_id,
                render_state=cancelled_state,
                render_step="pending",
                log_level="warning",
                log_message="排队中的渲染任务已取消，未占用显卡执行",
            )
        with self._lock:
            active = self._active_jobs.get(plan.project_id)
            if active is not None and active.job_id == plan.job_id:
                self._active_jobs.pop(plan.project_id, None)
        plan.lease.release()
        plan.occupancy.release()

    def _build_initial_state(
        self,
        *,
        job_id: str,
        request: FullRenderRequest,
        width: int,
        height: int,
        fps: int,
        total_frames: int,
        frames_relpath: str,
        project: SongProject,
    ) -> RenderState:
        now = self._now_fn()
        return RenderState(
            job_id=job_id,
            status="queued",
            phase="queued",
            preset=request.preset,
            width=width,
            height=height,
            fps=fps,
            total_frames=total_frames,
            completed_frames=total_frames if request.encode_only else 0,
            skipped_frames=total_frames if request.encode_only else 0,
            progress_pct=85.0 if request.encode_only else 0.0,
            stage_message=(
                "排队中，等待重新封装 MP4..." if request.encode_only else "排队中，等待显卡队列..."
            ),
            error=None,
            output_relpath=project.render_state.output_relpath,
            output_url=project.render_state.output_url,
            frames_dir_relpath=frames_relpath,
            resumed=request.encode_only,
            queued_at=now,
            started_at=now,
            finished_at=None,
        )

    def _resolve_plan_geometry(
        self,
        project_id: str,
        request: FullRenderRequest,
        inputs: ResolvedProjectInputs,
        duration_sec: float,
        custom_scene_blend: Path | None,
    ) -> tuple[int, int, int, int, str, Path, str]:
        preset_w, preset_h, preset_fps, _ = RENDER_PRESETS[request.preset]
        width = request.width or preset_w
        height = request.height or preset_h
        fps = request.fps or preset_fps
        total_frames = max(1, int(round(duration_sec * fps)))
        frames_relpath = f"render/frames_{request.preset}"
        frames_dir = self._store.resolve_asset_path(project_id, frames_relpath)
        if request.encode_only:
            validate_encode_only_frames(frames_dir, frames_relpath, total_frames)
        fingerprint = compute_render_fingerprint(
            preset=request.preset,
            width=width,
            height=height,
            fps=fps,
            project=inputs.project,
            audio_path=inputs.audio_path,
            cover_path=inputs.cover_path,
            background_path=inputs.background_path,
            custom_scene_blend=custom_scene_blend,
        )
        return width, height, fps, total_frames, frames_relpath, frames_dir, fingerprint

    def _build_plan(
        self,
        project_id: str,
        job_id: str,
        request: FullRenderRequest,
        custom_scene_blend: Path | None,
        inputs: ResolvedProjectInputs,
        duration_sec: float,
        occupancy: OccupancyHandle,
        stop_event: threading.Event,
    ) -> RenderJobPlan:
        project = inputs.project
        width, height, fps, total_frames, frames_relpath, frames_dir, fingerprint = (
            self._resolve_plan_geometry(
                project_id, request, inputs, duration_sec, custom_scene_blend
            )
        )
        output_filename = f"final_{request.preset}.mp4"
        output_relpath = f"output/{output_filename}"
        initial_state = self._build_initial_state(
            job_id=job_id,
            request=request,
            width=width,
            height=height,
            fps=fps,
            total_frames=total_frames,
            frames_relpath=frames_relpath,
            project=project,
        )
        return RenderJobPlan(
            project_id=project_id,
            job_id=job_id,
            template_id=project.template_id,
            components=project.visual_components,
            audio_path=inputs.audio_path,
            features_path=inputs.features_path,
            cover_path=inputs.cover_path,
            bg_path=inputs.background_path,
            frames_dir=frames_dir,
            render_fingerprint=fingerprint,
            output_mp4=self._store.resolve_asset_path(project_id, output_relpath),
            output_relpath=output_relpath,
            output_filename=output_filename,
            initial_state=initial_state,
            duration_sec=duration_sec,
            resume=request.resume,
            encode_only=request.encode_only,
            custom_scene_blend=custom_scene_blend,
            lease=inputs.lease,
            occupancy=occupancy,
            stop_event=stop_event,
        )

    def start_render(
        self,
        project_id: str,
        req: FullRenderRequest | None = None,
    ) -> RenderJobResponse:
        request = req or FullRenderRequest()
        job_id = f"render-{secrets.token_hex(4)}"
        stop_event = threading.Event()
        custom_scene_blend = self._resolve_custom_scene(project_id, request.use_custom_scene)
        inputs, duration_sec, occupancy = self._acquire_render_inputs(
            project_id, job_id, custom_scene_blend, stop_event
        )
        try:
            plan = self._build_plan(
                project_id,
                job_id,
                request,
                custom_scene_blend,
                inputs,
                duration_sec,
                occupancy,
                stop_event,
            )
            mode_label = "仅重编码 MP4" if request.encode_only else f"全片渲染 {request.preset}"
            if custom_scene_blend is not None and not request.encode_only:
                mode_label += "（基于手改 scene.blend）"
            start_entry = PipelineLogEntry(
                step="render",
                level="info",
                message=(
                    f"已加入共享显卡队列：{mode_label}"
                    f"（{plan.initial_state.width}x{plan.initial_state.height}"
                    f" @ {plan.initial_state.fps}fps，共 {plan.initial_state.total_frames} 帧）"
                ),
            )
            with self._lock:
                existing = self._active_jobs.get(project_id)
                if existing is not None:
                    raise RenderConflictError(
                        f"A render job ({existing.job_id}) is already running for {project_id}"
                    )
                saved = self._store.update(
                    project_id,
                    lambda latest: latest.model_copy(
                        update={
                            "render_state": plan.initial_state,
                            "steps": latest.steps.model_copy(update={"render": "running"}),
                            "pipeline_logs": [*latest.pipeline_logs, start_entry][-80:],
                        }
                    ),
                    bump_edit_version=False,
                )
                self._active_jobs[project_id] = plan
            kind: GpuTaskKind = "encode_only" if request.encode_only else "full_render"
            try:
                self._gpu_queue.submit(
                    project_id,
                    kind,
                    lambda q_cancel: execute_render_plan(
                        plan=plan,
                        store=self._store,
                        lock=self._lock,
                        gpu_queue=self._gpu_queue,
                        runner=self._runner,
                        verifier=self._verifier,
                        config=self._config,
                        now_fn=self._now_fn,
                        queue_cancel_event=q_cancel,
                    ),
                    on_release=lambda: self._release_plan(plan),
                    task_id=job_id,
                )
            except Exception:
                with self._lock:
                    self._active_jobs.pop(project_id, None)
                raise
        except Exception:
            inputs.lease.release()
            occupancy.release()
            raise
        return self._build_response(saved)

    def get_render_status(self, project_id: str) -> RenderJobResponse:
        project = self._store.get(project_id)
        return self._build_response(project)

    def cancel_render(self, project_id: str, *, job_id: str | None = None) -> RenderJobResponse:
        with self._lock:
            active = self._active_jobs.get(project_id)
        if active is None or (job_id is not None and active.job_id != job_id):
            return self.get_render_status(project_id)

        snap = self._gpu_queue.cancel_task(active.job_id)
        if snap is not None and snap.status == "cancelling":
            active.stop_event.set()
            now = self._now_fn()

            def _mark_cancelling(latest: SongProject) -> SongProject:
                rs = latest.render_state
                if rs.job_id != active.job_id or rs.status in {"completed", "cancelled", "failed"}:
                    return latest
                return latest.model_copy(
                    update={
                        "render_state": rs.model_copy(
                            update={
                                "phase": "cancelling",
                                "cancel_requested_at": now,
                                "stage_message": "正在停止渲染任务，等待子进程退出...",
                            }
                        )
                    }
                )

            with self._lock:
                self._store.update(project_id, _mark_cancelling, bump_edit_version=False)
        return self.get_render_status(project_id)

    def resolve_output_file(self, project_id: str, filename: str) -> tuple[Path, str]:
        media = open_published_output(self._store, project_id, filename)
        try:
            return media.path, media.media_type
        finally:
            media.lease.release()
