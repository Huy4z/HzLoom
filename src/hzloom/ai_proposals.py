"""Structured AI proposal schemas, field-level diffing, and strict write validation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from hzloom.ai_agent import AiPreviewWindowSuggestion, AiTrackSuggestion
from hzloom.models import ClimaxWindow
from hzloom.project_models import (
    AiAppliedFieldChange,
    AiTuneSnapshot,
    ProjectDetailResponse,
    ProjectTrackInfo,
    PublishingNotesResponse,
    SongProject,
    TrackMetadataField,
)
from hzloom.template_registry import TemplatePack
from hzloom.visual_components import VisualComponents, _deep_merge_dict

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


def _flatten_visual_diffs(
    before: dict[str, Any],
    after: dict[str, Any],
    prefix: str = "visual_components",
) -> list[AiFieldDiff]:
    diffs: list[AiFieldDiff] = []
    for key, after_val in after.items():
        path = f"{prefix}.{key}"
        before_val = before.get(key)
        if key == "rect":
            if before_val != after_val:
                diffs.append(
                    AiFieldDiff(
                        field=path,
                        category="visual_component",
                        label=field_label(path),
                        before=before_val,
                        after=after_val,
                    )
                )
        elif isinstance(before_val, dict) and isinstance(after_val, dict):
            diffs.extend(_flatten_visual_diffs(before_val, after_val, path))
        elif before_val != after_val:
            diffs.append(
                AiFieldDiff(
                    field=path,
                    category="visual_component",
                    label=field_label(path),
                    before=before_val,
                    after=after_val,
                )
            )
    return diffs


def _resolve_preview_window(
    project: SongProject,
    suggestion: AiPreviewWindowSuggestion | None,
) -> ClimaxWindow | None:
    if suggestion is None:
        return None
    if project.audio_overview is None:
        raise AiProposalValidationError("尚未完成音频分析，无法设置推荐试看段")
    duration = project.audio_overview.duration_sec
    if suggestion.end_sec <= suggestion.start_sec or suggestion.end_sec > duration + 0.05:
        raise AiProposalValidationError(
            f"推荐试看段 [{suggestion.start_sec}, {suggestion.end_sec}] "
            f"超出音频时长 [0, {duration:.2f}]"
        )
    clamped_end = min(suggestion.end_sec, duration)
    return ClimaxWindow(
        start_sec=round(suggestion.start_sec, 3),
        end_sec=round(clamped_end, 3),
        duration_sec=round(clamped_end - suggestion.start_sec, 3),
        energy_score=project.audio_overview.climax.energy_score,
    )


def _track_field_candidates(
    project: SongProject,
    suggestion: AiTrackSuggestion | None,
    *,
    kickstart_mode: bool,
) -> tuple[list[AiFieldDiff], list[str]]:
    if suggestion is None:
        return [], []
    protected = project.track.protected_fields()
    diffs: list[AiFieldDiff] = []
    protected_paths: list[str] = []
    entries: list[tuple[TrackMetadataField, str | None]] = [
        ("title", suggestion.title),
        ("artist", suggestion.artist),
        ("genre", suggestion.genre),
    ]
    for key, raw_val in entries:
        if raw_val is None:
            continue
        cleaned = raw_val.strip()
        if key == "genre":
            cleaned = cleaned or "Electronic"
        current_val = getattr(project.track, key)
        if cleaned == current_val:
            continue
        path = f"track.{key}"
        is_hand_edited = key in protected
        if is_hand_edited:
            protected_paths.append(path)
        if kickstart_mode and (
            is_hand_edited
            or (bool(current_val.strip()) and project.track.metadata_source == "tags")
        ):
            continue
        diffs.append(
            AiFieldDiff(
                field=path,
                category="track_metadata",
                label=field_label(path),
                before=current_val,
                after=cleaned,
                sensitive=True,
                protected_hand_edit=is_hand_edited,
                default_selected=False,
            )
        )
    return diffs, protected_paths


def _resolve_candidate_template_and_components(
    project: SongProject,
    patch: AiProposalPatch,
    packs: dict[str, TemplatePack],
) -> tuple[str, VisualComponents]:
    next_template = project.template_id
    base_components = project.visual_components.model_dump()
    if patch.template_id is not None:
        if patch.template_id not in packs:
            raise AiProposalValidationError(
                f"未知模板 template_id={patch.template_id!r}，可用模板：{sorted(packs.keys())}"
            )
        next_template = patch.template_id
        if next_template != project.template_id:
            base_components = (
                packs[next_template].manifest.resolved_default_components().model_dump()
            )
    merged = (
        _deep_merge_dict(base_components, patch.visual_components)
        if patch.visual_components
        else base_components
    )
    try:
        validated = VisualComponents.model_validate(merged)
    except ValidationError as exc:
        raise AiProposalValidationError(f"视觉组件参数未通过校验：{exc}") from exc
    return next_template, validated


def build_proposal_diffs(
    project: SongProject,
    patch: AiProposalPatch,
    packs: dict[str, TemplatePack],
    *,
    kickstart_mode: bool = False,
) -> tuple[list[AiFieldDiff], list[str]]:
    """Validate an AI proposal patch against current project state and build field diffs."""
    next_template, validated_components = _resolve_candidate_template_and_components(
        project, patch, packs
    )
    diffs: list[AiFieldDiff] = []
    if next_template != project.template_id:
        diffs.append(
            AiFieldDiff(
                field="template_id",
                category="template",
                label=field_label("template_id"),
                before=project.template_id,
                after=next_template,
                sensitive=True,
                default_selected=False,
            )
        )
    diffs.extend(
        _flatten_visual_diffs(
            project.visual_components.model_dump(), validated_components.model_dump()
        )
    )
    preview_window = _resolve_preview_window(project, patch.recommended_preview_window)
    if preview_window is not None and preview_window != project.recommended_preview_window:
        before_win = (
            project.recommended_preview_window.model_dump()
            if project.recommended_preview_window is not None
            else None
        )
        diffs.append(
            AiFieldDiff(
                field="recommended_preview_window",
                category="preview_window",
                label=field_label("recommended_preview_window"),
                before=before_win,
                after=preview_window.model_dump(),
            )
        )
    track_diffs, protected_paths = _track_field_candidates(
        project, patch.track, kickstart_mode=kickstart_mode
    )
    diffs.extend(track_diffs)
    return diffs, protected_paths


def parse_proposal_patch(raw_patch: dict[str, Any]) -> AiProposalPatch:
    """Parse and strictly validate a raw patch dict, rejecting any unknown/disallowed keys."""
    if not isinstance(raw_patch, dict):
        raise AiProposalValidationError("AI 建议补丁必须是 JSON 对象")
    try:
        return AiProposalPatch.model_validate(raw_patch)
    except ValidationError as exc:
        raise AiProposalValidationError(f"AI 建议包含不允许的动作或非法字段：{exc}") from exc


def _set_nested_visual(target: dict[str, Any], field_path: str, value: Any) -> None:
    parts = field_path.split(".")[1:]
    cursor = target
    for segment in parts[:-1]:
        cursor = cursor.setdefault(segment, {})
    cursor[parts[-1]] = value


def _resolve_selected_diffs(
    diffs: list[AiFieldDiff],
    *,
    selected_fields: list[str] | None,
    authorized_sensitive_fields: list[str],
    expected_before: dict[str, Any] | None,
) -> list[AiFieldDiff]:
    diff_map = {item.field: item for item in diffs}
    if selected_fields is None:
        chosen = [item for item in diffs if item.default_selected]
    else:
        unknown = [field for field in selected_fields if field not in diff_map]
        if unknown:
            raise AiProposalValidationError(f"所选字段不在有效建议范围内：{', '.join(unknown)}")
        chosen = [diff_map[field] for field in dict.fromkeys(selected_fields)]

    authorized = set(authorized_sensitive_fields)
    unapproved = [item.field for item in chosen if item.sensitive and item.field not in authorized]
    if unapproved:
        raise AiProposalValidationError(
            f"以下敏感或手改字段需单独勾选授权后才可写入：{', '.join(unapproved)}"
        )

    if expected_before:
        for item in chosen:
            if item.field in expected_before and expected_before[item.field] != item.before:
                raise AiProposalValidationError(
                    f"字段 {item.field} 在等待确认期间已发生变化，请重新获取 AI 建议后再应用。"
                )
    return chosen


def _materialize_chosen_diffs(
    project: SongProject,
    chosen: list[AiFieldDiff],
) -> tuple[str, dict[str, Any], dict[str, Any], ClimaxWindow | None, dict[str, Any]]:
    next_template = project.template_id
    next_components_dict = project.visual_components.model_dump()
    next_track_updates: dict[str, Any] = {}
    next_window = project.recommended_preview_window
    applied_patch: dict[str, Any] = {}
    for item in chosen:
        if item.field == "template_id":
            next_template = str(item.after)
            applied_patch["template_id"] = next_template
        elif item.field.startswith("visual_components."):
            _set_nested_visual(next_components_dict, item.field, item.after)
            _set_nested_visual(
                applied_patch.setdefault("visual_components", {}), item.field, item.after
            )
        elif item.field.startswith("track."):
            key = item.field.split(".", 1)[1]
            next_track_updates[key] = item.after
            applied_patch.setdefault("track", {})[key] = item.after
        elif item.field == "recommended_preview_window":
            next_window = ClimaxWindow.model_validate(item.after)
            applied_patch["recommended_preview_window"] = {
                "start_sec": next_window.start_sec,
                "end_sec": next_window.end_sec,
            }
    return next_template, next_components_dict, next_track_updates, next_window, applied_patch


def validate_and_build_mutation(
    project: SongProject,
    raw_patch: dict[str, Any],
    packs: dict[str, TemplatePack],
    *,
    selected_fields: list[str] | None,
    authorized_sensitive_fields: list[str],
    expected_before: dict[str, Any] | None = None,
    kickstart_mode: bool = False,
    allow_empty: bool = False,
) -> ValidatedAiMutation:
    """Validate an entire proposal and materialize only the explicitly approved changes."""
    patch = parse_proposal_patch(raw_patch)
    diffs, _ = build_proposal_diffs(project, patch, packs, kickstart_mode=kickstart_mode)
    chosen = _resolve_selected_diffs(
        diffs,
        selected_fields=selected_fields,
        authorized_sensitive_fields=authorized_sensitive_fields,
        expected_before=expected_before,
    )
    if not chosen and not allow_empty:
        raise AiProposalValidationError("未选择任何可应用的有效参数变更")
    next_template, comp_dict, track_updates, next_window, applied_patch = _materialize_chosen_diffs(
        project, chosen
    )
    try:
        validated_components = VisualComponents.model_validate(comp_dict)
    except ValidationError as exc:
        raise AiProposalValidationError(f"应用后的视觉组件未通过强校验：{exc}") from exc

    next_track = project.track.model_copy(update=track_updates) if track_updates else project.track
    applied_changes = [
        AiAppliedFieldChange(field=item.field, before=item.before, after=item.after)
        for item in chosen
    ]
    return ValidatedAiMutation(
        template_id=next_template,
        visual_components=validated_components,
        track=next_track,
        recommended_preview_window=next_window,
        applied_changes=applied_changes,
        changed_fields=[item.field for item in chosen],
        applied_patch=applied_patch,
    )


def build_ai_snapshot(
    before_project: SongProject,
    mutation: ValidatedAiMutation,
    *,
    instruction: str,
    source: Literal["ai_tune", "ai_kickstart"],
) -> AiTuneSnapshot:
    """Create an extensible AI undo snapshot with exact field-level before/after records."""
    return AiTuneSnapshot(
        template_id=before_project.template_id,
        visual_components=before_project.visual_components.model_copy(deep=True),
        track=before_project.track.model_copy(deep=True),
        instruction=instruction,
        applied_changes=mutation.applied_changes,
        base_edit_version=before_project.edit_version,
        applied_edit_version=before_project.edit_version + 1,
        source=source,
    )
