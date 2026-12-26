"""Explicit published artifact records, strict media verification, and legacy adoption."""

from __future__ import annotations

import json
import re
import secrets
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import ValidationError

from hzloom.asset_leases import FileLeaseHandle, normalize_relpath
from hzloom.atomic_io import atomic_write_text
from hzloom.media_assets import (
    SUPPORTED_AUDIO_EXTENSIONS,
    SUPPORTED_IMAGE_EXTENSIONS,
    guess_media_type,
)
from hzloom.project_errors import AssetKind, AssetNotFoundError, InvalidProjectPathError
from hzloom.project_models import (
    PublishedOutputRecord,
    PublishedPreviewRecord,
    RenderPresetId,
    SongProject,
    utc_now,
)
from hzloom.project_store_contract import ProjectStore

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_FRAME_PREVIEW_RE = re.compile(r"^frame_[0-9a-f]{16}\.png$")
_CLIP_PREVIEW_RE = re.compile(r"^clip_[0-9a-f]{16}\.mp4$")
_OUTPUT_MP4_RE = re.compile(r"^final_(1080p60|1080p30|2k60|2k30|4k60|4k30)\.mp4$")


@dataclass(frozen=True)
class LeasedMediaFile:
    """Verified published file paired with an active read lease held during streaming."""

    path: Path
    media_type: str
    relpath: str
    lease: FileLeaseHandle


def staged_preview_path(output_path: Path) -> Path:
    """Return a private sibling staging path preserving media extension."""
    return output_path.parent / f".tmp_{secrets.token_hex(4)}_{output_path.name}"


def staged_output_path(output_path: Path, job_id: str) -> Path:
    """Return a private sibling staging path for final MP4 encoding."""
    return output_path.parent / f".tmp_{job_id}_{output_path.name}"


