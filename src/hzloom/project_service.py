"""Application service layer for SongProject lifecycle (strictly backed by ProjectStore)."""

from __future__ import annotations

import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from hzloom.audio import analyze_audio, extract_cover_palette
from hzloom.media_assets import (
    MediaValidationError,
    apply_original_filename_metadata,
    downsample_curve,
    extract_embedded_cover_bytes,
    guess_media_type,
    validate_audio_upload,
    validate_image_upload,
)
from hzloom.models import AudioFeatures
from hzloom.project_models import (
    AudioOverview,
    CreateProjectRequest,
    ProjectStatus,
    ProjectTrackInfo,
    SongProject,
    UpdateProjectRequest,
    utc_now,
)
from hzloom.project_store import ProjectNotFoundError, ProjectStore

_SLUG_RE = re.compile(r"[^a-zA-Z0-9]+")

AssetKind = Literal["audio", "cover", "background", "effective_background"]
AudioAnalyzer = Callable[..., AudioFeatures]


class AudioAnalysisError(RuntimeError):
    """Raised when audio probing or FFT analysis fails for an uploaded file."""


@dataclass(frozen=True)
class UploadedPayload:
    """In-memory file upload passed across the HTTP -> ProjectService boundary."""

    filename: str
    data: bytes


def _generate_project_id(name: str | None) -> str:
    raw = (name or "").strip().lower()
    slug = _SLUG_RE.sub("-", raw).strip("-")[:32]
    prefix = slug if slug and slug[0].isalnum() else "song"
    stamp = datetime.now(UTC).strftime("%Y%m%d")
    token = secrets.token_hex(3)
    return f"{prefix}-{stamp}-{token}"


def _build_audio_overview(features: AudioFeatures) -> AudioOverview:
    stems_available = [
        stem_name
        for stem_name in ("drums", "bass", "vocals", "other")
        if getattr(features.stems, stem_name) is not None
    ]
    return AudioOverview(
        bpm=features.bpm,
        duration_sec=features.metadata.duration_sec,
        fps=features.fps,
        num_frames=features.num_frames,
        bands_count=features.bands_count,
        climax=features.climax,
        loudness_curve=downsample_curve(features.loudness, max_points=180),
        bass_curve=downsample_curve(features.bass, max_points=180),
        cover_palette=list(features.cover_palette),
        beat_count=len(features.beat_times),
        stems_enabled=features.stems.enabled,
        stems_available=stems_available,
        analyzed_at=utc_now(),
    )


