"""Atomic tombstone move-to-trash deletion and startup recovery for SongProjects."""

from __future__ import annotations

import os
import secrets
import shutil
from datetime import UTC, datetime
from pathlib import Path

from hzloom.project_occupancy import has_live_persisted_processes

TRASH_DIR_NAME = ".trash"


def _fsync_dir_best_effort(directory: Path) -> None:
    try:
        dir_fd = os.open(str(directory), os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pass


def move_project_to_tombstone(root_dir: Path, project_id: str, project_dir: Path) -> Path:
    """Atomically move project_dir into a same-disk private tombstone directory."""
    if project_dir.is_symlink():
        raise OSError(f"Refusing to delete symlinked project directory: {project_dir}")
    trash_root = root_dir / TRASH_DIR_NAME
    if trash_root.is_symlink():
        raise OSError(f"Trash directory must not be a symlink: {trash_root}")
    trash_root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    tombstone_dir = trash_root / f"{project_id}__{stamp}_{secrets.token_hex(4)}"
    os.replace(project_dir, tombstone_dir)
    _fsync_dir_best_effort(trash_root)
    _fsync_dir_best_effort(root_dir)
    return tombstone_dir


def purge_tombstone(tombstone_dir: Path) -> bool:
    """Physically delete a tombstone if no tracked process is still alive inside it."""
    if tombstone_dir.is_symlink():
        return False
    if not tombstone_dir.exists():
        return True
    if has_live_persisted_processes(tombstone_dir):
        return False
    try:
        shutil.rmtree(tombstone_dir)
    except OSError:
        return False
    return True


def recover_pending_tombstones(root_dir: Path) -> list[str]:
    """Retry physical deletion for tombstones left in .trash/ from prior runs."""
    trash_root = root_dir / TRASH_DIR_NAME
    if trash_root.is_symlink() or not trash_root.is_dir():
        return []
    purged: list[str] = []
    for entry in sorted(trash_root.iterdir()):
        if entry.is_symlink() or not entry.is_dir():
            continue
        if purge_tombstone(entry):
            purged.append(entry.name)
    return purged
