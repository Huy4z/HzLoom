"""Tests for clean isolated venv installation, probe staging, and server lifecycle."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

from tools.release_acceptance import clean_env as clean_env_module
from tools.release_acceptance.clean_env import (
    create_clean_venv,
    ensure_clean_directory,
    install_clean_package,
    launch_api_server,
    run_probe,
    sanitized_env,
    stage_probe_script,
    stop_process_group,
    validate_artifacts_root,
    verify_import_provenance,
)
from tools.release_acceptance.errors import ReleaseAcceptanceError
from tools.release_acceptance.package_builder import ReleasePackageError

REPO_ROOT = Path(__file__).resolve().parents[1]
PROBE_SOURCE = REPO_ROOT / "tools" / "release_acceptance" / "staged_probe.py"

_STUB_API = (
    "import json, os, sys\n"
    "from http.server import BaseHTTPRequestHandler, HTTPServer\n"
    "class Handler(BaseHTTPRequestHandler):\n"
    "    def do_GET(self):\n"
    "        if self.path == '/api/health':\n"
    "            body = json.dumps({'status': 'ok'}).encode()\n"
    "            self.send_response(200)\n"
    "            self.send_header('content-type', 'application/json')\n"
    "            self.send_header('content-length', str(len(body)))\n"
    "            self.end_headers()\n"
    "            self.wfile.write(body)\n"
    "        else:\n"
    "            self.send_response(404)\n"
    "            self.end_headers()\n"
    "    def log_message(self, *args):\n"
    "        pass\n"
    "if __name__ == '__main__':\n"
    "    if os.environ.get('STUB_API_EXIT'):\n"
    "        sys.exit(int(os.environ['STUB_API_EXIT']))\n"
    "    HTTPServer(('127.0.0.1', int(os.environ['HZLOOM_API_PORT'])), Handler).serve_forever()\n"
)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture(scope="module")
def stub_wheel(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("stub-wheel-src")
    pyproject = (
        '[build-system]\nrequires = ["hatchling>=1.25"]\n'
        'build-backend = "hatchling.build"\n'
        '[project]\nname = "hzloom"\nversion = "0.1.0"\nrequires-python = ">=3.12"\n'
        '[project.scripts]\nhzloom = "hzloom.cli:main"\n'
        '[tool.hatch.build.targets.wheel]\npackages = ["src/hzloom"]\n'
    )
    _write(root / "pyproject.toml", pyproject)
    _write(root / "src" / "hzloom" / "__init__.py", '__version__ = "0.1.0"\n')
    _write(root / "src" / "hzloom" / "api.py", _STUB_API)
    _write(root / "src" / "hzloom" / "cli.py", "def main() -> int:\n    return 0\n")
    dist = root / "dist"
    subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(dist)],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    )
    return next(dist.glob("*.whl"))


def test_sanitized_env_removes_source_python_paths_and_dev_overrides() -> None:
    base = {
        "PATH": "/usr/bin",
        "PYTHONPATH": "/repo/src",
        "PYTHONHOME": "/repo/.venv",
        "VIRTUAL_ENV": "/repo/.venv",
        "HZLOOM_PROJECTS_DIR": "/repo/projects",
        "HZLOOM_API_PORT": "8000",
        "HZLOOM_BLENDER_BIN": "/opt/blender",
        "KEEP": "yes",
    }
    env = sanitized_env(base, extra={"HZLOOM_API_PORT": "1234"})

    assert "PYTHONPATH" not in env and "PYTHONHOME" not in env
    assert "VIRTUAL_ENV" not in env and "HZLOOM_PROJECTS_DIR" not in env
    assert env["HZLOOM_BLENDER_BIN"] == "/opt/blender"
    assert env["HZLOOM_API_PORT"] == "1234"
    assert env["PYTHONNOUSERSITE"] == "1" and env["KEEP"] == "yes"


def test_verify_import_provenance_rejects_source_tree_and_outside_venv(tmp_path: Path) -> None:
    venv = tmp_path / "venv"
    source_root = tmp_path / "repo" / "src"
    inside = venv / "lib" / "python3.14" / "site-packages" / "hzloom" / "__init__.py"
    source = source_root / "hzloom" / "__init__.py"
    outside = tmp_path / "elsewhere" / "hzloom" / "__init__.py"
    for path in (inside, source, outside):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")

    resolved = verify_import_provenance(inside, venv_dir=venv, forbidden_roots=[source_root])
    assert resolved == inside.resolve()
    with pytest.raises(ReleaseAcceptanceError, match="forbidden source-tree"):
        verify_import_provenance(source, venv_dir=venv, forbidden_roots=[source_root])
    with pytest.raises(ReleaseAcceptanceError, match="outside clean venv"):
        verify_import_provenance(outside, venv_dir=venv, forbidden_roots=[source_root])


def test_clean_venv_install_and_probe_import_from_venv_not_source_tree(
    tmp_path: Path, stub_wheel: Path
) -> None:
    artifacts = tmp_path / "artifacts"
    logs = artifacts / "logs"
    venv = create_clean_venv(
        stub_wheel,
        venv_dir=artifacts / "venv",
        artifacts_root=artifacts,
        logs_dir=logs,
        label="stub",
    )
    probe = stage_probe_script(PROBE_SOURCE, artifacts / "staging")
    result = run_probe(
        venv,
        probe,
        "verify-import",
        [],
        cwd=tmp_path,
        log_path=logs / "probe.log",
        output_path=artifacts / "probe.json",
    )

    payload = result["output"]
    assert payload["hzloom_version"] == "0.1.0"
    resolved = verify_import_provenance(
        payload["hzloom_file"], venv_dir=venv["venv_dir"], forbidden_roots=[REPO_ROOT / "src"]
    )
    assert resolved.is_relative_to(Path(venv["venv_dir"]).resolve())
    assert not any(Path(item).is_relative_to(REPO_ROOT) for item in payload["sys_path"])


def test_launch_api_server_health_and_clean_stop(tmp_path: Path, stub_wheel: Path) -> None:
    artifacts = tmp_path / "artifacts"
    venv = create_clean_venv(
        stub_wheel,
        venv_dir=artifacts / "venv",
        artifacts_root=artifacts,
        logs_dir=artifacts / "logs",
        label="stub",
    )
    release = tmp_path / "release"
    release.mkdir()
    server = launch_api_server(
        venv,
        release,
        projects_dir=tmp_path / "data" / "projects",
        config_dir=tmp_path / "data" / "config",
        log_path=artifacts / "logs" / "server.log",
        timeout_sec=15.0,
    )
    with urllib.request.urlopen(f"{server.base_url}/api/health", timeout=2.0) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    assert body["status"] == "ok"
    stopped = server.stop(grace_sec=5.0)
    assert stopped["returncode"] in (0, -15)
    assert server.process.poll() is not None
    assert Path(stopped["log"]).is_file()


def test_launch_api_server_fails_closed_when_process_exits(
    tmp_path: Path, stub_wheel: Path
) -> None:
    artifacts = tmp_path / "artifacts"
    venv = create_clean_venv(
        stub_wheel,
        venv_dir=artifacts / "venv",
        artifacts_root=artifacts,
        logs_dir=artifacts / "logs",
        label="stub",
    )
    release = tmp_path / "release"
    release.mkdir()
    log_path = artifacts / "logs" / "server-exit.log"
    with pytest.raises(ReleaseAcceptanceError, match="API server exited"):
        launch_api_server(
            venv,
            release,
            projects_dir=tmp_path / "data" / "projects",
            config_dir=tmp_path / "data" / "config",
            log_path=log_path,
            timeout_sec=5.0,
            extra_env={"STUB_API_EXIT": "3"},
        )
    assert log_path.is_file()


def test_stop_process_group_escalates_to_sigkill_and_ensure_clean_directory_guards(
    tmp_path: Path,
) -> None:
    child = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)",
        ],
        start_new_session=True,
    )
    started = time.monotonic()
    code = stop_process_group(child, grace_sec=0.2)
    assert time.monotonic() - started < 4.0
    assert child.poll() == code

    root = tmp_path / "root"
    target = root / "child"
    ensure_clean_directory(target, root)
    assert target.is_dir()
    with pytest.raises(ReleaseAcceptanceError, match="outside root"):
        ensure_clean_directory(tmp_path / "other", root)
    stage = stage_probe_script(PROBE_SOURCE, tmp_path / "staging")
    assert stage.parent == (tmp_path / "staging").resolve()
    assert os.access(stage, os.R_OK)


def test_ensure_clean_directory_rejects_repo_root_sources_and_ancestors(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "src" / "hzloom").mkdir(parents=True)
    marker = repo / "pyproject.toml"
    marker.write_text("[project]\n", encoding="utf-8")

    with pytest.raises(ReleaseAcceptanceError, match="protected repository path"):
        ensure_clean_directory(repo, repo.parent, repo_root=repo)
    with pytest.raises(ReleaseAcceptanceError, match="protected repository path"):
        ensure_clean_directory(repo / "src", repo, repo_root=repo)
    with pytest.raises(ReleaseAcceptanceError, match="protected repository path"):
        ensure_clean_directory(repo / "src" / "hzloom", repo, repo_root=repo)
    assert marker.is_file() and (repo / "src" / "hzloom").is_dir()

    with pytest.raises(ReleaseAcceptanceError, match="unsafe artifacts"):
        validate_artifacts_root(repo, repo)
    with pytest.raises(ReleaseAcceptanceError, match="unsafe artifacts"):
        validate_artifacts_root(repo / "tools", repo)
    with pytest.raises(ReleaseAcceptanceError, match="must live under"):
        validate_artifacts_root(repo / "artifacts", repo)
    safe_root = validate_artifacts_root(repo / ".scratch" / "acceptance", repo)
    target = repo / ".scratch" / "acceptance" / "logs"
    target.mkdir(parents=True)
    (target / "old.log").write_text("stale", encoding="utf-8")
    ensure_clean_directory(target, safe_root, repo_root=repo)
    assert target.is_dir() and not (target / "old.log").exists()


def test_install_clean_package_rejects_wheel_path_escape_before_venv_creation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = tmp_path / "package"
    package.mkdir()
    (tmp_path / "evil.whl").write_bytes(b"wheel")
    manifest = {"wheel": {"relpath": "../evil.whl"}}
    monkeypatch.setattr(clean_env_module, "validate_release_package", lambda _root: manifest)
    calls: list[bool] = []

    def _fake_create(*args: object, **kwargs: object) -> dict[str, object]:
        calls.append(True)
        return {"venv": {}}

    monkeypatch.setattr(clean_env_module, "create_clean_venv", _fake_create)
    with pytest.raises(ReleasePackageError, match="Unsafe manifest path"):
        install_clean_package(
            package,
            artifacts_root=tmp_path / "artifacts",
            logs_dir=tmp_path / "logs",
            label="escape",
        )
    assert calls == []
