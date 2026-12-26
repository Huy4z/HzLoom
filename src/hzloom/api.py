"""FastAPI HTTP backend for HzLoom 2.0 Web workbench (Issue #12)."""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, File, Form, Query, Response, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware

from hzloom.api_ai import register_ai_routes
from hzloom.api_errors import register_exception_handlers
from hzloom.api_preview_jobs import register_preview_job_routes
from hzloom.cache_cleanup import (
    DEFAULT_PREVIEW_RETENTION_DAYS,
    CacheCleanupService,
    register_cache_routes,
)
from hzloom.escape_hatch_service import (
    BlenderLauncher,
    EscapeHatchExportRequest,
    EscapeHatchOpenResponse,
    EscapeHatchReassembleRequest,
    EscapeHatchRunner,
    EscapeHatchService,
    EscapeHatchStatusResponse,
)
from hzloom.gpu_queue import SharedGpuQueue
from hzloom.llm_gateway import (
    LlmConfig,
    LlmConfigPublicView,
    LlmGateway,
    LlmTestRequest,
    LlmTestResult,
    OpenAICompatibleGateway,
    UpdateLlmConfigRequest,
)
from hzloom.llm_settings import FilesystemLlmSettingsStore
from hzloom.media_streaming import register_media_routes
from hzloom.models import AudioFeatures
from hzloom.output_verification import OutputVerifier
from hzloom.preview_jobs import DEFAULT_SYNC_QUEUE_TIMEOUT_SEC
from hzloom.preview_service import (
    ClipPreviewRequest,
    FramePreviewRequest,
    PreviewArtifactResponse,
    PreviewRunner,
    PreviewService,
)
from hzloom.process_control import DEFAULT_STALL_TIMEOUT_SEC, DEFAULT_TERMINATE_GRACE_SEC
from hzloom.project_models import (
    AiTuneRequest,
    AiTuneResponse,
    AiTuneUndoResponse,
    CreateProjectRequest,
    ProjectDetailResponse,
    ProjectListResponse,
    ProjectStatus,
    PublishingNotesResponse,
    TemplateListResponse,
    TemplateSummaryResponse,
    UpdateProjectRequest,
    UpdatePublishingNotesRequest,
)
from hzloom.project_service import (
    AudioAnalyzer,
    ProjectService,
    UploadedPayload,
)
from hzloom.project_store import FilesystemProjectStore, ProjectStore
from hzloom.render_manifest import EnvSignatureFn
from hzloom.render_service import (
    FullRenderRequest,
    FullRenderRunner,
    RenderJobResponse,
    RenderService,
    RerunStepName,
    StepRerunRequest,
    StepRerunResponse,
)
from hzloom.render_speedup_policy import RenderSpeedupPolicy
from hzloom.template_registry import discover_templates_with_errors

_LOGGER = logging.getLogger(__name__)


def _default_projects_dir() -> Path:
    env_dir = os.environ.get("HZLOOM_PROJECTS_DIR")
    if env_dir:
        return Path(env_dir)
    return Path.cwd() / "projects"


async def _read_optional_upload(upload: UploadFile | None) -> UploadedPayload | None:
    if upload is None:
        return None
    data = await upload.read()
    return UploadedPayload(filename=upload.filename or "", data=data)


def _default_config_dir() -> Path:
    env_dir = os.environ.get("HZLOOM_CONFIG_DIR")
    if env_dir:
        return Path(env_dir)
    return Path.cwd() / ".hzloom"


def _register_render_routes(app: FastAPI, render_service: RenderService) -> None:
    @app.post(
        "/api/projects/{project_id}/render",
        response_model=RenderJobResponse,
        status_code=status.HTTP_202_ACCEPTED,
    )
    def start_full_render(
        project_id: str,
        payload: FullRenderRequest | None = None,
    ) -> RenderJobResponse:
        return render_service.start_render(project_id, payload)

    @app.get("/api/projects/{project_id}/render", response_model=RenderJobResponse)
    def get_full_render_status(project_id: str) -> RenderJobResponse:
        return render_service.get_render_status(project_id)

    @app.post("/api/projects/{project_id}/render/cancel", response_model=RenderJobResponse)
    def cancel_full_render(
        project_id: str,
        job_id: Annotated[str | None, Query()] = None,
    ) -> RenderJobResponse:
        return render_service.cancel_render(project_id, job_id=job_id)


