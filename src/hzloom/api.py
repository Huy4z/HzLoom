"""FastAPI HTTP backend for HzLoom 2.0 Web workbench (Issue #12)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, File, Form, HTTPException, Query, Response, UploadFile, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from hzloom.media_assets import MediaValidationError
from hzloom.models import AudioFeatures
from hzloom.project_models import (
    CreateProjectRequest,
    ProjectDetailResponse,
    ProjectListResponse,
    ProjectStatus,
    UpdateProjectRequest,
)
from hzloom.project_service import (
    AssetKind,
    AudioAnalysisError,
    AudioAnalyzer,
    ProjectService,
    UploadedPayload,
)
from hzloom.project_store import (
    FilesystemProjectStore,
    InvalidProjectPathError,
    ProjectNotFoundError,
    ProjectStore,
)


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


def create_app(
    *,
    store: ProjectStore | None = None,
    analyzer: AudioAnalyzer | None = None,
) -> FastAPI:
    """Create a configured FastAPI application backed by the given ProjectStore."""
    resolved_store = store or FilesystemProjectStore(_default_projects_dir())
    service = ProjectService(store=resolved_store, analyzer=analyzer)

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

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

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
        try:
            project = service.get_project(project_id)
        except (ProjectNotFoundError, InvalidProjectPathError) as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        return ProjectDetailResponse.from_project(project)

    @app.patch("/api/projects/{project_id}", response_model=ProjectDetailResponse)
    def update_project(
        project_id: str,
        payload: UpdateProjectRequest,
    ) -> ProjectDetailResponse:
        try:
            project = service.update_project(project_id, payload)
        except (ProjectNotFoundError, InvalidProjectPathError) as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        return ProjectDetailResponse.from_project(project)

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
        try:
            project = service.upload_assets(
                project_id,
                audio=audio_payload,
                cover=cover_payload,
                background=bg_payload,
                auto_analyze=auto_analyze,
            )
        except (ProjectNotFoundError, InvalidProjectPathError) as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        except MediaValidationError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        except AudioAnalysisError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
            ) from exc
        return ProjectDetailResponse.from_project(project)

    @app.post("/api/projects/{project_id}/analyze", response_model=ProjectDetailResponse)
    def analyze_project(
        project_id: str,
        fps: Annotated[int, Query(ge=24, le=120)] = 60,
        climax_duration_sec: Annotated[float, Query(gt=0.5, le=30.0)] = 5.0,
    ) -> ProjectDetailResponse:
        try:
            project = service.analyze_project(
                project_id,
                fps=fps,
                climax_duration_sec=climax_duration_sec,
            )
        except (ProjectNotFoundError, InvalidProjectPathError) as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        except MediaValidationError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        except AudioAnalysisError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
            ) from exc
        return ProjectDetailResponse.from_project(project)

    @app.get("/api/projects/{project_id}/audio-features", response_model=AudioFeatures)
    def get_audio_features(project_id: str) -> AudioFeatures:
        try:
            return service.get_audio_features(project_id)
        except (ProjectNotFoundError, InvalidProjectPathError) as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    @app.get("/api/projects/{project_id}/files/{asset_kind}")
    def get_asset_file(project_id: str, asset_kind: AssetKind) -> FileResponse:
        try:
            path, media_type = service.resolve_asset_file(project_id, asset_kind)
        except (ProjectNotFoundError, InvalidProjectPathError) as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        return FileResponse(path=path, media_type=media_type, filename=path.name)

    @app.post("/api/projects/{project_id}/archive", response_model=ProjectDetailResponse)
    def archive_project(project_id: str) -> ProjectDetailResponse:
        try:
            project = service.archive_project(project_id)
        except (ProjectNotFoundError, InvalidProjectPathError) as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        return ProjectDetailResponse.from_project(project)

    @app.delete("/api/projects/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
    def delete_project(project_id: str) -> Response:
        try:
            service.delete_project(project_id)
        except (ProjectNotFoundError, InvalidProjectPathError) as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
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
