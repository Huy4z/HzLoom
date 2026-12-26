"""Fail-closed repository software quality gate checks run during release acceptance."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from tools.release_acceptance.clean_env import run_logged, sanitized_env
from tools.release_acceptance.errors import ReleaseAcceptanceError
from tools.release_acceptance.workspace import ReleaseWorkspace

QUALITY_GATE_COMMANDS: tuple[tuple[str, list[str]], ...] = (
    ("ruff", ["uv", "run", "--locked", "ruff", "check", "src", "tests", "tools"]),
    ("quality_budget", ["uv", "run", "--locked", "python", "tools/development/quality.py"]),
    ("mypy", ["uv", "run", "--locked", "mypy"]),
    ("backend_pytest", ["uv", "run", "--locked", "python", "-m", "pytest", "-m", "not gpu"]),
)

CommandRunner = Callable[..., dict[str, Any]]


def run_quality_commands(
    ws: ReleaseWorkspace,
    *,
    runner: CommandRunner = run_logged,
    commands: tuple[tuple[str, list[str]], ...] = QUALITY_GATE_COMMANDS,
) -> dict[str, Any]:
    """Execute every repository quality command, capturing logs and failing closed."""
    results: list[dict[str, Any]] = []
    artifacts: list[str] = []
    for name, command in commands:
        log_path = ws.logs_dir / f"quality-{name}.log"
        run = runner(
            command,
            cwd=ws.repo_root,
            env=sanitized_env(),
            log_path=log_path,
            timeout=900,
            check=False,
        )
        result = {
            "name": name,
            "command": command,
            "returncode": run["returncode"],
            "duration_sec": run.get("duration_sec"),
            "log": str(log_path),
        }
        results.append(result)
        artifacts.append(str(log_path))
        if run["returncode"] != 0:
            tail = (run.get("stderr") or run.get("stdout") or "")[-800:]
            raise ReleaseAcceptanceError(
                f"Repository quality gate {name} failed ({run['returncode']}); "
                f"log: {log_path}\n{tail}"
            )
    return {"metrics": {"commands": results}, "artifacts": artifacts}


def check_repo_quality_gate(
    ws: ReleaseWorkspace, *, runner: CommandRunner = run_logged
) -> dict[str, Any]:
    """Run ruff, quality budgets, mypy, and non-GPU backend pytest on the repo checkout."""
    return run_quality_commands(ws, runner=runner)
