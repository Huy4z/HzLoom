"""Abstract ProjectStore repository contract and Phase-1 filesystem JSON implementation."""

from __future__ import annotations

import re
import shutil
import threading
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from pydantic import ValidationError

from hzloom.asset_leases import (
    FileLeaseHandle,
    ProjectFileLeaseRegistry,
    committed_asset_relpaths,
    normalize_relpath,
    recover_store_root,
)
from hzloom.atomic_io import atomic_write_bytes, atomic_write_text
from hzloom.models import AudioFeatures
from hzloom.project_models import PROJECT_ID_PATTERN, ProjectStatus, SongProject, utc_now

_PROJECT_ID_RE = re.compile(PROJECT_ID_PATTERN)


class ProjectStoreError(Exception):
    """Base error raised by ProjectStore implementations."""


class ProjectNotFoundError(ProjectStoreError):
    """Raised when a requested project_id does not exist in storage."""


class ProjectAlreadyExistsError(ProjectStoreError):
    """Raised when creating a project whose project_id already exists."""


class InvalidProjectPathError(ProjectStoreError):
    """Raised when a project_id or asset relative path escapes storage isolation."""


class AssetInUseError(ProjectStoreError):
    """Raised when attempting to overwrite or remove an asset file currently in use."""


class ProjectEditConflictError(ProjectStoreError):
    """Raised when an optimistic project edit targets a stale edit_version."""

    def __init__(self, expected_edit_version: int, current_project: SongProject) -> None:
        self.expected_edit_version = expected_edit_version
        self.current_project = current_project
        super().__init__(
            f"工程已在别处修改（当前编辑版本 {current_project.edit_version}，"
            f"提交基于版本 {expected_edit_version}），已保留你的草稿。"
        )


class NotesEditConflictError(ProjectStoreError):
    """Raised when an optimistic PublishingNotes save targets a stale notes_version."""

    def __init__(
        self,
        expected_notes_version: int,
        current_notes_version: int,
        current_content: str,
        notes_relpath: str,
        updated_at: datetime | None,
    ) -> None:
        self.expected_notes_version = expected_notes_version
        self.current_notes_version = current_notes_version
        self.current_content = current_content
        self.notes_relpath = notes_relpath
        self.updated_at = updated_at
        super().__init__(
            f"宣发灵感笔记已在别处修改（当前版本 {current_notes_version}，"
            f"提交基于版本 {expected_notes_version}），已保留你的草稿。"
        )


def validate_project_id(project_id: str) -> str:
    """Ensure project_id is safe for both filesystem directories and URLs."""
    if not _PROJECT_ID_RE.fullmatch(project_id):
        raise InvalidProjectPathError(f"Invalid project_id: {project_id!r}")
    return project_id


@dataclass(frozen=True)
class StoredNotes:
    """Atomic snapshot of PublishingNotes content and its independent version."""

    content: str
    notes_relpath: str
    notes_version: int
    updated_at: datetime | None