def _has_png_header(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            return fh.read(8) == _PNG_SIGNATURE
    except OSError:
        return False


def _has_mp4_header(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            header = fh.read(16)
        return len(header) >= 12 and header[4:8] == b"ftyp"
    except OSError:
        return False


def _resolve_regular_file(
    store: ProjectStore,
    project_id: str,
    relpath: str,
    *,
    required_subdir: str | None = None,
) -> Path:
    try:
        norm = normalize_relpath(relpath)
    except InvalidProjectPathError as exc:
        raise AssetNotFoundError(f"Private file access blocked: {relpath}") from exc
    if norm.startswith(".") or "/." in norm:
        raise AssetNotFoundError(f"Private file access blocked: {relpath}")
    target = store.resolve_asset_path(project_id, norm)
    if target.is_symlink() or not target.is_file():
        raise AssetNotFoundError(f"Published file not found: {relpath}")
    if required_subdir is not None:
        expected_dir = store.resolve_asset_path(project_id, required_subdir)
        if target.parent != expected_dir:
            raise AssetNotFoundError(f"File outside allowed directory: {relpath}")
    return target


def _normalize_or_none(relpath: str) -> str | None:
    try:
        return normalize_relpath(relpath)
    except InvalidProjectPathError:
        return None


def _select_asset_relpath(project: SongProject, asset_kind: AssetKind) -> str | None:
    relpath_map: dict[AssetKind, str | None] = {
        "audio": project.assets.audio_relpath,
        "cover": project.assets.cover_relpath,
        "background": project.assets.background_relpath,
        "effective_background": project.assets.effective_background_relpath,
    }
    return relpath_map[asset_kind]


def open_published_asset(
    store: ProjectStore,
    project_id: str,
    asset_kind: AssetKind,
) -> LeasedMediaFile:
    """Verify and lease a project's explicitly recorded audio/cover/background asset."""

    def _selector(proj: SongProject) -> list[str]:
        ref = _select_asset_relpath(proj, asset_kind)
        return [ref] if ref else []

    project, lease = store.snapshot_and_lease(
        project_id,
        _selector,
        holder=f"媒体文件发送 ({asset_kind})",
        block_replace=False,
    )
    try:
        relpath = _select_asset_relpath(project, asset_kind)
        if not relpath:
            raise AssetNotFoundError(f"Asset {asset_kind!r} not found for project: {project_id}")
        path = _resolve_regular_file(store, project_id, relpath)
        allowed_exts = (
            SUPPORTED_AUDIO_EXTENSIONS if asset_kind == "audio" else SUPPORTED_IMAGE_EXTENSIONS
        )
        if path.suffix.lower() not in allowed_exts:
            raise AssetNotFoundError(f"Asset type not publicly servable: {relpath}")
        return LeasedMediaFile(
            path=path,
            media_type=guess_media_type(path),
            relpath=normalize_relpath(relpath),
            lease=lease,
        )
    except Exception:
        lease.release()
        raise


def _expected_preview_media_type(filename: str) -> Literal["image/png", "video/mp4"]:
    if _FRAME_PREVIEW_RE.fullmatch(filename):
        return "image/png"
    if _CLIP_PREVIEW_RE.fullmatch(filename):
        return "video/mp4"
    raise AssetNotFoundError(f"Invalid preview filename: {filename!r}")


def open_published_preview(
    store: ProjectStore,
    project_id: str,
    filename: str,
) -> LeasedMediaFile:
    """Verify a preview filename is explicitly published for project_id and lease it."""
    expected_media_type = _expected_preview_media_type(filename)
    relpath = f"previews/{filename}"
    project, lease = store.snapshot_and_lease(
        project_id,
        lambda _proj: [relpath],
        holder=f"媒体文件发送 ({relpath})",
        block_replace=False,
    )
    try:
        record = next(
            (
                item
                for item in project.published_previews
                if item.filename == filename and _normalize_or_none(item.relpath) == relpath
            ),
            None,
        )
        if record is None or record.media_type != expected_media_type:
            raise AssetNotFoundError(f"Preview file not published: {filename}")
        path = _resolve_regular_file(store, project_id, relpath, required_subdir="previews")
        _touch_published_preview_access(store, project_id, filename=filename, relpath=relpath)
        return LeasedMediaFile(
            path=path,
            media_type=expected_media_type,
            relpath=relpath,
            lease=lease,
        )
    except Exception:
        lease.release()
        raise


def _touch_published_preview_access(
    store: ProjectStore,
    project_id: str,
    *,
    filename: str,
    relpath: str,
) -> None:
    now = utc_now()

    def _apply(latest: SongProject) -> SongProject | None:
        matched = False
        updated_records: list[PublishedPreviewRecord] = []
        for rec in latest.published_previews:
            if rec.filename == filename and _normalize_or_none(rec.relpath) == relpath:
                matched = True
                updated_records.append(rec.model_copy(update={"last_accessed_at": now}))
            else:
                updated_records.append(rec)
        if not matched:
            return None
        return latest.model_copy(update={"published_previews": updated_records})

    store.update(project_id, _apply, bump_edit_version=False)


def open_published_output(
    store: ProjectStore,
    project_id: str,
    filename: str,
) -> LeasedMediaFile:
    """Verify an output MP4 is explicitly published for project_id and lease it."""
    if not _OUTPUT_MP4_RE.fullmatch(filename):
        raise AssetNotFoundError(f"Invalid output filename: {filename!r}")
    relpath = f"output/{filename}"
    project, lease = store.snapshot_and_lease(
        project_id,
        lambda _proj: [relpath],
        holder=f"媒体文件发送 ({relpath})",
        block_replace=False,
    )
    try:
        is_recorded = any(
            item.filename == filename and _normalize_or_none(item.relpath) == relpath
            for item in project.published_outputs
        )
        matches_render_state = (
            project.render_state.output_relpath is not None
            and _normalize_or_none(project.render_state.output_relpath) == relpath
        )
        if not is_recorded and not matches_render_state:
            raise AssetNotFoundError(f"Output file not published: {filename}")
        path = _resolve_regular_file(store, project_id, relpath, required_subdir="output")
        return LeasedMediaFile(
            path=path,
            media_type="video/mp4",
            relpath=relpath,
            lease=lease,
        )
    except Exception:
        lease.release()
        raise


def record_published_preview(
    project: SongProject,
    *,
    kind: Literal["frame", "clip"],
    cache_key: str,
    filename: str,
    now: datetime | None = None,
    update_current: bool = True,
) -> SongProject:
    """Return updated SongProject registering a published preview and optionally marking current."""
    ts = now or utc_now()
    media_type: Literal["image/png", "video/mp4"] = "image/png" if kind == "frame" else "video/mp4"
    relpath = f"previews/{filename}"
    kept = [rec for rec in project.published_previews if rec.filename != filename]
    existing = next((rec for rec in project.published_previews if rec.filename == filename), None)
    created_at = existing.created_at if existing is not None else ts
    kept.append(
        PublishedPreviewRecord(
            kind=kind,
            cache_key=cache_key,
            filename=filename,
            relpath=relpath,
            media_type=media_type,
            created_at=created_at,
            last_accessed_at=ts,
        )
    )
    updates: dict[str, object] = {"published_previews": kept}
    if update_current:
        if kind == "frame":
            updates["current_frame_preview"] = filename
        else:
            updates["current_clip_preview"] = filename
    return project.model_copy(update=updates)


def record_published_output(
    project: SongProject,
    *,
    job_id: str | None,
    preset: RenderPresetId | None,
    filename: str,
    now: datetime | None = None,
) -> SongProject:
    """Return updated SongProject registering a published final MP4 output."""
    ts = now or utc_now()
    relpath = f"output/{filename}"
    kept = [rec for rec in project.published_outputs if rec.filename != filename]
    kept.append(
        PublishedOutputRecord(
            job_id=job_id,
            preset=preset,
            filename=filename,
            relpath=relpath,
            media_type="video/mp4",
            published_at=ts,
        )
    )
    return project.model_copy(update={"published_outputs": kept})


def _scan_legacy_previews(project_dir: Path) -> list[PublishedPreviewRecord]:
    previews_dir = project_dir / "previews"
    if previews_dir.is_symlink() or not previews_dir.is_dir():
        return []
    resolved_previews = previews_dir.resolve()
    records: list[PublishedPreviewRecord] = []
    for entry in sorted(previews_dir.iterdir()):
        if entry.is_symlink() or not entry.is_file():
            continue
        try:
            if entry.resolve().parent != resolved_previews:
                continue
        except OSError:
            continue
        name = entry.name
        if _FRAME_PREVIEW_RE.fullmatch(name) and _has_png_header(entry):
            kind: Literal["frame", "clip"] = "frame"
            media_type: Literal["image/png", "video/mp4"] = "image/png"
            cache_key = name.removeprefix("frame_").removesuffix(".png")
        elif _CLIP_PREVIEW_RE.fullmatch(name) and _has_mp4_header(entry):
            kind = "clip"
            media_type = "video/mp4"
            cache_key = name.removeprefix("clip_").removesuffix(".mp4")
        else:
            continue
        mtime = datetime.fromtimestamp(entry.stat().st_mtime, tz=UTC)
        records.append(
            PublishedPreviewRecord(
                kind=kind,
                cache_key=cache_key,
                filename=name,
                relpath=f"previews/{name}",
                media_type=media_type,
                created_at=mtime,
                last_accessed_at=mtime,
            )
        )
    return records


def _scan_legacy_output(project_dir: Path, project: SongProject) -> list[PublishedOutputRecord]:
    rel = project.render_state.output_relpath
    if not rel:
        return []
    norm = _normalize_or_none(rel)
    if norm is None:
        return []
    if not norm.startswith("output/"):
        return []
    name = norm.removeprefix("output/")
    match = _OUTPUT_MP4_RE.fullmatch(name)
    if not match:
        return []
    output_dir = project_dir / "output"
    if output_dir.is_symlink() or not output_dir.is_dir():
        return []
    candidate = output_dir / name
    if candidate.is_symlink() or not candidate.is_file() or not _has_mp4_header(candidate):
        return []
    try:
        if candidate.resolve().parent != output_dir.resolve():
            return []
    except OSError:
        return []
    mtime = datetime.fromtimestamp(candidate.stat().st_mtime, tz=UTC)
    return [
        PublishedOutputRecord(
            job_id=project.render_state.job_id,
            preset=project.render_state.preset,
            filename=name,
            relpath=norm,
            media_type="video/mp4",
            published_at=mtime,
        )
    ]


def adopt_legacy_published_artifacts(
    root_dir: Path, *, skip_projects: Iterable[str] = ()
) -> dict[str, int]:
    """Adopt verified pre-#40 previews/outputs on first open without bumping versions."""
    if root_dir.is_symlink() or not root_dir.is_dir():
        return {}
    resolved_root = root_dir.resolve()
    skipped = set(skip_projects)
    adopted: dict[str, int] = {}
    for child in sorted(root_dir.iterdir()):
        if child.is_symlink() or not child.is_dir() or child.name.startswith("."):
            continue
        if child.name in skipped:
            continue
        try:
            if child.resolve().parent != resolved_root:
                continue
        except OSError:
            continue
        meta_path = child / "project.json"
        if meta_path.is_symlink() or not meta_path.is_file():
            continue
        count = _adopt_single_legacy_project(child, meta_path)
        if count > 0:
            adopted[child.name] = count
    return adopted


def _adopt_single_legacy_project(project_dir: Path, meta_path: Path) -> int:
    try:
        raw = json.loads(meta_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or "published_previews" in raw:
            return 0
        project = SongProject.model_validate(raw)
    except (OSError, json.JSONDecodeError, ValidationError):
        return 0
    previews = _scan_legacy_previews(project_dir)
    outputs = _scan_legacy_output(project_dir, project)
    if not previews and not outputs:
        return 0
    frames = [r for r in previews if r.kind == "frame"]
    clips = [r for r in previews if r.kind == "clip"]
    current_frame = max(frames, key=lambda r: r.created_at).filename if frames else None
    current_clip = max(clips, key=lambda r: r.created_at).filename if clips else None
    updated = project.model_copy(
        update={
            "published_previews": previews,
            "current_frame_preview": current_frame,
            "current_clip_preview": current_clip,
            "published_outputs": outputs,
        }
    )
    atomic_write_text(meta_path, updated.model_dump_json(indent=2), create_parents=False)
    return len(previews) + len(outputs)
