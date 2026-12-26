"""Unit and integration tests for clean release package building and validation."""

from __future__ import annotations

import hashlib
import json
import subprocess
import zipfile
from pathlib import Path

import pytest

from tools.release_acceptance.package_builder import (
    ReleasePackageError,
    archive_release_package,
    build_release_package,
    export_source_snapshot,
    validate_release_package,
)


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _git(root: Path, *args: str) -> str:
    proc = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def _add_minimal_release_files(root: Path) -> None:
    pyproject = (
        '[build-system]\nrequires = ["hatchling>=1.25"]\n'
        'build-backend = "hatchling.build"\n\n'
        '[project]\nname = "hzloom"\nversion = "0.1.0"\n'
        'requires-python = ">=3.12"\n\n'
        '[tool.hatch.build.targets.wheel]\npackages = ["src/hzloom"]\n'
    )
    _write(root / "pyproject.toml", pyproject)
    for name in (
        "__init__.py",
        "api.py",
        "cli.py",
        "blender_driver.py",
        "project_models.py",
        "project_store.py",
        "preview_service.py",
        "render_service.py",
        "visual_diff.py",
    ):
        _write(root / "src" / "hzloom" / name, '"""stub"""\n')
    for template in ("cyber-hud", "anime-ambient"):
        base = root / "templates" / template
        _write(base / "manifest.json", json.dumps({"template_id": template}))
        _write(base / "master.blend", "BLENDER-STUB\n")
    _write(
        root / "web" / "package.json",
        json.dumps(
            {
                "name": "fixture-web",
                "version": "0.1.0",
                "scripts": {"build": "node build.mjs", "test": "node test.mjs"},
            }
        ),
    )
    _write(root / "web" / "test.mjs", "console.log('fixture web tests ok');\n")
    lock = {
        "name": "fixture-web",
        "version": "0.1.0",
        "lockfileVersion": 3,
        "requires": True,
        "packages": {"": {"name": "fixture-web", "version": "0.1.0"}},
    }
    _write(root / "web" / "package-lock.json", json.dumps(lock))
    build_mjs = (
        "import { mkdirSync, writeFileSync } from 'node:fs';\n"
        "mkdirSync('dist/assets', { recursive: true });\n"
        "writeFileSync('dist/index.html', '<html><body><div id=\"root\"></div>"
        '<script src="/assets/app.js"></script></body></html>\');\n'
        "writeFileSync('dist/assets/app.js', 'console.log(\"release\");\\n');\n"
    )
    _write(root / "web" / "build.mjs", build_mjs)


def _init_repo(root: Path) -> str:
    _add_minimal_release_files(root)
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "release@example.test")
    _git(root, "config", "user.name", "Release Test")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "fixture release")
    return _git(root, "rev-parse", "HEAD")


