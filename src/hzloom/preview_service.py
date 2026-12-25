"""On-demand TruePreview service with content-hash caching and injectable Render Runner."""

from __future__ import annotations

import os
import shutil
import tempfile
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, Field

from hzloom.asset_leases import ResolvedProjectInputs, acquire_analyzed_project_inputs
from hzloom.cache_cleanup import DEFAULT_PREVIEW_RETENTION_DAYS, cleanup_expired_previews
from hzloom.escape_hatch_service import SCENE_BLEND_RELPATH, EscapeHatchService
from hzloom.ffmpeg_encoder import encode_frames_nvenc
from hzloom.media_assets import MediaValidationError
from hzloom.models import AudioFeatures, PreviewRenderConfig
from hzloom.overlay import build_overlay_assets
from hzloom.preview_cache import (
    PreviewKind as PreviewKind,
)
from hzloom.preview_cache import (
    compute_preview_cache_key as compute_preview_cache_key,
)
from hzloom.preview_cache import (
    file_fingerprint as _file_fingerprint,
)
from hzloom.project_models import SongProject, utc_now
from hzloom.project_store import ProjectStore
from hzloom.published_artifacts import (
    open_published_preview,
    record_published_preview,
    staged_preview_path,
)
from hzloom.renderer import (
    load_template_pack,
    render_frame_sequence,
    render_single_frame,
)
from hzloom.visual_components import VisualComponents


class FramePreviewRequest(BaseModel):
    """Request payload for on-demand single-frame Blender TruePreview."""

    frame_time_sec: float | None = Field(default=None, ge=0.0)
    width: int = Field(default=1280, ge=320, le=3840)
    height: int = Field(default=720, ge=180, le=2160)
    force: bool = False
    use_custom_scene: bool | None = None


class ClipPreviewRequest(BaseModel):
    """Request payload for on-demand 5-8s audio-synced Blender TruePreview clip."""

    start_sec: float | None = Field(default=None, ge=0.0)
    duration_sec: float = Field(default=5.0, ge=1.0, le=8.0)
    width: int = Field(default=1280, ge=320, le=3840)
    height: int = Field(default=720, ge=180, le=2160)
    fps: int = Field(default=30, ge=15, le=60)
    force: bool = False
    use_custom_scene: bool | None = None


class PreviewArtifactResponse(BaseModel):
    """API response describing a rendered or cached TruePreview artifact."""

    kind: PreviewKind
    cache_key: str
    cache_hit: bool
    filename: str
    url: str
    width: int
    height: int
    fps: int | None = None
    frame_time_sec: float | None = None
    start_sec: float | None = None
    duration_sec: float | None = None
    elapsed_sec: float = Field(ge=0.0)
    created_at: datetime = Field(default_factory=utc_now)


class PreviewRenderError(RuntimeError):
    """Raised when Blender/FFmpeg preview rendering fails."""


class PreviewRunner(Protocol):
    """External render boundary for TruePreview (real Blender 5.x or test double)."""

    def render_frame(
        self,
        *,
        project_id: str,
        template_id: str,
        components: VisualComponents,
        audio_path: Path,
        audio_features_path: Path,
        cover_path: Path | None,
        background_path: Path | None,
        output_png: Path,
        frame_time_sec: float,
        width: int,
        height: int,
        custom_scene_blend: Path | None = None,
    ) -> None: ...

    def render_clip(
        self,
        *,
        project_id: str,
        template_id: str,
        components: VisualComponents,
        audio_path: Path,
        audio_features_path: Path,
        cover_path: Path | None,
        background_path: Path | None,
        output_mp4: Path,
        start_sec: float,
        duration_sec: float,
        width: int,
        height: int,
        fps: int,
        custom_scene_blend: Path | None = None,
    ) -> None: ...


