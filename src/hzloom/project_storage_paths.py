"""Symlink-safe path resolution helpers for the filesystem project store."""

from __future__ import annotations

from pathlib import Path

from hzloom.project_errors import InvalidProjectPathError, ProjectNotFoundError
from hzloom.project_store_contract import validate_project_id


def resolve_project_dir(root_dir: Path, project_id: str) -> Path:
    """Return the project directory, rejecting symlinked or escaping project roots."""
    valid_id = validate_project_id(project_id)
    raw = root_dir / valid_id
    if raw.is_symlink():
        raise InvalidProjectPathError(f"Project path must not be a symlink: {project_id!r}")
    candidate = raw.resolve()
    if candidate.parent != root_dir:
        raise InvalidProjectPathError(f"Project path escapes root: {project_id!r}")
    return candidate


def resolve_project_json_path(root_dir: Path, project_id: str) -> Path:
    """Return the project metadata path, rejecting symlinked project.json files."""
    meta_path = resolve_project_dir(root_dir, project_id) / "project.json"
    if meta_path.is_symlink():
        raise InvalidProjectPathError(f"Project metadata must not be a symlink: {project_id!r}")
    return meta_path


def resolve_scoped_path(root_dir: Path, project_id: str, relpath: str) -> Path:
    """Resolve a project relative asset path without traversal or symlink components."""
    if not relpath or relpath.startswith("/") or "\\" in relpath or "\x00" in relpath:
        raise InvalidProjectPathError(f"Invalid asset relpath: {relpath!r}")
    parts = relpath.split("/")
    if any(not part or part in {".", ".."} for part in parts):
        raise InvalidProjectPathError(f"Path traversal blocked: {relpath!r}")
    project_dir = resolve_project_dir(root_dir, project_id)
    meta_path = project_dir / "project.json"
    if meta_path.is_symlink():
        raise InvalidProjectPathError(f"Project metadata must not be a symlink: {project_id!r}")
    if not meta_path.is_file():
        raise ProjectNotFoundError(f"Project not found: {project_id}")
    current = project_dir
    for part in parts:
        current = current / part
        if current.is_symlink():
            raise InvalidProjectPathError(f"Symlink path blocked: {relpath!r}")
    target = current.resolve()
    try:
        target.relative_to(project_dir)
    except ValueError as exc:
        raise InvalidProjectPathError(f"Asset path escapes project directory: {relpath!r}") from exc
    if target == project_dir:
        raise InvalidProjectPathError("Asset path must reference a file inside project")
    return target


def prepare_write_target(root_dir: Path, project_id: str, relpath: str) -> Path:
    """Resolve and create parent directories inside an existing project scope."""
    target = resolve_scoped_path(root_dir, project_id, relpath)
    target.parent.mkdir(parents=True, exist_ok=True)
    return resolve_scoped_path(root_dir, project_id, relpath)
