"""Request/response schemas and errors for full-track MP4 render endpoints."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from hzloom.project_models import (
    PipelineLogEntry,
    ProjectDetailResponse,
    ProjectPipelineSteps,
    RenderPresetId,
    RenderState,
)
from hzloom.scene_source import SceneSource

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
    scene_source: SceneSource | None = None
    use_custom_scene: bool | None = None
    source_job_id: str | None = None
    png_compression: int = Field(default=15, ge=0, le=100)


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
    scene_source: SceneSource | None = None
    use_custom_scene: bool | None = None
    source_job_id: str | None = None


class StepRerunResponse(BaseModel):
    """Outcome of a single-step rerun request."""

    step: RerunStepName
    status: str
    message: str
    render_job: RenderJobResponse | None = None
    project: ProjectDetailResponse | None = None
