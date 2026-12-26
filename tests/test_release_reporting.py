"""Tests for structured check recording and report writing in release acceptance."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools.release_acceptance.errors import ReleaseAcceptanceError
from tools.release_acceptance.reporting import (
    CheckRecorder,
    artifact_entry,
    relativize_paths,
    write_json_report,
    write_markdown_summary,
)


def test_check_recorder_records_passed_check_metrics_and_artifacts() -> None:
    recorder = CheckRecorder("acceptance")

    entry = recorder.run(
        "sample_check",
        lambda: {"metrics": {"value": 42}, "artifacts": ["log.txt"]},
    )

    assert entry["name"] == "sample_check" and entry["status"] == "passed"
    assert entry["metrics"] == {"value": 42}
    assert entry["artifacts"] == ["log.txt"]
    assert recorder.summary() == {"total": 1, "passed": 1, "failed": 0}


def test_check_recorder_records_failure_then_raises_fail_closed() -> None:
    recorder = CheckRecorder("rollback")

    def _boom() -> dict[str, object]:
        raise ValueError("preserved edit missing")

    with pytest.raises(ReleaseAcceptanceError, match="rollback check failed"):
        recorder.run("verify_edits", _boom)
    assert recorder.summary() == {"total": 1, "passed": 0, "failed": 1}
    assert recorder.checks[0]["status"] == "failed"
    assert "preserved edit missing" in recorder.checks[0]["error"]


def test_artifact_entry_hashes_existing_file_and_marks_missing_artifact(tmp_path: Path) -> None:
    path = tmp_path / "metric.json"
    path.write_text('{"ok": true}\n', encoding="utf-8")
    entry = artifact_entry(path, repo_root=tmp_path)
    assert entry["path"] == "metric.json"
    assert entry["size_bytes"] > 0 and len(entry["sha256"]) == 64
    missing = artifact_entry(tmp_path / "absent.bin", repo_root=tmp_path)
    assert missing["path"] == "absent.bin" and missing["exists"] is False


def test_write_json_and_markdown_reports_render_status_and_checks(tmp_path: Path) -> None:
    report = {
        "status": "passed",
        "release": {"new": {"revision": {"sha": "abc123"}}},
        "acceptance": {
            "checks": [
                {"name": "legacy_read", "status": "passed", "duration_sec": 0.2, "metrics": {}}
            ],
            "summary": {"total": 1, "passed": 1, "failed": 0},
        },
        "rollback_drill": {"verdict": "passed", "checks": []},
    }
    json_path = write_json_report(tmp_path / "report.json", report)
    md_path = write_markdown_summary(tmp_path / "report.md", report)
    assert json.loads(json_path.read_text())["status"] == "passed"
    markdown = md_path.read_text(encoding="utf-8")
    assert "Status: **passed**" in markdown and "legacy_read" in markdown
    assert "abc123" in markdown and "Rollback drill" in markdown


def test_relativize_paths_rewrites_nested_repo_paths_only(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    inside = repo / ".scratch" / "logs" / "new.log"
    value = {
        "log": str(inside),
        "nested": [{"path": str(inside)}],
        "external": "/tmp/keep-absolute.log",
        "number": 3,
    }
    result = relativize_paths(value, repo)
    assert result["log"] == ".scratch/logs/new.log"
    assert result["nested"][0]["path"] == ".scratch/logs/new.log"
    assert result["external"] == "/tmp/keep-absolute.log"
    assert result["number"] == 3
