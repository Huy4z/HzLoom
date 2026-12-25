"""Application service layer for SongProject lifecycle (strictly backed by ProjectStore)."""

from __future__ import annotations

import re
import secrets
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from hzloom.ai_agent import run_ai_kickstart, run_ai_tune
from hzloom.asset_publishing import (
    AudioAnalysisError as AudioAnalysisError,
)
from hzloom.asset_publishing import (
    AudioAnalyzer,
    UploadedPayload,
    publish_audio_analysis,
    publish_uploaded_assets,
)
from hzloom.audio import analyze_audio
from hzloom.llm_gateway import LlmGateway, OpenAICompatibleGateway
from hzloom.llm_settings import FilesystemLlmSettingsStore
from hzloom.media_assets import MediaValidationError, guess_media_type
from hzloom.models import AudioFeatures
from hzloom.project_models import (
    AiTuneResponse,
    AiTuneSnapshot,
    AiTuneUndoResponse,
    CreateProjectRequest,
    PipelineLogEntry,
    ProjectDetailResponse,
    ProjectStatus,
    PublishingNotesResponse,
    SongProject,
    UpdateProjectRequest,
)
from hzloom.project_mutations import apply_project_patch
from hzloom.project_store import ProjectStore
from hzloom.template_registry import TemplatePackError, load_template_pack
from hzloom.visual_components import VisualComponents

_SLUG_RE = re.compile(r"[^a-zA-Z0-9]+")

AssetKind = Literal["audio", "cover", "background", "effective_background"]


class AssetNotFoundError(LookupError):
    """Raised when a requested project asset or analysis artifact does not exist."""


def _generate_project_id(name: str | None) -> str:
    raw = (name or "").strip().lower()
    slug = _SLUG_RE.sub("-", raw).strip("-")[:32]
    prefix = slug if slug and slug[0].isalnum() else "song"
    stamp = datetime.now(UTC).strftime("%Y%m%d")
    token = secrets.token_hex(3)
    return f"{prefix}-{stamp}-{token}"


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
        return self._store.update(
            project_id,
            lambda project: apply_project_patch(
                project, patch, self._default_components_for_template
            ),
            expected_edit_version=patch.expected_edit_version,
            bump_edit_version=True,
        )

    def _maybe_auto_kickstart(self, project_id: str, saved: SongProject) -> SongProject:
        if self._llm_settings_store is not None:
            public_cfg = self._llm_settings_store.get_public_view()
            if public_cfg.auto_kickstart and public_cfg.configured:
                return self.kickstart_project(project_id)
        return saved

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
        result = publish_uploaded_assets(
            self._store,
            self._analyzer,
            project_id,
            audio=audio,
            cover=cover,
            background=background,
            auto_analyze=auto_analyze,
        )
        if result.should_auto_kickstart:
            return self._maybe_auto_kickstart(project_id, result.project)
        return result.project

    def analyze_project(
        self,
        project_id: str,
        *,
        fps: int = 60,
        bands_count: int = 64,
        climax_duration_sec: float = 5.0,
    ) -> SongProject:
        """Run fast frame-aligned audio analysis and persist features + compact overview."""
        saved = publish_audio_analysis(
            self._store,
            self._analyzer,
            project_id,
            fps=fps,
            bands_count=bands_count,
            climax_duration_sec=climax_duration_sec,
        )
        return self._maybe_auto_kickstart(project_id, saved)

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
        return self._store.update(
            project_id,
            lambda latest: latest.model_copy(
                update={
                    "name": (
                        outcome.track_title
                        if latest.name == "Untitled Track" and outcome.track_title
                        else latest.name
                    ),
                    "template_id": outcome.template_id,
                    "visual_components": outcome.visual_components,
                    "recommended_preview_window": outcome.recommended_preview_window,
                    "track": latest.track.model_copy(
                        update={
                            "title": outcome.track_title,
                            "artist": outcome.track_artist,
                            "genre": outcome.track_genre,
                        }
                    ),
                    "steps": latest.steps.model_copy(update={"ai_kickstart": "completed"}),
                    "ai_kickstart": outcome.state,
                    "pipeline_logs": [*latest.pipeline_logs, outcome.log_entry][-50:],
                }
            ),
            bump_edit_version=True,
            bump_notes_version=True,
            notes_content=outcome.notes_markdown,
        )

    def get_notes(self, project_id: str) -> PublishingNotesResponse:
        stored = self._store.read_notes(project_id)
        return PublishingNotesResponse(
            content=stored.content,
            notes_relpath=stored.notes_relpath,
            notes_version=stored.notes_version,
            updated_at=stored.updated_at,
        )

    def save_notes(
        self,
        project_id: str,
        content: str,
        *,
        expected_notes_version: int | None = None,
    ) -> PublishingNotesResponse:
        stored = self._store.update_notes(
            project_id, content, expected_notes_version=expected_notes_version
        )
        return PublishingNotesResponse(
            content=stored.content,
            notes_relpath=stored.notes_relpath,
            notes_version=stored.notes_version,
            updated_at=stored.updated_at,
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

        def _apply_tune(latest: SongProject) -> SongProject:
            snapshot = AiTuneSnapshot(
                template_id=latest.template_id,
                visual_components=latest.visual_components.model_copy(deep=True),
                track=latest.track.model_copy(deep=True),
                instruction=instruction,
            )
            next_track = latest.track.model_copy(
                update={
                    "title": outcome.track_title
                    if outcome.track_title is not None
                    else latest.track.title,
                    "artist": outcome.track_artist
                    if outcome.track_artist is not None
                    else latest.track.artist,
                    "genre": outcome.track_genre
                    if outcome.track_genre is not None
                    else latest.track.genre,
                }
            )
            next_logs = (
                [*latest.pipeline_logs, outcome.log_entry][-50:]
                if outcome.log_entry is not None
                else latest.pipeline_logs
            )
            return latest.model_copy(
                update={
                    "template_id": outcome.template_id or latest.template_id,
                    "visual_components": outcome.visual_components,
                    "track": next_track,
                    "last_ai_tune_snapshot": snapshot,
                    "pipeline_logs": next_logs,
                }
            )

        saved = self._store.update(project_id, _apply_tune, bump_edit_version=True)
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
        saved = self._store.update(
            project_id,
            lambda latest: latest.model_copy(
                update={
                    "template_id": snapshot.template_id,
                    "visual_components": snapshot.visual_components,
                    "track": snapshot.track,
                    "last_ai_tune_snapshot": None,
                    "pipeline_logs": [*latest.pipeline_logs, log_entry][-50:],
                }
            ),
            bump_edit_version=True,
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
        features = self._store.load_audio_features(
            project_id, relpath=project.audio_features_relpath
        )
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
