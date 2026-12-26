"""CLI and rollback HTTP protocol integration tests for the release acceptance harness."""

from __future__ import annotations

import copy
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from test_release_package_builder import _init_repo

from tools.release_acceptance import cli
from tools.release_acceptance.errors import ReleaseAcceptanceError
from tools.release_acceptance.rollback_drill import (
    _old_release_save_preserves_edits,
    _read_old_release_and_verify,
    apply_user_edits,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "legacy" / "cases"


def test_cli_build_package_and_validate_package_subcommands(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    package = tmp_path / "package"
    archive = tmp_path / "archives" / "package.tar.gz"
    logs = tmp_path / "logs"

    assert (
        cli.main(
            [
                "build-package",
                "--repo-root",
                str(repo),
                "--revision",
                "HEAD",
                "--output-dir",
                str(package),
                "--logs-dir",
                str(logs),
                "--archive-path",
                str(archive),
                "--label",
                "cli",
                "--skip-frontend-tests",
            ]
        )
        == 0
    )
    assert archive.is_file()
    assert cli.main(["validate-package", "--package-dir", str(package)]) == 0
    (package / "unexpected.bin").write_bytes(b"x")
    assert cli.main(["validate-package", "--package-dir", str(package)]) == 1
    assert "validate-package failed" in capsys.readouterr().err


def test_cli_run_fails_closed_and_writes_failed_report(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    artifacts = repo / ".scratch" / "acceptance"

    code = cli.main(
        [
            "run",
            "--repo-root",
            str(repo),
            "--new-revision",
            "deadbeefdeadbeef",
            "--previous-revision",
            "0aef9fe",
            "--artifacts-dir",
            str(artifacts),
            "--skip-gpu",
        ]
    )

    assert code == 1
    report = json.loads((artifacts / "reports" / "report.json").read_text(encoding="utf-8"))
    assert report["status"] == "failed"
    assert report["error"]


class _State:
    projects: dict[str, dict[str, Any]] = {}
    notes: dict[str, str] = {}


def _deep_merge(current: dict[str, Any], updates: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(current)
    for key, value in updates.items():
        if key == "expected_edit_version":
            continue
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


class _RollbackHandler(BaseHTTPRequestHandler):
    def _send_json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/api/health":
            self._send_json(200, {"status": "ok"})
        elif path == "/api/projects":
            items = [{"project_id": pid, "name": p["name"]} for pid, p in _State.projects.items()]
            self._send_json(200, {"items": items, "total": len(items)})
        elif path.endswith("/notes"):
            pid = path.split("/")[3]
            self._send_json(200, {"content": _State.notes.get(pid, ""), "notes_version": 1})
        elif path.endswith("/files/audio"):
            body = b"RIFF-legacy-audio"
            self.send_response(200)
            self.send_header("content-type", "audio/wav")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif path.endswith("/audio-features"):
            self._send_json(200, {"num_frames": 30})
        elif path.endswith("/escape-hatch"):
            self._send_json(200, {"is_custom_edited": True, "use_custom_scene_for_render": True})
        elif path.startswith("/api/projects/"):
            pid = path.split("/")[3]
            self._send_json(200, _State.projects[pid])
        else:
            self._send_json(404, {"detail": "unknown"})

    def do_PATCH(self) -> None:
        length = int(self.headers.get("content-length", "0"))
        payload = json.loads(self.rfile.read(length).decode("utf-8"))
        pid = self.path.split("/")[3]
        project = _State.projects[pid]
        expected = payload.get("expected_edit_version")
        if expected is not None and project.get("edit_version") != expected:
            self._send_json(409, {"code": "project_edit_conflict"})
            return
        _State.projects[pid] = _deep_merge(project, payload)
        _State.projects[pid]["edit_version"] = int(project.get("edit_version", 1)) + 1
        self._send_json(200, _State.projects[pid])

    def do_PUT(self) -> None:
        length = int(self.headers.get("content-length", "0"))
        payload = json.loads(self.rfile.read(length).decode("utf-8"))
        pid = self.path.split("/")[3]
        _State.notes[pid] = str(payload.get("content", ""))
        self._send_json(200, {"content": _State.notes[pid], "notes_version": 2})

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture()
def rollback_server() -> Iterator[str]:
    _State.projects = {
        pid: json.loads((FIXTURES / pid / "project.json").read_text(encoding="utf-8"))
        for pid in ("legacy-analyzed", "legacy-draft-minimal", "legacy-archived")
    }
    for project in _State.projects.values():
        project.setdefault("edit_version", 1)
        project.setdefault("notes_version", 1)
        project.setdefault("archived", False)
    _State.notes = {pid: "" for pid in _State.projects}
    server = ThreadingHTTPServer(("127.0.0.1", 0), _RollbackHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_rollback_apply_edits_readback_old_save_and_lost_edit_fail_closed(
    rollback_server: str,
) -> None:
    project_ids = ["legacy-analyzed", "legacy-draft-minimal", "legacy-archived"]
    edits = apply_user_edits(rollback_server, project_ids)
    readback = _read_old_release_and_verify(rollback_server, edits["expected"])
    assert readback["manual_scene_protected"] is True
    assert readback["projects_read"]["legacy-analyzed"]["name"] == "Rollback Edited Analyzed"
    old_save = _old_release_save_preserves_edits(rollback_server, edits["expected"])
    assert old_save["preserved_after_old_save"] is True
    assert _State.projects["legacy-analyzed"]["name"] == "Rollback Previous Save"

    _State.projects["legacy-draft-minimal"]["name"] = "Lost Edit"
    with pytest.raises(ReleaseAcceptanceError, match="rollback edits not preserved"):
        _read_old_release_and_verify(rollback_server, edits["expected"])
