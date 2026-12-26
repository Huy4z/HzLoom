"""Domain models for SongProject lifecycle, assets, and API contracts (Issue #12)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from hzloom.models import ClimaxWindow, HexColor
from hzloom.visual_components import VisualComponents

ProjectStatus = Literal[
    "draft",
    "assets_uploaded",
    "analyzed",
    "preview_ready",
    "rendered",
    "archived",
]
StepStatus = Literal["pending", "running", "completed", "failed"]
CoverSource = Literal["none", "uploaded", "embedded"]
BackgroundSource = Literal["none", "uploaded", "cover_reuse"]
MetadataSource = Literal["tags", "filename_fallback", "manual"]
TrackMetadataField = Literal["title", "artist", "genre"]
TRACK_METADATA_FIELDS: tuple[TrackMetadataField, ...] = ("title", "artist", "genre")

PROJECT_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$"


def utc_now() -> datetime:
    """Return current timezone-aware UTC timestamp."""
    return datetime.now(UTC)


class ProjectTrackInfo(BaseModel):
    """Editable track metadata associated with a SongProject."""

    title: str = ""
    artist: str = ""
    genre: str = "Electronic"
    duration_sec: float | None = Field(default=None, gt=0.0)
    sample_rate: int | None = Field(default=None, gt=0)
    channels: int | None = Field(default=None, ge=1)
    has_embedded_cover: bool = False
    source_filename: str | None = None
    metadata_source: MetadataSource = "filename_fallback"
    manual_fields: list[TrackMetadataField] = Field(default_factory=list)

    def protected_fields(self) -> set[TrackMetadataField]:
        """Return track fields explicitly hand-edited by the user (legacy-compatible)."""
        if self.manual_fields:
            return set(self.manual_fields)
        if self.metadata_source == "manual":
            return set(TRACK_METADATA_FIELDS)
        return set()


class ProjectAssets(BaseModel):
    """Project-relative asset references and cover/background fallback state."""

    audio_filename: str | None = None
    audio_relpath: str | None = None
    cover_filename: str | None = None
    cover_relpath: str | None = None
    cover_source: CoverSource = "none"
    background_filename: str | None = None
    background_relpath: str | None = None
    background_source: BackgroundSource = "none"

    @property
    def effective_background_relpath(self) -> str | None:
        """Return active background image relpath (explicit upload or cover reuse)."""
        if self.background_source == "uploaded" and self.background_relpath:
            return self.background_relpath
        if self.background_source == "cover_reuse" and self.cover_relpath:
            return self.cover_relpath
        return None

    @property
    def uses_default_music_icon(self) -> bool:
        """True when neither embedded cover nor uploaded cover is available."""
        return self.cover_source == "none"

    @property
    def needs_cover_reminder(self) -> bool:
        """True when audio is present without embedded or uploaded cover art."""
        return self.audio_relpath is not None and self.cover_source == "none"


class AudioOverview(BaseModel):
    """Compact audio analysis summary cached inside SongProject for instant UI loading."""

    bpm: float = Field(gt=0.0)
    duration_sec: float = Field(gt=0.0)
    fps: int = Field(ge=1, le=240)
    num_frames: int = Field(ge=1)
    bands_count: int = Field(ge=8, le=256)
    climax: ClimaxWindow
    loudness_curve: list[float] = Field(default_factory=list)
    bass_curve: list[float] = Field(default_factory=list)
    cover_palette: list[HexColor] = Field(default_factory=lambda: ["#FF2244", "#38E4FF", "#101420"])
    beat_count: int = Field(default=0, ge=0)
    stems_enabled: bool = False
    stems_available: list[str] = Field(default_factory=list)
    analyzed_at: datetime = Field(default_factory=utc_now)


class ProjectPipelineSteps(BaseModel):
    """Explicit linear step states for the music visualization pipeline."""

    upload: StepStatus = "pending"
    analyze: StepStatus = "pending"
    ai_kickstart: StepStatus = "pending"
    preview: StepStatus = "pending"
    render: StepStatus = "pending"


LogLevel = Literal["info", "warning", "error"]
AiKickstartStatus = Literal["not_run", "applied", "fallback", "skipped"]
AiKickstartSource = Literal["none", "llm", "deterministic_fallback"]


class PipelineLogEntry(BaseModel):
    """Structured pipeline execution log entry surfaced in the workbench."""

    timestamp: datetime = Field(default_factory=utc_now)
    step: str = Field(min_length=1, max_length=64)
    level: LogLevel = "info"
    message: str = Field(min_length=1, max_length=1000)


class AiKickstartState(BaseModel):
    """Outcome metadata for the optional AI kickstart step."""

    status: AiKickstartStatus = "not_run"
    source: AiKickstartSource = "none"
    rationale: str = ""
    model: str | None = None
    warning: str | None = None
    updated_at: datetime | None = None


class PublishingNotesResponse(BaseModel):
    """Free-form PublishingNotes (`notes.md`) response with zero rigid validation."""

    content: str = ""
    notes_relpath: str = "notes.md"
    notes_version: int = Field(default=1, ge=1)
    updated_at: datetime | None = None


class UpdatePublishingNotesRequest(BaseModel):
    """Free-form PublishingNotes update payload (empty text is valid)."""

    content: str = Field(default="", max_length=100_000)
    expected_notes_version: int | None = Field(default=None, ge=1)


class EscapeHatchState(BaseModel):
    """Metadata tracking optional manual Blender editing (BlenderEscapeHatch)."""

    scene_blend_relpath: str | None = None
    is_custom_edited: bool = False
    exported_sha256: str | None = None
    exported_mtime_ns: int | None = None
    exported_size_bytes: int | None = None
    exported_at: datetime | None = None
    last_detected_sha256: str | None = None
    last_detected_mtime_ns: int | None = None
    last_detected_at: datetime | None = None
    use_custom_scene_for_render: bool = False
    bound_template_id: str | None = None
    bound_visual_components: VisualComponents | None = None


RenderPresetId = Literal["1080p60", "1080p30", "2k60", "2k30", "4k60", "4k30"]
RenderJobStatus = Literal[
    "idle",
    "queued",
    "rendering_frames",
    "encoding",
    "completed",
    "cancelled",
    "failed",
]
RenderJobPhase = Literal[
    "idle",
    "queued",
    "preparing",
    "rendering_frames",
    "encoding",
    "verifying",
    "cancelling",
    "needs_resubmit",
    "interrupted",
    "completed",
    "cancelled",
    "failed",
]
RenderRecoveryStatus = Literal[
    "none",
    "needs_resubmit",
    "resumable",
    "encode_ready",
    "not_resumable",
    "running_external",
]


class RecoverableRenderJob(BaseModel):
    """Verifiable persisted render job summary eligible for resume or explicit encode-only."""

    job_id: str
    preset: RenderPresetId
    width: int = Field(ge=320, le=3840)
    height: int = Field(ge=180, le=2160)
    fps: int = Field(ge=15, le=120)
    total_frames: int = Field(default=0, ge=0)
    valid_frames: int = Field(default=0, ge=0)
    missing_frames: int = Field(default=0, ge=0)
    invalid_frames: int = Field(default=0, ge=0)
    frames_dir_relpath: str
    template_id: str | None = None
    scene_source: Literal["workbench", "custom_scene"] = "workbench"
    audio_filename: str | None = None
    audio_sha256: str | None = None
    matches_current_inputs: bool = False
    can_resume: bool = False
    can_encode_only: bool = False
    reason: str | None = None
    updated_at: datetime | None = None


class RenderState(BaseModel):
    """Full-track MP4 render job state, frame progress, and resume metadata."""

    job_id: str | None = None
    status: RenderJobStatus = "idle"
    phase: RenderJobPhase = "idle"
    preset: RenderPresetId = "1080p60"
    scene_source: Literal["workbench", "custom_scene"] = "workbench"
    width: int = Field(default=1920, ge=320, le=3840)
    height: int = Field(default=1080, ge=180, le=2160)
    fps: int = Field(default=60, ge=15, le=120)
    png_compression: int = Field(default=15, ge=0, le=100)
    total_frames: int = Field(default=0, ge=0)
    completed_frames: int = Field(default=0, ge=0)
    skipped_frames: int = Field(default=0, ge=0)
    progress_pct: float = Field(default=0.0, ge=0.0, le=100.0)
    stage_message: str = ""
    error: str | None = None
    output_relpath: str | None = None
    output_url: str | None = None
    frames_dir_relpath: str | None = None
    resumed: bool = False
    queue_position: int | None = None
    ahead_count: int = Field(default=0, ge=0)
    queued_at: datetime | None = None
    execution_started_at: datetime | None = None
    queue_wait_sec: float = Field(default=0.0, ge=0.0)
    execution_elapsed_sec: float = Field(default=0.0, ge=0.0)
    last_progress_at: datetime | None = None
    cancel_requested_at: datetime | None = None
    verification_summary: str | None = None
    recovery_status: RenderRecoveryStatus = "none"
    can_resume: bool = False
    can_encode_only: bool = False
    valid_frames: int = Field(default=0, ge=0)
    missing_frames: int = Field(default=0, ge=0)
    invalid_frames: int = Field(default=0, ge=0)
    resume_reason: str | None = None
    recoverable_jobs: list[RecoverableRenderJob] = Field(default_factory=list)
    started_at: datetime | None = None
    finished_at: datetime | None = None

    @model_validator(mode="after")
    def _sync_default_phase(self) -> RenderState:
        if self.phase == "idle" and self.status != "idle":
            self.phase = self.status
        return self


class PublishedPreviewRecord(BaseModel):
    """Explicitly published TruePreview artifact eligible for public HTTP serving."""

    kind: Literal["frame", "clip"]
    cache_key: str
    filename: str
    relpath: str
    media_type: Literal["image/png", "video/mp4"]
    created_at: datetime = Field(default_factory=utc_now)
    last_accessed_at: datetime | None = None


class PublishedOutputRecord(BaseModel):
    """Explicitly published final MP4 output eligible for public HTTP serving."""

    job_id: str | None = None
    preset: RenderPresetId | None = None
    filename: str
    relpath: str
    media_type: Literal["video/mp4"] = "video/mp4"
    published_at: datetime = Field(default_factory=utc_now)


class AiAppliedFieldChange(BaseModel):
    """Single applied AI field change with before/after values (used for safe undo in #48)."""

    field: str
    before: Any = None
    after: Any = None


class AiTuneSnapshot(BaseModel):
    """Pre-tune project parameter snapshot enabling one-click undo of the last AI tune."""

    template_id: str
    visual_components: VisualComponents
    track: ProjectTrackInfo
    instruction: str = Field(default="", max_length=2000)
    applied_changes: list[AiAppliedFieldChange] = Field(default_factory=list)
    base_edit_version: int | None = None
    applied_edit_version: int | None = None
    source: Literal["ai_tune", "ai_kickstart"] = "ai_tune"
    created_at: datetime = Field(default_factory=utc_now)


AiTuneStatus = Literal["applied", "rejected", "unconfigured", "error"]


class AiTuneRequest(BaseModel):
    """Natural language parameter tuning instruction for the sidebar AI Agent."""

    instruction: str = Field(min_length=1, max_length=2000)
    expected_edit_version: int | None = Field(default=None, ge=1)
    authorized_sensitive_fields: list[str] = Field(default_factory=list)

    @field_validator("instruction")
    @classmethod
    def _strip_instruction(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("调参指令不能为空")
        return cleaned


class SongProject(BaseModel):
    """Root aggregate representing a single music visualization project (`SongProject`)."""

    schema_version: str = "1.0"
    project_id: str = Field(pattern=PROJECT_ID_PATTERN)
    version: int = Field(default=1, ge=1)
    edit_version: int = Field(default=1, ge=1)
    notes_version: int = Field(default=1, ge=1)
    notes_updated_at: datetime | None = None
    name: str = Field(min_length=1, max_length=200)
    status: ProjectStatus = "draft"
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)
    archived: bool = False
    template_id: str = "cyber-hud"
    visual_components: VisualComponents = Field(default_factory=VisualComponents)
    recommended_preview_window: ClimaxWindow | None = None
    track: ProjectTrackInfo = Field(default_factory=ProjectTrackInfo)
    assets: ProjectAssets = Field(default_factory=ProjectAssets)
    audio_overview: AudioOverview | None = None
    audio_features_relpath: str | None = None
    steps: ProjectPipelineSteps = Field(default_factory=ProjectPipelineSteps)
    ai_kickstart: AiKickstartState = Field(default_factory=AiKickstartState)
    pipeline_logs: list[PipelineLogEntry] = Field(default_factory=list)
    escape_hatch: EscapeHatchState = Field(default_factory=EscapeHatchState)
    render_state: RenderState = Field(default_factory=RenderState)
    published_previews: list[PublishedPreviewRecord] = Field(default_factory=list)
    current_frame_preview: str | None = None
    current_clip_preview: str | None = None
    published_outputs: list[PublishedOutputRecord] = Field(default_factory=list)
    last_ai_tune_snapshot: AiTuneSnapshot | None = None
    notes_relpath: str = "notes.md"


COVER_REMINDER_MESSAGE = (
    "未检测到音频内嵌封面且尚未上传封面图，渲染将默认使用简约音乐图标占位；"
    "建议上传封面图以获得更佳视觉效果（不阻塞后续制作）。"
)


class CreateProjectRequest(BaseModel):
    """Payload to create a new SongProject."""

    name: str | None = Field(default=None, max_length=200)
    template_id: str = Field(default="cyber-hud", min_length=1, max_length=64)

    @field_validator("template_id")
    @classmethod
    def _strip_template_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("template_id must not be blank")
        return cleaned


class TrackUpdatePatch(BaseModel):
    """Partial update for editable track metadata fields."""

    title: str | None = Field(default=None, max_length=200)
    artist: str | None = Field(default=None, max_length=200)
    genre: str | None = Field(default=None, max_length=100)


class UpdateProjectRequest(BaseModel):
    """Partial update payload for a SongProject."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    template_id: str | None = Field(default=None, min_length=1, max_length=64)
    visual_components: VisualComponents | None = None
    reset_components_to_template: bool = False
    track: TrackUpdatePatch | None = None
    expected_edit_version: int | None = Field(default=None, ge=1)

    @field_validator("name", "template_id")
    @classmethod
    def _reject_blank(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field must not be blank")
        return cleaned


class ProjectAssetUrls(BaseModel):
    """HTTP URLs for streaming project-scoped media assets in the Web workbench."""

    audio: str | None = None
    cover: str | None = None
    background: str | None = None
    effective_background: str | None = None


class ProjectDetailResponse(SongProject):
    """API response view of a SongProject enriched with resolved media & reminder hints."""

    effective_background_relpath: str | None = None
    uses_default_music_icon: bool = True
    needs_cover_reminder: bool = False
    cover_reminder_message: str | None = None
    can_undo_ai_tune: bool = False
    asset_urls: ProjectAssetUrls = Field(default_factory=ProjectAssetUrls)

    @classmethod
    def from_project(cls, project: SongProject) -> ProjectDetailResponse:
        pid = project.project_id
        ver = project.version
        eff_bg = project.assets.effective_background_relpath
        needs_reminder = project.assets.needs_cover_reminder
        urls = ProjectAssetUrls(
            audio=f"/api/projects/{pid}/files/audio?v={ver}"
            if project.assets.audio_relpath
            else None,
            cover=f"/api/projects/{pid}/files/cover?v={ver}"
            if project.assets.cover_relpath
            else None,
            background=f"/api/projects/{pid}/files/background?v={ver}"
            if project.assets.background_relpath
            else None,
            effective_background=f"/api/projects/{pid}/files/effective_background?v={ver}"
            if eff_bg
            else None,
        )
        return cls(
            **project.model_dump(),
            effective_background_relpath=eff_bg,
            uses_default_music_icon=project.assets.uses_default_music_icon,
            needs_cover_reminder=needs_reminder,
            cover_reminder_message=COVER_REMINDER_MESSAGE if needs_reminder else None,
            can_undo_ai_tune=project.last_ai_tune_snapshot is not None,
            asset_urls=urls,
        )


class ProjectListResponse(BaseModel):
    """Paginated list response for historical SongProjects."""

    items: list[ProjectDetailResponse]
    total: int = Field(ge=0)


class TemplateSummaryResponse(BaseModel):
    """Public metadata for a discoverable Blender TemplatePack."""

    template_id: str
    version: str
    name: str
    description: str
    style_tags: list[str]
    aspect_ratio: str
    default_resolution: tuple[int, int]
    default_fps: int
    default_components: VisualComponents


class TemplateListResponse(BaseModel):
    """List of available TemplatePacks for the Web workbench."""

    items: list[TemplateSummaryResponse]


class AiTuneResponse(BaseModel):
    """Structured result of a natural language AI parameter tuning request."""

    status: AiTuneStatus
    applied: bool
    message: str
    patch: dict[str, Any] = Field(default_factory=dict)
    changed_fields: list[str] = Field(default_factory=list)
    can_undo: bool = False
    suggest_preview: bool = False
    project: ProjectDetailResponse


AiUndoStatus = Literal["reverted", "conflict", "nothing_to_undo"]


class AiUndoConflictField(BaseModel):
    """Field modified after the last AI apply, blocking safe undo without writing."""

    field: str
    label: str
    ai_before: Any = None
    ai_after: Any = None
    current: Any = None


class AiTuneUndoResponse(BaseModel):
    """Result of reverting the most recent AI parameter tuning operation."""

    reverted: bool
    status: AiUndoStatus = "reverted"
    message: str
    restored_fields: list[str] = Field(default_factory=list)
    conflict_fields: list[str] = Field(default_factory=list)
    conflicts: list[AiUndoConflictField] = Field(default_factory=list)
    can_undo: bool = False
    project: ProjectDetailResponse
