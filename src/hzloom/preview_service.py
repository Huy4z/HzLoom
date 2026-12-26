"""On-demand TruePreview service backed by the shared single-GPU FIFO queue."""

from __future__ import annotations

import shutil
import tempfile
import threading
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from hzloom.cache_cleanup import DEFAULT_PREVIEW_RETENTION_DAYS
from hzloom.ffmpeg_encoder import encode_frames_nvenc
from hzloom.gpu_queue import SharedGpuQueue
from hzloom.models import AudioFeatures, PreviewRenderConfig
from hzloom.overlay import OverlayAssets, build_overlay_assets
from hzloom.preview_cache import (
    PreviewKind as PreviewKind,
)
from hzloom.preview_cache import (
    compute_preview_cache_key as compute_preview_cache_key,
)
from hzloom.preview_cache import (
    file_fingerprint as _file_fingerprint,
)
from hzloom.preview_jobs import DEFAULT_SYNC_QUEUE_TIMEOUT_SEC, PreviewJobService
from hzloom.preview_models import (
    ClipPreviewRequest as ClipPreviewRequest,
)
from hzloom.preview_models import (
    FramePreviewRequest as FramePreviewRequest,
)
from hzloom.preview_models import (
    PreviewArtifactResponse as PreviewArtifactResponse,
)
from hzloom.preview_models import (
    PreviewJobCancelledError as PreviewJobCancelledError,
)
from hzloom.preview_models import (
    PreviewJobListResponse as PreviewJobListResponse,
)
from hzloom.preview_models import (
    PreviewJobNotFoundError as PreviewJobNotFoundError,
)
from hzloom.preview_models import (
    PreviewJobResponse as PreviewJobResponse,
)
from hzloom.preview_models import (
    PreviewRenderError as PreviewRenderError,
)
from hzloom.preview_models import (
    PreviewRunner as PreviewRunner,
)
from hzloom.process_control import DEFAULT_STALL_TIMEOUT_SEC
from hzloom.project_store_contract import ProjectStore
from hzloom.published_artifacts import open_published_preview
from hzloom.renderer import (
    load_template_pack,
    render_frame_sequence,
    render_single_frame,
)
from hzloom.visual_components import VisualComponents

__all__ = [
    "BlenderPreviewRunner",
    "ClipPreviewRequest",
    "FramePreviewRequest",
    "PreviewArtifactResponse",
    "PreviewJobCancelledError",
    "PreviewJobListResponse",
    "PreviewJobNotFoundError",
    "PreviewJobResponse",
    "PreviewKind",
    "PreviewRenderError",
    "PreviewRunner",
    "PreviewService",
    "_file_fingerprint",
    "compute_preview_cache_key",
]


class BlenderPreviewRunner:
    """Real Ubuntu Blender 5.x GPU + FFmpeg NVENC preview runner."""

    def __init__(self, templates_root: str | Path | None = None) -> None:
        self._templates_root = templates_root

    def _prepare_preview_overlay(
        self,
        *,
        work_dir: Path,
        template_id: str,
        audio_features_path: Path,
        cfg: PreviewRenderConfig,
        components: VisualComponents,
    ) -> tuple[AudioFeatures, OverlayAssets]:
        pack = load_template_pack(template_id, templates_root=self._templates_root)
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
        cancel_event: threading.Event | None = None,
        stall_timeout_sec: float | None = None,
        on_process_started: Callable[[int], Callable[[], None] | None] | None = None,
    ) -> None:
        del project_id, audio_path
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
            features, hud_assets = self._prepare_preview_overlay(
                work_dir=work_dir,
                template_id=template_id,
                audio_features_path=audio_features_path,
                cfg=cfg,
                components=components,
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
                templates_root=self._templates_root,
                cancel_event=cancel_event,
                stall_timeout_sec=stall_timeout_sec,
                on_process_started=on_process_started,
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
        cancel_event: threading.Event | None = None,
        stall_timeout_sec: float | None = None,
        on_process_started: Callable[[int], Callable[[], None] | None] | None = None,
    ) -> None:
        del project_id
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
            self._render_clip_in_workdir(
                work_dir=work_dir,
                template_id=template_id,
                components=components,
                audio_path=audio_path,
                audio_features_path=audio_features_path,
                cfg=cfg,
                output_mp4=output_mp4,
                start_sec=start_sec,
                duration_sec=duration_sec,
                custom_scene_blend=custom_scene_blend,
                cancel_event=cancel_event,
                stall_timeout_sec=stall_timeout_sec,
                on_process_started=on_process_started,
            )
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

    def _render_clip_in_workdir(
        self,
        *,
        work_dir: Path,
        template_id: str,
        components: VisualComponents,
        audio_path: Path,
        audio_features_path: Path,
        cfg: PreviewRenderConfig,
        output_mp4: Path,
        start_sec: float,
        duration_sec: float,
        custom_scene_blend: Path | None,
        cancel_event: threading.Event | None,
        stall_timeout_sec: float | None,
        on_process_started: Callable[[int], Callable[[], None] | None] | None,
    ) -> None:
        features, hud_assets = self._prepare_preview_overlay(
            work_dir=work_dir,
            template_id=template_id,
            audio_features_path=audio_features_path,
            cfg=cfg,
            components=components,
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
            templates_root=self._templates_root,
            cancel_event=cancel_event,
            stall_timeout_sec=stall_timeout_sec,
            on_process_started=on_process_started,
        )
        encode_frames_nvenc(
            frames_dir=frames_dir,
            audio_path=audio_path,
            output_mp4=output_mp4,
            fps=cfg.fps,
            start_sec=start_sec,
            duration_sec=duration_sec,
            cancel_event=cancel_event,
            stall_timeout_sec=stall_timeout_sec,
            on_process_started=on_process_started,
        )


class PreviewService:
    """Coordinates TruePreview rendering through the shared single-GPU queue."""

    def __init__(
        self,
        store: ProjectStore,
        *,
        runner: PreviewRunner | None = None,
        gpu_queue: SharedGpuQueue | None = None,
        now_fn: Callable[[], datetime] | None = None,
        retention_days: int = DEFAULT_PREVIEW_RETENTION_DAYS,
        sync_queue_timeout_sec: float = DEFAULT_SYNC_QUEUE_TIMEOUT_SEC,
        templates_root: str | Path | None = None,
        stall_timeout_sec: float = DEFAULT_STALL_TIMEOUT_SEC,
    ) -> None:
        self._store = store
        self._runner: PreviewRunner = runner or BlenderPreviewRunner(templates_root=templates_root)
        self._jobs = PreviewJobService(
            store=store,
            runner=self._runner,
            gpu_queue=gpu_queue,
            now_fn=now_fn,
            retention_days=retention_days,
            sync_queue_timeout_sec=sync_queue_timeout_sec,
            stall_timeout_sec=stall_timeout_sec,
        )

    @property
    def jobs(self) -> PreviewJobService:
        """Return the underlying async PreviewJobService."""
        return self._jobs

    def render_frame_preview(
        self,
        project_id: str,
        req: FramePreviewRequest | None = None,
    ) -> PreviewArtifactResponse:
        return self._jobs.render_frame_sync(project_id, req)

    def render_clip_preview(
        self,
        project_id: str,
        req: ClipPreviewRequest | None = None,
    ) -> PreviewArtifactResponse:
        return self._jobs.render_clip_sync(project_id, req)

    def resolve_preview_file(self, project_id: str, filename: str) -> tuple[Path, str]:
        media = open_published_preview(self._store, project_id, filename)
        try:
            return media.path, media.media_type
        finally:
            media.lease.release()
