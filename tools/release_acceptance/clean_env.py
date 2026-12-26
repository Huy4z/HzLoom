"""Clean isolated venv creation, probe running, and API server launch/stop helpers."""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any

from tools.release_acceptance.errors import ReleaseAcceptanceError
from tools.release_acceptance.package_builder import (
    resolve_package_path,
    validate_release_package,
)

_SCRUBBED_ENV = (
    "PYTHONPATH",
    "PYTHONHOME",
    "PYTHONSTARTUP",
    "VIRTUAL_ENV",
    "HZLOOM_PROJECTS_DIR",
    "HZLOOM_CONFIG_DIR",
    "HZLOOM_API_HOST",
    "HZLOOM_API_PORT",
    "HZLOOM_DEV_DATA_DIR",
    "HZLOOM_DEV_API_TARGET",
    "HZLOOM_GPU_IDLE",
    "HZLOOM_CHECK_BASE",
    "HZLOOM_CHECK_ROOT",
    "HZLOOM_CHECK_TREE",
)

_PROTECTED_REPO_DIRS = frozenset(
    {".git", ".github", "src", "tests", "tools", "web", "templates", "docs", "scripts"}
)
_ARTIFACTS_SUBDIR = ".scratch"


def sanitized_env(
    base_env: Mapping[str, str] | None = None,
    extra: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Return an environment free of source-tree Python paths and dev overrides."""
    env = dict(os.environ if base_env is None else base_env)
    for key in _SCRUBBED_ENV:
        env.pop(key, None)
    env["PYTHONNOUSERSITE"] = "1"
    if extra is not None:
        env.update({str(key): str(value) for key, value in extra.items()})
    return env


def venv_env(
    venv: Mapping[str, Any],
    extra: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Return a subprocess environment rooted in a clean venv."""
    venv_dir = Path(str(venv["venv_dir"])).resolve()
    env = sanitized_env(extra=extra)
    env["VIRTUAL_ENV"] = str(venv_dir)
    bin_dir = str(venv_dir / "bin")
    existing_path = env.get("PATH", "")
    env["PATH"] = f"{bin_dir}{os.pathsep}{existing_path}" if existing_path else bin_dir
    return env


def find_free_port() -> int:
    """Reserve and return a free localhost TCP port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def is_protected_repo_path(path: Path, repo_root: Path) -> bool:
    """Return True when path is the repo root, an ancestor, or a source directory."""
    resolved = Path(path).resolve()
    repo = Path(repo_root).resolve()
    if resolved == repo or repo.is_relative_to(resolved):
        return True
    if not resolved.is_relative_to(repo):
        return False
    relative = resolved.relative_to(repo)
    return bool(relative.parts) and relative.parts[0] in _PROTECTED_REPO_DIRS


def is_broad_system_path(path: Path) -> bool:
    """Reject filesystem root, its direct children, and home/ancestors of home."""
    resolved = Path(path).resolve()
    anchor = Path(resolved.anchor)
    if resolved == anchor or resolved.parent == anchor:
        return True
    home = Path.home().resolve()
    return resolved == home or home.is_relative_to(resolved)


def validate_artifacts_root(path: Path, repo_root: Path) -> Path:
    """Fail closed unless path is a dedicated artifacts directory safe to manage."""
    resolved = Path(path).resolve()
    repo = Path(repo_root).resolve()
    if is_protected_repo_path(resolved, repo):
        raise ReleaseAcceptanceError(f"Refusing unsafe artifacts directory: {path}")
    if is_broad_system_path(resolved):
        raise ReleaseAcceptanceError(f"Refusing broad system path as artifacts directory: {path}")
    if resolved.is_relative_to(repo):
        relative = resolved.relative_to(repo)
        if not relative.parts or relative.parts[0] != _ARTIFACTS_SUBDIR:
            raise ReleaseAcceptanceError(
                "Artifacts directory inside repository must live under "
                f"{_ARTIFACTS_SUBDIR}/: {path}"
            )
    return resolved


def ensure_clean_directory(
    path: Path, allowed_root: Path, *, repo_root: Path | None = None
) -> None:
    """Remove and recreate a known staging directory only when safely under allowed_root."""
    raw = Path(path)
    if raw.is_symlink():
        raise ReleaseAcceptanceError(f"Refusing to clean symlink directory: {path}")
    resolved_root = allowed_root.resolve()
    resolved = raw.resolve()
    if resolved == resolved_root or not resolved.is_relative_to(resolved_root):
        raise ReleaseAcceptanceError(f"Refusing to clean directory outside root: {path}")
    if repo_root is not None and is_protected_repo_path(resolved, repo_root):
        raise ReleaseAcceptanceError(f"Refusing to clean protected repository path: {path}")
    if resolved.exists() and not resolved.is_dir():
        raise ReleaseAcceptanceError(f"Refusing to clean non-directory: {path}")
    if resolved.exists():
        shutil.rmtree(resolved)
    resolved.mkdir(parents=True, exist_ok=True)


def run_logged(
    command: list[str],
    *,
    cwd: Path,
    env: Mapping[str, str] | None = None,
    log_path: Path,
    timeout: float | None = None,
    check: bool = True,
) -> dict[str, Any]:
    """Run a command with captured output, full log file, and optional fail-closed check."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    started = datetime.now(UTC)
    proc = subprocess.run(
        command,
        cwd=cwd,
        env=dict(env) if env is not None else None,
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )
    duration = round((datetime.now(UTC) - started).total_seconds(), 3)
    log_path.write_text(
        f"$ {' '.join(command)}\ncwd: {cwd}\nreturncode: {proc.returncode}\n"
        f"--- stdout ---\n{proc.stdout}\n--- stderr ---\n{proc.stderr}\n",
        encoding="utf-8",
    )
    result = {
        "command": command,
        "cwd": str(cwd),
        "returncode": proc.returncode,
        "duration_sec": duration,
        "log": str(log_path),
        "stdout": proc.stdout,
        "stderr": proc.stderr,
    }
    if check and proc.returncode != 0:
        tail = (proc.stderr or proc.stdout)[-800:]
        raise ReleaseAcceptanceError(
            f"Command failed ({proc.returncode}): {' '.join(command)}; log: {log_path}\n{tail}"
        )
    return result


def verify_import_provenance(
    hzloom_file: str | Path,
    *,
    venv_dir: str | Path,
    forbidden_roots: list[Path],
) -> Path:
    """Ensure imported hzloom lives in the clean venv and outside the source tree."""
    resolved = Path(hzloom_file).resolve()
    venv_root = Path(venv_dir).resolve()
    for root in forbidden_roots:
        forbidden = root.resolve()
        if resolved == forbidden or resolved.is_relative_to(forbidden):
            raise ReleaseAcceptanceError(
                f"hzloom imported from forbidden source-tree path: {resolved} under {forbidden}"
            )
    if not resolved.is_relative_to(venv_root):
        raise ReleaseAcceptanceError(
            f"hzloom imported outside clean venv: {resolved} not under {venv_root}"
        )
    return resolved


def create_clean_venv(
    wheel_path: str | Path,
    *,
    venv_dir: str | Path,
    artifacts_root: str | Path,
    logs_dir: str | Path,
    label: str,
    python: str = "python3.14",
) -> dict[str, Any]:
    """Create a fresh venv and install the release wheel (never editable/source)."""
    root = Path(artifacts_root).resolve()
    target = Path(venv_dir).resolve()
    ensure_clean_directory(target, root)
    logs = Path(logs_dir)
    logs.mkdir(parents=True, exist_ok=True)
    uv_venv = run_logged(
        ["uv", "venv", "--python", python, str(target)],
        cwd=target.parent,
        log_path=logs / f"{label}-uv-venv.log",
        timeout=120,
    )
    venv_python = target / "bin" / "python"
    hzloom_bin = target / "bin" / "hzloom"
    install = run_logged(
        ["uv", "pip", "install", "--python", str(venv_python), str(wheel_path)],
        cwd=target.parent,
        log_path=logs / f"{label}-uv-pip-install.log",
        timeout=300,
    )
    if not venv_python.is_file() or not hzloom_bin.is_file():
        raise ReleaseAcceptanceError(f"Clean venv install incomplete under {target}")
    return {
        "venv_dir": str(target.resolve()),
        "python": str(venv_python.absolute()),
        "hzloom_bin": str(hzloom_bin.absolute()),
        "logs": {"create": uv_venv["log"], "install": install["log"]},
        "wheel_path": str(Path(wheel_path).resolve()),
    }


def install_clean_package(
    package_dir: str | Path,
    *,
    artifacts_root: str | Path,
    logs_dir: str | Path,
    label: str,
    venv_dir: str | Path | None = None,
    python: str = "python3.14",
) -> dict[str, Any]:
    """Validate a release package and install its wheel into a clean isolated venv."""
    manifest = validate_release_package(package_dir)
    root = Path(package_dir).resolve()
    wheel_path = resolve_package_path(root, manifest["wheel"]["relpath"])
    if not wheel_path.is_file():
        raise ReleaseAcceptanceError(
            f"Release package wheel missing after validation: {wheel_path}"
        )
    target = Path(venv_dir) if venv_dir is not None else Path(artifacts_root) / "clean-env" / label
    venv = create_clean_venv(
        wheel_path,
        venv_dir=target,
        artifacts_root=artifacts_root,
        logs_dir=logs_dir,
        label=label,
        python=python,
    )
    return {"manifest": manifest, "venv": venv, "package_dir": str(root)}


def stage_probe_script(source: str | Path, staging_dir: str | Path) -> Path:
    """Copy the probe script outside the source tree so sys.path[0] is staging only."""
    target_dir = Path(staging_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / "staged_probe.py"
    shutil.copy2(Path(source), target)
    return target.resolve()


def run_probe(
    venv: Mapping[str, Any],
    probe_script: str | Path,
    command: str,
    arguments: list[str],
    *,
    cwd: str | Path,
    log_path: str | Path,
    output_path: str | Path,
    extra_env: Mapping[str, str] | None = None,
    timeout: float = 300.0,
) -> dict[str, Any]:
    """Execute a staged probe command inside the clean venv and parse its JSON output."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.unlink(missing_ok=True)
    env = venv_env(venv, extra=extra_env)
    command_line = [
        str(venv["python"]),
        str(Path(probe_script).resolve()),
        command,
        *arguments,
        "--output",
        str(out),
    ]
    run = run_logged(
        command_line,
        cwd=Path(cwd),
        env=env,
        log_path=Path(log_path),
        timeout=timeout,
        check=False,
    )
    if run["returncode"] != 0 or not out.is_file():
        tail = (run["stderr"] or run["stdout"])[-800:]
        raise ReleaseAcceptanceError(
            f"Clean-venv probe {command!r} failed ({run['returncode']}); log: {log_path}\n{tail}"
        )
    return {
        "output": json.loads(out.read_text(encoding="utf-8")),
        "output_path": str(out),
        "log": str(log_path),
        "duration_sec": run["duration_sec"],
    }


def stop_process_group(process: subprocess.Popen[Any], *, grace_sec: float = 10.0) -> int:
    """Stop only our spawned process group (SIGTERM -> grace -> SIGKILL) and wait."""
    if process.poll() is not None:
        return int(process.returncode)
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        return int(process.wait(timeout=grace_sec))
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    return int(process.wait())


@dataclass
class ServerHandle:
    """Handle for a clean-env API server subprocess and its log."""

    base_url: str
    port: int
    process: subprocess.Popen[bytes]
    log_path: Path
    _log_handle: IO[bytes]

    def stop(self, *, grace_sec: float = 10.0) -> dict[str, Any]:
        """Stop the server process group and close its log handle."""
        code = stop_process_group(self.process, grace_sec=grace_sec)
        self._log_handle.close()
        return {"returncode": code, "log": str(self.log_path)}

    def log_text(self) -> str:
        """Read the captured server log."""
        if self.log_path.is_file():
            return self.log_path.read_text(encoding="utf-8", errors="replace")
        return ""


def _health_ok(base_url: str) -> bool:
    try:
        with urllib.request.urlopen(f"{base_url}/api/health", timeout=1.0) as response:
            return response.status == 200
    except (OSError, urllib.error.URLError):
        return False


def _wait_for_server(
    process: subprocess.Popen[bytes],
    base_url: str,
    log_path: Path,
    timeout_sec: float,
) -> None:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        if process.poll() is not None:
            text = (
                log_path.read_text(encoding="utf-8", errors="replace") if log_path.is_file() else ""
            )
            raise ReleaseAcceptanceError(
                f"API server exited before ready ({process.returncode}); log: {log_path}\n"
                f"{text[-800:]}"
            )
        if _health_ok(base_url):
            return
        time.sleep(0.1)
    raise ReleaseAcceptanceError(f"API server not ready within {timeout_sec}s; log: {log_path}")


def launch_api_server(
    venv: Mapping[str, Any],
    release_dir: str | Path,
    *,
    projects_dir: str | Path,
    config_dir: str | Path,
    log_path: str | Path,
    timeout_sec: float = 30.0,
    extra_env: Mapping[str, str] | None = None,
) -> ServerHandle:
    """Launch `python -m hzloom.api` from the clean venv with isolated data dirs."""
    projects = Path(projects_dir)
    config = Path(config_dir)
    projects.mkdir(parents=True, exist_ok=True)
    config.mkdir(parents=True, exist_ok=True)
    port = find_free_port()
    log_file = Path(log_path)
    log_file.parent.mkdir(parents=True, exist_ok=True)
    extra = {
        "HZLOOM_PROJECTS_DIR": str(projects),
        "HZLOOM_CONFIG_DIR": str(config),
        "HZLOOM_API_HOST": "127.0.0.1",
        "HZLOOM_API_PORT": str(port),
    }
    if extra_env is not None:
        extra.update(extra_env)
    env = venv_env(venv, extra=extra)
    handle = log_file.open("ab")
    process = subprocess.Popen(
        [str(venv["python"]), "-m", "hzloom.api"],
        cwd=Path(release_dir),
        env=env,
        stdout=handle,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    base_url = f"http://127.0.0.1:{port}"
    try:
        _wait_for_server(process, base_url, log_file, timeout_sec)
    except Exception:
        stop_process_group(process, grace_sec=2.0)
        handle.close()
        raise
    return ServerHandle(
        base_url=base_url, port=port, process=process, log_path=log_file, _log_handle=handle
    )
