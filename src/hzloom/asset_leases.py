"""Per-project file occupancy leases, staged naming, and restart recovery."""

from __future__ import annotations

import re
import secrets
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import TYPE_CHECKING, Literal

from pydantic import ValidationError

from hzloom.media_assets import MediaValidationError
from hzloom.project_models import SongProject

if TYPE_CHECKING:
    from hzloom.project_store import ProjectStore

AssetSlot = Literal["audio", "cover", "background"]

_STAGED_ASSET_RE = re.compile(r"^inputs/(?:audio|cover|background)_[0-9a-f]{12}\.[a-z0-9]+$")
_STAGED_FEATURES_RE = re.compile(r"^audio_features_[0-9a-f]{12}\.json$")
_TEMP_FILE_RE = re.compile(r"^(?:\..+\.tmp|\.tmp_.+)$")


def normalize_relpath(relpath: str) -> str:
    """Normalize a project-relative POSIX path for consistent lease lookup."""
    return relpath.replace("\\", "/").lstrip("./")


def staged_asset_relpath(kind: AssetSlot, ext: str) -> str:
    """Return a unique immutable relative path for a staged uploaded asset."""
    clean_ext = ext.lower() if ext.startswith(".") else f".{ext.lower()}"
    return f"inputs/{kind}_{secrets.token_hex(6)}{clean_ext}"


def staged_features_relpath() -> str:
    """Return a unique immutable relative path for a staged audio features JSON file."""
    return f"audio_features_{secrets.token_hex(6)}.json"


def is_managed_staged_relpath(relpath: str) -> bool:
    """True only for versioned staged asset/feature paths created by HzLoom."""
    norm = normalize_relpath(relpath)
    return bool(_STAGED_ASSET_RE.fullmatch(norm) or _STAGED_FEATURES_RE.fullmatch(norm))


def committed_asset_relpaths(project: SongProject) -> set[str]:
    """Return all currently committed asset and audio-feature relpaths on a SongProject."""
    refs = (
        project.assets.audio_relpath,
        project.assets.cover_relpath,
        project.assets.background_relpath,
        project.audio_features_relpath,
    )
    return {normalize_relpath(ref) for ref in refs if ref}


def collect_project_input_relpaths(
    project: SongProject,
    *,
    custom_scene_relpath: str | None = None,
) -> tuple[str, ...]:
    """Collect active input relpaths used by a render, preview, or escape-hatch task."""
    candidates = (
        project.assets.audio_relpath,
        project.audio_features_relpath,
        project.assets.cover_relpath,
        project.assets.effective_background_relpath,
        custom_scene_relpath,
    )
    seen: list[str] = []
    for item in candidates:
        if not item:
            continue
        norm = normalize_relpath(item)
        if norm not in seen:
            seen.append(norm)
    return tuple(seen)


def resolve_optional_existing_asset(
    store: ProjectStore,
    project_id: str,
    relpath: str | None,
) -> Path | None:
    """Resolve relpath inside project_id and return it only if the file currently exists."""
    if not relpath:
        return None
    candidate = store.resolve_asset_path(project_id, relpath)
    return candidate if candidate.is_file() else None


@dataclass(frozen=True)
class ResolvedProjectInputs:
    """Leased snapshot of an analyzed project's committed input paths."""

    project: SongProject
    audio_path: Path
    features_path: Path
    cover_path: Path | None
    background_path: Path | None
    lease: FileLeaseHandle


def acquire_analyzed_project_inputs(
    store: ProjectStore,
    project_id: str,
    *,
    holder: str,
    audio_missing_msg: str,
    features_missing_msg: str,
    files_missing_msg: str,
    custom_scene_relpath: str | None = None,
    block_replace: bool = True,
) -> ResolvedProjectInputs:
    """Atomically snapshot a project, lease its active inputs, and resolve existing file paths."""
    project, lease = store.snapshot_and_lease(
        project_id,
        lambda snap: collect_project_input_relpaths(
            snap, custom_scene_relpath=custom_scene_relpath
        ),
        holder=holder,
        block_replace=block_replace,
    )
    try:
        if not project.assets.audio_relpath:
            raise MediaValidationError(audio_missing_msg)
        if not project.audio_features_relpath:
            raise MediaValidationError(features_missing_msg)
        audio_path = store.resolve_asset_path(project_id, project.assets.audio_relpath)
        features_path = store.resolve_asset_path(project_id, project.audio_features_relpath)
        if not audio_path.is_file() or not features_path.is_file():
            raise MediaValidationError(files_missing_msg)
        cover_path = resolve_optional_existing_asset(
            store, project_id, project.assets.cover_relpath
        )
        bg_path = resolve_optional_existing_asset(
            store, project_id, project.assets.effective_background_relpath
        )
    except Exception:
        lease.release()
        raise
    return ResolvedProjectInputs(
        project=project,
        audio_path=audio_path,
        features_path=features_path,
        cover_path=cover_path,
        background_path=bg_path,
        lease=lease,
    )


@dataclass(frozen=True)
class _LeaseEntry:
    lease_id: str
    project_id: str
    relpaths: frozenset[str]
    holder: str
    block_replace: bool


class FileLeaseHandle:
    """Context-managed lease handle keeping project files protected while in use."""

    def __init__(self, release_fn: Callable[[], None] | None = None) -> None:
        self._release_fn = release_fn
        self._released = False
        self._lock = threading.Lock()

    def release(self) -> None:
        with self._lock:
            if self._released:
                return
            self._released = True
            callback = self._release_fn
            self._release_fn = None
        if callback is not None:
            callback()

    def __enter__(self) -> FileLeaseHandle:
        return self

    def __exit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc: BaseException | None,
        _tb: TracebackType | None,
    ) -> None:
        self.release()


