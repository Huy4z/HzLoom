"""Leased HTTP media streaming responses and public media routes."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from starlette.types import Receive, Scope, Send

from hzloom.asset_leases import FileLeaseHandle
from hzloom.project_errors import AssetKind
from hzloom.project_store_contract import ProjectStore
from hzloom.published_artifacts import (
    LeasedMediaFile,
    open_published_asset,
    open_published_output,
    open_published_preview,
)


class LeasedFileResponse(FileResponse):
    """FileResponse that holds a ProjectStore file lease until streaming completes."""

    def __init__(self, media: LeasedMediaFile) -> None:
        self._lease: FileLeaseHandle = media.lease
        super().__init__(
            path=Path(media.path),
            media_type=media.media_type,
            filename=media.path.name,
            content_disposition_type="inline",
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._lease.release()


def register_media_routes(app: FastAPI, store: ProjectStore) -> None:
    """Register hardened, lease-holding public media endpoints onto app."""

    @app.get("/api/projects/{project_id}/files/{asset_kind}")
    def get_asset_file(project_id: str, asset_kind: AssetKind) -> FileResponse:
        media = open_published_asset(store, project_id, asset_kind)
        return LeasedFileResponse(media)

    @app.get("/api/projects/{project_id}/previews/{filename}")
    def get_preview_file(project_id: str, filename: str) -> FileResponse:
        media = open_published_preview(store, project_id, filename)
        return LeasedFileResponse(media)

    @app.get("/api/projects/{project_id}/output/{filename}")
    def get_output_file(project_id: str, filename: str) -> FileResponse:
        media = open_published_output(store, project_id, filename)
        return LeasedFileResponse(media)
