"""Abstract ProjectStore repository contract and shared storage types."""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from hzloom.asset_leases import FileLeaseHandle
from hzloom.models import AudioFeatures
from hzloom.project_errors import InvalidProjectPathError, ProjectInUseError
from hzloom.project_models import PROJECT_ID_PATTERN, ProjectStatus, SongProject
from hzloom.project_occupancy import OccupancyHandle

_PROJECT_ID_RE = re.compile(PROJECT_ID_PATTERN)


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
        expected_notes_version: int | None = None,
        bump_edit_version: bool = False,
        bump_notes_version: bool = False,
        notes_content: str | None = None,
        notes_mutator: Callable[[str], str | None] | None = None,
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
        is_alive: Callable[[], bool] | None = None,
    ) -> FileLeaseHandle:
        del project_id, relpaths, holder, block_replace, is_alive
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
        holders = self.blocking_lease_holders(project_id, relpaths)
        return holders[0] if holders else None

    def blocking_lease_holders(self, project_id: str, relpaths: Iterable[str]) -> list[str]:
        del project_id, relpaths
        return []

    def defer_asset_cleanup(self, project_id: str, relpath: str) -> None:
        self.remove_asset(project_id, relpath)

    def acquire_project_occupancy(
        self,
        project_id: str,
        *,
        kind: str,
        holder: str,
        holder_fn: Callable[[], str] | None = None,
        is_alive: Callable[[], bool] | None = None,
    ) -> OccupancyHandle:
        return OccupancyHandle()

    def acquire_guarded_project_occupancy(
        self,
        project_id: str,
        *,
        kind: str,
        holder: str,
        holder_fn: Callable[[], str] | None = None,
        is_alive: Callable[[], bool] | None = None,
        blocking_kinds: Iterable[str] | None = None,
        include_blocking_leases: bool = False,
    ) -> OccupancyHandle:
        """Atomically check blockers and acquire a project occupancy.

        Backends with a deletion gate must perform the blocker check and
        occupancy acquisition under the same lock as deletion reservation.
        The default fallback conservatively rejects any active occupancy or
        file lease when kind filtering is requested, then delegates to
        ``acquire_project_occupancy`` so deletion checks in that method still
        apply.
        """
        if blocking_kinds is None or tuple(blocking_kinds):
            blockers = self.active_project_occupancies(project_id)
            if blockers:
                raise ProjectInUseError(project_id, blockers)
        del include_blocking_leases
        return self.acquire_project_occupancy(
            project_id,
            kind=kind,
            holder=holder,
            holder_fn=holder_fn,
            is_alive=is_alive,
        )

    def register_tracked_process(
        self,
        project_id: str,
        *,
        pid: int,
        kind: str,
        holder: str,
        is_alive_override: Callable[[], bool] | None = None,
    ) -> OccupancyHandle:
        return OccupancyHandle()

    def active_project_occupancies(
        self,
        project_id: str,
        *,
        exclude_kinds: Iterable[str] = (),
        include_lease_holders: bool = True,
        blocking_lease_holders_only: bool = False,
    ) -> list[str]:
        del project_id, exclude_kinds, include_lease_holders, blocking_lease_holders_only
        return []

    @abstractmethod
    def save_notes(self, project_id: str, content: str) -> str:
        """Persist free-form PublishingNotes (`notes.md`) and return its relative path."""

    @abstractmethod
    def load_notes(self, project_id: str) -> str:
        """Load free-form PublishingNotes (`notes.md`), returning empty string if absent."""
