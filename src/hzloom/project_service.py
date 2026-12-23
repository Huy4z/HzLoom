"""Application service layer for SongProject lifecycle (strictly backed by ProjectStore)."""

from __future__ import annotations

import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from hzloom.ai_agent import run_ai_kickstart, run_ai_tune
from hzloom.audio import analyze_audio, extract_cover_palette
from hzloom.llm_gateway import LlmGateway, OpenAICompatibleGateway
from hzloom.llm_settings import FilesystemLlmSettingsStore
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
    AiTuneResponse,
    AiTuneSnapshot,
    AiTuneUndoResponse,
    AudioOverview,
    CreateProjectRequest,
    PipelineLogEntry,
    ProjectDetailResponse,
    ProjectStatus,
    ProjectTrackInfo,
    PublishingNotesResponse,
    SongProject,
    UpdateProjectRequest,
    utc_now,
)
from hzloom.project_store import ProjectStore
from hzloom.template_registry import TemplatePackError, load_template_pack
from hzloom.visual_components import VisualComponents

_SLUG_RE = re.compile(r"[^a-zA-Z0-9]+")

AssetKind = Literal["audio", "cover", "background", "effective_background"]
AudioAnalyzer = Callable[..., AudioFeatures]


class AudioAnalysisError(RuntimeError):
    """Raised when audio probing or FFT analysis fails for an uploaded file."""


