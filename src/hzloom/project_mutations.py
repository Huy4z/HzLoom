"""Pure SongProject mutation helpers for versioned edits and analysis merges."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from hzloom.models import TrackMetadata
from hzloom.project_models import (
    AudioOverview,
    ProjectAssets,
    ProjectPipelineSteps,
    ProjectStatus,
    ProjectTrackInfo,
    SongProject,
    UpdateProjectRequest,
)
from hzloom.visual_components import VisualComponents


def apply_project_patch(
    project: SongProject,
    patch: UpdateProjectRequest,
    default_components: Callable[[str], VisualComponents],
) -> SongProject | None:
    """Apply explicitly supplied fields from UpdateProjectRequest to a SongProject."""
    updates: dict[str, object] = {}
    if patch.name is not None:
        updates["name"] = patch.name
    if patch.template_id is not None:
        updates["template_id"] = patch.template_id
    if patch.visual_components is not None:
        updates["visual_components"] = patch.visual_components
    elif patch.reset_components_to_template:
        updates["visual_components"] = default_components(patch.template_id or project.template_id)
    if patch.track is not None:
        track_updates: dict[str, object] = {}
        if patch.track.title is not None:
            track_updates["title"] = patch.track.title.strip()
        if patch.track.artist is not None:
            track_updates["artist"] = patch.track.artist.strip()
        if patch.track.genre is not None:
            track_updates["genre"] = patch.track.genre.strip() or "Electronic"
        if track_updates:
            track_updates["metadata_source"] = "manual"
            updates["track"] = project.track.model_copy(update=track_updates)
    return project.model_copy(update=updates) if updates else None


def merge_analysis_result(
    current: SongProject,
    meta: TrackMetadata,
    overview: AudioOverview,
    features_relpath: str,
) -> SongProject:
    """Merge audio analysis results into the latest SongProject without overwriting manual tags."""
    has_embedded = current.assets.cover_source == "embedded"
    if current.track.metadata_source == "manual":
        merged_track = current.track.model_copy(
            update={
                "duration_sec": meta.duration_sec,
                "sample_rate": meta.sample_rate,
                "channels": meta.channels,
                "has_embedded_cover": has_embedded,
                "source_filename": meta.source_filename,
            }
        )
    else:
        merged_track = ProjectTrackInfo(
            title=meta.title,
            artist=meta.artist,
            genre=meta.genre,
            duration_sec=meta.duration_sec,
            sample_rate=meta.sample_rate,
            channels=meta.channels,
            has_embedded_cover=has_embedded,
            source_filename=meta.source_filename,
            metadata_source=meta.metadata_source,
        )
    next_name = (
        merged_track.title
        if current.name == "Untitled Track" and merged_track.title
        else current.name
    )
    return current.model_copy(
        update={
            "archived": False,
            "name": next_name,
            "status": "analyzed",
            "track": merged_track,
            "audio_overview": overview,
            "audio_features_relpath": features_relpath,
            "recommended_preview_window": overview.climax.model_copy(deep=True),
            "steps": current.steps.model_copy(
                update={"upload": "completed", "analyze": "completed"}
            ),
        }
    )


@dataclass(frozen=True)
class StagedAssetUpload:
    """Computed asset upload fields to merge atomically into the latest SongProject."""

    assets: ProjectAssets
    steps: ProjectPipelineSteps
    track: ProjectTrackInfo
    next_status: ProjectStatus
    next_overview: AudioOverview | None
    next_features_relpath: str | None
    audio_replaced: bool


def merge_asset_upload(current: SongProject, staged: StagedAssetUpload) -> SongProject:
    """Apply staged asset uploads onto the latest project without clobbering manual metadata."""
    updates: dict[str, object] = {
        "archived": False,
        "assets": staged.assets,
        "status": staged.next_status,
        "audio_overview": staged.next_overview,
    }
    if staged.audio_replaced:
        updates["steps"] = staged.steps
        updates["track"] = staged.track
        updates["audio_features_relpath"] = staged.next_features_relpath
    return current.model_copy(update=updates)
