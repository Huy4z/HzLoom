"""Field-level conflict-checked undo for the most recent AI modification (Spec #34 #48)."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from hzloom.ai_proposals import field_label
from hzloom.ai_template_discovery import discover_ai_template_ids
from hzloom.models import ClimaxWindow
from hzloom.project_models import (
    TRACK_METADATA_FIELDS,
    AiAppliedFieldChange,
    AiTuneUndoResponse,
    AiUndoConflictField,
    AiUndoStatus,
    PipelineLogEntry,
    ProjectDetailResponse,
    SongProject,
)
from hzloom.project_mutations import freeze_custom_scene_bindings
from hzloom.project_store import ProjectStore
from hzloom.visual_components import VisualComponents


@dataclass
class _UndoOutcome:
    status: AiUndoStatus = "nothing_to_undo"
    message: str = "当前没有可撤回的 AI 修改记录。"
    restored_fields: list[str] = field(default_factory=list)
    conflicts: list[AiUndoConflictField] = field(default_factory=list)


def _values_equal(left: Any, right: Any) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return math.isclose(float(left), float(right), rel_tol=1e-9, abs_tol=1e-9)
    if isinstance(left, dict) and isinstance(right, dict):
        if set(left.keys()) != set(right.keys()):
            return False
        return all(_values_equal(left[k], right[k]) for k in left)
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(
            _values_equal(a, b) for a, b in zip(left, right, strict=True)
        )
    return bool(left == right)


def _read_field_value(project: SongProject, field_path: str) -> tuple[bool, Any]:
    if field_path == "template_id":
        return True, project.template_id
    if field_path == "recommended_preview_window":
        win = project.recommended_preview_window
        return True, win.model_dump() if win is not None else None
    if field_path.startswith("track."):
        key = field_path.split(".", 1)[1]
        if key in TRACK_METADATA_FIELDS:
            return True, getattr(project.track, key)
        return False, None
    if field_path.startswith("visual_components."):
        cursor: Any = project.visual_components.model_dump()
        for segment in field_path.split(".")[1:]:
            if not isinstance(cursor, dict) or segment not in cursor:
                return False, None
            cursor = cursor[segment]
        return True, cursor
    return False, None


def _set_nested_visual(target: dict[str, Any], field_path: str, value: Any) -> bool:
    parts = field_path.split(".")[1:]
    if len(parts) < 2:
        return False
    cursor: Any = target
    for segment in parts[:-1]:
        if not isinstance(cursor, dict) or segment not in cursor:
            return False
        cursor = cursor[segment]
    if not isinstance(cursor, dict) or parts[-1] not in cursor:
        return False
    cursor[parts[-1]] = value
    return True


def _detect_conflicts(
    project: SongProject,
    changes: list[AiAppliedFieldChange],
) -> list[AiUndoConflictField]:
    conflicts: list[AiUndoConflictField] = []
    for change in changes:
        exists, current = _read_field_value(project, change.field)
        if not exists or not _values_equal(current, change.after):
            conflicts.append(
                AiUndoConflictField(
                    field=change.field,
                    label=field_label(change.field),
                    ai_before=change.before,
                    ai_after=change.after,
                    current=current,
                )
            )
    return conflicts


def _format_conflict_message(conflicts: list[AiUndoConflictField]) -> str:
    summary = "、".join(f"{item.label}（{item.field}）" for item in conflicts)
    return (
        "无法安全撤回最近一次 AI 修改：以下字段在 AI 应用后已被修改，"
        f"未写入任何撤回内容，已保留当前值：{summary}。"
    )


def _apply_field_restorations(
    latest: SongProject,
    changes: list[AiAppliedFieldChange],
    *,
    templates_root: str | Path | None,
) -> SongProject | None:
    next_template = latest.template_id
    comp_dict = latest.visual_components.model_dump()
    track_updates: dict[str, Any] = {}
    next_window = latest.recommended_preview_window
    visual_changed = False
    window_changed = False

    for change in changes:
        if change.field == "template_id":
            if not isinstance(change.before, str) or not change.before:
                return None
            next_template = change.before
        elif change.field.startswith("visual_components."):
            if not _set_nested_visual(comp_dict, change.field, change.before):
                return None
            visual_changed = True
        elif change.field.startswith("track."):
            key = change.field.split(".", 1)[1]
            if key not in TRACK_METADATA_FIELDS or not isinstance(change.before, str):
                return None
            track_updates[key] = change.before
        elif change.field == "recommended_preview_window":
            try:
                next_window = (
                    ClimaxWindow.model_validate(change.before)
                    if change.before is not None
                    else None
                )
            except ValidationError:
                return None
            window_changed = True
        else:
            return None

    return _finalize_restored_project(
        latest,
        changes,
        next_template=next_template,
        comp_dict=comp_dict,
        visual_changed=visual_changed,
        track_updates=track_updates,
        next_window=next_window,
        window_changed=window_changed,
        templates_root=templates_root,
    )


def _finalize_restored_project(
    latest: SongProject,
    changes: list[AiAppliedFieldChange],
    *,
    next_template: str,
    comp_dict: dict[str, Any],
    visual_changed: bool,
    track_updates: dict[str, Any],
    next_window: ClimaxWindow | None,
    window_changed: bool,
    templates_root: str | Path | None,
) -> SongProject | None:
    updates: dict[str, Any] = {"last_ai_tune_snapshot": None}
    if next_template != latest.template_id:
        known = discover_ai_template_ids(templates_root)
        if next_template not in known:
            return None
        updates["template_id"] = next_template
    if visual_changed:
        try:
            updates["visual_components"] = VisualComponents.model_validate(comp_dict)
        except ValidationError:
            return None
    if track_updates:
        updates["track"] = latest.track.model_copy(update=track_updates)
    if window_changed:
        updates["recommended_preview_window"] = next_window
    freeze_custom_scene_bindings(
        latest,
        updates,
        changed=next_template != latest.template_id or visual_changed,
    )

    restored_names = [change.field for change in changes]
    log_entry = PipelineLogEntry(
        step="ai_tune",
        level="info",
        message=(
            f"已安全撤回最近一次 AI 修改（还原 {len(restored_names)} 项字段，其余手动修改已保留）。"
        ),
    )
    updates["pipeline_logs"] = [*latest.pipeline_logs, log_entry][-50:]
    return latest.model_copy(update=updates)


def undo_last_ai_change(
    store: ProjectStore,
    project_id: str,
    *,
    templates_root: str | Path | None = None,
) -> AiTuneUndoResponse:
    """Atomically check field-level conflicts and undo only the last AI-applied fields."""
    outcome = _UndoOutcome()

    def _mutate(latest: SongProject) -> SongProject | None:
        snapshot = latest.last_ai_tune_snapshot
        if snapshot is None:
            outcome.status = "nothing_to_undo"
            outcome.message = "当前没有可撤回的 AI 修改记录，未执行写入。"
            return None
        if not snapshot.applied_changes:
            outcome.status = "conflict"
            outcome.message = (
                "最近一次 AI 快照缺少字段级变更记录，为保护后续手动修改已拒绝撤回且未写入。"
            )
            return None

        conflicts = _detect_conflicts(latest, snapshot.applied_changes)
        if conflicts:
            outcome.status = "conflict"
            outcome.conflicts = conflicts
            outcome.message = _format_conflict_message(conflicts)
            return None

        restored = _apply_field_restorations(
            latest, snapshot.applied_changes, templates_root=templates_root
        )
        if restored is None:
            outcome.status = "conflict"
            outcome.message = "撤回目标参数未通过校验，未写入任何撤回内容。"
            return None

        outcome.status = "reverted"
        outcome.restored_fields = [change.field for change in snapshot.applied_changes]
        outcome.message = (
            f"已安全撤回最近一次 AI 修改（已还原 {len(outcome.restored_fields)} 项字段，"
            "其余手动修改已保留）。"
        )
        return restored

    saved = store.update(project_id, _mutate, bump_edit_version=True)
    return AiTuneUndoResponse(
        reverted=outcome.status == "reverted",
        status=outcome.status,
        message=outcome.message,
        restored_fields=outcome.restored_fields,
        conflict_fields=[item.field for item in outcome.conflicts],
        conflicts=outcome.conflicts,
        can_undo=False,
        project=ProjectDetailResponse.from_project(saved),
    )
