"""Shared request/response models, errors, and runner protocol for TruePreview."""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Literal, Protocol

from pydantic import BaseModel, Field

from hzloom.gpu_queue import GpuTaskStatus
from hzloom.preview_cache import PreviewKind
from hzloom.project_models import utc_now
from hzloom.visual_components import VisualComponents

PreviewJobStatus = GpuTaskStatus
PreviewSceneSource = Literal["workbench", "custom_scene"]


class FramePreviewRequest(BaseModel):
    """Request payload for on-demand single-frame Blender TruePreview."""

    frame_time_sec: float | None = Field(default=None, ge=0.0)
    width: int = Field(default=1280, ge=320, le=3840)
    height: int = Field(default=720, ge=180, le=2160)
    force: bool = False
    scene_source: PreviewSceneSource | None = None
    use_custom_scene: bool | None = None
    expected_edit_version: int | None = Field(default=None, ge=1)


class ClipPreviewRequest(BaseModel):
    """Request payload for on-demand 5-8s audio-synced Blender TruePreview clip."""

    start_sec: float | None = Field(default=None, ge=0.0)
    duration_sec: float = Field(default=5.0, ge=1.0, le=8.0)
    width: int = Field(default=1280, ge=320, le=3840)
    height: int = Field(default=720, ge=180, le=2160)
    fps: int = Field(default=30, ge=15, le=60)
    force: bool = False
    scene_source: PreviewSceneSource | None = None
    use_custom_scene: bool | None = None
    expected_edit_version: int | None = Field(default=None, ge=1)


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
    scene_source: PreviewSceneSource = "workbench"
    elapsed_sec: float = Field(ge=0.0)
    created_at: datetime = Field(default_factory=utc_now)


class PreviewJobResponse(BaseModel):
    """API response representing an asynchronous queued/running/finished preview job."""

    job_id: str
    project_id: str
    kind: PreviewKind
    status: PreviewJobStatus
    queue_position: int | None = None
    ahead_count: int = Field(default=0, ge=0)
    cache_key: str
    cache_hit: bool = False
    coalesced: bool = False
    force: bool = False
    source_edit_version: int = Field(ge=1)
    scene_source: PreviewSceneSource = "workbench"
    use_custom_scene: bool = False
    frame_time_sec: float | None = None
    start_sec: float | None = None
    duration_sec: float | None = None
    width: int
    height: int
    fps: int | None = None
    artifact: PreviewArtifactResponse | None = None
    error: str | None = None
    created_at: datetime = Field(default_factory=utc_now)
    started_at: datetime | None = None
    finished_at: datetime | None = None


class PreviewJobListResponse(BaseModel):
    """List of preview jobs associated with a project."""

    items: list[PreviewJobResponse] = Field(default_factory=list)


class PreviewRenderError(RuntimeError):
    """Raised when Blender/FFmpeg preview rendering fails."""


class PreviewJobNotFoundError(LookupError):
    """Raised when a preview job ID does not exist for the given project."""


class PreviewJobCancelledError(RuntimeError):
    """Raised when a preview job is cancelled while a synchronous caller is waiting."""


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
        cancel_event: threading.Event | None = None,
        stall_timeout_sec: float | None = None,
        on_process_started: Callable[[int], Callable[[], None] | None] | None = None,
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
        cancel_event: threading.Event | None = None,
        stall_timeout_sec: float | None = None,
        on_process_started: Callable[[int], Callable[[], None] | None] | None = None,
    ) -> None: ...
