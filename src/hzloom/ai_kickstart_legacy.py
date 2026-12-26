"""Legacy AI kickstart commit helpers with hand-edit, notes, and version guards."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hzloom.ai_agent import AiKickstartOutcome, run_ai_kickstart
from hzloom.ai_proposals import is_default_auto_kickstart_eligible
from hzloom.ai_template_discovery import discover_ai_template_packs
from hzloom.llm_gateway import LlmGateway
from hzloom.llm_settings import FilesystemLlmSettingsStore
from hzloom.media_assets import MediaValidationError
from hzloom.project_models import SongProject, TrackMetadataField
from hzloom.project_mutations import freeze_custom_scene_bindings
from hzloom.project_store import ProjectStore


def sanitize_project_for_model(project: SongProject) -> SongProject:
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
    updates: dict[str, Any] = {
        "name": next_name,
        "template_id": outcome.template_id,
        "visual_components": outcome.visual_components,
        "recommended_preview_window": outcome.recommended_preview_window,
        "track": next_track,
        "steps": latest.steps.model_copy(update={"ai_kickstart": "completed"}),
        "ai_kickstart": outcome.state,
        "pipeline_logs": [*latest.pipeline_logs, outcome.log_entry][-50:],
    }
    freeze_custom_scene_bindings(
        latest,
        updates,
        changed=(
            outcome.template_id != latest.template_id
            or outcome.visual_components != latest.visual_components
        ),
    )
    return latest.model_copy(update=updates)


def _record_legacy_kickstart_status(
    latest: SongProject,
    outcome: AiKickstartOutcome,
) -> SongProject:
    return latest.model_copy(
        update={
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

    packs = discover_ai_template_packs(templates_root)
    if auto_triggered:
        pack = packs.get(project.template_id)
        if pack is None or not is_default_auto_kickstart_eligible(
            project, pack.manifest.resolved_default_components()
        ):
            return project

    outcome = run_ai_kickstart(
        sanitize_project_for_model(project),
        settings_store=settings_store,
        gateway=gateway,
        templates_root=templates_root,
    )
    if outcome.state.source != "llm":
        return store.update(
            project_id,
            lambda latest: _record_legacy_kickstart_status(latest, outcome),
            bump_edit_version=False,
        )

    return store.update(
        project_id,
        lambda latest: _build_legacy_llm_kickstart_commit(
            latest, outcome, auto_triggered=auto_triggered, base_edit_version=project.edit_version
        ),
        # Manual legacy kickstart mirrors legacy tune: a concurrent edit raises
        # ProjectEditConflictError (HTTP 409) and writes neither project nor notes.
        expected_edit_version=None if auto_triggered else project.edit_version,
        bump_edit_version=True,
        notes_mutator=lambda cur: None if cur.strip() else outcome.notes_markdown,
    )