def create_app(
    *,
    store: ProjectStore | None = None,
    analyzer: AudioAnalyzer | None = None,
    preview_runner: PreviewRunner | None = None,
    render_runner: FullRenderRunner | None = None,
    escape_hatch_runner: EscapeHatchRunner | None = None,
    blender_launcher: BlenderLauncher | None = None,
    llm_settings_store: FilesystemLlmSettingsStore | None = None,
    llm_gateway: LlmGateway | None = None,
    templates_root: str | Path | None = None,
    now_fn: Callable[[], datetime] | None = None,
    preview_retention_days: int = DEFAULT_PREVIEW_RETENTION_DAYS,
    gpu_queue: SharedGpuQueue | None = None,
    preview_sync_queue_timeout_sec: float = DEFAULT_SYNC_QUEUE_TIMEOUT_SEC,
    escape_hatch_sync_queue_timeout_sec: float = DEFAULT_SYNC_QUEUE_TIMEOUT_SEC,
    render_verifier: OutputVerifier | None = None,
    render_stall_timeout_sec: float = DEFAULT_STALL_TIMEOUT_SEC,
    render_terminate_grace_sec: float = DEFAULT_TERMINATE_GRACE_SEC,
    render_env_signature_fn: EnvSignatureFn | None = None,
    render_speedup_policy: RenderSpeedupPolicy | None = None,
) -> FastAPI:
    """Create a configured FastAPI application backed by the given ProjectStore."""
    resolved_store = store or FilesystemProjectStore(_default_projects_dir())
    resolved_llm_store = llm_settings_store or FilesystemLlmSettingsStore(_default_config_dir())
    resolved_llm_gateway: LlmGateway = llm_gateway or OpenAICompatibleGateway()
    resolved_gpu_queue = gpu_queue or SharedGpuQueue(now_fn=now_fn)
    service = ProjectService(
        store=resolved_store,
        analyzer=analyzer,
        llm_settings_store=resolved_llm_store,
        llm_gateway=resolved_llm_gateway,
        templates_root=templates_root,
    )
    preview_service = PreviewService(
        store=resolved_store,
        runner=preview_runner,
        gpu_queue=resolved_gpu_queue,
        now_fn=now_fn,
        retention_days=preview_retention_days,
        sync_queue_timeout_sec=preview_sync_queue_timeout_sec,
        templates_root=templates_root,
    )
    cache_service = CacheCleanupService(
        store=resolved_store,
        now_fn=now_fn,
        retention_days=preview_retention_days,
    )
    render_service = RenderService(
        store=resolved_store,
        runner=render_runner,
        gpu_queue=resolved_gpu_queue,
        output_verifier=render_verifier,
        stall_timeout_sec=render_stall_timeout_sec,
        terminate_grace_sec=render_terminate_grace_sec,
        now_fn=now_fn,
        templates_root=templates_root,
        env_signature_fn=render_env_signature_fn,
        speedup_policy=render_speedup_policy,
    )
    escape_hatch_service = EscapeHatchService(
        store=resolved_store,
        runner=escape_hatch_runner,
        launcher=blender_launcher,
        gpu_queue=resolved_gpu_queue,
        sync_queue_timeout_sec=escape_hatch_sync_queue_timeout_sec,
        now_fn=now_fn,
        templates_root=templates_root,
    )

    app = FastAPI(
        title="HzLoom 2.0 API",
        version="0.1.0",
        description="SongProject management, fast audio feature analysis, and workbench API.",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "http://localhost:4173",
            "http://127.0.0.1:4173",
        ],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    register_exception_handlers(app)
    register_ai_routes(app, service)
    register_media_routes(app, resolved_store)
    register_cache_routes(app, cache_service)
    register_preview_job_routes(app, preview_service.jobs)
    _register_render_routes(app, render_service)
    app.state.gpu_queue = resolved_gpu_queue

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/templates", response_model=TemplateListResponse)
    def list_templates() -> TemplateListResponse:
        discovery = discover_templates_with_errors(templates_root=templates_root)
        for diag in discovery.errors:
            _LOGGER.warning("Skipping invalid TemplatePack %s: %s", diag.template_id, diag.message)
        return TemplateListResponse(
            items=[
                TemplateSummaryResponse(
                    template_id=pack.manifest.template_id,
                    version=pack.manifest.version,
                    name=pack.manifest.name,
                    description=pack.manifest.description,
                    style_tags=list(pack.manifest.style_tags),
                    aspect_ratio=pack.manifest.aspect_ratio,
                    default_resolution=pack.manifest.default_resolution,
                    default_fps=pack.manifest.default_fps,
                    default_components=pack.manifest.resolved_default_components(),
                )
                for pack in discovery.packs
            ]
        )

    @app.get("/api/llm/config", response_model=LlmConfigPublicView)
    def get_llm_config() -> LlmConfigPublicView:
        return resolved_llm_store.get_public_view()

    @app.put("/api/llm/config", response_model=LlmConfigPublicView)
    def update_llm_config(payload: UpdateLlmConfigRequest) -> LlmConfigPublicView:
        return resolved_llm_store.update(payload)

    @app.post("/api/llm/test", response_model=LlmTestResult)
    def test_llm_connection(payload: LlmTestRequest | None = None) -> LlmTestResult:
        saved_cfg = resolved_llm_store.load_config()
        saved_key = resolved_llm_store.load_api_key() or ""
        req = payload or LlmTestRequest()
        effective_cfg = LlmConfig(
            base_url=req.base_url if req.base_url is not None else saved_cfg.base_url,
            model=req.model if req.model is not None else saved_cfg.model,
            auto_kickstart=saved_cfg.auto_kickstart,
            timeout_sec=req.timeout_sec if req.timeout_sec is not None else saved_cfg.timeout_sec,
        )
        effective_key = req.api_key.strip() if req.api_key is not None else saved_key
        return resolved_llm_gateway.test_connection(effective_cfg, effective_key)

    @app.post(
        "/api/projects",
        response_model=ProjectDetailResponse,
        status_code=status.HTTP_201_CREATED,
    )
    def create_project(payload: CreateProjectRequest | None = None) -> ProjectDetailResponse:
        project = service.create_project(payload)
        return ProjectDetailResponse.from_project(project)

    @app.get("/api/projects", response_model=ProjectListResponse)
    def list_projects(
        include_archived: Annotated[bool, Query()] = False,
        project_status: Annotated[ProjectStatus | None, Query(alias="status")] = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> ProjectListResponse:
        items, total = service.list_projects(
            include_archived=include_archived,
            status=project_status,
            limit=limit,
            offset=offset,
        )
        return ProjectListResponse(
            items=[ProjectDetailResponse.from_project(p) for p in items],
            total=total,
        )

    @app.get("/api/projects/{project_id}", response_model=ProjectDetailResponse)
    def get_project(project_id: str) -> ProjectDetailResponse:
        enriched = render_service.enrich_project(service.get_project(project_id))
        return ProjectDetailResponse.from_project(enriched)

    @app.patch("/api/projects/{project_id}", response_model=ProjectDetailResponse)
    def update_project(
        project_id: str,
        payload: UpdateProjectRequest,
    ) -> ProjectDetailResponse:
        return ProjectDetailResponse.from_project(service.update_project(project_id, payload))

    @app.post("/api/projects/{project_id}/assets", response_model=ProjectDetailResponse)
    async def upload_project_assets(
        project_id: str,
        audio: Annotated[UploadFile | None, File()] = None,
        cover: Annotated[UploadFile | None, File()] = None,
        background: Annotated[UploadFile | None, File()] = None,
        auto_analyze: Annotated[bool, Form()] = True,
    ) -> ProjectDetailResponse:
        audio_payload = await _read_optional_upload(audio)
        cover_payload = await _read_optional_upload(cover)
        bg_payload = await _read_optional_upload(background)
        project = await run_in_threadpool(
            service.upload_assets,
            project_id,
            audio=audio_payload,
            cover=cover_payload,
            background=bg_payload,
            auto_analyze=auto_analyze,
        )
        return ProjectDetailResponse.from_project(project)

    @app.post("/api/projects/{project_id}/analyze", response_model=ProjectDetailResponse)
    def analyze_project(
        project_id: str,
        fps: Annotated[int, Query(ge=24, le=120)] = 60,
        climax_duration_sec: Annotated[float, Query(gt=0.5, le=30.0)] = 5.0,
    ) -> ProjectDetailResponse:
        project = service.analyze_project(
            project_id,
            fps=fps,
            climax_duration_sec=climax_duration_sec,
        )
        return ProjectDetailResponse.from_project(project)

    @app.get("/api/projects/{project_id}/audio-features", response_model=AudioFeatures)
    def get_audio_features(project_id: str) -> AudioFeatures:
        return service.get_audio_features(project_id)

    @app.post(
        "/api/projects/{project_id}/preview/frame",
        response_model=PreviewArtifactResponse,
    )
    async def render_frame_preview(
        project_id: str,
        payload: FramePreviewRequest | None = None,
    ) -> PreviewArtifactResponse:
        return await run_in_threadpool(
            preview_service.render_frame_preview,
            project_id,
            payload,
        )

    @app.post(
        "/api/projects/{project_id}/preview/clip",
        response_model=PreviewArtifactResponse,
    )
    async def render_clip_preview(
        project_id: str,
        payload: ClipPreviewRequest | None = None,
    ) -> PreviewArtifactResponse:
        return await run_in_threadpool(
            preview_service.render_clip_preview,
            project_id,
            payload,
        )

    @app.post(
        "/api/projects/{project_id}/steps/{step_name}/rerun",
        response_model=StepRerunResponse,
    )
    async def rerun_pipeline_step(
        project_id: str,
        step_name: RerunStepName,
        response: Response,
        payload: StepRerunRequest | None = None,
    ) -> StepRerunResponse:
        req = payload or StepRerunRequest()
        if step_name == "analyze":
            updated = await run_in_threadpool(service.analyze_project, project_id)
            return StepRerunResponse(
                step="analyze",
                status="completed",
                message="已重新完成音频特征分析",
                project=ProjectDetailResponse.from_project(updated),
            )
        if step_name == "ai_kickstart":
            updated = await run_in_threadpool(service.kickstart_project, project_id)
            return StepRerunResponse(
                step="ai_kickstart",
                status="completed",
                message="已重新执行 AI 智能起手",
                project=ProjectDetailResponse.from_project(updated),
            )
        if step_name == "preview":
            await run_in_threadpool(
                preview_service.render_frame_preview,
                project_id,
                FramePreviewRequest(
                    force=True,
                    scene_source=req.scene_source,
                    use_custom_scene=req.use_custom_scene,
                ),
            )
            updated = service.get_project(project_id)
            return StepRerunResponse(
                step="preview",
                status="completed",
                message="已强制重新渲染单帧预览",
                project=ProjectDetailResponse.from_project(updated),
            )
        if step_name == "render":
            render_req = FullRenderRequest(
                preset=req.preset,
                width=req.width,
                height=req.height,
                fps=req.fps,
                resume=req.resume,
                encode_only=False,
                scene_source=req.scene_source,
                use_custom_scene=req.use_custom_scene,
            )
            job = render_service.start_render(project_id, render_req)
            response.status_code = status.HTTP_202_ACCEPTED
            return StepRerunResponse(
                step="render", status="running", message="已重新启动全片渲染任务", render_job=job
            )
        encode_req = FullRenderRequest(
            preset=req.preset,
            width=req.width,
            height=req.height,
            fps=req.fps,
            resume=True,
            encode_only=True,
            scene_source=req.scene_source,
            use_custom_scene=req.use_custom_scene,
            source_job_id=req.source_job_id,
        )
        job = render_service.start_render(project_id, encode_req)
        response.status_code = status.HTTP_202_ACCEPTED
        return StepRerunResponse(
            step="encode", status="running", message="已启动仅重编码 MP4 任务", render_job=job
        )

    @app.get(
        "/api/projects/{project_id}/escape-hatch",
        response_model=EscapeHatchStatusResponse,
    )
    def get_escape_hatch_status(project_id: str) -> EscapeHatchStatusResponse:
        return escape_hatch_service.get_status(project_id)

    @app.post(
        "/api/projects/{project_id}/escape-hatch/export",
        response_model=EscapeHatchStatusResponse,
    )
    async def export_escape_hatch_scene(
        project_id: str,
        payload: EscapeHatchExportRequest | None = None,
    ) -> EscapeHatchStatusResponse:
        req = payload or EscapeHatchExportRequest()
        return await run_in_threadpool(
            escape_hatch_service.export_scene,
            project_id,
            force_reassemble=req.force_reassemble,
        )

    @app.post(
        "/api/projects/{project_id}/escape-hatch/open",
        response_model=EscapeHatchOpenResponse,
    )
    def open_escape_hatch_scene(project_id: str) -> EscapeHatchOpenResponse:
        return escape_hatch_service.open_in_blender(project_id)

    @app.post(
        "/api/projects/{project_id}/escape-hatch/reassemble",
        response_model=EscapeHatchStatusResponse,
    )
    async def reassemble_escape_hatch_scene(
        project_id: str,
        payload: EscapeHatchReassembleRequest,
    ) -> EscapeHatchStatusResponse:
        return await run_in_threadpool(
            escape_hatch_service.reassemble_scene,
            project_id,
            confirm=payload.confirm,
        )

    @app.post("/api/projects/{project_id}/ai-kickstart", response_model=ProjectDetailResponse)
    def kickstart_project(project_id: str) -> ProjectDetailResponse:
        return ProjectDetailResponse.from_project(service.kickstart_project(project_id))

    @app.post("/api/projects/{project_id}/ai-tune", response_model=AiTuneResponse)
    def tune_project(project_id: str, payload: AiTuneRequest) -> AiTuneResponse:
        return service.tune_project(project_id, payload)

    @app.post("/api/projects/{project_id}/ai-tune/undo", response_model=AiTuneUndoResponse)
    def undo_ai_tune(project_id: str) -> AiTuneUndoResponse:
        return service.undo_ai_tune(project_id)

    @app.get("/api/projects/{project_id}/notes", response_model=PublishingNotesResponse)
    def get_project_notes(project_id: str) -> PublishingNotesResponse:
        return service.get_notes(project_id)

    @app.put("/api/projects/{project_id}/notes", response_model=PublishingNotesResponse)
    def update_project_notes(
        project_id: str,
        payload: UpdatePublishingNotesRequest,
    ) -> PublishingNotesResponse:
        return service.save_notes(
            project_id,
            payload.content,
            expected_notes_version=payload.expected_notes_version,
        )

    @app.delete("/api/projects/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
    def delete_project(project_id: str) -> Response:
        service.delete_project(project_id)
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    return app


def main() -> None:
    """Run local uvicorn server (`uv run python -m hzloom.api`)."""
    import uvicorn

    host = os.environ.get("HZLOOM_API_HOST", "127.0.0.1")
    port = int(os.environ.get("HZLOOM_API_PORT", "8000"))
    uvicorn.run(create_app(), host=host, port=port)


if __name__ == "__main__":
    main()
