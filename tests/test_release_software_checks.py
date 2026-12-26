"""Tests for software-check wiring and fail-closed frontend test evidence."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, cast

import pytest

from tools.release_acceptance import software_checks
from tools.release_acceptance.errors import ReleaseAcceptanceError
from tools.release_acceptance.reporting import CheckRecorder
from tools.release_acceptance.workspace import ReleaseWorkspace


def test_require_frontend_checks_passed_fails_closed_when_skipped() -> None:
    software_checks.require_frontend_checks_passed({"ran": True, "passed": True})
    for invalid in ({}, {"ran": False}, {"ran": True, "passed": False}):
        with pytest.raises(ReleaseAcceptanceError, match="must run and pass"):
            software_checks.require_frontend_checks_passed(invalid)


def _check_stub(name: str) -> Callable[[ReleaseWorkspace], dict[str, Any]]:
    def _check(_ws: ReleaseWorkspace) -> dict[str, Any]:
        return {"metrics": {"check": name}, "artifacts": []}

    return _check


def test_run_software_checks_includes_quality_gate_and_frozen_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorder = CheckRecorder("acceptance")
    wired = [
        "repo_quality_gate",
        "clean_import_and_launch",
        "frozen_legacy_http_contract",
        "frontend_dist_launch",
        "legacy_project_read_write",
        "draft_recovery",
        "reference_media_compat",
    ]
    function_names = [
        "check_repo_quality_gate",
        "check_clean_import_and_server",
        "check_frozen_openapi_contract",
        "check_frontend_dist_launch",
        "check_legacy_project_read_write",
        "check_draft_recovery_conflicts",
        "check_reference_media_compat",
    ]
    for function_name in function_names:
        monkeypatch.setattr(software_checks, function_name, _check_stub(function_name))
    software_checks.run_software_checks(cast(ReleaseWorkspace, object()), recorder)
    assert [item["name"] for item in recorder.checks] == wired
    assert all(item["status"] == "passed" for item in recorder.checks)
    assert recorder.checks[0]["metrics"] == {"check": "check_repo_quality_gate"}
    assert recorder.checks[2]["metrics"] == {"check": "check_frozen_openapi_contract"}
    assert isinstance(recorder.checks[0]["artifacts"], list)
    assert isinstance(recorder.checks[0]["duration_sec"], float)
