"""Build, manifest, validate, archive, and verify clean HzLoom release packages."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import tomllib
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REQUIRED_WHEEL_ENTRIES = (
    "hzloom/__init__.py",
    "hzloom/api.py",
    "hzloom/cli.py",
    "hzloom/blender_driver.py",
)
REQUIRED_TEMPLATE_IDS = ("cyber-hud", "anime-ambient")
MANIFEST_NAME = "release-manifest.json"


class ReleasePackageError(RuntimeError):
    """Raised when a release package build or integrity check fails."""


def sha256_file(path: Path) -> str:
    """Return the SHA-256 hex digest of a file."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _run_logged(
    command: list[str],
    *,
    cwd: Path,
    log_path: Path,
    timeout: float | None = None,
) -> dict[str, Any]:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    started = datetime.now(UTC)
    proc = subprocess.run(
        command,
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )
    elapsed = (datetime.now(UTC) - started).total_seconds()
    body = (
        f"$ {' '.join(command)}\n"
        f"cwd: {cwd}\nreturncode: {proc.returncode}\n"
        f"--- stdout ---\n{proc.stdout}\n--- stderr ---\n{proc.stderr}\n"
    )
    log_path.write_text(body, encoding="utf-8")
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout)[-800:]
        raise ReleasePackageError(
            f"Command failed ({proc.returncode}): {' '.join(command)}; log: {log_path}\n{tail}"
        )
    return {
        "command": command,
        "log": str(log_path),
        "duration_sec": round(elapsed, 3),
        "returncode": proc.returncode,
    }


def _git_output(repo_root: Path, args: list[str]) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise ReleasePackageError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout.strip()


def _git_metadata(repo_root: Path, sha: str) -> dict[str, Any]:
    raw = _git_output(repo_root, ["show", "-s", "--format=%H%x00%h%x00%s%x00%cI", sha])
    full, short, subject, committed_at = raw.split("\x00", 3)
    return {
        "sha": full,
        "short": short,
        "resolved_sha": full,
        "short_sha": short,
        "subject": subject,
        "committed_at": committed_at,
    }


def _copy_worktree(repo_root: Path, dest: Path) -> None:
    raw = subprocess.check_output(
        ["git", "ls-files", "-z", "-co", "--exclude-standard"], cwd=repo_root
    )
    names = [item for item in raw.decode("utf-8").split("\x00") if item]
    for rel in names:
        source = repo_root / rel
        target = dest / rel
        if source.is_symlink():
            target.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(os.readlink(source), target)
        elif source.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)


def export_source_snapshot(
    repo_root: str | Path, revision: str, dest: str | Path
) -> dict[str, Any]:
    """Export tracked files at a git revision (or WORKTREE) into a clean directory."""
    repo = Path(repo_root).resolve()
    target = Path(dest)
    target.mkdir(parents=True, exist_ok=True)
    if revision == "WORKTREE":
        head_sha = _git_output(repo, ["rev-parse", "HEAD"])
        _copy_worktree(repo, target)
        metadata = _git_metadata(repo, head_sha)
        metadata["input"] = "WORKTREE"
        return metadata
    sha = _git_output(repo, ["rev-parse", "--verify", f"{revision}^{{commit}}"])
    archive = target.parent / f".snapshot-{sha[:12]}.tar"
    with archive.open("wb") as handle:
        subprocess.run(
            ["git", "archive", "--format=tar", sha],
            cwd=repo,
            stdout=handle,
            check=True,
        )
    with tarfile.open(archive) as bundle:
        bundle.extractall(target, filter="data")
    archive.unlink(missing_ok=True)
    metadata = _git_metadata(repo, sha)
    metadata["input"] = revision
    return metadata


def _build_wheel(snapshot_dir: Path, package_dir: Path, log_path: Path) -> Path:
    dist_dir = package_dir / "dist"
    if dist_dir.exists():
        shutil.rmtree(dist_dir)
    dist_dir.mkdir(parents=True)
    _run_logged(
        ["uv", "build", "--wheel", "--out-dir", str(dist_dir)],
        cwd=snapshot_dir,
        log_path=log_path,
        timeout=300,
    )
    wheels = sorted(dist_dir.glob("*.whl"))
    if len(wheels) != 1:
        raise ReleasePackageError(f"Expected exactly one built wheel, found {len(wheels)}")
    return wheels[0]