class ProjectFileLeaseRegistry:
    """Thread-safe lease table protecting occupied project files from overwrite or deletion."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._leases: dict[str, _LeaseEntry] = {}
        self._deferred: dict[tuple[str, str], list[Callable[[], None]]] = {}

    def acquire(
        self,
        project_id: str,
        relpaths: Iterable[str],
        *,
        holder: str,
        block_replace: bool = False,
    ) -> FileLeaseHandle:
        normalized = frozenset(normalize_relpath(p) for p in relpaths if p)
        if not normalized:
            return FileLeaseHandle()
        lease_id = secrets.token_hex(8)
        entry = _LeaseEntry(
            lease_id=lease_id,
            project_id=project_id,
            relpaths=normalized,
            holder=holder,
            block_replace=block_replace,
        )
        with self._lock:
            self._leases[lease_id] = entry
        return FileLeaseHandle(lambda: self._release(lease_id))

    def _release(self, lease_id: str) -> None:
        callbacks: list[Callable[[], None]] = []
        with self._lock:
            entry = self._leases.pop(lease_id, None)
            if entry is None:
                return
            for relpath in entry.relpaths:
                if not self._is_leased_locked(entry.project_id, relpath):
                    callbacks.extend(self._deferred.pop((entry.project_id, relpath), ()))
        for callback in callbacks:
            try:
                callback()
            except OSError:
                continue

    def _is_leased_locked(self, project_id: str, relpath: str) -> bool:
        norm = normalize_relpath(relpath)
        return any(
            lease.project_id == project_id and norm in lease.relpaths
            for lease in self._leases.values()
        )

    def is_leased(self, project_id: str, relpath: str) -> bool:
        with self._lock:
            return self._is_leased_locked(project_id, relpath)

    def lease_holder(self, project_id: str, relpath: str) -> str | None:
        norm = normalize_relpath(relpath)
        with self._lock:
            for lease in self._leases.values():
                if lease.project_id == project_id and norm in lease.relpaths:
                    return lease.holder
        return None

    def blocking_holder(self, project_id: str, relpaths: Iterable[str]) -> str | None:
        targets = {normalize_relpath(p) for p in relpaths if p}
        if not targets:
            return None
        with self._lock:
            for lease in self._leases.values():
                if (
                    lease.project_id == project_id
                    and lease.block_replace
                    and bool(lease.relpaths & targets)
                ):
                    return lease.holder
        return None

    def project_holders(self, project_id: str) -> list[str]:
        with self._lock:
            return list(
                dict.fromkeys(
                    lease.holder
                    for lease in self._leases.values()
                    if lease.project_id == project_id
                )
            )

    def blocking_project_holders(self, project_id: str) -> list[str]:
        with self._lock:
            return list(
                dict.fromkeys(
                    lease.holder
                    for lease in self._leases.values()
                    if lease.project_id == project_id and lease.block_replace
                )
            )

    def run_or_defer_cleanup(
        self,
        project_id: str,
        relpath: str,
        immediate_cleanup: Callable[[], None],
        deferred_cleanup: Callable[[], None],
    ) -> bool:
        """Atomically enqueue deferred_cleanup if leased, else execute immediate_cleanup locked."""
        norm = normalize_relpath(relpath)
        with self._lock:
            if self._is_leased_locked(project_id, norm):
                self._deferred.setdefault((project_id, norm), []).append(deferred_cleanup)
                return True
            immediate_cleanup()
            return False


def _cleanup_directory_residue(
    directory: Path,
    project_dir: Path,
    committed: set[str],
    is_leased: Callable[[str], bool],
) -> list[str]:
    if not directory.is_dir():
        return []
    removed: list[str] = []
    for entry in directory.iterdir():
        if not entry.is_file():
            continue
        relpath = entry.relative_to(project_dir).as_posix()
        if relpath in committed or is_leased(relpath):
            continue
        if _TEMP_FILE_RE.fullmatch(entry.name) or is_managed_staged_relpath(relpath):
            try:
                entry.unlink(missing_ok=True)
                removed.append(relpath)
            except OSError:
                continue
    return removed


def recover_project_directory(
    project_dir: Path,
    *,
    is_leased: Callable[[str], bool] | None = None,
) -> list[str]:
    """Remove interrupted temp files and uncommitted staged assets without touching committed."""
    meta_path = project_dir / "project.json"
    if not meta_path.is_file():
        return []
    try:
        project = SongProject.model_validate_json(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValidationError):
        return []
    committed = committed_asset_relpaths(project)
    lease_check = is_leased or (lambda _relpath: False)
    removed: list[str] = []
    for directory in (
        project_dir,
        project_dir / "inputs",
        project_dir / "previews",
        project_dir / "output",
    ):
        removed.extend(_cleanup_directory_residue(directory, project_dir, committed, lease_check))
    return removed


def recover_store_root(
    root_dir: Path,
    leases: ProjectFileLeaseRegistry,
) -> dict[str, list[str]]:
    """Scan a project store root directory and remove uncommitted residue per project."""
    if not root_dir.is_dir():
        return {}
    cleaned: dict[str, list[str]] = {}
    for child in root_dir.iterdir():
        if not child.is_dir() or child.name.startswith("."):
            continue
        project_id = child.name

        def _check(relpath: str, pid: str = project_id) -> bool:
            return leases.is_leased(pid, relpath)

        removed = recover_project_directory(child, is_leased=_check)
        if removed:
            cleaned[project_id] = removed
    return cleaned