class AssetNotFoundError(LookupError):
    """Raised when a requested project asset or analysis artifact does not exist."""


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
        llm_settings_store: FilesystemLlmSettingsStore | None = None,
        llm_gateway: LlmGateway | None = None,
        templates_root: str | Path | None = None,
    ) -> None:
        self._store = store
        self._analyzer: AudioAnalyzer = analyzer or analyze_audio
        self._llm_settings_store = llm_settings_store
        self._llm_gateway: LlmGateway = llm_gateway or OpenAICompatibleGateway()
        self._templates_root = templates_root

    def _stage_asset_replacement(
        self,
        project_id: str,
        *,
        new_relpath: str,
        old_relpath: str | None,
        data: bytes,
        stale_relpaths: list[str],
    ) -> Path:
        """Write replacement asset first and defer old-path removal until metadata saves."""
        saved_path = self._store.save_asset_bytes(project_id, new_relpath, data)
        if old_relpath and old_relpath != new_relpath:
            stale_relpaths.append(old_relpath)
        return saved_path

    def _default_components_for_template(self, template_id: str) -> VisualComponents:
        try:
            pack = load_template_pack(template_id, templates_root=self._templates_root)
            return pack.manifest.resolved_default_components()
        except TemplatePackError:
            return VisualComponents()

    def create_project(self, payload: CreateProjectRequest | None = None) -> SongProject:
        req = payload or CreateProjectRequest()
        name = (req.name or "").strip() or "Untitled Track"
        project = SongProject(
            project_id=_generate_project_id(name),
            name=name,
            template_id=req.template_id,
            visual_components=self._default_components_for_template(req.template_id),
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
            updates["name"] = patch.name
        if patch.template_id is not None:
            updates["template_id"] = patch.template_id
        if patch.visual_components is not None:
            updates["visual_components"] = patch.visual_components
        elif patch.reset_components_to_template:
            target_template = patch.template_id or project.template_id
            updates["visual_components"] = self._default_components_for_template(target_template)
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
        stale_relpaths: list[str] = []
        saved_audio_path: Path | None = None
        cover_changed = False

        if audio is not None and validated_audio is not None:
            clean_audio_name, audio_ext = validated_audio
            new_audio_relpath = f"inputs/audio{audio_ext}"
            saved_audio_path = self._stage_asset_replacement(
                project_id,
                new_relpath=new_audio_relpath,
                old_relpath=assets.audio_relpath,
                data=audio.data,
                stale_relpaths=stale_relpaths,
            )
            assets.audio_filename = clean_audio_name
            assets.audio_relpath = new_audio_relpath
            track = ProjectTrackInfo(source_filename=clean_audio_name)
            steps.upload = "completed"
            steps.analyze = "pending"
            steps.preview = "pending"
            steps.render = "pending"
            if project.audio_features_relpath:
                stale_relpaths.append(project.audio_features_relpath)

        if cover is not None and validated_cover is not None:
            clean_cover_name, cover_ext = validated_cover
            new_cover_relpath = f"inputs/cover{cover_ext}"
            self._stage_asset_replacement(
                project_id,
                new_relpath=new_cover_relpath,
                old_relpath=assets.cover_relpath,
                data=cover.data,
                stale_relpaths=stale_relpaths,
            )
            assets.cover_filename = clean_cover_name
            assets.cover_relpath = new_cover_relpath
            assets.cover_source = "uploaded"
            cover_changed = True
        elif saved_audio_path is not None and assets.cover_source != "uploaded":
            embedded = extract_embedded_cover_bytes(saved_audio_path)
            if embedded is not None:
                emb_bytes, emb_ext = embedded
                new_cover_relpath = f"inputs/cover{emb_ext}"
                self._stage_asset_replacement(
                    project_id,
                    new_relpath=new_cover_relpath,
                    old_relpath=assets.cover_relpath,
                    data=emb_bytes,
                    stale_relpaths=stale_relpaths,
                )
                assets.cover_filename = f"embedded_cover{emb_ext}"
                assets.cover_relpath = new_cover_relpath
                assets.cover_source = "embedded"
                track.has_embedded_cover = True
                cover_changed = True
            else:
                if assets.cover_relpath:
                    stale_relpaths.append(assets.cover_relpath)
                assets.cover_filename = None
                assets.cover_relpath = None
                assets.cover_source = "none"
                track.has_embedded_cover = False
                cover_changed = True

        if background is not None and validated_bg is not None:
            clean_bg_name, bg_ext = validated_bg
            new_bg_relpath = f"inputs/background{bg_ext}"
            self._stage_asset_replacement(
                project_id,
                new_relpath=new_bg_relpath,
                old_relpath=assets.background_relpath,
                data=background.data,
                stale_relpaths=stale_relpaths,
            )
            assets.background_filename = clean_bg_name
            assets.background_relpath = new_bg_relpath
            assets.background_source = "uploaded"
        elif assets.background_source != "uploaded":
            assets.background_source = "cover_reuse" if assets.cover_relpath else "none"

        next_status: ProjectStatus = project.status
        next_overview = project.audio_overview
        next_features_relpath = project.audio_features_relpath
        if audio is not None:
            next_status = "assets_uploaded"
            next_overview = None
            next_features_relpath = None
        elif next_status in ("draft", "archived") and assets.audio_relpath is not None:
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
                    "archived": False,
                    "assets": assets,
                    "steps": steps,
                    "track": track,
                    "status": next_status,
                    "audio_overview": next_overview,
                    "audio_features_relpath": next_features_relpath,
                }
            )
        )

        for stale in stale_relpaths:
            self._store.remove_asset(project_id, stale)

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

        audio_relpath = project.assets.audio_relpath
        audio_path = self._store.resolve_asset_path(project_id, audio_relpath)
        if not audio_path.is_file():
            raise MediaValidationError(f"Stored audio file is missing: {audio_relpath}")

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
            latest_on_err = self._store.get(project_id)
            failed_steps = latest_on_err.steps.model_copy(update={"analyze": "failed"})
            self._store.save(latest_on_err.model_copy(update={"steps": failed_steps}))
            raise AudioAnalysisError(f"Audio analysis failed: {exc}") from exc

        # Reload latest snapshot so concurrent cover/background/metadata updates are preserved.
        latest = self._store.get(project_id)
        original_name = latest.assets.audio_filename or audio_path.name
        features = apply_original_filename_metadata(raw_features, audio_path, original_name)

        # Refresh palette if cover changed while analysis was in flight.
        if (
            latest.assets.cover_relpath
            and latest.assets.cover_relpath != project.assets.cover_relpath
        ):
            fresh_cover = self._store.resolve_asset_path(project_id, latest.assets.cover_relpath)
            if fresh_cover.is_file():
                features = features.model_copy(
                    update={"cover_palette": extract_cover_palette(fresh_cover)}
                )

        features_relpath = self._store.save_audio_features(project_id, features)
        overview = _build_audio_overview(features)
        meta = features.metadata
        has_extractable_embedded_cover = latest.assets.cover_source == "embedded"

        if latest.track.metadata_source == "manual":
            track_info = latest.track.model_copy(
                update={
                    "duration_sec": meta.duration_sec,
                    "sample_rate": meta.sample_rate,
                    "channels": meta.channels,
                    "has_embedded_cover": has_extractable_embedded_cover,
                    "source_filename": meta.source_filename,
                }
            )
        else:
            track_info = ProjectTrackInfo(
                title=meta.title,
                artist=meta.artist,
                genre=meta.genre,
                duration_sec=meta.duration_sec,
                sample_rate=meta.sample_rate,
                channels=meta.channels,
                has_embedded_cover=has_extractable_embedded_cover,
                source_filename=meta.source_filename,
                metadata_source=meta.metadata_source,
            )

        next_name = latest.name
        if latest.name == "Untitled Track" and track_info.title:
            next_name = track_info.title

        done_steps = latest.steps.model_copy(
            update={"upload": "completed", "analyze": "completed"}
        )
        saved = self._store.save(
            latest.model_copy(
                update={
                    "archived": False,
                    "name": next_name,
                    "status": "analyzed",
                    "track": track_info,
                    "audio_overview": overview,
                    "audio_features_relpath": features_relpath,
                    "recommended_preview_window": overview.climax.model_copy(deep=True),
                    "steps": done_steps,
                }
            )
        )
        if self._llm_settings_store is not None:
            public_cfg = self._llm_settings_store.get_public_view()
            if public_cfg.auto_kickstart and public_cfg.configured:
                return self.kickstart_project(project_id)
        return saved

    def kickstart_project(self, project_id: str) -> SongProject:
        """Run optional AI kickstart with strict Pydantic validation and deterministic fallback."""
        project = self._store.get(project_id)
        if project.audio_overview is None:
            raise MediaValidationError("Run audio analysis before triggering AI kickstart")
        if self._llm_settings_store is None:
            raise MediaValidationError("LLM settings store is not configured")

        outcome = run_ai_kickstart(
            project,
            settings_store=self._llm_settings_store,
            gateway=self._llm_gateway,
            templates_root=self._templates_root,
        )
        notes_relpath = self._store.save_notes(project_id, outcome.notes_markdown)

        latest = self._store.get(project_id)
        next_track = latest.track.model_copy(
            update={
                "title": outcome.track_title,
                "artist": outcome.track_artist,
                "genre": outcome.track_genre,
            }
        )
        next_name = latest.name
        if latest.name == "Untitled Track" and outcome.track_title:
            next_name = outcome.track_title

        next_steps = latest.steps.model_copy(update={"ai_kickstart": "completed"})
        next_logs: list[PipelineLogEntry] = [*latest.pipeline_logs, outcome.log_entry][-50:]

        return self._store.save(
            latest.model_copy(
                update={
                    "name": next_name,
                    "template_id": outcome.template_id,
                    "visual_components": outcome.visual_components,
                    "recommended_preview_window": outcome.recommended_preview_window,
                    "track": next_track,
                    "steps": next_steps,
                    "ai_kickstart": outcome.state,
                    "pipeline_logs": next_logs,
                    "notes_relpath": notes_relpath,
                }
            )
        )

    def get_notes(self, project_id: str) -> PublishingNotesResponse:
        project = self._store.get(project_id)
        content = self._store.load_notes(project_id)
        return PublishingNotesResponse(
            content=content,
            notes_relpath=project.notes_relpath,
            updated_at=project.updated_at if content else None,
        )

    def save_notes(self, project_id: str, content: str) -> PublishingNotesResponse:
        project = self._store.get(project_id)
        relpath = self._store.save_notes(project_id, content)
        if project.notes_relpath != relpath:
            project = self._store.save(project.model_copy(update={"notes_relpath": relpath}))
        return PublishingNotesResponse(
            content=content,
            notes_relpath=relpath,
            updated_at=utc_now() if content or project.notes_relpath else None,
        )

    def tune_project(self, project_id: str, instruction: str) -> AiTuneResponse:
        """Apply a strictly validated natural language parameter patch to a SongProject."""
        project = self._store.get(project_id)
        if self._llm_settings_store is None:
            return AiTuneResponse(
                status="unconfigured",
                applied=False,
                message="未配置 LLM 设置存储，暂无法使用自然语言调参。",
                can_undo=project.last_ai_tune_snapshot is not None,
                suggest_preview=False,
                project=ProjectDetailResponse.from_project(project),
            )

        outcome = run_ai_tune(
            project,
            instruction,
            settings_store=self._llm_settings_store,
            gateway=self._llm_gateway,
            templates_root=self._templates_root,
        )
        if not outcome.applied or outcome.visual_components is None:
            return AiTuneResponse(
                status=outcome.status,
                applied=False,
                message=outcome.message,
                patch={},
                changed_fields=[],
                can_undo=project.last_ai_tune_snapshot is not None,
                suggest_preview=False,
                project=ProjectDetailResponse.from_project(project),
            )

        latest = self._store.get(project_id)
        snapshot = AiTuneSnapshot(
            template_id=latest.template_id,
            visual_components=latest.visual_components.model_copy(deep=True),
            track=latest.track.model_copy(deep=True),
            instruction=instruction,
        )
        next_track = latest.track.model_copy(
            update={
                "title": (
                    outcome.track_title
                    if outcome.track_title is not None
                    else latest.track.title
                ),
                "artist": (
                    outcome.track_artist
                    if outcome.track_artist is not None
                    else latest.track.artist
                ),
                "genre": (
                    outcome.track_genre
                    if outcome.track_genre is not None
                    else latest.track.genre
                ),
            }
        )
        next_logs = (
            [*latest.pipeline_logs, outcome.log_entry][-50:]
            if outcome.log_entry is not None
            else latest.pipeline_logs
        )
        saved = self._store.save(
            latest.model_copy(
                update={
                    "template_id": outcome.template_id or latest.template_id,
                    "visual_components": outcome.visual_components,
                    "track": next_track,
                    "last_ai_tune_snapshot": snapshot,
                    "pipeline_logs": next_logs,
                }
            )
        )
        return AiTuneResponse(
            status="applied",
            applied=True,
            message=outcome.message,
            patch=outcome.patch,
            changed_fields=outcome.changed_fields,
            can_undo=True,
            suggest_preview=True,
            project=ProjectDetailResponse.from_project(saved),
        )

    def undo_ai_tune(self, project_id: str) -> AiTuneUndoResponse:
        """Revert the most recent AI parameter tuning operation on a SongProject."""
        project = self._store.get(project_id)
        snapshot = project.last_ai_tune_snapshot
        if snapshot is None:
            return AiTuneUndoResponse(
                reverted=False,
                message="当前没有可撤回的 AI 调参记录。",
                can_undo=False,
                project=ProjectDetailResponse.from_project(project),
            )

        log_entry = PipelineLogEntry(
            step="ai_tune",
            level="info",
            message="已一键撤回最近一次 AI 自然语言调参，恢复至先前参数配置。",
        )
        saved = self._store.save(
            project.model_copy(
                update={
                    "template_id": snapshot.template_id,
                    "visual_components": snapshot.visual_components,
                    "track": snapshot.track,
                    "last_ai_tune_snapshot": None,
                    "pipeline_logs": [*project.pipeline_logs, log_entry][-50:],
                }
            )
        )
        return AiTuneUndoResponse(
            reverted=True,
            message="已撤回最近一次 AI 调参，组件面板与 2D 布局已恢复。",
            can_undo=False,
            project=ProjectDetailResponse.from_project(saved),
        )

    def get_audio_features(self, project_id: str) -> AudioFeatures:
        project = self._store.get(project_id)
        if not project.audio_features_relpath:
            raise AssetNotFoundError(f"Audio features not yet analyzed for project: {project_id}")
        features = self._store.load_audio_features(project_id)
        if features is None:
            raise AssetNotFoundError(f"Audio features missing for project: {project_id}")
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
            raise AssetNotFoundError(f"Asset {asset_kind!r} not found for project: {project_id}")
        path = self._store.resolve_asset_path(project_id, relpath)
        if not path.is_file():
            raise AssetNotFoundError(f"Asset file missing on disk: {relpath}")
        return path, guess_media_type(path)

    def archive_project(self, project_id: str) -> SongProject:
        return self._store.archive(project_id)

    def delete_project(self, project_id: str) -> None:
        self._store.delete(project_id)
