"""Pure SongProject mutation helpers for versioned edits and analysis merges."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from hzloom.models import AudioFeatures, TrackMetadata
from hzloom.project_models import (
    AudioOverview,
    ProjectAssets,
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
    if (
        ("template_id" in updates or "visual_components" in updates)
        and project.escape_hatch.is_custom_edited
        and (
            project.escape_hatch.bound_template_id is None
            or project.escape_hatch.bound_visual_components is None
        )
    ):
        eh = project.escape_hatch
        updates["escape_hatch"] = eh.model_copy(
            update={
                "bound_template_id": eh.bound_template_id or project.template_id,
                "bound_visual_components": (
                    eh.bound_visual_components
                    if eh.bound_visual_components is not None
                    else project.visual_components.model_copy(deep=True)
                ),
            }
        )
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


def _track_info_from_metadata(meta: TrackMetadata, *, has_embedded_cover: bool) -> ProjectTrackInfo:
    return ProjectTrackInfo(
        title=meta.title,
        artist=meta.artist,
        genre=meta.genre,
        duration_sec=meta.duration_sec,
        sample_rate=meta.sample_rate,
        channels=meta.channels,
        has_embedded_cover=has_embedded_cover,
        source_filename=meta.source_filename,
        metadata_source=meta.metadata_source,
    )


def _analyzed_project_updates(
    current: SongProject,
    *,
    merged_track: ProjectTrackInfo,
    overview: AudioOverview,
    features_relpath: str,
) -> dict[str, object]:
    next_name = (
        merged_track.title
        if current.name == "Untitled Track" and merged_track.title
        else current.name
    )
    return {
        "archived": False,
        "name": next_name,
        "status": "analyzed",
        "track": merged_track,
        "audio_overview": overview,
        "audio_features_relpath": features_relpath,
        "recommended_preview_window": overview.climax.model_copy(deep=True),
    }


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
        merged_track = _track_info_from_metadata(meta, has_embedded_cover=has_embedded)
    updates = _analyzed_project_updates(
        current, merged_track=merged_track, overview=overview, features_relpath=features_relpath
    )
    updates["steps"] = current.steps.model_copy(
        update={"upload": "completed", "analyze": "completed"}
    )
    return current.model_copy(update=updates)


CoverStageMode = Literal["uploaded", "embedded", "clear", "keep"]


@dataclass(frozen=True)
class StagedUploadRefs:
    """Validated, already-written asset references awaiting atomic project commit."""

    audio_filename: str | None
    audio_relpath: str | None
    cover_filename: str | None
    cover_relpath: str | None
    cover_mode: CoverStageMode
    background_filename: str | None
    background_relpath: str | None


@dataclass(frozen=True)
class StagedPaletteUpdate:
    """Computed cover palette and optional versioned features relpath for cover-only uploads."""

    palette: list[str]
    features_relpath: str | None
    base_audio_relpath: str | None
    base_features_relpath: str | None


def merge_staged_assets(
    current_assets: ProjectAssets,
    staged: StagedUploadRefs,
) -> tuple[ProjectAssets, list[str]]:
    """Merge staged asset references onto latest ProjectAssets and list superseded relpaths."""
    assets = current_assets.model_copy(deep=True)
    superseded: list[str] = []

    if staged.audio_relpath is not None:
        if assets.audio_relpath and assets.audio_relpath != staged.audio_relpath:
            superseded.append(assets.audio_relpath)
        assets.audio_filename = staged.audio_filename
        assets.audio_relpath = staged.audio_relpath

    if staged.cover_mode == "uploaded" and staged.cover_relpath is not None:
        if assets.cover_relpath and assets.cover_relpath != staged.cover_relpath:
            superseded.append(assets.cover_relpath)
        assets.cover_filename = staged.cover_filename
        assets.cover_relpath = staged.cover_relpath
        assets.cover_source = "uploaded"
    elif staged.cover_mode == "embedded" and assets.cover_source != "uploaded":
        if assets.cover_relpath and assets.cover_relpath != staged.cover_relpath:
            superseded.append(assets.cover_relpath)
        assets.cover_filename = staged.cover_filename
        assets.cover_relpath = staged.cover_relpath
        assets.cover_source = "embedded"
    elif staged.cover_mode == "clear" and assets.cover_source != "uploaded":
        if assets.cover_relpath:
            superseded.append(assets.cover_relpath)
        assets.cover_filename = None
        assets.cover_relpath = None
        assets.cover_source = "none"

    if staged.background_relpath is not None:
        if assets.background_relpath and assets.background_relpath != staged.background_relpath:
            superseded.append(assets.background_relpath)
        assets.background_filename = staged.background_filename
        assets.background_relpath = staged.background_relpath
        assets.background_source = "uploaded"
    elif assets.background_source != "uploaded":
        assets.background_source = "cover_reuse" if assets.cover_relpath else "none"

    return assets, superseded


def build_analyzed_upload_commit(
    cur: SongProject,
    *,
    staged: StagedUploadRefs,
    features: AudioFeatures,
    features_relpath: str,
    overview: AudioOverview,
    superseded: list[str],
) -> SongProject:
    """Commit newly uploaded assets together with their freshly computed audio analysis."""
    next_assets, asset_superseded = merge_staged_assets(cur.assets, staged)
    superseded.extend(asset_superseded)
    if cur.audio_features_relpath and cur.audio_features_relpath != features_relpath:
        superseded.append(cur.audio_features_relpath)
    if staged.cover_mode == "embedded" and next_assets.cover_source == "uploaded":
        if staged.cover_relpath:
            superseded.append(staged.cover_relpath)
    merged_track = _track_info_from_metadata(
        features.metadata, has_embedded_cover=next_assets.cover_source == "embedded"
    )
    updates = _analyzed_project_updates(
        cur, merged_track=merged_track, overview=overview, features_relpath=features_relpath
    )
    updates["assets"] = next_assets
    updates["steps"] = cur.steps.model_copy(
        update={
            "upload": "completed",
            "analyze": "completed",
            "preview": "pending",
            "render": "pending",
        }
    )
    return cur.model_copy(update=updates)


def _apply_palette_commit(
    cur: SongProject,
    palette_update: StagedPaletteUpdate | None,
    updates: dict[str, object],
    superseded: list[str],
) -> None:
    if palette_update is None:
        return
    same_audio = cur.assets.audio_relpath == palette_update.base_audio_relpath
    same_features = cur.audio_features_relpath == palette_update.base_features_relpath
    if same_audio and same_features and cur.audio_overview is not None:
        updates["audio_overview"] = cur.audio_overview.model_copy(
            update={"cover_palette": palette_update.palette}
        )
        if palette_update.features_relpath is not None:
            if cur.audio_features_relpath:
                superseded.append(cur.audio_features_relpath)
            updates["audio_features_relpath"] = palette_update.features_relpath
    elif palette_update.features_relpath is not None:
        superseded.append(palette_update.features_relpath)


def build_assets_only_commit(
    cur: SongProject,
    *,
    staged: StagedUploadRefs,
    palette_update: StagedPaletteUpdate | None,
    superseded: list[str],
) -> SongProject:
    """Commit staged asset replacements without inline audio analysis."""
    next_assets, asset_superseded = merge_staged_assets(cur.assets, staged)
    superseded.extend(asset_superseded)
    if staged.cover_mode == "embedded" and next_assets.cover_source == "uploaded":
        if staged.cover_relpath:
            superseded.append(staged.cover_relpath)
    updates: dict[str, object] = {"archived": False, "assets": next_assets}

    if staged.audio_relpath is not None:
        if cur.audio_features_relpath:
            superseded.append(cur.audio_features_relpath)
        updates["status"] = "assets_uploaded"
        updates["audio_overview"] = None
        updates["audio_features_relpath"] = None
        updates["track"] = ProjectTrackInfo(
            source_filename=staged.audio_filename,
            has_embedded_cover=next_assets.cover_source == "embedded",
        )
        updates["steps"] = cur.steps.model_copy(
            update={
                "upload": "completed",
                "analyze": "pending",
                "preview": "pending",
                "render": "pending",
            }
        )
    else:
        next_status: ProjectStatus = cur.status
        if next_status in ("draft", "archived") and next_assets.audio_relpath is not None:
            next_status = "assets_uploaded"
        updates["status"] = next_status
        _apply_palette_commit(cur, palette_update, updates, superseded)

    return cur.model_copy(update=updates)