class BlenderPreviewRunner:
    """Real Ubuntu Blender 5.x GPU + FFmpeg NVENC preview runner."""

    def render_frame(
        self,
        *,
        project_id: str,
        template_id: str,
        components: VisualComponents,
        audio_path: Path,
        audio_features_path: Path,
        cover_path: Path | None,
        background_path: Path | None,
        output_png: Path,
        frame_time_sec: float,
        width: int,
        height: int,
        custom_scene_blend: Path | None = None,
    ) -> None:
        del project_id, audio_path
        pack = load_template_pack(template_id)
        features = AudioFeatures.model_validate_json(
            audio_features_path.read_text(encoding="utf-8")
        )
        cfg = PreviewRenderConfig(
            template_id=template_id,
            width=width,
            height=height,
            fps=features.fps,
            start_sec=max(0.0, frame_time_sec),
            duration_sec=1.0,
            cover_path=str(cover_path) if cover_path else None,
            background_path=str(background_path) if background_path else None,
        )
        work_dir = Path(tempfile.mkdtemp(prefix="hzloom_frame_", dir=str(output_png.parent)))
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
            render_single_frame(
                features=features,
                audio_features_json=audio_features_path,
                hud_assets=hud_assets,
                output_png=output_png,
                config=cfg,
                components=components,
                frame_time_sec=frame_time_sec,
                custom_scene_blend=custom_scene_blend,
            )
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

    def render_clip(
        self,
        *,
        project_id: str,
        template_id: str,
        components: VisualComponents,
        audio_path: Path,
        audio_features_path: Path,
        cover_path: Path | None,
        background_path: Path | None,
        output_mp4: Path,
        start_sec: float,
        duration_sec: float,
        width: int,
        height: int,
        fps: int,
        custom_scene_blend: Path | None = None,
    ) -> None:
        del project_id
        pack = load_template_pack(template_id)
        features = AudioFeatures.model_validate_json(
            audio_features_path.read_text(encoding="utf-8")
        )
        cfg = PreviewRenderConfig(
            template_id=template_id,
            width=width,
            height=height,
            fps=fps,
            start_sec=start_sec,
            duration_sec=duration_sec,
            cover_path=str(cover_path) if cover_path else None,
            background_path=str(background_path) if background_path else None,
        )
        work_dir = Path(tempfile.mkdtemp(prefix="hzloom_clip_", dir=str(output_mp4.parent)))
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
            frames_dir = work_dir / "frames"
            render_frame_sequence(
                features=features,
                audio_features_json=audio_features_path,
                hud_assets=hud_assets,
                frames_dir=frames_dir,
                config=cfg,
                components=components,
                custom_scene_blend=custom_scene_blend,
            )
            encode_frames_nvenc(
                frames_dir=frames_dir,
                audio_path=audio_path,
                output_mp4=output_mp4,
                fps=fps,
                start_sec=start_sec,
                duration_sec=duration_sec,
            )
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)


