"""Application service layer for SongProject lifecycle (strictly backed by ProjectStore)."""

from __future__ import annotations

import re
import secrets
from datetime import UTC, datetime
from pathlib import Path

from hzloom.ai_proposals import (
    AiKickstartApplyRequest,
    AiKickstartApplyResponse,
    AiKickstartProposalResponse,
    AiTuneApplyRequest,
    AiTuneProposalResponse,
)
from hzloom.ai_workflows import (
    apply_ai_kickstart_proposal,
    apply_ai_tune_proposal,
    propose_ai_kickstart,
    propose_ai_tune,
    run_protected_legacy_kickstart,
    run_protected_legacy_tune,
)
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
from hzloom.media_assets import guess_media_type
from hzloom.models import AudioFeatures
from hzloom.project_errors import (
    AssetKind as AssetKind,
)
from hzloom.project_errors import (
    AssetNotFoundError as AssetNotFoundError,
)
from hzloom.project_models import (
    AiTuneRequest,
    AiTuneResponse,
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
                return run_protected_legacy_kickstart(
                    self._store,
                    project_id,
                    settings_store=self._llm_settings_store,
                    gateway=self._llm_gateway,
                    templates_root=self._templates_root,
                    auto_triggered=True,
                )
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

    def propose_kickstart_project(self, project_id: str) -> AiKickstartProposalResponse:
        """Preview AI kickstart diffs and copyable notes draft without writing to storage."""
        return propose_ai_kickstart(
            self._store,
            project_id,
            settings_store=self._llm_settings_store,
            gateway=self._llm_gateway,
            templates_root=self._templates_root,
        )

    def apply_kickstart_proposal(
        self, project_id: str, req: AiKickstartApplyRequest
    ) -> AiKickstartApplyResponse:
        """Apply user-confirmed AI kickstart diffs and/or explicit notes append/replace."""
        return apply_ai_kickstart_proposal(
            self._store, project_id, req, templates_root=self._templates_root
        )

    def kickstart_project(self, project_id: str) -> SongProject:
        """Run optional AI kickstart with strict Pydantic validation & hand-edit protection."""
        return run_protected_legacy_kickstart(
            self._store,
            project_id,
            settings_store=self._llm_settings_store,
            gateway=self._llm_gateway,
            templates_root=self._templates_root,
            auto_triggered=False,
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

    def propose_tune_project(self, project_id: str, instruction: str) -> AiTuneProposalResponse:
        """Preview field-level AI natural language tuning diffs without mutating the project."""
        return propose_ai_tune(
            self._store,
            project_id,
            instruction,
            settings_store=self._llm_settings_store,
            gateway=self._llm_gateway,
            templates_root=self._templates_root,
        )

    def apply_tune_proposal(self, project_id: str, req: AiTuneApplyRequest) -> AiTuneResponse:
        """Apply a user-confirmed AI tune proposal after version & validation checks."""
        return apply_ai_tune_proposal(
            self._store, project_id, req, templates_root=self._templates_root
        )

    def tune_project(self, project_id: str, request: str | AiTuneRequest) -> AiTuneResponse:
        """Apply a strictly validated natural language parameter patch to a SongProject."""
        req = AiTuneRequest(instruction=request) if isinstance(request, str) else request
        return run_protected_legacy_tune(
            self._store,
            project_id,
            req,
            settings_store=self._llm_settings_store,
            gateway=self._llm_gateway,
            templates_root=self._templates_root,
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
