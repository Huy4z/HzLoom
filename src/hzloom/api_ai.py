"""FastAPI routes for preview-before-apply AI suggestion workflows (Spec #34 #47)."""

from __future__ import annotations

from fastapi import FastAPI, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from hzloom.ai_proposals import (
    AiKickstartApplyRequest,
    AiKickstartApplyResponse,
    AiKickstartProposalResponse,
    AiProposalValidationError,
    AiTuneApplyRequest,
    AiTuneProposalRequest,
    AiTuneProposalResponse,
)
from hzloom.project_models import AiTuneResponse
from hzloom.project_service import ProjectService


def register_ai_routes(app: FastAPI, service: ProjectService) -> None:
    """Register preview-before-apply AI proposal and confirmation endpoints."""

    @app.exception_handler(AiProposalValidationError)
    async def _handle_ai_proposal_invalid(
        _request: Request, exc: AiProposalValidationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"detail": str(exc), "code": "ai_proposal_invalid"},
        )

    @app.post(
        "/api/projects/{project_id}/ai-tune/propose",
        response_model=AiTuneProposalResponse,
    )
    async def propose_ai_tune(
        project_id: str,
        payload: AiTuneProposalRequest,
    ) -> AiTuneProposalResponse:
        """Preview field-level AI tuning diffs without mutating the project."""
        return await run_in_threadpool(
            service.propose_tune_project, project_id, payload.instruction
        )

    @app.post(
        "/api/projects/{project_id}/ai-tune/apply",
        response_model=AiTuneResponse,
    )
    def apply_ai_tune(
        project_id: str,
        payload: AiTuneApplyRequest,
    ) -> AiTuneResponse:
        """Validate version, ranges, and explicit sensitive opt-in, then apply approved AI diffs."""
        return service.apply_tune_proposal(project_id, payload)

    @app.post(
        "/api/projects/{project_id}/ai-kickstart/propose",
        response_model=AiKickstartProposalResponse,
    )
    async def propose_ai_kickstart(project_id: str) -> AiKickstartProposalResponse:
        """Preview AI kickstart diffs and copyable notes draft without writing to the project."""
        return await run_in_threadpool(service.propose_kickstart_project, project_id)

    @app.post(
        "/api/projects/{project_id}/ai-kickstart/apply",
        response_model=AiKickstartApplyResponse,
    )
    def apply_ai_kickstart(
        project_id: str,
        payload: AiKickstartApplyRequest,
    ) -> AiKickstartApplyResponse:
        """Validate edit/notes versions and apply explicitly confirmed kickstart diffs or notes."""
        return service.apply_kickstart_proposal(project_id, payload)
