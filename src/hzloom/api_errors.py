"""FastAPI exception handler registration for HzLoom HTTP API."""

from __future__ import annotations

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse

from hzloom.asset_publishing import AssetConflictError
from hzloom.escape_hatch_service import EscapeHatchConflictError
from hzloom.gpu_queue import GpuQueueTimeoutError
from hzloom.media_assets import MediaValidationError
from hzloom.preview_models import (
    PreviewJobCancelledError,
    PreviewJobNotFoundError,
    PreviewRenderError,
)
from hzloom.project_models import ProjectDetailResponse, PublishingNotesResponse
from hzloom.project_service import AssetNotFoundError, AudioAnalysisError
from hzloom.project_store import (
    AssetInUseError,
    InvalidProjectPathError,
    NotesEditConflictError,
    ProjectEditConflictError,
    ProjectInUseError,
    ProjectNotFoundError,
)
from hzloom.render_resume import RenderResumeError
from hzloom.render_service import RenderConflictError


def _register_conflict_handlers(app: FastAPI) -> None:
    @app.exception_handler(RenderConflictError)
    @app.exception_handler(EscapeHatchConflictError)
    @app.exception_handler(AssetInUseError)
    @app.exception_handler(AssetConflictError)
    async def _handle_conflict(_request: Request, exc: Exception) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_409_CONFLICT, content={"detail": str(exc)})

    @app.exception_handler(ProjectInUseError)
    async def _handle_project_in_use(_request: Request, exc: ProjectInUseError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={
                "detail": str(exc),
                "code": "project_in_use",
                "project_id": exc.project_id,
                "occupancies": exc.reasons,
            },
        )

    @app.exception_handler(ProjectEditConflictError)
    async def _handle_project_conflict(
        _request: Request, exc: ProjectEditConflictError
    ) -> JSONResponse:
        latest = ProjectDetailResponse.from_project(exc.current_project).model_dump(mode="json")
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={
                "detail": str(exc),
                "code": "project_edit_conflict",
                "expected_edit_version": exc.expected_edit_version,
                "current_edit_version": exc.current_project.edit_version,
                "latest_project": latest,
            },
        )

    @app.exception_handler(NotesEditConflictError)
    async def _handle_notes_conflict(
        _request: Request, exc: NotesEditConflictError
    ) -> JSONResponse:
        latest = PublishingNotesResponse(
            content=exc.current_content,
            notes_relpath=exc.notes_relpath,
            notes_version=exc.current_notes_version,
            updated_at=exc.updated_at,
        ).model_dump(mode="json")
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={
                "detail": str(exc),
                "code": "notes_edit_conflict",
                "expected_notes_version": exc.expected_notes_version,
                "current_notes_version": exc.current_notes_version,
                "latest_notes": latest,
            },
        )


def _register_render_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(RenderResumeError)
    async def _handle_render_resume_error(
        _request: Request, exc: RenderResumeError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": str(exc), "code": exc.code, **exc.details},
        )


def register_exception_handlers(app: FastAPI) -> None:
    """Register domain exception handlers onto the FastAPI app."""

    @app.exception_handler(ProjectNotFoundError)
    @app.exception_handler(InvalidProjectPathError)
    @app.exception_handler(AssetNotFoundError)
    @app.exception_handler(PreviewJobNotFoundError)
    async def _handle_not_found(_request: Request, exc: Exception) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"detail": str(exc)})

    @app.exception_handler(GpuQueueTimeoutError)
    async def _handle_gpu_queue_timeout(
        _request: Request, exc: GpuQueueTimeoutError
    ) -> JSONResponse:
        code = (
            "scene_assembly_queue_timeout"
            if exc.task_kind == "scene_assembly"
            else "preview_queue_timeout"
        )
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "detail": str(exc),
                "code": code,
                "job_id": exc.task_id,
                "wait_timeout_sec": exc.timeout_sec,
            },
        )

    @app.exception_handler(MediaValidationError)
    async def _handle_bad_request(_request: Request, exc: MediaValidationError) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"detail": str(exc)})

    @app.exception_handler(AudioAnalysisError)
    async def _handle_analysis_error(_request: Request, exc: AudioAnalysisError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"detail": str(exc)},
        )

    @app.exception_handler(PreviewRenderError)
    async def _handle_preview_error(_request: Request, exc: PreviewRenderError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": str(exc)},
        )

    @app.exception_handler(PreviewJobCancelledError)
    async def _handle_preview_cancelled(
        _request: Request, exc: PreviewJobCancelledError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={"detail": str(exc), "code": "preview_cancelled"},
        )

    _register_conflict_handlers(app)
    _register_render_error_handlers(app)