class PreviewService:
    """Coordinates on-demand TruePreview rendering and hash-based cache reuse."""

    def __init__(
        self,
        store: ProjectStore,
        *,
        runner: PreviewRunner | None = None,
        now_fn: Callable[[], datetime] | None = None,
        retention_days: int = DEFAULT_PREVIEW_RETENTION_DAYS,
    ) -> None:
        self._store = store
        self._runner: PreviewRunner = runner or BlenderPreviewRunner()
        self._now_fn: Callable[[], datetime] = now_fn or utc_now
        self._retention_days = retention_days

    def _acquire_inputs(
        self, project_id: str, custom_scene_blend: Path | None
    ) -> ResolvedProjectInputs:
        return acquire_analyzed_project_inputs(
            self._store,
            project_id,
            holder="局部真渲染预览",
            audio_missing_msg="Upload an audio file before generating previews",
            features_missing_msg="Run audio analysis before generating previews",
            files_missing_msg="Required audio or analysis file is missing on disk",
            custom_scene_relpath=SCENE_BLEND_RELPATH if custom_scene_blend else None,
        )

    def _publish_preview_record(
        self,
        project_id: str,
        *,
        kind: PreviewKind,
        cache_key: str,
        filename: str,
        mark_ready: bool,
    ) -> None:
        now = self._now_fn()

        def _apply(latest: SongProject) -> SongProject:
            updated = record_published_preview(
                latest, kind=kind, cache_key=cache_key, filename=filename, now=now
            )
            if not mark_ready:
                return updated
            return updated.model_copy(
                update={
                    "status": updated.status if updated.status == "rendered" else "preview_ready",
                    "steps": updated.steps.model_copy(update={"preview": "completed"}),
                }
            )

        self._store.update(project_id, _apply, bump_edit_version=False)
        if mark_ready:
            cleanup_expired_previews(
                self._store, project_id, now=now, retention_days=self._retention_days
            )

    def _is_cache_hit(
        self, project: SongProject, filename: str, output_path: Path, force: bool
    ) -> bool:
        if force or not output_path.is_file():
            return False
        return any(rec.filename == filename for rec in project.published_previews)

    def _resolve_custom_scene(
        self, project_id: str, use_custom_scene: bool | None
    ) -> tuple[SongProject, Path | None]:
        project, blend_path = EscapeHatchService(self._store).sync_custom_edit_state(project_id)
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

    def _render_frame_uncached(
        self,
        inputs: ResolvedProjectInputs,
        *,
        cache_key: str,
        output_png: Path,
        frame_time: float,
        width: int,
        height: int,
        custom_scene_blend: Path | None,
    ) -> float:
        t0 = time.perf_counter()
        staged_png = staged_preview_path(output_png)
        try:
            output_png.parent.mkdir(parents=True, exist_ok=True)
            self._runner.render_frame(
                project_id=inputs.project.project_id,
                template_id=inputs.project.template_id,
                components=inputs.project.visual_components,
                audio_path=inputs.audio_path,
                audio_features_path=inputs.features_path,
                cover_path=inputs.cover_path,
                background_path=inputs.background_path,
                output_png=staged_png,
                frame_time_sec=frame_time,
                width=width,
                height=height,
                custom_scene_blend=custom_scene_blend,
            )
            os.replace(staged_png, output_png)
        except Exception as exc:
            staged_png.unlink(missing_ok=True)
            raise PreviewRenderError(f"Single-frame preview render failed: {exc}") from exc
        elapsed = round(time.perf_counter() - t0, 3)
        self._publish_preview_record(
            inputs.project.project_id,
            kind="frame",
            cache_key=cache_key,
            filename=output_png.name,
            mark_ready=True,
        )
        return elapsed

    def _render_clip_uncached(
        self,
        inputs: ResolvedProjectInputs,
        *,
        cache_key: str,
        output_mp4: Path,
        start_sec: float,
        duration_sec: float,
        width: int,
        height: int,
        fps: int,
        custom_scene_blend: Path | None,
    ) -> float:
        t0 = time.perf_counter()
        staged_mp4 = staged_preview_path(output_mp4)
        try:
            output_mp4.parent.mkdir(parents=True, exist_ok=True)
            self._runner.render_clip(
                project_id=inputs.project.project_id,
                template_id=inputs.project.template_id,
                components=inputs.project.visual_components,
                audio_path=inputs.audio_path,
                audio_features_path=inputs.features_path,
                cover_path=inputs.cover_path,
                background_path=inputs.background_path,
                output_mp4=staged_mp4,
                start_sec=start_sec,
                duration_sec=duration_sec,
                width=width,
                height=height,
                fps=fps,
                custom_scene_blend=custom_scene_blend,
            )
            os.replace(staged_mp4, output_mp4)
        except Exception as exc:
            staged_mp4.unlink(missing_ok=True)
            raise PreviewRenderError(f"Clip preview render failed: {exc}") from exc
        elapsed = round(time.perf_counter() - t0, 3)
        self._publish_preview_record(
            inputs.project.project_id,
            kind="clip",
            cache_key=cache_key,
            filename=output_mp4.name,
            mark_ready=True,
        )
        return elapsed

    def render_frame_preview(
        self,
        project_id: str,
        req: FramePreviewRequest | None = None,
    ) -> PreviewArtifactResponse:
        request = req or FramePreviewRequest()
        _, custom_scene_blend = self._resolve_custom_scene(project_id, request.use_custom_scene)
        inputs = self._acquire_inputs(project_id, custom_scene_blend)
        with inputs.lease:
            project = inputs.project
            duration = (
                project.audio_overview.duration_sec
                if project.audio_overview is not None
                else (project.track.duration_sec or 10.0)
            )
            default_time = (
                project.audio_overview.climax.start_sec
                + project.audio_overview.climax.duration_sec * 0.45
                if project.audio_overview is not None
                else duration * 0.5
            )
            raw_time = (
                request.frame_time_sec if request.frame_time_sec is not None else default_time
            )
            frame_time = round(min(max(0.0, raw_time), max(0.0, duration - 0.05)), 3)

            cache_key = compute_preview_cache_key(
                kind="frame",
                project=project,
                audio_path=inputs.audio_path,
                cover_path=inputs.cover_path,
                background_path=inputs.background_path,
                params={
                    "frame_time_sec": frame_time,
                    "width": request.width,
                    "height": request.height,
                    "custom_scene_blend": _file_fingerprint(custom_scene_blend),
                },
            )
            filename = f"frame_{cache_key}.png"
            output_png = self._store.resolve_asset_path(project_id, f"previews/{filename}")
            url = f"/api/projects/{project_id}/previews/{filename}"
            cache_hit = self._is_cache_hit(project, filename, output_png, request.force)
            if cache_hit:
                self._publish_preview_record(
                    project_id,
                    kind="frame",
                    cache_key=cache_key,
                    filename=filename,
                    mark_ready=False,
                )
                elapsed = 0.0
            else:
                elapsed = self._render_frame_uncached(
                    inputs,
                    cache_key=cache_key,
                    output_png=output_png,
                    frame_time=frame_time,
                    width=request.width,
                    height=request.height,
                    custom_scene_blend=custom_scene_blend,
                )
        return PreviewArtifactResponse(
            kind="frame",
            cache_key=cache_key,
            cache_hit=cache_hit,
            filename=filename,
            url=url,
            width=request.width,
            height=request.height,
            frame_time_sec=frame_time,
            elapsed_sec=elapsed,
        )

    def render_clip_preview(
        self,
        project_id: str,
        req: ClipPreviewRequest | None = None,
    ) -> PreviewArtifactResponse:
        request = req or ClipPreviewRequest()
        _, custom_scene_blend = self._resolve_custom_scene(project_id, request.use_custom_scene)
        inputs = self._acquire_inputs(project_id, custom_scene_blend)
        with inputs.lease:
            project = inputs.project
            duration = (
                project.audio_overview.duration_sec
                if project.audio_overview is not None
                else (project.track.duration_sec or 10.0)
            )
            default_start = (
                project.audio_overview.climax.start_sec
                if project.audio_overview is not None
                else 0.0
            )
            start_sec = round(
                min(
                    max(0.0, request.start_sec if request.start_sec is not None else default_start),
                    max(0.0, duration - 0.5),
                ),
                3,
            )
            effective_dur = round(min(request.duration_sec, max(0.5, duration - start_sec)), 3)

            cache_key = compute_preview_cache_key(
                kind="clip",
                project=project,
                audio_path=inputs.audio_path,
                cover_path=inputs.cover_path,
                background_path=inputs.background_path,
                params={
                    "start_sec": start_sec,
                    "duration_sec": effective_dur,
                    "width": request.width,
                    "height": request.height,
                    "fps": request.fps,
                    "custom_scene_blend": _file_fingerprint(custom_scene_blend),
                },
            )
            filename = f"clip_{cache_key}.mp4"
            output_mp4 = self._store.resolve_asset_path(project_id, f"previews/{filename}")
            url = f"/api/projects/{project_id}/previews/{filename}"
            cache_hit = self._is_cache_hit(project, filename, output_mp4, request.force)
            if cache_hit:
                self._publish_preview_record(
                    project_id,
                    kind="clip",
                    cache_key=cache_key,
                    filename=filename,
                    mark_ready=False,
                )
                elapsed = 0.0
            else:
                elapsed = self._render_clip_uncached(
                    inputs,
                    cache_key=cache_key,
                    output_mp4=output_mp4,
                    start_sec=start_sec,
                    duration_sec=effective_dur,
                    width=request.width,
                    height=request.height,
                    fps=request.fps,
                    custom_scene_blend=custom_scene_blend,
                )
        return PreviewArtifactResponse(
            kind="clip",
            cache_key=cache_key,
            cache_hit=cache_hit,
            filename=filename,
            url=url,
            width=request.width,
            height=request.height,
            fps=request.fps,
            start_sec=start_sec,
            duration_sec=effective_dur,
            elapsed_sec=elapsed,
        )

    def resolve_preview_file(self, project_id: str, filename: str) -> tuple[Path, str]:
        media = open_published_preview(self._store, project_id, filename)
        try:
            return media.path, media.media_type
        finally:
            media.lease.release()