def _build_frontend(
    snapshot_dir: Path,
    package_dir: Path,
    *,
    logs_dir: Path,
    label: str,
    run_frontend_tests: bool,
) -> dict[str, Any]:
    web_dir = snapshot_dir / "web"
    if not (web_dir / "package.json").is_file():
        raise ReleasePackageError(f"Missing web/package.json in release snapshot: {snapshot_dir}")
    if not (web_dir / "package-lock.json").is_file():
        raise ReleasePackageError(
            "Missing web/package-lock.json; clean frontend build requires lock"
        )
    commands: dict[str, Any] = {}
    commands["npm_ci"] = _run_logged(
        ["npm", "ci"], cwd=web_dir, log_path=logs_dir / f"{label}-npm-ci.log", timeout=600
    )
    commands["npm_build"] = _run_logged(
        ["npm", "run", "build"],
        cwd=web_dir,
        log_path=logs_dir / f"{label}-npm-build.log",
        timeout=300,
    )
    frontend_tests: dict[str, Any] = {"ran": False}
    if run_frontend_tests:
        commands["npm_test"] = _run_logged(
            ["npm", "test"],
            cwd=web_dir,
            log_path=logs_dir / f"{label}-npm-test.log",
            timeout=600,
        )
        frontend_tests = {"ran": True, "passed": True, "log": commands["npm_test"]["log"]}
    dist_dir = web_dir / "dist"
    if not (dist_dir / "index.html").is_file():
        raise ReleasePackageError("Frontend build did not produce web/dist/index.html")
    target_dist = package_dir / "web-dist"
    if target_dist.exists():
        shutil.rmtree(target_dist)
    shutil.copytree(dist_dir, target_dist)
    return {"commands": commands, "frontend_tests": frontend_tests}


def _copy_templates(snapshot_dir: Path, package_dir: Path) -> list[str]:
    source_root = snapshot_dir / "templates"
    if not source_root.is_dir():
        raise ReleasePackageError(f"Missing templates directory in snapshot: {source_root}")
    for template_id in REQUIRED_TEMPLATE_IDS:
        pack = source_root / template_id
        if not (pack / "manifest.json").is_file() or not (pack / "master.blend").is_file():
            raise ReleasePackageError(f"Missing required template pack content: {template_id}")
    target_root = package_dir / "templates"
    if target_root.exists():
        shutil.rmtree(target_root)
    shutil.copytree(
        source_root,
        target_root,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"),
    )
    return sorted(path.name for path in target_root.iterdir() if path.is_dir())


def _package_version(snapshot_dir: Path) -> str:
    pyproject = snapshot_dir / "pyproject.toml"
    if not pyproject.is_file():
        raise ReleasePackageError(f"Missing pyproject.toml in snapshot: {snapshot_dir}")
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    version = str(data.get("project", {}).get("version", "")).strip()
    if not version:
        raise ReleasePackageError("pyproject.toml does not declare project.version")
    return version


def _snapshot_wheel_entries(snapshot_dir: Path) -> list[str]:
    package_root = snapshot_dir / "src" / "hzloom"
    if not package_root.is_dir():
        raise ReleasePackageError(f"Missing src/hzloom in release snapshot: {snapshot_dir}")
    return sorted(
        f"hzloom/{path.relative_to(package_root).as_posix()}"
        for path in package_root.rglob("*.py")
        if "__pycache__" not in path.parts
    )


def _tool_version(command: list[str]) -> str:
    proc = subprocess.run(command, capture_output=True, text=True, check=False)
    text = (proc.stdout or proc.stderr).strip().splitlines()
    return text[0] if text else "unknown"


def _build_metadata() -> dict[str, str]:
    return {
        "built_at": datetime.now(UTC).isoformat(),
        "python": _tool_version(["python3", "--version"]),
        "uv": _tool_version(["uv", "--version"]),
        "node": _tool_version(["node", "--version"]),
        "npm": _tool_version(["npm", "--version"]),
    }


def _iter_package_files(package_dir: Path) -> list[Path]:
    return sorted(
        path for path in package_dir.rglob("*") if path.is_file() and path.name != MANIFEST_NAME
    )


