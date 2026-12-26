"""AI propose/apply workflows and unified write-protection rules for SongProject."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from hzloom.ai_agent import AiKickstartOutcome, run_ai_kickstart, run_ai_tune
from hzloom.ai_kickstart_legacy import (
    run_protected_legacy_kickstart as run_protected_legacy_kickstart,
)
from hzloom.ai_kickstart_legacy import sanitize_project_for_model
from hzloom.ai_proposals import (
    AiKickstartApplyRequest,
    AiKickstartApplyResponse,
    AiKickstartProposalResponse,
    AiProposalStatus,
    AiProposalValidationError,
    AiTuneApplyRequest,
    AiTuneProposalResponse,
    NotesApplyAction,
    ValidatedAiMutation,
    build_ai_snapshot,
    build_proposal_diffs,
    parse_proposal_patch,
    validate_and_build_mutation,
)
from hzloom.ai_template_discovery import discover_ai_template_packs
from hzloom.llm_gateway import LlmGateway
from hzloom.llm_settings import FilesystemLlmSettingsStore
from hzloom.media_assets import MediaValidationError
from hzloom.project_models import (
    AiKickstartState,
    AiTuneRequest,
    AiTuneResponse,
    PipelineLogEntry,
    ProjectDetailResponse,
    PublishingNotesResponse,
    SongProject,
    utc_now,
)
from hzloom.project_mutations import freeze_custom_scene_bindings
from hzloom.project_store import ProjectStore


def _short_changed_names(changed_fields: list[str]) -> list[str]:
    return [
        field.removeprefix("visual_components.")
        if field.startswith("visual_components.")
        else field
        for field in changed_fields
    ]


def _changes_scene(fields: list[str]) -> bool:
    return any(field == "template_id" or field.startswith("visual_components.") for field in fields)


def _empty_tune_proposal(
    project: SongProject,
    instruction: str,
    *,
    status: Literal["rejected", "unconfigured", "error"],
    message: str,
) -> AiTuneProposalResponse:
    return AiTuneProposalResponse(
        status=status,
        can_apply=False,
        message=message,
        project_id=project.project_id,
        base_edit_version=project.edit_version,
        instruction=instruction,
    )


def _rejected_tune_response(
    project: SongProject,
    *,
    status: Literal["rejected", "unconfigured", "error"],
    message: str,
    patch: dict[str, Any] | None = None,
) -> AiTuneResponse:
    return AiTuneResponse(
        status=status,
        applied=False,
        message=message,
        patch=patch or {},
        changed_fields=[],
        can_undo=project.last_ai_tune_snapshot is not None,
        suggest_preview=False,
        project=ProjectDetailResponse.from_project(project),
    )


def propose_ai_tune(
    store: ProjectStore,
    project_id: str,
    instruction: str,
    *,
    settings_store: FilesystemLlmSettingsStore | None,
    gateway: LlmGateway,
    templates_root: str | Path | None,
) -> AiTuneProposalResponse:
    """Generate a validated, non-mutating AI tune proposal with field-level diffs."""
    project = store.get(project_id)
    if settings_store is None:
        return _empty_tune_proposal(
            project,
            instruction,
            status="unconfigured",
            message="未配置 LLM 设置存储，暂无法使用自然语言调参。",
        )
    outcome = run_ai_tune(
        project,
        instruction,
        settings_store=settings_store,
        gateway=gateway,
        templates_root=templates_root,
    )
    if not outcome.applied or not outcome.patch:
        mapped: Literal["rejected", "unconfigured", "error"] = (
            "rejected" if outcome.status == "applied" else outcome.status
        )
        return _empty_tune_proposal(project, instruction, status=mapped, message=outcome.message)

    packs = discover_ai_template_packs(templates_root)
    try:
        diffs, protected_fields = build_proposal_diffs(
            project, parse_proposal_patch(outcome.patch), packs, kickstart_mode=False
        )
    except AiProposalValidationError as exc:
        return _empty_tune_proposal(
            project,
            instruction,
            status="rejected",
            message=f"AI 建议未通过强校验，未写入工程：{exc}",
        )
    if not diffs:
        return _empty_tune_proposal(
            project, instruction, status="rejected", message="模型未返回任何有效的参数变更。"
        )
    return AiTuneProposalResponse(
        status="ready",
        can_apply=True,
        message=outcome.message,
        project_id=project.project_id,
        base_edit_version=project.edit_version,
        instruction=instruction,
        patch=outcome.patch,
        diffs=diffs,
        sensitive_fields=[item.field for item in diffs if item.sensitive],
        protected_fields=protected_fields,
    )


def _build_ai_tune_commit(
    latest: SongProject,
    req: AiTuneApplyRequest,
    mutation: ValidatedAiMutation,
) -> SongProject:
    snapshot = build_ai_snapshot(latest, mutation, instruction=req.instruction, source="ai_tune")
    log_entry = PipelineLogEntry(
        step="ai_tune",
        level="info",
        message=(
            f"已确认应用 AI 调参建议（{len(mutation.changed_fields)} 项变更）："
            f"{', '.join(mutation.changed_fields[:4])}。"
        ),
    )
    updates: dict[str, Any] = {
        "template_id": mutation.template_id,
        "visual_components": mutation.visual_components,
        "track": mutation.track,
        "recommended_preview_window": mutation.recommended_preview_window,
        "last_ai_tune_snapshot": snapshot,
        "pipeline_logs": [*latest.pipeline_logs, log_entry][-50:],
    }
    freeze_custom_scene_bindings(
        latest,
        updates,
        changed=_changes_scene(mutation.changed_fields),
    )
    return latest.model_copy(update=updates)


def apply_ai_tune_proposal(
    store: ProjectStore,
    project_id: str,
    req: AiTuneApplyRequest,
    *,
    templates_root: str | Path | None,
) -> AiTuneResponse:
    """Atomically verify version, re-validate the entire proposal, and commit approved fields."""
    packs = discover_ai_template_packs(templates_root)
    holder: dict[str, ValidatedAiMutation] = {}

    def _mutate(latest: SongProject) -> SongProject:
        mutation = validate_and_build_mutation(
            latest,
            req.patch,
            packs,
            selected_fields=req.selected_fields,
            authorized_sensitive_fields=req.authorized_sensitive_fields,
            expected_before=req.expected_before,
            kickstart_mode=False,
        )
        holder["mutation"] = mutation
        return _build_ai_tune_commit(latest, req, mutation)

    saved = store.update(
        project_id,
        _mutate,
        expected_edit_version=req.expected_edit_version,
        bump_edit_version=True,
    )
    mutation = holder["mutation"]
    return AiTuneResponse(
        status="applied",
        applied=True,
        message=f"已应用 {len(mutation.changed_fields)} 项 AI 建议变更。",
        patch=mutation.applied_patch,
        changed_fields=_short_changed_names(mutation.changed_fields),
        can_undo=True,
        suggest_preview=True,
        project=ProjectDetailResponse.from_project(saved),
    )


def run_protected_legacy_tune(
    store: ProjectStore,
    project_id: str,
    req: AiTuneRequest,
    *,
    settings_store: FilesystemLlmSettingsStore | None,
    gateway: LlmGateway,
    templates_root: str | Path | None,
) -> AiTuneResponse:
    """Legacy POST /ai-tune entry enforcing the same field validation & sensitive protection."""
    project = store.get(project_id)
    if settings_store is None:
        return _rejected_tune_response(
            project,
            status="unconfigured",
            message="未配置 LLM 设置存储，暂无法使用自然语言调参。",
        )
    proposal = propose_ai_tune(
        store,
        project_id,
        req.instruction,
        settings_store=settings_store,
        gateway=gateway,
        templates_root=templates_root,
    )
    if not proposal.can_apply:
        mapped: Literal["rejected", "unconfigured", "error"] = (
            "rejected" if proposal.status in ("fallback", "ready") else proposal.status
        )
        return _rejected_tune_response(project, status=mapped, message=proposal.message)

    authorized = set(req.authorized_sensitive_fields)
    blocked = [field for field in proposal.sensitive_fields if field not in authorized]
    if blocked:
        return _rejected_tune_response(
            project,
            status="rejected",
            message=(
                f"AI 建议涉及需单独确认的敏感或手改字段（{', '.join(blocked)}），"
                "未获得明确授权前不会写入；请在工作台预览差异并单独勾选确认，"
                "或显式传入 authorized_sensitive_fields。"
            ),
            patch=proposal.patch,
        )

    apply_req = AiTuneApplyRequest(
        expected_edit_version=req.expected_edit_version or proposal.base_edit_version,
        instruction=req.instruction,
        patch=proposal.patch,
        selected_fields=[item.field for item in proposal.diffs],
        authorized_sensitive_fields=list(authorized),
    )
    result = apply_ai_tune_proposal(store, project_id, apply_req, templates_root=templates_root)
    return result.model_copy(update={"message": proposal.message})


def _kickstart_outcome_to_patch(outcome: AiKickstartOutcome) -> dict[str, Any]:
    return {
        "template_id": outcome.template_id,
        "visual_components": outcome.visual_components.model_dump(),
        "track": {
            "title": outcome.track_title,
            "artist": outcome.track_artist,
            "genre": outcome.track_genre,
        },
        "recommended_preview_window": {
            "start_sec": outcome.recommended_preview_window.start_sec,
            "end_sec": outcome.recommended_preview_window.end_sec,
        },
    }


def _rejected_kickstart_proposal(
    project: SongProject,
    outcome: AiKickstartOutcome,
    *,
    base_notes_version: int,
    existing_notes_non_empty: bool,
    detail: str,
) -> AiKickstartProposalResponse:
    return AiKickstartProposalResponse(
        status="rejected",
        source=outcome.state.source,
        can_apply=False,
        model=outcome.state.model,
        rationale="",
        warning=f"AI 建议未通过强校验，未写入工程：{detail}",
        project_id=project.project_id,
        base_edit_version=project.edit_version,
        base_notes_version=base_notes_version,
        existing_notes_non_empty=existing_notes_non_empty,
    )


def propose_ai_kickstart(
    store: ProjectStore,
    project_id: str,
    *,
    settings_store: FilesystemLlmSettingsStore | None,
    gateway: LlmGateway,
    templates_root: str | Path | None,
) -> AiKickstartProposalResponse:
    """Preview AI kickstart diffs and copyable notes draft without writing to project or notes."""
    project = store.get(project_id)
    if project.audio_overview is None:
        raise MediaValidationError("Run audio analysis before triggering AI kickstart")
    if settings_store is None:
        raise MediaValidationError("LLM settings store is not configured")

    outcome = run_ai_kickstart(
        sanitize_project_for_model(project),
        settings_store=settings_store,
        gateway=gateway,
        templates_root=templates_root,
    )
    packs = discover_ai_template_packs(templates_root)
    raw_patch = _kickstart_outcome_to_patch(outcome)
    stored_notes = store.read_notes(project_id)
    try:
        diffs, protected_fields = build_proposal_diffs(
            project, parse_proposal_patch(raw_patch), packs, kickstart_mode=True
        )
    except AiProposalValidationError as exc:
        return _rejected_kickstart_proposal(
            project,
            outcome,
            base_notes_version=stored_notes.notes_version,
            existing_notes_non_empty=bool(stored_notes.content.strip()),
            detail=str(exc),
        )
    prop_status: AiProposalStatus = (
        "ready"
        if outcome.state.source == "llm"
        else ("unconfigured" if outcome.state.status == "skipped" else "fallback")
    )
    return AiKickstartProposalResponse(
        status=prop_status,
        source=outcome.state.source,
        can_apply=True,
        model=outcome.state.model,
        rationale=outcome.state.rationale,
        warning=outcome.state.warning,
        project_id=project.project_id,
        base_edit_version=project.edit_version,
        base_notes_version=stored_notes.notes_version,
        patch=raw_patch,
        diffs=diffs,
        sensitive_fields=[item.field for item in diffs if item.sensitive],
        protected_fields=protected_fields,
        notes_draft=outcome.notes_markdown,
        existing_notes_non_empty=bool(stored_notes.content.strip()),
    )


def _merge_notes_action(action: NotesApplyAction, existing: str, draft: str) -> str | None:
    if action == "none":
        return None
    if action == "replace":
        return draft
    trimmed = existing.rstrip()
    return f"{trimmed}\n\n{draft}" if trimmed else draft


def _build_kickstart_apply_updates(
    latest: SongProject,
    mutation: ValidatedAiMutation,
    req: AiKickstartApplyRequest,
) -> SongProject:
    updates: dict[str, Any] = {}
    if mutation.applied_changes:
        updates["template_id"] = mutation.template_id
        updates["visual_components"] = mutation.visual_components
        updates["track"] = mutation.track
        updates["recommended_preview_window"] = mutation.recommended_preview_window
        updates["last_ai_tune_snapshot"] = build_ai_snapshot(
            latest, mutation, instruction="AI 起手建议应用", source="ai_kickstart"
        )
        updates["steps"] = latest.steps.model_copy(update={"ai_kickstart": "completed"})
        updates["ai_kickstart"] = AiKickstartState(
            status="applied" if req.source == "llm" else "fallback",
            source=req.source,
            rationale=req.rationale,
            model=req.model,
            warning=req.warning,
            updated_at=utc_now(),
        )
        freeze_custom_scene_bindings(
            latest,
            updates,
            changed=_changes_scene(mutation.changed_fields),
        )
    notes_desc = (
        "追加笔记"
        if req.notes_action == "append"
        else ("替换笔记" if req.notes_action == "replace" else "未修改笔记")
    )
    log_entry = PipelineLogEntry(
        step="ai_kickstart",
        level="info",
        message=(
            f"已确认应用 AI 起手建议（{len(mutation.changed_fields)} 项参数变更，{notes_desc}）。"
        ),
    )
    updates["pipeline_logs"] = [*latest.pipeline_logs, log_entry][-50:]
    return latest.model_copy(update=updates)


def _read_optional_notes_response(
    store: ProjectStore, project_id: str, *, include: bool
) -> PublishingNotesResponse | None:
    if not include:
        return None
    stored = store.read_notes(project_id)
    return PublishingNotesResponse(
        content=stored.content,
        notes_relpath=stored.notes_relpath,
        notes_version=stored.notes_version,
        updated_at=stored.updated_at,
    )


def _kickstart_params_will_apply(
    store: ProjectStore,
    project_id: str,
    req: AiKickstartApplyRequest,
    packs: dict[str, Any],
    *,
    wants_notes: bool,
) -> bool:
    """Preview whether a kickstart apply selects real parameter changes (for edit_version bump)."""
    try:
        probe = validate_and_build_mutation(
            store.get(project_id),
            req.patch,
            packs,
            selected_fields=req.selected_fields,
            authorized_sensitive_fields=req.authorized_sensitive_fields,
            expected_before=req.expected_before,
            kickstart_mode=True,
            allow_empty=wants_notes,
        )
    except AiProposalValidationError:
        return bool(req.selected_fields is None or req.selected_fields)
    return bool(probe.applied_changes)


def _validate_kickstart_notes_request(
    req: AiKickstartApplyRequest,
    *,
    wants_notes: bool,
) -> None:
    if wants_notes and req.expected_notes_version is None:
        raise AiProposalValidationError("写入宣发灵感笔记必须携带 expected_notes_version")
    if wants_notes and not (req.notes_draft or "").strip():
        raise AiProposalValidationError("待写入的宣发灵感笔记草稿不能为空")


def apply_ai_kickstart_proposal(
    store: ProjectStore,
    project_id: str,
    req: AiKickstartApplyRequest,
    *,
    templates_root: str | Path | None,
) -> AiKickstartApplyResponse:
    """Atomically verify edit & notes versions, then apply approved kickstart diffs/notes."""
    wants_notes = req.notes_action != "none"
    _validate_kickstart_notes_request(req, wants_notes=wants_notes)

    packs = discover_ai_template_packs(templates_root)
    holder: dict[str, ValidatedAiMutation] = {}

    def _mutate(latest: SongProject) -> SongProject:
        mutation = validate_and_build_mutation(
            latest,
            req.patch,
            packs,
            selected_fields=req.selected_fields,
            authorized_sensitive_fields=req.authorized_sensitive_fields,
            expected_before=req.expected_before,
            kickstart_mode=True,
            allow_empty=wants_notes,
        )
        if not mutation.applied_changes and not wants_notes:
            raise AiProposalValidationError("未选择任何可应用的建议或笔记操作")
        holder["mutation"] = mutation
        return _build_kickstart_apply_updates(latest, mutation, req)

    bump_edit_version = _kickstart_params_will_apply(
        store, project_id, req, packs, wants_notes=wants_notes
    )
    saved = store.update(
        project_id,
        _mutate,
        expected_edit_version=req.expected_edit_version,
        expected_notes_version=req.expected_notes_version if wants_notes else None,
        bump_edit_version=bump_edit_version,
        bump_notes_version=wants_notes,
        notes_mutator=(
            lambda cur: _merge_notes_action(req.notes_action, cur, req.notes_draft or "")
        )
        if wants_notes
        else None,
    )
    mutation = holder["mutation"]
    return AiKickstartApplyResponse(
        applied=bool(mutation.applied_changes),
        notes_written=wants_notes,
        notes_action=req.notes_action,
        message=f"已确认应用 AI 起手建议（{len(mutation.changed_fields)} 项参数变更）。",
        changed_fields=_short_changed_names(mutation.changed_fields),
        can_undo=saved.last_ai_tune_snapshot is not None,
        suggest_preview=bool(mutation.applied_changes),
        project=ProjectDetailResponse.from_project(saved),
        notes=_read_optional_notes_response(store, project_id, include=wants_notes),
    )
