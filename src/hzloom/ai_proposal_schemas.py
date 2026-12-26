"""Structured AI proposal schemas, error type, and shared labels."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from hzloom.ai_agent import AiPreviewWindowSuggestion, AiTrackSuggestion
from hzloom.models import ClimaxWindow
from hzloom.project_models import (
    AiAppliedFieldChange,
    ProjectDetailResponse,
    ProjectTrackInfo,
    PublishingNotesResponse,
    SongProject,
)
from hzloom.visual_components import VisualComponents

AiDiffCategory = Literal["visual_component", "preview_window", "template", "track_metadata"]
AiProposalStatus = Literal["ready", "fallback", "rejected", "unconfigured", "error"]
AiProposalSource = Literal["llm", "deterministic_fallback", "none"]
NotesApplyAction = Literal["none", "append", "replace"]

SENSITIVE_AI_FIELDS: frozenset[str] = frozenset(
    {"template_id", "track.title", "track.artist", "track.genre"}
)

_FIELD_LABELS: dict[str, str] = {
    "template_id": "母版模板",
    "track.title": "曲目名称",
    "track.artist": "歌手 / 创作者",
    "track.genre": "流派标签",
    "recommended_preview_window": "推荐试看段",
    "visual_components.background.mode": "背景模式",
    "visual_components.background.blur_strength": "背景模糊强度",
    "visual_components.background.bass_zoom_strength": "低音缩放幅度",
    "visual_components.cover.shape": "封面框形状",
    "visual_components.cover.rect": "封面布局框",
    "visual_components.cover.show_border": "封面边框",
    "visual_components.cover.glow_enabled": "封面光晕",
    "visual_components.spectrum.style": "频谱形态",
    "visual_components.spectrum.rect": "频谱布局框",
    "visual_components.spectrum.primary_color": "频谱主色",
    "visual_components.spectrum.secondary_color": "频谱辅色",
    "visual_components.spectrum.sensitivity": "频谱灵敏度",
    "visual_components.text_overlay.style": "文字层风格",
    "visual_components.text_overlay.rect": "文字层布局框",
    "visual_components.text_overlay.primary_color": "文字主色",
    "visual_components.text_overlay.show_progress": "显示进度条",
    "visual_components.effects.bloom_intensity": "光学辉光强度",
    "visual_components.effects.floating_particles": "悬浮氛围粒子",
    "visual_components.effects.bass_shake": "低音镜头震动",
    "visual_components.effects.chromatic_aberration": "色差强度",
}


class AiProposalValidationError(ValueError):
    """Raised when an AI proposal or apply payload violates validation or authorization rules."""


class AiProposalPatch(BaseModel):
    """Strictly validated patch payload accepted by AI propose/apply endpoints."""

    model_config = ConfigDict(extra="forbid")

    template_id: str | None = Field(default=None, min_length=1, max_length=64)
    visual_components: dict[str, Any] = Field(default_factory=dict)
    track: AiTrackSuggestion | None = None
    recommended_preview_window: AiPreviewWindowSuggestion | None = None


class AiFieldDiff(BaseModel):
    """Single field-level before -> after difference presented for user confirmation."""

    field: str
    category: AiDiffCategory
    label: str
    before: Any = None
    after: Any = None
    sensitive: bool = False
    protected_hand_edit: bool = False
    default_selected: bool = True


class AiTuneProposalRequest(BaseModel):
    """Request payload for previewing AI natural-language parameter changes without writing."""

    instruction: str = Field(min_length=1, max_length=2000)

    @field_validator("instruction")
    @classmethod
    def _strip_instruction(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("调参指令不能为空")
        return cleaned


class AiTuneProposalResponse(BaseModel):
    """Non-mutating AI tune suggestion containing field-level diffs and base edit version."""

    status: AiProposalStatus
    can_apply: bool
    message: str
    project_id: str
    base_edit_version: int
    instruction: str
    patch: dict[str, Any] = Field(default_factory=dict)
    diffs: list[AiFieldDiff] = Field(default_factory=list)
    sensitive_fields: list[str] = Field(default_factory=list)
    protected_fields: list[str] = Field(default_factory=list)


class AiTuneApplyRequest(BaseModel):
    """Explicit user-confirmed application of a previously proposed AI tune patch."""

    model_config = ConfigDict(extra="forbid")

    expected_edit_version: int = Field(ge=1)
    instruction: str = Field(default="", max_length=2000)
    patch: dict[str, Any]
    selected_fields: list[str] | None = None
    authorized_sensitive_fields: list[str] = Field(default_factory=list)
    expected_before: dict[str, Any] | None = None


class AiKickstartProposalResponse(BaseModel):
    """Non-mutating AI kickstart suggestion with diffs and copyable notes draft."""

    status: AiProposalStatus
    source: AiProposalSource
    can_apply: bool
    model: str | None = None
    rationale: str = ""
    warning: str | None = None
    project_id: str
    base_edit_version: int
    base_notes_version: int
    patch: dict[str, Any] = Field(default_factory=dict)
    diffs: list[AiFieldDiff] = Field(default_factory=list)
    sensitive_fields: list[str] = Field(default_factory=list)
    protected_fields: list[str] = Field(default_factory=list)
    notes_draft: str = ""
    existing_notes_non_empty: bool = False


class AiKickstartApplyRequest(BaseModel):
    """Explicit user-confirmed application of an AI kickstart suggestion and/or notes draft."""

    model_config = ConfigDict(extra="forbid")

    expected_edit_version: int = Field(ge=1)
    expected_notes_version: int | None = Field(default=None, ge=1)
    patch: dict[str, Any] = Field(default_factory=dict)
    selected_fields: list[str] | None = None
    authorized_sensitive_fields: list[str] = Field(default_factory=list)
    expected_before: dict[str, Any] | None = None
    notes_action: NotesApplyAction = "none"
    notes_draft: str | None = Field(default=None, max_length=100_000)
    source: AiProposalSource = "llm"
    model: str | None = None
    rationale: str = Field(default="", max_length=600)
    warning: str | None = Field(default=None, max_length=1000)


class AiKickstartApplyResponse(BaseModel):
    """Structured result of applying a confirmed AI kickstart proposal."""

    applied: bool
    notes_written: bool
    notes_action: NotesApplyAction
    message: str
    changed_fields: list[str] = Field(default_factory=list)
    can_undo: bool = False
    suggest_preview: bool = False
    project: ProjectDetailResponse
    notes: PublishingNotesResponse | None = None


@dataclass(frozen=True)
class ValidatedAiMutation:
    """Validated field updates and change log ready for atomic commit."""

    template_id: str
    visual_components: VisualComponents
    track: ProjectTrackInfo
    recommended_preview_window: ClimaxWindow | None
    applied_changes: list[AiAppliedFieldChange]
    changed_fields: list[str]
    applied_patch: dict[str, Any]


def is_sensitive_field(field: str) -> bool:
    """Return True if changing this field requires explicit user confirmation."""
    return field in SENSITIVE_AI_FIELDS


def field_label(field: str) -> str:
    """Return a concise human-readable Chinese label for a dotted AI field path."""
    return _FIELD_LABELS.get(field, field)


def is_default_auto_kickstart_eligible(
    project: SongProject,
    default_components: VisualComponents,
) -> bool:
    """Return True only when a project is still in its initial default state."""
    return (
        project.ai_kickstart.status == "not_run"
        and project.steps.ai_kickstart == "pending"
        and not project.escape_hatch.is_custom_edited
        and project.visual_components == default_components
    )