def compute_package_files(package_dir: str | Path) -> dict[str, dict[str, Any]]:
    """Return sha256 and byte size for every release package file except the manifest."""
    root = Path(package_dir)
    entries: dict[str, dict[str, Any]] = {}
    for path in _iter_package_files(root):
        rel = path.relative_to(root).as_posix()
        entries[rel] = {"sha256": sha256_file(path), "size_bytes": path.stat().st_size}
    return entries


def write_release_package_manifest(
    package_dir: str | Path,
    *,
    revision: dict[str, Any],
    version: str,
    template_ids: list[str],
    wheel_entries: list[str] | None = None,
    frontend_checks: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Write release-manifest.json with full file checksums and metadata."""
    root = Path(package_dir)
    wheels = sorted((root / "dist").glob("*.whl"))
    if len(wheels) != 1:
        raise ReleasePackageError("Package must contain exactly one wheel")
    files = compute_package_files(root)
    wheel_rel = wheels[0].relative_to(root).as_posix()
    manifest: dict[str, Any] = {
        "schema_version": 1,
        "package_name": "hzloom-release",
        "version": version,
        "revision": revision,
        "wheel": {
            "filename": wheels[0].name,
            "relpath": wheel_rel,
            "sha256": files[wheel_rel]["sha256"],
            "size_bytes": files[wheel_rel]["size_bytes"],
            "entries": wheel_entries or list(REQUIRED_WHEEL_ENTRIES),
        },
        "templates": {
            "required": list(REQUIRED_TEMPLATE_IDS),
            "template_ids": template_ids,
        },
        "web_dist": {
            "entry": "web-dist/index.html",
            "file_count": sum(1 for key in files if key.startswith("web-dist/")),
        },
        "build": _build_metadata(),
        "frontend_checks": frontend_checks or {},
        "files": files,
    }
    (root / MANIFEST_NAME).write_text(
        json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return manifest


def _verify_wheel(package_dir: Path, manifest: dict[str, Any]) -> None:
    wheel_info = manifest.get("wheel")
    if not isinstance(wheel_info, dict):
        raise ReleasePackageError("Manifest is missing wheel metadata")
    wheel_path = package_dir / str(wheel_info.get("relpath", ""))
    if not wheel_path.is_file():
        raise ReleasePackageError(f"Release package missing wheel: {wheel_path}")
    if sha256_file(wheel_path) != wheel_info.get("sha256"):
        raise ReleasePackageError(f"Release wheel checksum mismatch: {wheel_path}")
    with zipfile.ZipFile(wheel_path) as archive:
        names = set(archive.namelist())
    required = wheel_info.get("entries") or list(REQUIRED_WHEEL_ENTRIES)
    missing = [entry for entry in required if entry not in names]
    if missing:
        raise ReleasePackageError(f"Wheel is missing required modules: {missing}")


def _verify_templates(package_dir: Path, manifest: dict[str, Any]) -> None:
    templates = manifest.get("templates")
    if not isinstance(templates, dict):
        raise ReleasePackageError("Manifest is missing templates metadata")
    required = templates.get("required") or list(REQUIRED_TEMPLATE_IDS)
    for template_id in required:
        base = package_dir / "templates" / str(template_id)
        if not (base / "manifest.json").is_file() or not (base / "master.blend").is_file():
            raise ReleasePackageError(
                f"Release package missing required template files: {template_id}"
            )


def _verify_files(package_dir: Path, manifest: dict[str, Any]) -> None:
    expected = manifest.get("files")
    if not isinstance(expected, dict) or not expected:
        raise ReleasePackageError("Manifest is missing file checksums")
    actual = compute_package_files(package_dir)
    missing = sorted(set(expected) - set(actual))
    unexpected = sorted(set(actual) - set(expected))
    if missing:
        raise ReleasePackageError(f"Release package missing files: {missing[:5]}")
    if unexpected:
        raise ReleasePackageError(f"Release package has unexpected files: {unexpected[:5]}")
    for rel, info in expected.items():
        if actual[rel]["sha256"] != info.get("sha256") or actual[rel]["size_bytes"] != info.get(
            "size_bytes"
        ):
            raise ReleasePackageError(f"Release package checksum mismatch: {rel}")


def validate_release_package(package_dir: str | Path) -> dict[str, Any]:
    """Fail-closed validation of release package layout, checksums, wheel, templates, and web."""
    root = Path(package_dir)
    manifest_path = root / MANIFEST_NAME
    if not manifest_path.is_file():
        raise ReleasePackageError(f"Release package missing {MANIFEST_NAME}: {root}")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ReleasePackageError(f"Invalid {MANIFEST_NAME}: {exc}") from exc
    if manifest.get("schema_version") != 1 or manifest.get("package_name") != "hzloom-release":
        raise ReleasePackageError("Unsupported release package manifest schema")
    _verify_files(root, manifest)
    _verify_wheel(root, manifest)
    _verify_templates(root, manifest)
    if not (root / "web-dist" / "index.html").is_file():
        raise ReleasePackageError("Release package missing web-dist/index.html")
    return manifest


def build_release_package(
    repo_root: str | Path,
    revision: str,
    output_dir: str | Path,
    *,
    logs_dir: str | Path | None = None,
    label: str = "release",
    run_frontend_tests: bool = False,
) -> dict[str, Any]:
    """Build a clean release package (wheel + web dist + templates + manifest) from a revision."""
    target = Path(output_dir)
    if target.exists() and any(target.iterdir()):
        raise ReleasePackageError(f"Release package output directory is not empty: {target}")
    target.mkdir(parents=True, exist_ok=True)
    logs = Path(logs_dir) if logs_dir is not None else target.parent / "build-logs"
    logs.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f"hzloom-release-src-{label}-") as tmp:
        snapshot = Path(tmp) / "src"
        revision_info = export_source_snapshot(repo_root, revision, snapshot)
        wheel = _build_wheel(snapshot, target, logs / f"{label}-wheel.log")
        frontend = _build_frontend(
            snapshot,
            target,
            logs_dir=logs,
            label=label,
            run_frontend_tests=run_frontend_tests,
        )
        template_ids = _copy_templates(snapshot, target)
        version = _package_version(snapshot)
        manifest = write_release_package_manifest(
            target,
            revision=revision_info,
            version=version,
            template_ids=template_ids,
            wheel_entries=_snapshot_wheel_entries(snapshot),
            frontend_checks=frontend["frontend_tests"],
        )
    validate_release_package(target)
    return {
        "package_dir": str(target),
        "wheel_path": str(wheel),
        "manifest": manifest,
        "logs": {
            "wheel": str(logs / f"{label}-wheel.log"),
            "npm_ci": frontend["commands"]["npm_ci"]["log"],
            "npm_build": frontend["commands"]["npm_build"]["log"],
            "npm_test": frontend["commands"].get("npm_test", {}).get("log"),
        },
        "frontend_checks": frontend["frontend_tests"],
    }


def _archive_entries(root: Path) -> list[Path]:
    files = _iter_package_files(root)
    manifest_file = root / MANIFEST_NAME
    return [*files, manifest_file] if manifest_file.is_file() else files


def _add_deterministic_tar_entry(bundle: tarfile.TarFile, path: Path, arcname: str) -> None:
    info = bundle.gettarinfo(str(path), arcname=arcname)
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    info.mtime = 0
    with path.open("rb") as file_handle:
        bundle.addfile(info, file_handle)


def archive_release_package(package_dir: str | Path, archive_path: str | Path) -> dict[str, Any]:
    """Create a deterministic tar.gz archive of a release package and record its checksum."""
    root = Path(package_dir).resolve()
    archive = Path(archive_path)
    archive.parent.mkdir(parents=True, exist_ok=True)
    files = _archive_entries(root)
    with archive.open("wb") as raw_handle:
        with gzip.GzipFile(fileobj=raw_handle, mode="wb", mtime=0) as gz_handle:
            with tarfile.open(fileobj=gz_handle, mode="w") as bundle:
                for path in files:
                    rel = path.relative_to(root).as_posix()
                    _add_deterministic_tar_entry(bundle, path, f"{root.name}/{rel}")
    return {
        "path": str(archive),
        "package_dir": str(root),
        "sha256": sha256_file(archive),
        "size_bytes": archive.stat().st_size,
        "file_count": len(files),
    }
