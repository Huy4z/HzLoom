"""Full-track MP4 render service with PNG frame-sequence resume, cancellation, and step reruns."""

from __future__ import annotations

import os
import secrets
import shutil
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from pydantic import BaseModel, Field

from hzloom.asset_leases import (
    FileLeaseHandle,
    ResolvedProjectInputs,
    acquire_analyzed_project_inputs,
)
from hzloom.escape_hatch_service import SCENE_BLEND_RELPATH, EscapeHatchService
from hzloom.ffmpeg_encoder import encode_frames_nvenc
from hzloom.media_assets import MediaValidationError
from hzloom.models import AudioFeatures, PreviewRenderConfig
from hzloom.overlay import build_overlay_assets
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
from hzloom.published_artifacts import (
    open_published_output,
    record_published_output,
    staged_output_path,
)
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
from hzloom.renderer import load_template_pack, render_frame_sequence
from hzloom.visual_components import VisualComponents

RerunStepName = Literal["analyze", "ai_kickstart", "preview", "render", "encode"]


class RenderConflictError(RuntimeError):
    """Raised when a full-track render job is already running for the project."""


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


class BlenderFullRenderRunner:
    """Real Ubuntu Blender 5.x RTX 4060 EEVEE + FFmpeg NVENC full-track runner."""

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
        pack = load_template_pack(template_id)
        features = AudioFeatures.model_validate_json(
            audio_features_path.read_text(encoding="utf-8")
        )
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
        last_completed = 0
        last_skipped = 0

        def _capture_progress(completed: int, total: int, skipped: int) -> None:
            nonlocal last_completed, last_skipped
            last_completed = completed
            last_skipped = skipped
            on_progress(completed, total, skipped)

        try:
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
                on_progress=_capture_progress,
            )
            total = len(frames)
            if last_completed < total:
                last_completed = total
                on_progress(total, total, last_skipped)
            return last_completed, last_skipped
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
        encode_frames_nvenc(
            frames_dir=frames_dir,
            audio_path=audio_path,
            output_mp4=output_mp4,
            fps=fps,
            start_sec=0.0,
            duration_sec=duration_sec,
        )


@dataclass
class _ActiveRenderJob:
    job_id: str
    cancel_event: threading.Event
    thread: threading.Thread
    lease: FileLeaseHandle
    occupancy: OccupancyHandle


