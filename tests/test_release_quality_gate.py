"""Tests for the fail-closed repository software quality gate in release acceptance."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import pytest

from tools.release_acceptance.errors import ReleaseAcceptanceError
from tools.release_acceptance.repo_quality_checks import (
    QUALITY_GATE_COMMANDS,
    check_repo_quality_gate,
)
from tools.release_acceptance.workspace import ReleaseWorkspace


@dataclass
class _Workspace:
    repo_root: Path
    logs_dir: Path


def _runner(
    returncodes: Mapping[str, int], calls: list[dict[str, Any]]
) -> Callable[..., dict[str, Any]]:
    def _run(
        command: list[str],
        *,
        cwd: Path,
        env: Mapping[str, str] | None = None,
        log_path: Path,
        timeout: float | None = None,
        check: bool = True,
    ) -> dict[str, Any]:
        calls.append(
            {"command": command, "cwd": cwd, "log_path": log_path, "env": env, "check": check}
        )
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text("log line\n", encoding="utf-8")
        key = next(
            (name for name, expected in QUALITY_GATE_COMMANDS if expected == command), command[0]
        )
        code = returncodes.get(key, 0)
        return {
            "returncode": code,
            "duration_sec": 1.25,
            "stdout": "stdout text",
            "stderr": "boom failure" if code else "",
        }

    return _run


def _workspace(tmp_path: Path) -> ReleaseWorkspace:
    fake = _Workspace(repo_root=tmp_path / "repo", logs_dir=tmp_path / "logs")
    return cast(ReleaseWorkspace, fake)


def test_repo_quality_gate_runs_all_required_commands_with_logs(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    calls: list[dict[str, Any]] = []
    result = check_repo_quality_gate(ws, runner=_runner({}, calls))

    assert [name for name, _ in QUALITY_GATE_COMMANDS] == [
        "ruff",
        "quality_budget",
        "mypy",
        "backend_pytest",
    ]
    assert [item["command"] for item in calls] == [
        [*command] for _, command in QUALITY_GATE_COMMANDS
    ]
    assert all(item["cwd"] == ws.repo_root and item["check"] is False for item in calls)
    assert all("PYTHONPATH" not in (item["env"] or {}) for item in calls)
    metrics = result["metrics"]["commands"]
    assert [item["name"] for item in metrics] == [
        "ruff",
        "quality_budget",
        "mypy",
        "backend_pytest",
    ]
    assert all(item["returncode"] == 0 for item in metrics)
    assert len(result["artifacts"]) == len(QUALITY_GATE_COMMANDS)
    assert all(path.endswith(".log") for path in result["artifacts"])


def test_repo_quality_gate_fails_closed_on_any_failing_command(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    calls: list[dict[str, Any]] = []
    with pytest.raises(ReleaseAcceptanceError, match="quality gate mypy failed"):
        check_repo_quality_gate(ws, runner=_runner({"mypy": 1}, calls))
    assert len(calls) == 3
    assert (tmp_path / "logs" / "quality-mypy.log").is_file()