class ProjectService:
    """Orchestrates SongProject operations exclusively through an abstract ProjectStore."""

    def __init__(
        self,
        store: ProjectStore,
        *,
        analyzer: AudioAnalyzer | None = None,
    ) -> None:
        self._store = store
        self._analyzer: AudioAnalyzer = analyzer or analyze_audio

    def create_project(self, payload: CreateProjectRequest | None = None) -> SongProject:
        req = payload or CreateProjectRequest()
        name = (req.name or "").strip() or "Untitled Track"
        project = SongProject(
            project_id=_generate_project_id(name),
            name=name,
            template_id=req.template_id,
        )
        return self._store.create(project)

    def get_project(self, project_id: str) -> SongProject:
        return self._store.get(project_id)

    def list_projects(
        self,
        *,
        include_archived: bool = False,
        status: ProjectStatus | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[SongProject], int]:
        items = self._store.list_projects(
            include_archived=include_archived,
            status=status,
            limit=limit,
            offset=offset,
        )
        total = self._store.count_projects(
            include_archived=include_archived,
            status=status,
        )
        return items, total

    def update_project(self, project_id: str, patch: UpdateProjectRequest) -> SongProject:
        project = self._store.get(project_id)
        updates: dict[str, object] = {}
        if patch.name is not None:
            cleaned = patch.name.strip()
            if cleaned:
                updates["name"] = cleaned
        if patch.template_id is not None:
            updates["template_id"] = patch.template_id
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

        if not updates:
            return project
        return self._store.save(project.model_copy(update=updates))

    def upload_assets(
        self,
        project_id: str,
        *,
        audio: UploadedPayload | None = None,
        cover: UploadedPayload | None = None,
        background: UploadedPayload | None = None,
        auto_analyze: bool = True,
    ) -> SongProject:
        """Store uploaded audio/cover/background in project scope and optionally analyze audio."""
        if audio is None and cover is None and background is None:
            raise MediaValidationError("At least one of audio, cover, or background must be sent")

        project = self._store.get(project_id)

        validated_audio = (
            validate_audio_upload(audio.filename, audio.data) if audio is not None else None
        )
        validated_cover = (
            validate_image_upload(cover.filename, cover.data) if cover is not None else None
        )
        validated_bg = (
            validate_image_upload(background.filename, background.data)
            if background is not None
            else None
        )

        assets = project.assets.model_copy(deep=True)
        steps = project.steps.model_copy(deep=True)
        track = project.track.model_copy(deep=True)
        saved_audio_path: Path | None = None
        cover_changed = False

        if audio is not None and validated_audio is not None:
            clean_audio_name, audio_ext = validated_audio
            new_audio_relpath = f"inputs/audio{audio_ext}"
            if assets.audio_relpath and assets.audio_relpath != new_audio_relpath:
                self._store.remove_asset(project_id, assets.audio_relpath)
            saved_audio_path = self._store.save_asset_bytes(
                project_id, new_audio_relpath, audio.data
            )
            assets.audio_filename = clean_audio_name
            assets.audio_relpath = new_audio_relpath
            track.source_filename = clean_audio_name
            steps.upload = "completed"

        if cover is not None and validated_cover is not None:
            clean_cover_name, cover_ext = validated_cover
            new_cover_relpath = f"inputs/cover{cover_ext}"
            if assets.cover_relpath and assets.cover_relpath != new_cover_relpath:
                self._store.remove_asset(project_id, assets.cover_relpath)
            self._store.save_asset_bytes(project_id, new_cover_relpath, cover.data)
            assets.cover_filename = clean_cover_name
            assets.cover_relpath = new_cover_relpath
            assets.cover_source = "uploaded"
            cover_changed = True
        elif saved_audio_path is not None and assets.cover_source != "uploaded":
            embedded = extract_embedded_cover_bytes(saved_audio_path)
            if embedded is not None:
                emb_bytes, emb_ext = embedded
                new_cover_relpath = f"inputs/cover{emb_ext}"
                if assets.cover_relpath and assets.cover_relpath != new_cover_relpath:
                    self._store.remove_asset(project_id, assets.cover_relpath)
                self._store.save_asset_bytes(project_id, new_cover_relpath, emb_bytes)
                assets.cover_filename = f"embedded_cover{emb_ext}"
                assets.cover_relpath = new_cover_relpath
                assets.cover_source = "embedded"
                track.has_embedded_cover = True
                cover_changed = True
            else:
                if assets.cover_relpath:
                    self._store.remove_asset(project_id, assets.cover_relpath)
                assets.cover_filename = None
                assets.cover_relpath = None
                assets.cover_source = "none"
                track.has_embedded_cover = False
                cover_changed = True

        if background is not None and validated_bg is not None:
            clean_bg_name, bg_ext = validated_bg
            new_bg_relpath = f"inputs/background{bg_ext}"
            if assets.background_relpath and assets.background_relpath != new_bg_relpath:
                self._store.remove_asset(project_id, assets.background_relpath)
            self._store.save_asset_bytes(project_id, new_bg_relpath, background.data)
            assets.background_filename = clean_bg_name
            assets.background_relpath = new_bg_relpath
            assets.background_source = "uploaded"
        elif assets.background_source != "uploaded":
            if assets.cover_relpath:
                assets.background_source = "cover_reuse"
            else:
                assets.background_source = "none"

        next_status: ProjectStatus = project.status
        next_overview = project.audio_overview
        if audio is not None:
            next_status = "assets_uploaded"
            steps.analyze = "pending"
            next_overview = None
        elif next_status == "draft" and assets.audio_relpath is not None:
            next_status = "assets_uploaded"

        # If cover updated on an already-analyzed project, refresh cover_palette immediately.
        if cover_changed and audio is None and next_overview is not None:
            cover_path = (
                self._store.resolve_asset_path(project_id, assets.cover_relpath)
                if assets.cover_relpath
                else None
            )
            palette = extract_cover_palette(cover_path)
            next_overview = next_overview.model_copy(update={"cover_palette": palette})
            existing_features = self._store.load_audio_features(project_id)
            if existing_features is not None:
                self._store.save_audio_features(
                    project_id,
                    existing_features.model_copy(update={"cover_palette": palette}),
                )

        saved = self._store.save(
            project.model_copy(
                update={
                    "assets": assets,
                    "steps": steps,
                    "track": track,
                    "status": next_status,
                    "audio_overview": next_overview,
                }
            )
        )

        if auto_analyze and audio is not None and saved.assets.audio_relpath is not None:
            return self.analyze_project(project_id)
        return saved

    def analyze_project(
        self,
        project_id: str,
        *,
        fps: int = 60,
        bands_count: int = 64,
        climax_duration_sec: float = 5.0,
    ) -> SongProject:
        """Run fast frame-aligned audio analysis and persist features + compact overview."""
        project = self._store.get(project_id)
        if not project.assets.audio_relpath:
            raise MediaValidationError("Upload an audio file before running audio analysis")

        audio_path = self._store.resolve_asset_path(project_id, project.assets.audio_relpath)
        if not audio_path.is_file():
            raise MediaValidationError(
                f"Stored audio file is missing: {project.assets.audio_relpath}"
            )

        cover_path: Path | None = None
        if project.assets.cover_relpath:
            candidate = self._store.resolve_asset_path(project_id, project.assets.cover_relpath)
            if candidate.is_file():
                cover_path = candidate

        try:
            raw_features = self._analyzer(
                audio_path,
                fps=fps,
                bands_count=bands_count,
                climax_duration_sec=climax_duration_sec,
                cover_path=cover_path,
            )
        except Exception as exc:
            failed_steps = project.steps.model_copy(update={"analyze": "failed"})
            self._store.save(project.model_copy(update={"steps": failed_steps}))
            raise AudioAnalysisError(f"Audio analysis failed: {exc}") from exc

        original_name = project.assets.audio_filename or audio_path.name
        features = apply_original_filename_metadata(raw_features, audio_path, original_name)

        features_relpath = self._store.save_audio_features(project_id, features)
        overview = _build_audio_overview(features)
        meta = features.metadata
        track_info = ProjectTrackInfo(
            title=meta.title,
            artist=meta.artist,
            genre=meta.genre,
            duration_sec=meta.duration_sec,
            sample_rate=meta.sample_rate,
            channels=meta.channels,
            has_embedded_cover=meta.has_embedded_cover
            or project.assets.cover_source == "embedded",
            source_filename=meta.source_filename,
            metadata_source=meta.metadata_source,
        )
        next_name = project.name
        if project.name == "Untitled Track" and meta.title:
            next_name = meta.title

        done_steps = project.steps.model_copy(
            update={"upload": "completed", "analyze": "completed"}
        )
        return self._store.save(
            project.model_copy(
                update={
                    "name": next_name,
                    "status": "analyzed",
                    "track": track_info,
                    "audio_overview": overview,
                    "audio_features_relpath": features_relpath,
                    "steps": done_steps,
                }
            )
        )

    def get_audio_features(self, project_id: str) -> AudioFeatures:
        self._store.get(project_id)
        features = self._store.load_audio_features(project_id)
        if features is None:
            raise ProjectNotFoundError(f"Audio features not yet analyzed for project: {project_id}")
        return features

    def resolve_asset_file(self, project_id: str, asset_kind: AssetKind) -> tuple[Path, str]:
        project = self._store.get(project_id)
        relpath_map: dict[AssetKind, str | None] = {
            "audio": project.assets.audio_relpath,
            "cover": project.assets.cover_relpath,
            "background": project.assets.background_relpath,
            "effective_background": project.assets.effective_background_relpath,
        }
        relpath = relpath_map[asset_kind]
        if not relpath:
            raise ProjectNotFoundError(f"Asset {asset_kind!r} not found for project: {project_id}")
        path = self._store.resolve_asset_path(project_id, relpath)
        if not path.is_file():
            raise ProjectNotFoundError(f"Asset file missing on disk: {relpath}")
        return path, guess_media_type(path)

    def archive_project(self, project_id: str) -> SongProject:
        return self._store.archive(project_id)

    def delete_project(self, project_id: str) -> None:
        self._store.delete(project_id)
