"""FastAPI routes for asynchronous TruePreview queue jobs."""

from __future__ import annotations

from typing import Annotated

from fastapi import FastAPI, Query, Response, status

from hzloom.preview_jobs import PreviewJobService
from hzloom.preview_models import (
    ClipPreviewRequest,
    FramePreviewRequest,
    PreviewJobListResponse,
    PreviewJobResponse,
)


def register_preview_job_routes(app: FastAPI, preview_jobs: PreviewJobService) -> None:
    """Register async queued TruePreview submit, poll, list, and cancel endpoints."""

    @app.post(
        "/api/projects/{project_id}/preview/jobs/frame",
        response_model=PreviewJobResponse,
        status_code=status.HTTP_202_ACCEPTED,
    )
    def submit_frame_preview_job(
        project_id: str,
        response: Response,
        payload: FramePreviewRequest | None = None,
    ) -> PreviewJobResponse:
        job, _ = preview_jobs.submit_frame_job(project_id, payload)
        if job.status == "completed" and job.cache_hit:
            response.status_code = status.HTTP_200_OK
        return job

    @app.post(
        "/api/projects/{project_id}/preview/jobs/clip",
        response_model=PreviewJobResponse,
        status_code=status.HTTP_202_ACCEPTED,
    )
    def submit_clip_preview_job(
        project_id: str,
        response: Response,
        payload: ClipPreviewRequest | None = None,
    ) -> PreviewJobResponse:
        job, _ = preview_jobs.submit_clip_job(project_id, payload)
        if job.status == "completed" and job.cache_hit:
            response.status_code = status.HTTP_200_OK
        return job

    @app.get(
        "/api/projects/{project_id}/preview/jobs",
        response_model=PreviewJobListResponse,
    )
    def list_preview_jobs(
        project_id: str,
        active_only: Annotated[bool, Query()] = False,
    ) -> PreviewJobListResponse:
        return preview_jobs.list_jobs(project_id, active_only=active_only)

    @app.get(
        "/api/projects/{project_id}/preview/jobs/{job_id}",
        response_model=PreviewJobResponse,
    )
    def get_preview_job(project_id: str, job_id: str) -> PreviewJobResponse:
        return preview_jobs.get_job(project_id, job_id)

    @app.post(
        "/api/projects/{project_id}/preview/jobs/{job_id}/cancel",
        response_model=PreviewJobResponse,
    )
    def cancel_preview_job(project_id: str, job_id: str) -> PreviewJobResponse:
        return preview_jobs.cancel_job(project_id, job_id)