class RenderService:
    """Coordinates background full-track rendering, resume, cancellation, and output serving."""

    def __init__(
        self,
        store: ProjectStore,
        *,
        runner: FullRenderRunner | None = None,
    ) -> None:
        self._store = store
        self._runner: FullRenderRunner = runner or BlenderFullRenderRunner()
        self._lock = threading.Lock()
        self._active_jobs: dict[str, _ActiveRenderJob] = {}

    def _acquire_render_inputs(
        self, project_id: str, job_id: str, custom_scene_blend: Path | None
    ) -> tuple[ResolvedProjectInputs, float, threading.Event, OccupancyHandle]:
        cancel_event = threading.Event()
        occupancy = self._store.acquire_project_occupancy(
            project_id,
            kind="render",
            holder=f"全片渲染任务 {job_id}",
            holder_fn=lambda: (
                f"全片渲染取消中（任务 {job_id} 等待进程退出）"
                if cancel_event.is_set()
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
        return inputs, float(duration_sec), cancel_event, occupancy

    def _append_log_and_update(
        self,
        project_id: str,
        *,
        render_state: RenderState | None = None,
        render_step: Literal["pending", "running", "completed", "failed"] | None = None,
        project_status: Literal["rendered"] | None = None,
        log_level: Literal["info", "warning", "error"] | None = None,
        log_message: str | None = None,
        published_output: tuple[str, RenderPresetId, str] | None = None,
    ) -> SongProject:
        def _apply(latest: SongProject) -> SongProject:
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
                updates["render_state"] = render_state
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

        with self._lock:
            return self._store.update(project_id, _apply, bump_edit_version=False)

    def _build_response(self, project: SongProject) -> RenderJobResponse:
        return RenderJobResponse(
            project_id=project.project_id,
            render_state=project.render_state,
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

    def _release_job(self, project_id: str, job_id: str) -> None:
        with self._lock:
            active = self._active_jobs.get(project_id)
            popped = (
                self._active_jobs.pop(project_id)
                if active is not None and active.job_id == job_id
                else None
            )
        if popped is not None:
            popped.lease.release()
            popped.occupancy.release()

    def start_render(
        self,
        project_id: str,
        req: FullRenderRequest | None = None,
    ) -> RenderJobResponse:
        request = req or FullRenderRequest()
        job_id = f"render-{secrets.token_hex(4)}"
        custom_scene_blend = self._resolve_custom_scene(project_id, request.use_custom_scene)
        inputs, duration_sec, cancel_event, occupancy = self._acquire_render_inputs(
            project_id, job_id, custom_scene_blend
        )
        project = inputs.project
        try:
            preset_w, preset_h, preset_fps, _ = RENDER_PRESETS[request.preset]
            width = request.width or preset_w
            height = request.height or preset_h
            fps = request.fps or preset_fps
            total_frames = max(1, int(round(duration_sec * fps)))
            frames_relpath = f"render/frames_{request.preset}"
            frames_dir = self._store.resolve_asset_path(project_id, frames_relpath)
            render_fingerprint = compute_render_fingerprint(
                preset=request.preset,
                width=width,
                height=height,
                fps=fps,
                project=project,
                audio_path=inputs.audio_path,
                cover_path=inputs.cover_path,
                background_path=inputs.background_path,
                custom_scene_blend=custom_scene_blend,
            )
            output_filename = f"final_{request.preset}.mp4"
            output_relpath = f"output/{output_filename}"
            output_mp4 = self._store.resolve_asset_path(project_id, output_relpath)
            if request.encode_only:
                validate_encode_only_frames(frames_dir, frames_relpath, total_frames)
            with self._lock:
                existing = self._active_jobs.get(project_id)
                if existing is not None and existing.thread.is_alive():
                    raise RenderConflictError(
                        f"A render job ({existing.job_id}) is already running for {project_id}"
                    )
                initial_state = RenderState(
                    job_id=job_id,
                    status="queued",
                    preset=request.preset,
                    width=width,
                    height=height,
                    fps=fps,
                    total_frames=total_frames,
                    completed_frames=total_frames if request.encode_only else 0,
                    skipped_frames=total_frames if request.encode_only else 0,
                    progress_pct=85.0 if request.encode_only else 0.0,
                    stage_message=(
                        "准备重新封装 MP4..." if request.encode_only else "排队中，准备启动渲染..."
                    ),
                    error=None,
                    output_relpath=project.render_state.output_relpath,
                    output_url=project.render_state.output_url,
                    frames_dir_relpath=frames_relpath,
                    resumed=request.encode_only,
                    started_at=utc_now(),
                    finished_at=None,
                )
                mode_label = "仅重编码 MP4" if request.encode_only else f"全片渲染 {request.preset}"
                if custom_scene_blend is not None and not request.encode_only:
                    mode_label += "（基于手改 scene.blend）"
                start_entry = PipelineLogEntry(
                    step="render",
                    level="info",
                    message=(
                        f"启动{mode_label}（{width}x{height} @ {fps}fps，共 {total_frames} 帧）"
                    ),
                )
                saved = self._store.update(
                    project_id,
                    lambda latest: latest.model_copy(
                        update={
                            "render_state": initial_state,
                            "steps": latest.steps.model_copy(update={"render": "running"}),
                            "pipeline_logs": [*latest.pipeline_logs, start_entry][-80:],
                        }
                    ),
                    bump_edit_version=False,
                )
                worker = threading.Thread(
                    target=self._run_worker,
                    kwargs={
                        "project_id": project_id,
                        "job_id": job_id,
                        "template_id": project.template_id,
                        "components": project.visual_components,
                        "audio_path": inputs.audio_path,
                        "features_path": inputs.features_path,
                        "cover_path": inputs.cover_path,
                        "bg_path": inputs.background_path,
                        "frames_dir": frames_dir,
                        "render_fingerprint": render_fingerprint,
                        "output_mp4": output_mp4,
                        "output_relpath": output_relpath,
                        "output_filename": output_filename,
                        "state": initial_state,
                        "duration_sec": duration_sec,
                        "resume": request.resume,
                        "encode_only": request.encode_only,
                        "custom_scene_blend": custom_scene_blend,
                        "cancel_event": cancel_event,
                    },
                    daemon=True,
                    name=f"hzloom-render-{project_id}",
                )
                self._active_jobs[project_id] = _ActiveRenderJob(
                    job_id, cancel_event, worker, inputs.lease, occupancy
                )
                try:
                    worker.start()
                except Exception:
                    self._active_jobs.pop(project_id, None)
                    raise
        except Exception:
            inputs.lease.release()
            occupancy.release()
            raise
        return self._build_response(saved)

    def _run_worker(
        self,
        *,
        project_id: str,
        job_id: str,
        template_id: str,
        components: VisualComponents,
        audio_path: Path,
        features_path: Path,
        cover_path: Path | None,
        bg_path: Path | None,
        frames_dir: Path,
        render_fingerprint: str,
        output_mp4: Path,
        output_relpath: str,
        output_filename: str,
        state: RenderState,
        duration_sec: float,
        resume: bool,
        encode_only: bool,
        custom_scene_blend: Path | None,
        cancel_event: threading.Event,
    ) -> None:
        current = state
        try:
            if not encode_only:
                current = current.model_copy(
                    update={
                        "status": "rendering_frames",
                        "stage_message": "正在渲染 PNG 帧序列...",
                    }
                )
                self._append_log_and_update(project_id, render_state=current)

                last_saved_frame = -1

                def _on_progress(completed: int, total: int, skipped: int) -> None:
                    nonlocal current, last_saved_frame
                    pct = round((completed / max(1, total)) * 85.0, 1)
                    current = current.model_copy(
                        update={
                            "status": "rendering_frames",
                            "total_frames": total,
                            "completed_frames": completed,
                            "skipped_frames": skipped,
                            "resumed": skipped > 0,
                            "progress_pct": pct,
                            "stage_message": (
                                f"渲染帧序列 {completed}/{total}"
                                + (f"（断点续渲已跳过 {skipped} 帧）" if skipped > 0 else "")
                            ),
                        }
                    )
                    # Throttle disk writes on long renders while keeping tests & UI responsive.
                    if completed == total or completed - last_saved_frame >= max(1, total // 30):
                        last_saved_frame = completed
                        self._append_log_and_update(project_id, render_state=current)

                frames_dir.mkdir(parents=True, exist_ok=True)
                fp_path = frames_dir / ".render_fingerprint"
                if fp_path.is_file():
                    existing_fp = fp_path.read_text(encoding="utf-8").strip()
                    if existing_fp != render_fingerprint:
                        for stale_png in frames_dir.glob("frame_*.png"):
                            stale_png.unlink(missing_ok=True)
                fp_path.write_text(render_fingerprint, encoding="utf-8")

                completed, skipped = self._runner.render_frames(
                    project_id=project_id,
                    template_id=template_id,
                    components=components,
                    audio_path=audio_path,
                    audio_features_path=features_path,
                    cover_path=cover_path,
                    background_path=bg_path,
                    frames_dir=frames_dir,
                    width=current.width,
                    height=current.height,
                    fps=current.fps,
                    duration_sec=duration_sec,
                    resume=resume,
                    cancel_event=cancel_event,
                    on_progress=_on_progress,
                    custom_scene_blend=custom_scene_blend,
                )
                current = current.model_copy(
                    update={
                        "completed_frames": completed,
                        "skipped_frames": skipped,
                        "resumed": skipped > 0,
                        "progress_pct": 85.0,
                    }
                )
                if skipped > 0:
                    self._append_log_and_update(
                        project_id,
                        render_state=current,
                        log_level="info",
                        log_message=f"帧序列渲染完成，断点续渲共跳过 {skipped} 帧已落盘帧",
                    )

            if cancel_event.is_set():
                raise InterruptedError("Render cancelled by user")

            current = current.model_copy(
                update={
                    "status": "encoding",
                    "progress_pct": 90.0,
                    "stage_message": "正在使用 FFmpeg NVENC 封装 BT.709 MP4...",
                }
            )
            self._append_log_and_update(
                project_id,
                render_state=current,
                log_level="info",
                log_message="开始 FFmpeg NVENC 封装（BT.709 + 原曲 AAC 音频）",
            )

            self._encode_and_publish_mp4(
                frames_dir=frames_dir,
                audio_path=audio_path,
                output_mp4=output_mp4,
                job_id=job_id,
                fps=current.fps,
                duration_sec=duration_sec,
                cancel_event=cancel_event,
            )

            output_url = f"/api/projects/{project_id}/output/{output_filename}?job={job_id}"
            current = current.model_copy(
                update={
                    "status": "completed",
                    "completed_frames": current.total_frames,
                    "progress_pct": 100.0,
                    "stage_message": "全片 MP4 渲染完成",
                    "output_relpath": output_relpath,
                    "output_url": output_url,
                    "finished_at": utc_now(),
                }
            )
            self._append_log_and_update(
                project_id,
                render_state=current,
                render_step="completed",
                project_status="rendered",
                log_level="info",
                log_message=f"全片 MP4 导出成功：{output_relpath}",
                published_output=(job_id, current.preset, output_filename),
            )
        except InterruptedError:
            current = current.model_copy(
                update={
                    "status": "cancelled",
                    "stage_message": "渲染任务已取消（已落盘帧已保留，可断点续渲）",
                    "finished_at": utc_now(),
                }
            )
            self._append_log_and_update(
                project_id,
                render_state=current,
                render_step="pending",
                log_level="warning",
                log_message="渲染任务已取消，已完成的 PNG 帧已保留用于下次断点续渲",
            )
        except Exception as exc:
            current = current.model_copy(
                update={
                    "status": "failed",
                    "error": str(exc),
                    "stage_message": f"渲染失败：{exc}",
                    "finished_at": utc_now(),
                }
            )
            self._append_log_and_update(
                project_id,
                render_state=current,
                render_step="failed",
                log_level="error",
                log_message=f"全片渲染失败：{exc}",
            )
        finally:
            self._release_job(project_id, job_id)

    def get_render_status(self, project_id: str) -> RenderJobResponse:
        project = self._store.get(project_id)
        return self._build_response(project)

    def cancel_render(self, project_id: str) -> RenderJobResponse:
        project = self._store.get(project_id)
        with self._lock:
            active = self._active_jobs.get(project_id)
            if active is not None and active.thread.is_alive():
                active.cancel_event.set()
        return self._build_response(project)

    def _encode_and_publish_mp4(
        self,
        *,
        frames_dir: Path,
        audio_path: Path,
        output_mp4: Path,
        job_id: str,
        fps: int,
        duration_sec: float,
        cancel_event: threading.Event,
    ) -> None:
        staged_mp4 = staged_output_path(output_mp4, job_id)
        output_mp4.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._runner.encode_mp4(
                frames_dir=frames_dir,
                audio_path=audio_path,
                output_mp4=staged_mp4,
                fps=fps,
                duration_sec=duration_sec,
                cancel_event=cancel_event,
            )
            if cancel_event.is_set():
                raise InterruptedError("Render cancelled before publishing MP4")
            os.replace(staged_mp4, output_mp4)
        except Exception:
            staged_mp4.unlink(missing_ok=True)
            raise

    def resolve_output_file(self, project_id: str, filename: str) -> tuple[Path, str]:
        media = open_published_output(self._store, project_id, filename)
        try:
            return media.path, media.media_type
        finally:
            media.lease.release()