class ProjectStore(ABC):
    """Unified storage interface decoupling business services from JSON/DB backends."""

    @abstractmethod
    def create(self, project: SongProject) -> SongProject:
        """Persist a new SongProject; raise ProjectAlreadyExistsError if ID exists."""

    @abstractmethod
    def get(self, project_id: str) -> SongProject:
        """Load a SongProject by ID; raise ProjectNotFoundError if absent."""

    @abstractmethod
    def save(self, project: SongProject) -> SongProject:
        """Persist updates to an existing SongProject, bumping version and updated_at."""

    @abstractmethod
    def update(
        self,
        project_id: str,
        mutator: Callable[[SongProject], SongProject | None],
        *,
        expected_edit_version: int | None = None,
        bump_edit_version: bool = False,
        bump_notes_version: bool = False,
        notes_content: str | None = None,
    ) -> SongProject:
        """Atomically read, check edit_version, mutate, and replace a SongProject."""

    @abstractmethod
    def read_notes(self, project_id: str) -> StoredNotes:
        """Atomically read PublishingNotes content alongside its current notes_version."""

    @abstractmethod
    def update_notes(
        self,
        project_id: str,
        content: str,
        *,
        expected_notes_version: int | None = None,
    ) -> StoredNotes:
        """Atomically check notes_version, persist notes.md, and bump notes_version."""

    @abstractmethod
    def list_projects(
        self,
        *,
        include_archived: bool = False,
        status: ProjectStatus | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[SongProject]:
        """List projects ordered by updated_at descending with filtering & pagination."""

    @abstractmethod
    def count_projects(
        self,
        *,
        include_archived: bool = False,
        status: ProjectStatus | None = None,
    ) -> int:
        """Return total number of projects matching the given filter."""

    @abstractmethod
    def archive(self, project_id: str) -> SongProject:
        """Mark a project as archived (raises ProjectNotFoundError if absent)."""

    @abstractmethod
    def delete(self, project_id: str) -> None:
        """Permanently delete a project and its artifacts (NotFound if absent)."""

    @abstractmethod
    def save_asset_bytes(self, project_id: str, relpath: str, data: bytes) -> Path:
        """Persist a binary asset under the project's isolated storage scope."""

    @abstractmethod
    def resolve_asset_path(self, project_id: str, relpath: str) -> Path:
        """Resolve a project-scoped relative asset path safely without traversal."""

    @abstractmethod
    def remove_asset(self, project_id: str, relpath: str) -> None:
        """Remove a project-scoped asset file if it exists."""

    @abstractmethod
    def save_audio_features(
        self, project_id: str, features: AudioFeatures, *, relpath: str | None = None
    ) -> str:
        """Persist AudioFeatures for a project and return its relative path."""

    @abstractmethod
    def load_audio_features(
        self, project_id: str, *, relpath: str | None = None
    ) -> AudioFeatures | None:
        """Load persisted AudioFeatures for a project, or None if not analyzed."""

    def acquire_file_lease(
        self,
        project_id: str,
        relpaths: Iterable[str],
        *,
        holder: str,
        block_replace: bool = False,
    ) -> FileLeaseHandle:
        return FileLeaseHandle()

    def snapshot_and_lease(
        self,
        project_id: str,
        relpath_selector: Callable[[SongProject], Iterable[str]],
        *,
        holder: str,
        block_replace: bool = False,
    ) -> tuple[SongProject, FileLeaseHandle]:
        project = self.get(project_id)
        lease = self.acquire_file_lease(
            project_id, relpath_selector(project), holder=holder, block_replace=block_replace
        )
        return project, lease

    def is_file_leased(self, project_id: str, relpath: str) -> bool:
        return False

    def blocking_lease_holder(self, project_id: str, relpaths: Iterable[str]) -> str | None:
        return None

    def defer_asset_cleanup(self, project_id: str, relpath: str) -> None:
        self.remove_asset(project_id, relpath)

    @abstractmethod
    def save_notes(self, project_id: str, content: str) -> str:
        """Persist free-form PublishingNotes (`notes.md`) and return its relative path."""

    @abstractmethod
    def load_notes(self, project_id: str) -> str:
        """Load free-form PublishingNotes (`notes.md`), returning empty string if absent."""


class FilesystemProjectStore(ProjectStore):
    """Phase-1 one-song-one-folder + JSON repository under `projects/<project_id>/`."""

    def __init__(self, root_dir: str | Path) -> None:
        self._root_dir = Path(root_dir).resolve()
        self._root_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._leases = ProjectFileLeaseRegistry()
        self._last_ts: datetime | None = None
        self.recover_uncommitted_files()

    def recover_uncommitted_files(self) -> dict[str, list[str]]:
        """Clean interrupted temp and uncommitted staged files across all projects."""
        with self._lock:
            return recover_store_root(self._root_dir, self._leases)

    def _next_timestamp(self, floor: datetime | None = None) -> datetime:
        with self._lock:
            now = utc_now()
            candidates = [now]
            if self._last_ts is not None:
                candidates.append(self._last_ts + timedelta(microseconds=1))
            if floor is not None:
                candidates.append(floor + timedelta(microseconds=1))
            ts = max(candidates)
            self._last_ts = ts
            return ts

    @property
    def root_dir(self) -> Path:
        return self._root_dir

    def _project_dir(self, project_id: str) -> Path:
        valid_id = validate_project_id(project_id)
        candidate = (self._root_dir / valid_id).resolve()
        if candidate.parent != self._root_dir:
            raise InvalidProjectPathError(f"Project path escapes root: {project_id!r}")
        return candidate

    def _project_json_path(self, project_id: str) -> Path:
        return self._project_dir(project_id) / "project.json"

    def create(self, project: SongProject) -> SongProject:
        with self._lock:
            project_dir = self._project_dir(project.project_id)
            meta_path = project_dir / "project.json"
            if meta_path.exists():
                raise ProjectAlreadyExistsError(f"Project already exists: {project.project_id}")

            try:
                project_dir.mkdir(parents=True, exist_ok=False)
            except FileExistsError as exc:
                if meta_path.exists():
                    raise ProjectAlreadyExistsError(
                        f"Project already exists: {project.project_id}"
                    ) from exc
            for subdir in ("inputs", "previews", "frames"):
                (project_dir / subdir).mkdir(exist_ok=True)

            ts = self._next_timestamp()
            stored = project.model_copy(
                deep=True,
                update={
                    "version": 1,
                    "edit_version": 1,
                    "notes_version": 1,
                    "created_at": ts,
                    "updated_at": ts,
                },
            )
            atomic_write_text(meta_path, stored.model_dump_json(indent=2))
            return stored.model_copy(deep=True)

    def get(self, project_id: str) -> SongProject:
        meta_path = self._project_json_path(project_id)
        if not meta_path.is_file():
            raise ProjectNotFoundError(f"Project not found: {project_id}")
        return SongProject.model_validate_json(meta_path.read_text(encoding="utf-8"))

    def save(self, project: SongProject) -> SongProject:
        return self.update(project.project_id, lambda _existing: project)

    def update(
        self,
        project_id: str,
        mutator: Callable[[SongProject], SongProject | None],
        *,
        expected_edit_version: int | None = None,
        bump_edit_version: bool = False,
        bump_notes_version: bool = False,
        notes_content: str | None = None,
    ) -> SongProject:
        with self._lock:
            existing = self.get(project_id)
            if expected_edit_version is not None and existing.edit_version != expected_edit_version:
                raise ProjectEditConflictError(
                    expected_edit_version, existing.model_copy(deep=True)
                )
            candidate = mutator(existing.model_copy(deep=True))
            if candidate is None:
                return existing.model_copy(deep=True)
            ts = self._next_timestamp(floor=existing.updated_at)
            extra_updates: dict[str, object] = {
                "version": existing.version + 1,
                "edit_version": existing.edit_version + (1 if bump_edit_version else 0),
                "notes_version": existing.notes_version + (1 if bump_notes_version else 0),
                "created_at": existing.created_at,
                "updated_at": ts,
            }
            if notes_content is not None:
                extra_updates["notes_relpath"] = self.save_notes(project_id, notes_content)
                extra_updates["notes_updated_at"] = ts
            updated = candidate.model_copy(deep=True, update=extra_updates)
            atomic_write_text(
                self._project_json_path(project_id),
                updated.model_dump_json(indent=2),
            )
            return updated.model_copy(deep=True)

    def read_notes(self, project_id: str) -> StoredNotes:
        with self._lock:
            existing = self.get(project_id)
            content = self.load_notes(project_id)
            updated_at = existing.notes_updated_at or (existing.updated_at if content else None)
            return StoredNotes(
                content=content,
                notes_relpath=existing.notes_relpath,
                notes_version=existing.notes_version,
                updated_at=updated_at,
            )

    def update_notes(
        self,
        project_id: str,
        content: str,
        *,
        expected_notes_version: int | None = None,
    ) -> StoredNotes:
        with self._lock:
            existing = self.get(project_id)
            if (
                expected_notes_version is not None
                and existing.notes_version != expected_notes_version
            ):
                current_content = self.load_notes(project_id)
                updated_at = existing.notes_updated_at or (
                    existing.updated_at if current_content else None
                )
                raise NotesEditConflictError(
                    expected_notes_version=expected_notes_version,
                    current_notes_version=existing.notes_version,
                    current_content=current_content,
                    notes_relpath=existing.notes_relpath,
                    updated_at=updated_at,
                )
            relpath = self.save_notes(project_id, content)
            ts = self._next_timestamp(floor=existing.updated_at)
            updated = existing.model_copy(
                deep=True,
                update={
                    "version": existing.version + 1,
                    "notes_version": existing.notes_version + 1,
                    "notes_relpath": relpath,
                    "notes_updated_at": ts,
                    "updated_at": ts,
                },
            )
            atomic_write_text(
                self._project_json_path(project_id),
                updated.model_dump_json(indent=2),
            )
            return StoredNotes(
                content=content,
                notes_relpath=relpath,
                notes_version=updated.notes_version,
                updated_at=ts,
            )

    def _iter_filtered(
        self,
        *,
        include_archived: bool = False,
        status: ProjectStatus | None = None,
    ) -> list[SongProject]:
        items: list[SongProject] = []
        if not self._root_dir.is_dir():
            return items
        effective_include_archived = include_archived or status == "archived"
        for child in self._root_dir.iterdir():
            if not child.is_dir():
                continue
            meta_path = child / "project.json"
            if not meta_path.is_file():
                continue
            try:
                project = SongProject.model_validate_json(meta_path.read_text(encoding="utf-8"))
            except (FileNotFoundError, OSError, ValidationError):
                continue
            if not effective_include_archived and project.archived:
                continue
            if status is not None and project.status != status:
                continue
            items.append(project)
        items.sort(key=lambda p: (p.updated_at, p.project_id), reverse=True)
        return items

    def list_projects(
        self,
        *,
        include_archived: bool = False,
        status: ProjectStatus | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[SongProject]:
        if limit < 0 or offset < 0:
            raise ValueError("limit and offset must be non-negative")
        filtered = self._iter_filtered(include_archived=include_archived, status=status)
        return filtered[offset : offset + limit]

    def count_projects(
        self,
        *,
        include_archived: bool = False,
        status: ProjectStatus | None = None,
    ) -> int:
        return len(self._iter_filtered(include_archived=include_archived, status=status))

    def archive(self, project_id: str) -> SongProject:
        return self.update(
            project_id,
            lambda existing: existing.model_copy(update={"archived": True, "status": "archived"}),
            bump_edit_version=True,
        )

    def delete(self, project_id: str) -> None:
        with self._lock:
            project_dir = self._project_dir(project_id)
            if not (project_dir / "project.json").is_file():
                raise ProjectNotFoundError(f"Project not found: {project_id}")
            shutil.rmtree(project_dir)

    def _resolve_scoped_path(self, project_id: str, relpath: str) -> Path:
        if not relpath or relpath.startswith("/") or "\\" in relpath:
            raise InvalidProjectPathError(f"Invalid asset relpath: {relpath!r}")
        rel = Path(relpath)
        if rel.is_absolute() or ".." in rel.parts:
            raise InvalidProjectPathError(f"Path traversal blocked: {relpath!r}")
        project_dir = self._project_dir(project_id)
        if not (project_dir / "project.json").is_file():
            raise ProjectNotFoundError(f"Project not found: {project_id}")
        target = (project_dir / rel).resolve()
        try:
            target.relative_to(project_dir)
        except ValueError as exc:
            raise InvalidProjectPathError(
                f"Asset path escapes project directory: {relpath!r}"
            ) from exc
        if target == project_dir:
            raise InvalidProjectPathError("Asset path must reference a file inside project")
        return target

    def _ensure_not_leased(self, project_id: str, relpath: str) -> None:
        holder = self._leases.lease_holder(project_id, relpath)
        if holder is not None:
            raise AssetInUseError(f"文件 {relpath} 正被「{holder}」使用，无法就地覆盖或删除")

    def acquire_file_lease(
        self,
        project_id: str,
        relpaths: Iterable[str],
        *,
        holder: str,
        block_replace: bool = False,
    ) -> FileLeaseHandle:
        return self._leases.acquire(
            project_id, relpaths, holder=holder, block_replace=block_replace
        )

    def snapshot_and_lease(
        self,
        project_id: str,
        relpath_selector: Callable[[SongProject], Iterable[str]],
        *,
        holder: str,
        block_replace: bool = False,
    ) -> tuple[SongProject, FileLeaseHandle]:
        with self._lock:
            project = self.get(project_id)
            lease = self._leases.acquire(
                project_id, relpath_selector(project), holder=holder, block_replace=block_replace
            )
            return project, lease

    def is_file_leased(self, project_id: str, relpath: str) -> bool:
        return self._leases.is_leased(project_id, relpath)

    def blocking_lease_holder(self, project_id: str, relpaths: Iterable[str]) -> str | None:
        return self._leases.blocking_holder(project_id, relpaths)

    def defer_asset_cleanup(self, project_id: str, relpath: str) -> None:
        norm = normalize_relpath(relpath)

        def _unlink_locked() -> None:
            try:
                current = self.get(project_id)
            except ProjectNotFoundError:
                return
            if norm not in committed_asset_relpaths(current):
                self._resolve_scoped_path(project_id, norm).unlink(missing_ok=True)

        def _run() -> None:
            with self._lock:
                self._leases.run_or_defer_cleanup(project_id, norm, _unlink_locked, _run)

        _run()

    def save_asset_bytes(self, project_id: str, relpath: str, data: bytes) -> Path:
        self._ensure_not_leased(project_id, relpath)
        target = self._resolve_scoped_path(project_id, relpath)
        atomic_write_bytes(target, data)
        return target

    def resolve_asset_path(self, project_id: str, relpath: str) -> Path:
        return self._resolve_scoped_path(project_id, relpath)

    def remove_asset(self, project_id: str, relpath: str) -> None:
        self._ensure_not_leased(project_id, relpath)
        target = self._resolve_scoped_path(project_id, relpath)
        if target.is_file():
            target.unlink()

    def save_audio_features(
        self, project_id: str, features: AudioFeatures, *, relpath: str | None = None
    ) -> str:
        target_relpath = relpath or "audio_features.json"
        self._ensure_not_leased(project_id, target_relpath)
        target = self._resolve_scoped_path(project_id, target_relpath)
        atomic_write_text(target, features.model_dump_json())
        return target_relpath

    def load_audio_features(
        self, project_id: str, *, relpath: str | None = None
    ) -> AudioFeatures | None:
        target_relpath = (
            relpath or self.get(project_id).audio_features_relpath or "audio_features.json"
        )
        target = self._resolve_scoped_path(project_id, target_relpath)
        if not target.is_file():
            return None
        return AudioFeatures.model_validate_json(target.read_text(encoding="utf-8"))

    def save_notes(self, project_id: str, content: str) -> str:
        relpath = "notes.md"
        target = self._resolve_scoped_path(project_id, relpath)
        atomic_write_text(target, content)
        return relpath

    def load_notes(self, project_id: str) -> str:
        target = self._resolve_scoped_path(project_id, "notes.md")
        if not target.is_file():
            return ""
        return target.read_text(encoding="utf-8")
