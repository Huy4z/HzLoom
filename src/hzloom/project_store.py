"""Abstract ProjectStore repository contract and Phase-1 filesystem JSON implementation."""

from __future__ import annotations

import os
import re
import shutil
import tempfile
import threading
from abc import ABC, abstractmethod
from datetime import datetime, timedelta
from pathlib import Path

from pydantic import ValidationError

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


def validate_project_id(project_id: str) -> str:
    """Ensure project_id is safe for both filesystem directories and URLs."""
    if not _PROJECT_ID_RE.fullmatch(project_id):
        raise InvalidProjectPathError(f"Invalid project_id: {project_id!r}")
    return project_id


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
    def save_audio_features(self, project_id: str, features: AudioFeatures) -> str:
        """Persist AudioFeatures for a project and return its relative path."""

    @abstractmethod
    def load_audio_features(self, project_id: str) -> AudioFeatures | None:
        """Load persisted AudioFeatures for a project, or None if not analyzed."""

    @abstractmethod
    def save_notes(self, project_id: str, content: str) -> str:
        """Persist free-form PublishingNotes (`notes.md`) and return its relative path."""

    @abstractmethod
    def load_notes(self, project_id: str) -> str:
        """Load free-form PublishingNotes (`notes.md`), returning empty string if absent."""


def _atomic_write_bytes(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _atomic_write_text(path: Path, content: str) -> None:
    _atomic_write_bytes(path, content.encode("utf-8"))


class FilesystemProjectStore(ProjectStore):
    """Phase-1 one-song-one-folder + JSON repository under `projects/<project_id>/`."""

    def __init__(self, root_dir: str | Path) -> None:
        self._root_dir = Path(root_dir).resolve()
        self._root_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._last_ts: datetime | None = None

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
                update={"version": 1, "created_at": ts, "updated_at": ts},
            )
            _atomic_write_text(meta_path, stored.model_dump_json(indent=2))
            return stored.model_copy(deep=True)

    def get(self, project_id: str) -> SongProject:
        meta_path = self._project_json_path(project_id)
        if not meta_path.is_file():
            raise ProjectNotFoundError(f"Project not found: {project_id}")
        return SongProject.model_validate_json(meta_path.read_text(encoding="utf-8"))

    def save(self, project: SongProject) -> SongProject:
        with self._lock:
            existing = self.get(project.project_id)
            ts = self._next_timestamp(floor=existing.updated_at)
            updated = project.model_copy(
                deep=True,
                update={
                    "version": existing.version + 1,
                    "created_at": existing.created_at,
                    "updated_at": ts,
                },
            )
            _atomic_write_text(
                self._project_json_path(project.project_id),
                updated.model_dump_json(indent=2),
            )
            return updated.model_copy(deep=True)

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
        with self._lock:
            existing = self.get(project_id)
            return self.save(existing.model_copy(update={"archived": True, "status": "archived"}))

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

    def save_asset_bytes(self, project_id: str, relpath: str, data: bytes) -> Path:
        target = self._resolve_scoped_path(project_id, relpath)
        _atomic_write_bytes(target, data)
        return target

    def resolve_asset_path(self, project_id: str, relpath: str) -> Path:
        return self._resolve_scoped_path(project_id, relpath)

    def remove_asset(self, project_id: str, relpath: str) -> None:
        target = self._resolve_scoped_path(project_id, relpath)
        if target.is_file():
            target.unlink()

    def save_audio_features(self, project_id: str, features: AudioFeatures) -> str:
        relpath = "audio_features.json"
        target = self._resolve_scoped_path(project_id, relpath)
        _atomic_write_text(target, features.model_dump_json())
        return relpath

    def load_audio_features(self, project_id: str) -> AudioFeatures | None:
        target = self._resolve_scoped_path(project_id, "audio_features.json")
        if not target.is_file():
            return None
        return AudioFeatures.model_validate_json(target.read_text(encoding="utf-8"))

    def save_notes(self, project_id: str, content: str) -> str:
        relpath = "notes.md"
        target = self._resolve_scoped_path(project_id, relpath)
        _atomic_write_text(target, content)
        return relpath

    def load_notes(self, project_id: str) -> str:
        target = self._resolve_scoped_path(project_id, "notes.md")
        if not target.is_file():
            return ""
        return target.read_text(encoding="utf-8")
