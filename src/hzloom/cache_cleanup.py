"""Preview 7-day retention and resumable frame cache cleanup service and routes."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import FastAPI
from pydantic import BaseModel, Field

from hzloom.asset_leases import normalize_relpath
from hzloom.media_assets import MediaValidationError
from hzloom.project_errors import InvalidProjectPathError, ProjectNotFoundError
from hzloom.project_models import PublishedPreviewRecord, SongProject, utc_now
from hzloom.project_store_contract import ProjectStore
from hzloom.render_artifacts import is_partial_frame, is_valid_png_frame

DEFAULT_PREVIEW_RETENTION_DAYS = 7
PRESERVED_ARTIFACTS_NOTE = (
    "原始素材、音频特征、宣发灵感笔记、手改 Blender 场景和已有成片 MP4 不会因缓存清理被删除。"
)


class ProjectCacheSummaryResponse(BaseModel):
    """Inspection summary of preview cache and resumable PNG frames for a project."""

    project_id: str
    current_previews: list[str] = Field(default_factory=list)
    total_preview_count: int = Field(default=0, ge=0)
    expired_preview_count: int = Field(default=0, ge=0)
    preview_bytes: int = Field(default=0, ge=0)
    resumable_frame_count: int = Field(default=0, ge=0)
    resumable_frames_bytes: int = Field(default=0, ge=0)
    has_resumable_frames: bool = False
    clear_frames_warning: str | None = None
    preserved_artifacts_note: str = PRESERVED_ARTIFACTS_NOTE


class ProjectCacheCleanupRequest(BaseModel):
    """Explicit cache cleanup options for a project."""

    clear_expired_previews: bool = True
    clear_unused_previews: bool = False
    clear_resumable_frames: bool = False
    confirm_lose_resume: bool = False


class ProjectCacheCleanupResponse(BaseModel):
    """Outcome of a project cache cleanup operation."""

    project_id: str
    removed_previews: list[str] = Field(default_factory=list)
    kept_current_previews: list[str] = Field(default_factory=list)
    removed_frame_count: int = Field(default=0, ge=0)
    freed_bytes: int = Field(default=0, ge=0)
    requires_rerender: bool = False
    warning: str | None = None
    message: str


def _protected_preview_names(project: SongProject) -> set[str]:
    return {
        name
        for name in (project.current_frame_preview, project.current_clip_preview)
        if name is not None
    }


def _is_preview_expired(
    record: PublishedPreviewRecord, *, cutoff: datetime, include_unexpired: bool
) -> bool:
    if include_unexpired:
        return True
    ref_time = record.last_accessed_at or record.created_at
    return ref_time <= cutoff


def _safe_file_size(path: Path) -> int:
    try:
        return path.stat().st_size if path.is_file() else 0
    except OSError:
        return 0


def _safe_preview_relpath(
    store: ProjectStore, project_id: str, record: PublishedPreviewRecord
) -> str | None:
    """Validate a persisted preview record targets a direct regular file under previews/."""
    try:
        norm = normalize_relpath(record.relpath)
    except InvalidProjectPathError:
        return None
    if not norm.startswith("previews/") or norm != f"previews/{record.filename}":
        return None
    try:
        previews_dir = store.resolve_asset_path(project_id, "previews")
        target = store.resolve_asset_path(project_id, norm)
    except (InvalidProjectPathError, ProjectNotFoundError):
        return None
    if target.parent != previews_dir or target.is_symlink():
        return None
    return norm


def _iter_render_frame_dirs(store: ProjectStore, project_id: str) -> list[Path]:
    try:
        render_root = store.resolve_asset_path(project_id, "render")
    except (InvalidProjectPathError, ProjectNotFoundError):
        return []
    if render_root.is_symlink() or not render_root.is_dir():
        return []
    resolved_render = render_root.resolve()
    frame_dirs: list[Path] = []
    for child in sorted(render_root.iterdir()):
        if child.is_symlink() or not child.is_dir() or not child.name.startswith("frames_"):
            continue
        try:
            if child.resolve().parent != resolved_render:
                continue
        except OSError:
            continue
        frame_dirs.append(child)
    return frame_dirs


def _scan_resumable_frames(store: ProjectStore, project_id: str) -> tuple[int, int]:
    count = 0
    total_bytes = 0
    for frame_dir in _iter_render_frame_dirs(store, project_id):
        for frame_path in frame_dir.glob("frame_*.png"):
            if frame_path.is_symlink():
                continue
            try:
                if frame_path.resolve().parent != frame_dir.resolve():
                    continue
            except OSError:
                continue
            if is_valid_png_frame(frame_path):
                count += 1
                total_bytes += _safe_file_size(frame_path)
    return count, total_bytes


def cleanup_expired_previews(
    store: ProjectStore,
    project_id: str,
    *,
    now: datetime,
    retention_days: int = DEFAULT_PREVIEW_RETENTION_DAYS,
    include_unexpired_unused: bool = False,
) -> tuple[list[str], list[str], int]:
    """Remove unleased unused previews past retention while always preserving current previews."""
    project = store.get(project_id)
    protected = _protected_preview_names(project)
    cutoff = now - timedelta(days=retention_days)
    removed: list[str] = []
    freed_bytes = 0
    protected_relpaths = {f"previews/{name}" for name in protected}

    for record in project.published_previews:
        if record.filename in protected:
            continue
        if not _is_preview_expired(
            record, cutoff=cutoff, include_unexpired=include_unexpired_unused
        ):
            continue
        norm_rel = _safe_preview_relpath(store, project_id, record)
        if norm_rel is None or norm_rel in protected_relpaths:
            continue
        if store.is_file_leased(project_id, norm_rel):
            continue
        path = store.resolve_asset_path(project_id, norm_rel)
        size = _safe_file_size(path)
        try:
            store.remove_asset(project_id, norm_rel)
        except Exception:
            continue
        removed.append(record.filename)
        freed_bytes += size

    if removed:
        removed_set = set(removed)
        store.update(
            project_id,
            lambda latest: latest.model_copy(
                update={
                    "published_previews": [
                        r for r in latest.published_previews if r.filename not in removed_set
                    ]
                }
            ),
            bump_edit_version=False,
        )
    return removed, sorted(protected), freed_bytes


def _unlink_frame_entry(entry: Path) -> tuple[int, int]:
    if entry.is_symlink() or not entry.is_file():
        return 0, 0
    is_frame = entry.name.startswith("frame_") and entry.suffix.lower() == ".png"
    is_meta = (
        entry.name in {".render_fingerprint", "render_manifest.json"}
        or is_partial_frame(entry)
        or entry.name.startswith("bound_audio.")
    )
    if not is_frame and not is_meta:
        return 0, 0
    size = _safe_file_size(entry)
    try:
        entry.unlink(missing_ok=True)
    except OSError:
        return 0, 0
    return (1 if is_frame else 0), size


def _clear_resumable_frame_dirs(store: ProjectStore, project_id: str) -> tuple[int, int]:
    removed_frames = 0
    freed_bytes = 0
    for frame_dir in _iter_render_frame_dirs(store, project_id):
        for entry in list(frame_dir.iterdir()):
            if entry.is_symlink():
                continue
            try:
                if entry.resolve().parent != frame_dir.resolve():
                    continue
            except OSError:
                continue
            f_count, f_bytes = _unlink_frame_entry(entry)
            removed_frames += f_count
            freed_bytes += f_bytes
        try:
            if not any(frame_dir.iterdir()):
                frame_dir.rmdir()
        except OSError:
            pass
    if removed_frames > 0 or freed_bytes > 0:
        store.update(
            project_id,
            lambda latest: (
                latest
                if latest.render_state.status == "completed"
                else latest.model_copy(
                    update={
                        "render_state": latest.render_state.model_copy(
                            update={
                                "completed_frames": 0,
                                "skipped_frames": 0,
                                "resumed": False,
                                "recovery_status": "none",
                                "can_resume": False,
                                "can_encode_only": False,
                                "valid_frames": 0,
                                "missing_frames": 0,
                                "invalid_frames": 0,
                                "resume_reason": None,
                                "frames_dir_relpath": None,
                                "recoverable_jobs": [],
                            }
                        )
                    }
                )
            ),
            bump_edit_version=False,
        )
    return removed_frames, freed_bytes


class CacheCleanupService:
    """Inspects and safely cleans preview and resumable frame caches."""

    def __init__(
        self,
        store: ProjectStore,
        *,
        now_fn: Callable[[], datetime] | None = None,
        retention_days: int = DEFAULT_PREVIEW_RETENTION_DAYS,
    ) -> None:
        self._store = store
        self._now_fn: Callable[[], datetime] = now_fn or utc_now
        self._retention_days = retention_days

    def get_summary(self, project_id: str) -> ProjectCacheSummaryResponse:
        project = self._store.get(project_id)
        protected = _protected_preview_names(project)
        cutoff = self._now_fn() - timedelta(days=self._retention_days)
        expired_count = 0
        preview_bytes = 0
        for rec in project.published_previews:
            norm_rel = _safe_preview_relpath(self._store, project_id, rec)
            if norm_rel is None:
                continue
            path = self._store.resolve_asset_path(project_id, norm_rel)
            preview_bytes += _safe_file_size(path)
            if rec.filename not in protected and _is_preview_expired(
                rec, cutoff=cutoff, include_unexpired=False
            ):
                expired_count += 1
        frame_count, frame_bytes = _scan_resumable_frames(self._store, project_id)
        warning = (
            f"清理续渲帧将删除已落盘的 {frame_count} 帧 PNG 缓存，下次导出或重编码需从头重新渲染；"
            f"{PRESERVED_ARTIFACTS_NOTE}"
            if frame_count > 0
            else None
        )
        return ProjectCacheSummaryResponse(
            project_id=project_id,
            current_previews=sorted(protected),
            total_preview_count=len(project.published_previews),
            expired_preview_count=expired_count,
            preview_bytes=preview_bytes,
            resumable_frame_count=frame_count,
            resumable_frames_bytes=frame_bytes,
            has_resumable_frames=frame_count > 0,
            clear_frames_warning=warning,
        )

    def cleanup(
        self, project_id: str, req: ProjectCacheCleanupRequest | None = None
    ) -> ProjectCacheCleanupResponse:
        request = req or ProjectCacheCleanupRequest()
        with self._store.acquire_guarded_project_occupancy(
            project_id,
            kind="cache_cleanup",
            holder="缓存清理",
            blocking_kinds=None,
            include_blocking_leases=True,
        ):
            return self._execute_cleanup(project_id, request)

    def _execute_cleanup(
        self, project_id: str, request: ProjectCacheCleanupRequest
    ) -> ProjectCacheCleanupResponse:
        frame_count, _ = _scan_resumable_frames(self._store, project_id)
        if request.clear_resumable_frames and frame_count > 0 and not request.confirm_lose_resume:
            raise MediaValidationError(
                f"清理续渲帧将删除已落盘的 {frame_count} 帧缓存，下次导出需从头重新渲染；"
                f"{PRESERVED_ARTIFACTS_NOTE}请显式确认 confirm_lose_resume=true。"
            )
        removed_previews: list[str] = []
        kept_current = sorted(_protected_preview_names(self._store.get(project_id)))
        freed_bytes = 0
        if request.clear_expired_previews or request.clear_unused_previews:
            removed_previews, kept_current, freed_p = cleanup_expired_previews(
                self._store,
                project_id,
                now=self._now_fn(),
                retention_days=self._retention_days,
                include_unexpired_unused=request.clear_unused_previews,
            )
            freed_bytes += freed_p
        removed_frames = 0
        if request.clear_resumable_frames and frame_count > 0:
            removed_frames, freed_f = _clear_resumable_frame_dirs(self._store, project_id)
            freed_bytes += freed_f
        requires_rerender = removed_frames > 0
        warning = (
            f"已清理 {removed_frames} 帧续渲缓存，下次全片导出或重编码需从头重新渲染；"
            f"{PRESERVED_ARTIFACTS_NOTE}"
            if requires_rerender
            else None
        )
        msg = (
            f"已清理 {len(removed_previews)} 个旧预览和 {removed_frames} 个续渲帧。"
            if requires_rerender
            else f"已清理 {len(removed_previews)} 个过期预览，保留当前预览与续渲帧。"
        )
        return ProjectCacheCleanupResponse(
            project_id=project_id,
            removed_previews=removed_previews,
            kept_current_previews=kept_current,
            removed_frame_count=removed_frames,
            freed_bytes=freed_bytes,
            requires_rerender=requires_rerender,
            warning=warning,
            message=msg,
        )


def register_cache_routes(app: FastAPI, cache_service: CacheCleanupService) -> None:
    """Register cache inspection and cleanup endpoints onto app."""

    @app.get("/api/projects/{project_id}/cache", response_model=ProjectCacheSummaryResponse)
    def get_project_cache_summary(project_id: str) -> ProjectCacheSummaryResponse:
        return cache_service.get_summary(project_id)

    @app.post(
        "/api/projects/{project_id}/cache/cleanup",
        response_model=ProjectCacheCleanupResponse,
    )
    def cleanup_project_cache(
        project_id: str,
        payload: ProjectCacheCleanupRequest | None = None,
    ) -> ProjectCacheCleanupResponse:
        return cache_service.cleanup(project_id, payload)
