"""Abstract ProjectStore repository contract and Phase-1 filesystem JSON implementation."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable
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
from hzloom.project_deletion import (
    move_project_to_tombstone,
    purge_tombstone,
    recover_pending_tombstones,
)
from hzloom.project_errors import (
    AssetInUseError as AssetInUseError,
)
from hzloom.project_errors import (
    InvalidProjectPathError as InvalidProjectPathError,
)
from hzloom.project_errors import (
    NotesEditConflictError as NotesEditConflictError,
)
from hzloom.project_errors import (
    ProjectAlreadyExistsError as ProjectAlreadyExistsError,
)
from hzloom.project_errors import (
    ProjectEditConflictError as ProjectEditConflictError,
)
from hzloom.project_errors import (
    ProjectInUseError as ProjectInUseError,
)
from hzloom.project_errors import (
    ProjectNotFoundError as ProjectNotFoundError,
)
from hzloom.project_errors import (
    ProjectStoreError as ProjectStoreError,
)
from hzloom.project_models import ProjectStatus, SongProject, utc_now
from hzloom.project_occupancy import OccupancyHandle, ProjectOccupancyRegistry
from hzloom.project_store_contract import (
    ProjectStore as ProjectStore,
)
from hzloom.project_store_contract import (
    StoredNotes as StoredNotes,
)
from hzloom.project_store_contract import (
    validate_project_id as validate_project_id,
)
from hzloom.published_artifacts import adopt_legacy_published_artifacts


class FilesystemProjectStore(ProjectStore):
    """Phase-1 one-song-one-folder + JSON repository under `projects/<project_id>/`."""

    def __init__(self, root_dir: str | Path) -> None:
        self._root_dir = Path(root_dir).resolve()
        self._root_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._leases = ProjectFileLeaseRegistry()
        self._occupancy = ProjectOccupancyRegistry()
        self._last_ts: datetime | None = None
        self.recover_startup()

    def recover_startup(self) -> dict[str, list[str]]:
        """Recover tombstones, verify persisted processes, and clean uncommitted files."""
        with self._lock:
            recover_pending_tombstones(self._root_dir)
            self._occupancy.recover_persisted_processes(self._root_dir)
            adopt_legacy_published_artifacts(self._root_dir)
            return recover_store_root(self._root_dir, self._leases)

    def recover_uncommitted_files(self) -> dict[str, list[str]]:
        """Clean interrupted temp and uncommitted staged files across all projects."""
        with self._lock:
            return recover_store_root(self._root_dir, self._leases)

    def _ensure_not_deleting(self, project_id: str) -> None:
        if self._occupancy.is_deleting(project_id):
            raise ProjectInUseError(project_id, ["工程正在删除中"])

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
        with self._lock:
            self._ensure_not_deleting(project_id)
            meta_path = self._project_json_path(project_id)
            if not meta_path.is_file():
                raise ProjectNotFoundError(f"Project not found: {project_id}")
            try:
                raw = meta_path.read_text(encoding="utf-8")
            except FileNotFoundError as exc:
                raise ProjectNotFoundError(f"Project not found: {project_id}") from exc
            return SongProject.model_validate_json(raw)

    def save(self, project: SongProject) -> SongProject:
        return self.update(project.project_id, lambda _existing: project)

    def _check_expected_notes_version(
        self, project_id: str, existing: SongProject, expected_notes_version: int | None
    ) -> None:
        if expected_notes_version is None or existing.notes_version == expected_notes_version:
            return
        current_content = self.load_notes(project_id)
        updated_at = existing.notes_updated_at or (existing.updated_at if current_content else None)
        raise NotesEditConflictError(
            expected_notes_version=expected_notes_version,
            current_notes_version=existing.notes_version,
            current_content=current_content,
            notes_relpath=existing.notes_relpath,
            updated_at=updated_at,
        )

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
        with self._lock:
            existing = self.get(project_id)
            if expected_edit_version is not None and existing.edit_version != expected_edit_version:
                raise ProjectEditConflictError(
                    expected_edit_version, existing.model_copy(deep=True)
                )
            self._check_expected_notes_version(project_id, existing, expected_notes_version)
            candidate = mutator(existing.model_copy(deep=True))
            resolved_notes = (
                notes_mutator(self.load_notes(project_id))
                if notes_mutator is not None
                else notes_content
            )
            if candidate is None and resolved_notes is None:
                return existing.model_copy(deep=True)
            base_target = candidate if candidate is not None else existing
            ts = self._next_timestamp(floor=existing.updated_at)
            did_write_notes = resolved_notes is not None
            extra_updates: dict[str, object] = {
                "version": existing.version + 1,
                "edit_version": existing.edit_version + (1 if bump_edit_version else 0),
                "notes_version": existing.notes_version
                + (1 if (bump_notes_version or did_write_notes) else 0),
                "created_at": existing.created_at,
                "updated_at": ts,
            }
            if resolved_notes is not None:
                extra_updates["notes_relpath"] = self.save_notes(project_id, resolved_notes)
                extra_updates["notes_updated_at"] = ts
            updated = base_target.model_copy(deep=True, update=extra_updates)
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
            if not child.is_dir() or child.name.startswith("."):
                continue
            if self._occupancy.is_deleting(child.name):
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
            if self._occupancy.is_deleting(project_id):
                raise ProjectInUseError(project_id, ["工程正在删除中"])
            if not (project_dir / "project.json").is_file():
                raise ProjectNotFoundError(f"Project not found: {project_id}")
            blockers = self._occupancy.begin_delete(
                project_id, file_lease_holders=self._leases.project_holders(project_id)
            )
            if blockers:
                raise ProjectInUseError(project_id, blockers)
        try:
            tombstone_dir = move_project_to_tombstone(self._root_dir, project_id, project_dir)
        finally:
            with self._lock:
                self._occupancy.end_delete(project_id)
        purge_tombstone(tombstone_dir)

    def acquire_project_occupancy(
        self,
        project_id: str,
        *,
        kind: str,
        holder: str,
        holder_fn: Callable[[], str] | None = None,
        is_alive: Callable[[], bool] | None = None,
    ) -> OccupancyHandle:
        with self._lock:
            self._ensure_not_deleting(project_id)
            if not self._project_json_path(project_id).is_file():
                raise ProjectNotFoundError(f"Project not found: {project_id}")
            return self._occupancy.acquire(
                project_id, kind=kind, holder=holder, holder_fn=holder_fn, is_alive=is_alive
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
        with self._lock:
            self._ensure_not_deleting(project_id)
            project_dir = self._project_dir(project_id)
            if not (project_dir / "project.json").is_file():
                raise ProjectNotFoundError(f"Project not found: {project_id}")
            return self._occupancy.register_process(
                project_dir,
                project_id,
                pid=pid,
                kind=kind,
                holder=holder,
                is_alive_override=is_alive_override,
            )

    def active_project_occupancies(
        self, project_id: str, *, exclude_kinds: Iterable[str] = ()
    ) -> list[str]:
        with self._lock:
            extra = (
                self._leases.blocking_project_holders(project_id)
                if "media_read" in set(exclude_kinds)
                else self._leases.project_holders(project_id)
            )
            return self._occupancy.active_reasons(
                project_id, extra_holders=extra, exclude_kinds=exclude_kinds
            )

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
            self._ensure_not_deleting(project_id)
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
        self._ensure_not_deleting(project_id)
        self._ensure_not_leased(project_id, relpath)
        target = self._resolve_scoped_path(project_id, relpath)
        atomic_write_bytes(target, data)
        return target

    def resolve_asset_path(self, project_id: str, relpath: str) -> Path:
        return self._resolve_scoped_path(project_id, relpath)

    def remove_asset(self, project_id: str, relpath: str) -> None:
        self._ensure_not_deleting(project_id)
        self._ensure_not_leased(project_id, relpath)
        target = self._resolve_scoped_path(project_id, relpath)
        if target.is_file():
            target.unlink()

    def save_audio_features(
        self, project_id: str, features: AudioFeatures, *, relpath: str | None = None
    ) -> str:
        self._ensure_not_deleting(project_id)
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
