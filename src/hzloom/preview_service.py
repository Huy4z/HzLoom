"""On-demand TruePreview service with content-hash caching and injectable Render Runner."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Literal, Protocol

from pydantic import BaseModel, Field

from hzloom.asset_leases import (
    FileLeaseHandle,
    acquire_project_input_lease,
    resolve_analyzed_project_inputs,
)
from hzloom.escape_hatch_service import EscapeHatchService
from hzloom.ffmpeg_encoder import encode_frames_nvenc
from hzloom.media_assets import MediaValidationError, guess_media_type
from hzloom.models import AudioFeatures, PreviewRenderConfig
from hzloom.overlay import build_overlay_assets
from hzloom.project_models import SongProject, utc_now
from hzloom.project_service import AssetNotFoundError
from hzloom.project_store import ProjectStore
from hzloom.renderer import (
    load_template_pack,
    render_frame_sequence,
    render_single_frame,
)
from hzloom.visual_components import VisualComponents

PreviewKind = Literal["frame", "clip"]
_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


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


def _file_fingerprint(path: Path | None) -> str:
    if path is None or not path.is_file():
        return "none"
    stat = path.stat()
    return f"{path.name}:{stat.st_size}:{stat.st_mtime_ns}"


def compute_preview_cache_key(
    *,
    kind: PreviewKind,
    project: SongProject,
    audio_path: Path,
    cover_path: Path | None,
    background_path: Path | None,
    params: dict[str, object],
) -> str:
    """Compute a deterministic 16-char content hash for preview cache lookup."""
    payload = {
        "kind": kind,
        "template_id": project.template_id,
        "visual_components": project.visual_components.model_dump(mode="json"),
        "track": {
            "title": project.track.title,
            "artist": project.track.artist,
            "genre": project.track.genre,
        },
        "assets": {
            "audio": _file_fingerprint(audio_path),
            "cover": _file_fingerprint(cover_path),
            "background": _file_fingerprint(background_path),
        },
        "params": params,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


class PreviewService:
    """Coordinates on-demand TruePreview rendering and hash-based cache reuse."""

    def __init__(
        self,
        store: ProjectStore,
        *,
        runner: PreviewRunner | None = None,
    ) -> None:
        self._store = store
        self._runner: PreviewRunner = runner or BlenderPreviewRunner()

    def _resolve_inputs(
        self, project_id: str
    ) -> tuple[SongProject, Path, Path, Path | None, Path | None]:
        return resolve_analyzed_project_inputs(
            self._store,
            project_id,
            audio_missing_msg="Upload an audio file before generating previews",
            features_missing_msg="Run audio analysis before generating previews",
            files_missing_msg="Required audio or analysis file is missing on disk",
        )

    def _mark_preview_ready(self, project_id: str) -> None:
        self._store.update(
            project_id,
            lambda latest: latest.model_copy(
                update={
                    "status": latest.status if latest.status == "rendered" else "preview_ready",
                    "steps": latest.steps.model_copy(update={"preview": "completed"}),
                }
            ),
            bump_edit_version=False,
        )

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

    def _preview_lease(
        self, project: SongProject, custom_scene_blend: Path | None
    ) -> FileLeaseHandle:
        scene_rel = project.escape_hatch.scene_blend_relpath if custom_scene_blend else None
        return acquire_project_input_lease(
            self._store, project, holder="局部真渲染预览", custom_scene_relpath=scene_rel
        )

    def _frame_artifact(
        self,
        *,
        cache_key: str,
        cache_hit: bool,
        filename: str,
        url: str,
        width: int,
        height: int,
        frame_time_sec: float,
        elapsed_sec: float,
    ) -> PreviewArtifactResponse:
        return PreviewArtifactResponse(
            kind="frame",
            cache_key=cache_key,
            cache_hit=cache_hit,
            filename=filename,
            url=url,
            width=width,
            height=height,
            frame_time_sec=frame_time_sec,
            elapsed_sec=elapsed_sec,
        )

    def _clip_artifact(
        self,
        *,
        cache_key: str,
        cache_hit: bool,
        filename: str,
        url: str,
        width: int,
        height: int,
        fps: int,
        start_sec: float,
        duration_sec: float,
        elapsed_sec: float,
    ) -> PreviewArtifactResponse:
        return PreviewArtifactResponse(
            kind="clip",
            cache_key=cache_key,
            cache_hit=cache_hit,
            filename=filename,
            url=url,
            width=width,
            height=height,
            fps=fps,
            start_sec=start_sec,
            duration_sec=duration_sec,
            elapsed_sec=elapsed_sec,
        )

    def render_frame_preview(
        self,
        project_id: str,
        req: FramePreviewRequest | None = None,
    ) -> PreviewArtifactResponse:
        request = req or FramePreviewRequest()
        _, custom_scene_blend = self._resolve_custom_scene(project_id, request.use_custom_scene)
        project, audio_path, features_path, cover_path, bg_path = self._resolve_inputs(project_id)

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
        raw_time = request.frame_time_sec if request.frame_time_sec is not None else default_time
        frame_time = round(min(max(0.0, raw_time), max(0.0, duration - 0.05)), 3)

        cache_key = compute_preview_cache_key(
            kind="frame",
            project=project,
            audio_path=audio_path,
            cover_path=cover_path,
            background_path=bg_path,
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

        if output_png.is_file() and not request.force:
            return self._frame_artifact(
                cache_key=cache_key,
                cache_hit=True,
                filename=filename,
                url=url,
                width=request.width,
                height=request.height,
                frame_time_sec=frame_time,
                elapsed_sec=0.0,
            )

        t0 = time.perf_counter()
        try:
            output_png.parent.mkdir(parents=True, exist_ok=True)
            with self._preview_lease(project, custom_scene_blend):
                self._runner.render_frame(
                    project_id=project_id,
                    template_id=project.template_id,
                    components=project.visual_components,
                    audio_path=audio_path,
                    audio_features_path=features_path,
                    cover_path=cover_path,
                    background_path=bg_path,
                    output_png=output_png,
                    frame_time_sec=frame_time,
                    width=request.width,
                    height=request.height,
                    custom_scene_blend=custom_scene_blend,
                )
        except Exception as exc:
            raise PreviewRenderError(f"Single-frame preview render failed: {exc}") from exc
        elapsed = round(time.perf_counter() - t0, 3)
        self._mark_preview_ready(project_id)
        return self._frame_artifact(
            cache_key=cache_key,
            cache_hit=False,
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
        project, audio_path, features_path, cover_path, bg_path = self._resolve_inputs(project_id)

        duration = (
            project.audio_overview.duration_sec
            if project.audio_overview is not None
            else (project.track.duration_sec or 10.0)
        )
        default_start = (
            project.audio_overview.climax.start_sec if project.audio_overview is not None else 0.0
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
            audio_path=audio_path,
            cover_path=cover_path,
            background_path=bg_path,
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

        if output_mp4.is_file() and not request.force:
            return self._clip_artifact(
                cache_key=cache_key,
                cache_hit=True,
                filename=filename,
                url=url,
                width=request.width,
                height=request.height,
                fps=request.fps,
                start_sec=start_sec,
                duration_sec=effective_dur,
                elapsed_sec=0.0,
            )

        t0 = time.perf_counter()
        try:
            output_mp4.parent.mkdir(parents=True, exist_ok=True)
            with self._preview_lease(project, custom_scene_blend):
                self._runner.render_clip(
                    project_id=project_id,
                    template_id=project.template_id,
                    components=project.visual_components,
                    audio_path=audio_path,
                    audio_features_path=features_path,
                    cover_path=cover_path,
                    background_path=bg_path,
                    output_mp4=output_mp4,
                    start_sec=start_sec,
                    duration_sec=effective_dur,
                    width=request.width,
                    height=request.height,
                    fps=request.fps,
                    custom_scene_blend=custom_scene_blend,
                )
        except Exception as exc:
            raise PreviewRenderError(f"Clip preview render failed: {exc}") from exc
        elapsed = round(time.perf_counter() - t0, 3)
        self._mark_preview_ready(project_id)
        return self._clip_artifact(
            cache_key=cache_key,
            cache_hit=False,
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
        if not _SAFE_FILENAME_RE.fullmatch(filename):
            raise AssetNotFoundError(f"Invalid preview filename: {filename!r}")
        path = self._store.resolve_asset_path(project_id, f"previews/{filename}")
        if not path.is_file():
            raise AssetNotFoundError(f"Preview file not found: {filename}")
        return path, guess_media_type(path)
