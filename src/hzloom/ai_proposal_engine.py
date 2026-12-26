"""Diffing, strict validation, and template-aware materialization for AI proposals."""

from __future__ import annotations

import math
from typing import Any, Literal

from pydantic import ValidationError

from hzloom.ai_agent import AiPreviewWindowSuggestion, AiTrackSuggestion
from hzloom.ai_proposal_schemas import (
    AiFieldDiff,
    AiProposalPatch,
    AiProposalValidationError,
    ValidatedAiMutation,
    field_label,
)
from hzloom.models import ClimaxWindow
from hzloom.project_models import (
    AiAppliedFieldChange,
    AiTuneSnapshot,
    SongProject,
    TrackMetadataField,
)
from hzloom.template_registry import TemplatePack
from hzloom.visual_components import VisualComponents, _deep_merge_dict

_PREVIEW_END_TOLERANCE_SEC = 0.05


def _flatten_visual_diffs(
    before: dict[str, Any],
    after: dict[str, Any],
    prefix: str = "visual_components",
    *,
    default_selected: bool = True,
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
                        default_selected=default_selected,
                    )
                )
        elif isinstance(before_val, dict) and isinstance(after_val, dict):
            diffs.extend(
                _flatten_visual_diffs(
                    before_val,
                    after_val,
                    path,
                    default_selected=default_selected,
                )
            )
        elif before_val != after_val:
            diffs.append(
                AiFieldDiff(
                    field=path,
                    category="visual_component",
                    label=field_label(path),
                    before=before_val,
                    after=after_val,
                    default_selected=default_selected,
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
    start = suggestion.start_sec
    end = suggestion.end_sec
    if not math.isfinite(start) or not math.isfinite(end):
        raise AiProposalValidationError("推荐试看段起止时间必须是有限数值")
    if start < 0.0 or start >= duration:
        raise AiProposalValidationError(f"推荐试看段起点 {start} 超出音频时长 [0, {duration:.2f})")
    if end <= start or end > duration + _PREVIEW_END_TOLERANCE_SEC:
        raise AiProposalValidationError(
            f"推荐试看段 [{start}, {end}] 超出音频时长 [0, {duration:.2f}]"
        )
    rounded_start = round(start, 3)
    rounded_end = round(min(end, duration), 3)
    rounded_duration = round(rounded_end - rounded_start, 3)
    if rounded_start < 0.0 or rounded_end <= rounded_start or rounded_duration <= 0.0:
        raise AiProposalValidationError("推荐试看段四舍五入到毫秒后区间无效，请调整起止时间")
    return ClimaxWindow(
        start_sec=rounded_start,
        end_sec=rounded_end,
        duration_sec=rounded_duration,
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


def _build_template_and_visual_diffs(
    project: SongProject,
    patch: AiProposalPatch,
    packs: dict[str, TemplatePack],
) -> list[AiFieldDiff]:
    next_template, validated = _resolve_candidate_template_and_components(project, patch, packs)
    template_changed = next_template != project.template_id
    diffs: list[AiFieldDiff] = []
    if template_changed:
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
    # Every visual diff from a patch that switches templates is coupled to the
    # template change: users must opt into template_id before any new-template
    # defaults (or template-derived overrides) can be written.
    diffs.extend(
        _flatten_visual_diffs(
            project.visual_components.model_dump(),
            validated.model_dump(),
            default_selected=not template_changed,
        )
    )
    return diffs


def _build_preview_window_diff(
    project: SongProject,
    suggestion: AiPreviewWindowSuggestion | None,
) -> AiFieldDiff | None:
    preview_window = _resolve_preview_window(project, suggestion)
    if preview_window is None or preview_window == project.recommended_preview_window:
        return None
    before_win = (
        project.recommended_preview_window.model_dump()
        if project.recommended_preview_window is not None
        else None
    )
    return AiFieldDiff(
        field="recommended_preview_window",
        category="preview_window",
        label=field_label("recommended_preview_window"),
        before=before_win,
        after=preview_window.model_dump(),
    )


def build_proposal_diffs(
    project: SongProject,
    patch: AiProposalPatch,
    packs: dict[str, TemplatePack],
    *,
    kickstart_mode: bool = False,
) -> tuple[list[AiFieldDiff], list[str]]:
    """Validate an AI proposal patch against current project state and build field diffs."""
    diffs = _build_template_and_visual_diffs(project, patch, packs)
    preview_diff = _build_preview_window_diff(project, patch.recommended_preview_window)
    if preview_diff is not None:
        diffs.append(preview_diff)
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


def _reject_ungated_template_visuals(
    project: SongProject,
    patch: AiProposalPatch,
    chosen: list[AiFieldDiff],
) -> None:
    """Reject visual changes from a template-switching patch unless template_id is selected."""
    template_changed = patch.template_id is not None and patch.template_id != project.template_id
    if not template_changed:
        return
    fields = {item.field for item in chosen}
    if "template_id" in fields:
        return
    if any(field.startswith("visual_components.") for field in fields):
        raise AiProposalValidationError(
            "该建议包含模板切换引起的视觉组件变更，必须同时选择并授权 template_id 才能应用。"
        )


def _materialize_chosen_diffs(
    project: SongProject,
    chosen: list[AiFieldDiff],
    packs: dict[str, TemplatePack],
) -> tuple[str, dict[str, Any], dict[str, Any], ClimaxWindow | None, dict[str, Any]]:
    next_template = project.template_id
    for item in chosen:
        if item.field == "template_id":
            next_template = str(item.after)
    template_changed = next_template != project.template_id
    # Selecting template_id materializes the new template's default components;
    # any selected visual diffs (including explicit overrides) layer on top.
    next_components_dict = (
        packs[next_template].manifest.resolved_default_components().model_dump()
        if template_changed
        else project.visual_components.model_dump()
    )
    next_track_updates: dict[str, Any] = {}
    next_window = project.recommended_preview_window
    applied_patch: dict[str, Any] = {}
    for item in chosen:
        if item.field == "template_id":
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


def _build_applied_changes(
    project: SongProject,
    chosen: list[AiFieldDiff],
    *,
    next_template: str,
    next_components: VisualComponents,
) -> list[AiAppliedFieldChange]:
    applied: list[AiAppliedFieldChange] = []
    if next_template != project.template_id:
        applied.append(
            AiAppliedFieldChange(
                field="template_id",
                before=project.template_id,
                after=next_template,
            )
        )
    # Record every actual visual change from a template switch so safe undo
    # restores the exact pre-AI look rather than a hybrid of old and new templates.
    visual_diffs = _flatten_visual_diffs(
        project.visual_components.model_dump(), next_components.model_dump()
    )
    applied.extend(
        AiAppliedFieldChange(field=item.field, before=item.before, after=item.after)
        for item in visual_diffs
    )
    for item in chosen:
        if item.field == "template_id" or item.field.startswith("visual_components."):
            continue
        applied.append(AiAppliedFieldChange(field=item.field, before=item.before, after=item.after))
    return applied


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
    _reject_ungated_template_visuals(project, patch, chosen)
    if not chosen and not allow_empty:
        raise AiProposalValidationError("未选择任何可应用的有效参数变更")
    next_template, comp_dict, track_updates, next_window, applied_patch = _materialize_chosen_diffs(
        project, chosen, packs
    )
    try:
        validated_components = VisualComponents.model_validate(comp_dict)
    except ValidationError as exc:
        raise AiProposalValidationError(f"应用后的视觉组件未通过强校验：{exc}") from exc

    next_track = project.track.model_copy(update=track_updates) if track_updates else project.track
    applied_changes = _build_applied_changes(
        project,
        chosen,
        next_template=next_template,
        next_components=validated_components,
    )
    return ValidatedAiMutation(
        template_id=next_template,
        visual_components=validated_components,
        track=next_track,
        recommended_preview_window=next_window,
        applied_changes=applied_changes,
        changed_fields=[change.field for change in applied_changes],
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