def test_export_source_snapshot_exports_exact_commit_without_untracked_files(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    first_sha = _init_repo(repo)
    _write(repo / "README.md", "second revision\n")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-q", "-m", "second")
    _write(repo / "untracked.txt", "must not be exported\n")

    dest = tmp_path / "snapshot"
    info = export_source_snapshot(repo, first_sha, dest)

    assert info["resolved_sha"] == first_sha
    assert (dest / "pyproject.toml").is_file()
    assert not (dest / "README.md").exists()
    assert not (dest / "untracked.txt").exists()


def test_build_release_package_creates_wheel_web_dist_templates_and_valid_manifest(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    head_sha = _init_repo(repo)

    result = build_release_package(
        repo,
        "HEAD",
        tmp_path / "package",
        logs_dir=tmp_path / "logs",
        label="new",
    )

    package_dir = Path(result["package_dir"])
    manifest = validate_release_package(package_dir)
    assert result["manifest"]["revision"]["sha"] == head_sha
    assert manifest["revision"]["sha"] == head_sha
    wheel = next((package_dir / "dist").glob("*.whl"))
    with zipfile.ZipFile(wheel) as archive:
        names = set(archive.namelist())
    assert {"hzloom/__init__.py", "hzloom/api.py", "hzloom/cli.py"} <= names
    assert (package_dir / "web-dist" / "index.html").is_file()
    assert (package_dir / "templates" / "cyber-hud" / "master.blend").is_file()
    assert any((tmp_path / "logs").glob("new-*.log"))


def test_validate_release_package_rejects_tampered_missing_and_extra_files(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    result = build_release_package(repo, "HEAD", tmp_path / "package", logs_dir=tmp_path / "logs")
    package_dir = Path(result["package_dir"])

    wheel = next((package_dir / "dist").glob("*.whl"))
    original = wheel.read_bytes()
    wheel.write_bytes(original + b"tampered")
    with pytest.raises(ReleasePackageError, match="checksum"):
        validate_release_package(package_dir)
    wheel.write_bytes(original)

    index = package_dir / "web-dist" / "index.html"
    index.unlink()
    with pytest.raises(ReleasePackageError, match="missing"):
        validate_release_package(package_dir)
    index.write_text("<html></html>", encoding="utf-8")

    extra = package_dir / "unexpected.bin"
    extra.write_bytes(b"x")
    with pytest.raises(ReleasePackageError, match="unexpected"):
        validate_release_package(package_dir)


def test_validate_release_package_requires_legacy_templates_and_wheel_modules(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    result = build_release_package(repo, "HEAD", tmp_path / "package", logs_dir=tmp_path / "logs")
    package_dir = Path(result["package_dir"])
    (package_dir / "templates" / "anime-ambient" / "master.blend").unlink()
    with pytest.raises(ReleasePackageError, match="template"):
        validate_release_package(package_dir)


def test_validate_release_package_rejects_tampered_manifest_paths_and_allowlists(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    result = build_release_package(repo, "HEAD", tmp_path / "package", logs_dir=tmp_path / "logs")
    package_dir = Path(result["package_dir"])
    manifest_path = package_dir / "release-manifest.json"
    original = json.loads(manifest_path.read_text(encoding="utf-8"))

    def _tampered(update: dict[str, object]) -> None:
        manifest = json.loads(json.dumps(original))
        for key, value in update.items():
            target = manifest
            parts = key.split(".")
            for part in parts[:-1]:
                target = target[part]
            target[parts[-1]] = value
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    cases: list[tuple[dict[str, object], str]] = [
        ({"wheel.entries": ["hzloom/__init__.py"]}, "missing required modules"),
        (
            {"wheel.entries": [*original["wheel"]["entries"], "hzloom/extra.py"]},
            "do not match wheel module contents",
        ),
        ({"templates.required": ["cyber-hud"]}, "templates.required"),
        ({"templates.required": []}, "templates.required"),
        ({"wheel.relpath": "../escape.whl"}, "Unsafe manifest path"),
        ({"wheel.relpath": "/tmp/escape.whl"}, "Unsafe manifest path"),
        (
            {"frontend_checks": {"ran": False, "passed": False}},
            "frontend test evidence",
        ),
    ]
    for update, message in cases:
        _tampered(update)
        with pytest.raises(ReleasePackageError, match=message):
            validate_release_package(package_dir)
    manifest_path.write_text(json.dumps(original), encoding="utf-8")
    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"escape")
    (package_dir / "linked.bin").symlink_to(outside)
    with pytest.raises(ReleasePackageError, match="symlink"):
        validate_release_package(package_dir)


def test_export_source_snapshot_rejects_worktree_dirty_packaging(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    _write(repo / "untracked.txt", "must not be released\n")
    with pytest.raises(ReleasePackageError, match="WORKTREE"):
        export_source_snapshot(repo, "WORKTREE", tmp_path / "snapshot")
    with pytest.raises(ReleasePackageError, match="WORKTREE"):
        build_release_package(repo, "WORKTREE", tmp_path / "package", logs_dir=tmp_path / "logs")


def test_archive_release_package_is_reproducible_and_matches_package_manifest(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    result = build_release_package(repo, "HEAD", tmp_path / "package", logs_dir=tmp_path / "logs")
    package_dir = Path(result["package_dir"])
    archive = tmp_path / "archives" / "release.tar.gz"

    info = archive_release_package(package_dir, archive)

    assert archive.is_file()
    assert info["sha256"] == hashlib.sha256(archive.read_bytes()).hexdigest()
    assert info["size_bytes"] == archive.stat().st_size
    assert info["file_count"] >= 8
