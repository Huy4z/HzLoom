"""AI propose/apply workflows and unified write-protection rules for SongProject."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from hzloom.ai_agent import AiKickstartOutcome, run_ai_kickstart, run_ai_tune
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
    is_default_auto_kickstart_eligible,
    parse_proposal_patch,
    validate_and_build_mutation,
)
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
    TrackMetadataField,
    utc_now,
)
from hzloom.project_store import ProjectStore
from hzloom.template_registry import TemplatePack, discover_templates


def _discover_pack_map(templates_root: str | Path | None) -> dict[str, TemplatePack]:
    discovered = discover_templates(templates_root)
    if not discovered:
        raise RuntimeError("No valid TemplatePacks found")
    return {pack.manifest.template_id: pack for pack in discovered}


def _short_changed_names(changed_fields: list[str]) -> list[str]:
    return [
        field.removeprefix("visual_components.")
        if field.startswith("visual_components.")
        else field
        for field in changed_fields
    ]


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

    packs = _discover_pack_map(templates_root)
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


def apply_ai_tune_proposal(
    store: ProjectStore,
    project_id: str,
    req: AiTuneApplyRequest,
    *,
    templates_root: str | Path | None,
) -> AiTuneResponse:
    """Atomically verify version, re-validate the entire proposal, and commit approved fields."""
    packs = _discover_pack_map(templates_root)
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
        snapshot = build_ai_snapshot(
            latest, mutation, instruction=req.instruction, source="ai_tune"
        )
        log_entry = PipelineLogEntry(
            step="ai_tune",
            level="info",
            message=(
                f"已确认应用 AI 调参建议（{len(mutation.changed_fields)} 项变更）："
                f"{', '.join(mutation.changed_fields[:4])}。"
            ),
        )
        return latest.model_copy(
            update={
                "template_id": mutation.template_id,
                "visual_components": mutation.visual_components,
                "track": mutation.track,
                "last_ai_tune_snapshot": snapshot,
                "pipeline_logs": [*latest.pipeline_logs, log_entry][-50:],
            }
        )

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


def _sanitize_project_for_model(project: SongProject) -> SongProject:
    """Strip any path segments from source_filename before passing metadata to LLM prompts."""
    raw_name = project.track.source_filename
    if not raw_name:
        return project
    safe_name = Path(raw_name.replace("\\", "/")).name
    if safe_name == raw_name:
        return project
    return project.model_copy(
        update={"track": project.track.model_copy(update={"source_filename": safe_name})}
    )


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
        _sanitize_project_for_model(project),
        settings_store=settings_store,
        gateway=gateway,
        templates_root=templates_root,
    )
    packs = _discover_pack_map(templates_root)
    raw_patch = _kickstart_outcome_to_patch(outcome)
    diffs, protected_fields = build_proposal_diffs(
        project, parse_proposal_patch(raw_patch), packs, kickstart_mode=True
    )
    stored_notes = store.read_notes(project_id)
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


def apply_ai_kickstart_proposal(
    store: ProjectStore,
    project_id: str,
    req: AiKickstartApplyRequest,
    *,
    templates_root: str | Path | None,
) -> AiKickstartApplyResponse:
    """Atomically verify edit & notes versions, then apply approved kickstart diffs/notes."""
    wants_notes = req.notes_action != "none"
    if wants_notes and req.expected_notes_version is None:
        raise AiProposalValidationError("写入宣发灵感笔记必须携带 expected_notes_version")
    if wants_notes and not (req.notes_draft or "").strip():
        raise AiProposalValidationError("待写入的宣发灵感笔记草稿不能为空")

    packs = _discover_pack_map(templates_root)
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

    saved = store.update(
        project_id,
        _mutate,
        expected_edit_version=req.expected_edit_version,
        expected_notes_version=req.expected_notes_version if wants_notes else None,
        bump_edit_version=bool(req.selected_fields is None or req.selected_fields),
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


def _merge_protected_kickstart_track(
    latest: SongProject,
    outcome: AiKickstartOutcome,
) -> dict[str, str]:
    protected = latest.track.protected_fields()
    updates: dict[str, str] = {}
    proposed: list[tuple[TrackMetadataField, str]] = [
        ("title", outcome.track_title),
        ("artist", outcome.track_artist),
        ("genre", outcome.track_genre),
    ]
    for key, value in proposed:
        current_val = getattr(latest.track, key)
        if key in protected:
            continue
        if current_val.strip() and latest.track.metadata_source == "tags":
            continue
        updates[key] = value
    return updates


def _build_legacy_llm_kickstart_commit(
    latest: SongProject,
    outcome: AiKickstartOutcome,
    *,
    auto_triggered: bool,
    base_edit_version: int,
) -> SongProject | None:
    if auto_triggered and latest.edit_version != base_edit_version:
        return None
    track_updates = _merge_protected_kickstart_track(latest, outcome)
    next_track = latest.track.model_copy(update=track_updates) if track_updates else latest.track
    next_name = (
        next_track.title if latest.name == "Untitled Track" and next_track.title else latest.name
    )
    return latest.model_copy(
        update={
            "name": next_name,
            "template_id": outcome.template_id,
            "visual_components": outcome.visual_components,
            "recommended_preview_window": outcome.recommended_preview_window,
            "track": next_track,
            "steps": latest.steps.model_copy(update={"ai_kickstart": "completed"}),
            "ai_kickstart": outcome.state,
            "pipeline_logs": [*latest.pipeline_logs, outcome.log_entry][-50:],
        }
    )


def run_protected_legacy_kickstart(
    store: ProjectStore,
    project_id: str,
    *,
    settings_store: FilesystemLlmSettingsStore | None,
    gateway: LlmGateway,
    templates_root: str | Path | None,
    auto_triggered: bool = False,
) -> SongProject:
    """Legacy POST /ai-kickstart and auto-kickstart with hand-edit, notes & fallback guards."""
    project = store.get(project_id)
    if project.audio_overview is None:
        raise MediaValidationError("Run audio analysis before triggering AI kickstart")
    if settings_store is None:
        raise MediaValidationError("LLM settings store is not configured")

    packs = _discover_pack_map(templates_root)
    if auto_triggered:
        pack = packs.get(project.template_id)
        if pack is None or not is_default_auto_kickstart_eligible(
            project, pack.manifest.resolved_default_components()
        ):
            return project

    outcome = run_ai_kickstart(
        _sanitize_project_for_model(project),
        settings_store=settings_store,
        gateway=gateway,
        templates_root=templates_root,
    )
    if outcome.state.source != "llm":
        return store.update(
            project_id,
            lambda latest: latest.model_copy(
                update={
                    "ai_kickstart": outcome.state,
                    "pipeline_logs": [*latest.pipeline_logs, outcome.log_entry][-50:],
                }
            ),
            bump_edit_version=False,
        )

    return store.update(
        project_id,
        lambda latest: _build_legacy_llm_kickstart_commit(
            latest, outcome, auto_triggered=auto_triggered, base_edit_version=project.edit_version
        ),
        bump_edit_version=True,
        notes_mutator=lambda cur: None if cur.strip() else outcome.notes_markdown,
    )
