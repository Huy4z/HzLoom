"""CLI and rollback HTTP protocol integration tests for the release acceptance harness."""

from __future__ import annotations

import argparse
import copy
import json
import subprocess
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from test_release_package_builder import _init_repo

from tools.release_acceptance import cli
from tools.release_acceptance.errors import ReleaseAcceptanceError
from tools.release_acceptance.package_builder import (
    archive_release_package,
    build_release_package,
)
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
            "b11b9bb",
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
    notes_versions: dict[str, int] = {}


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
            self._send_json(
                200,
                {
                    "content": _State.notes.get(pid, ""),
                    "notes_version": _State.notes_versions.get(pid, 1),
                },
            )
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
        current = _State.notes_versions.get(pid, 1)
        expected = payload.get("expected_notes_version")
        if expected is not None and expected != current:
            self._send_json(409, {"code": "notes_edit_conflict"})
            return
        _State.notes[pid] = str(payload.get("content", ""))
        _State.notes_versions[pid] = current + 1
        self._send_json(
            200, {"content": _State.notes[pid], "notes_version": _State.notes_versions[pid]}
        )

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
    _State.notes_versions = {
        pid: int(project["notes_version"]) for pid, project in _State.projects.items()
    }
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
    assert old_save["edit_version_after"] == old_save["edit_version_before"] + 1
    assert old_save["notes_version_after"] == old_save["notes_version_before"] + 1
    assert _State.projects["legacy-analyzed"]["name"] == "Rollback Previous Save"

    _State.projects["legacy-draft-minimal"]["name"] = "Lost Edit"
    with pytest.raises(ReleaseAcceptanceError, match="rollback edits not preserved"):
        _read_old_release_and_verify(rollback_server, edits["expected"])


def test_rollback_verification_preserves_and_rejects_version_resets(
    rollback_server: str,
) -> None:
    project_ids = ["legacy-analyzed", "legacy-draft-minimal", "legacy-archived"]
    edits = apply_user_edits(rollback_server, project_ids)
    readback = _read_old_release_and_verify(rollback_server, edits["expected"])
    for pid in project_ids:
        assert readback["projects_read"][pid]["edit_version"] == edits["versions"][pid]
        assert readback["projects_read"][pid]["notes_version"] == edits["notes_versions"][pid]

    original_edit = _State.projects["legacy-analyzed"]["edit_version"]
    _State.projects["legacy-analyzed"]["edit_version"] = 1
    with pytest.raises(ReleaseAcceptanceError, match="edit_version not preserved"):
        _read_old_release_and_verify(rollback_server, edits["expected"])
    _State.projects["legacy-analyzed"]["edit_version"] = original_edit

    original_notes = _State.notes_versions["legacy-analyzed"]
    _State.notes_versions["legacy-analyzed"] = 1
    with pytest.raises(ReleaseAcceptanceError, match="notes_version not preserved"):
        _read_old_release_and_verify(rollback_server, edits["expected"])
    _State.notes_versions["legacy-analyzed"] = original_notes


def test_parser_defaults_and_fail_closed_flags() -> None:
    parser = cli.build_parser()
    args = parser.parse_args(["run"])
    assert args.previous_revision == "b11b9bb"
    assert args.report_markdown is None and args.report_json is None
    assert args.skip_gpu is False
    for argv in (
        ["run", "--skip-frontend-tests"],
        ["build-package", "--output-dir", "x", "--skip-frontend-tests"],
    ):
        with pytest.raises(SystemExit):
            parser.parse_args(argv)


def test_cli_rejects_worktree_and_unsafe_output_dirs(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    source_marker = repo / "src" / "hzloom" / "api.py"
    assert (
        cli.main(
            [
                "build-package",
                "--repo-root",
                str(repo),
                "--revision",
                "WORKTREE",
                "--output-dir",
                str(repo / ".scratch" / "pkg"),
                "--logs-dir",
                str(tmp_path / "logs"),
            ]
        )
        == 1
    )
    for output in (repo, repo / "src"):
        assert (
            cli.main(
                [
                    "build-package",
                    "--repo-root",
                    str(repo),
                    "--revision",
                    "HEAD",
                    "--output-dir",
                    str(output),
                    "--logs-dir",
                    str(tmp_path / "logs"),
                ]
            )
            == 1
        )
    assert source_marker.is_file() and (repo / "pyproject.toml").is_file()
    artifacts = repo / ".scratch" / "worktree-run"
    assert (
        cli.main(
            [
                "run",
                "--repo-root",
                str(repo),
                "--new-revision",
                "WORKTREE",
                "--artifacts-dir",
                str(artifacts),
                "--skip-gpu",
            ]
        )
        == 1
    )
    report = json.loads((artifacts / "reports" / "report.json").read_text(encoding="utf-8"))
    assert report["status"] == "failed" and "WORKTREE" in str(report["error"])


def test_init_artifacts_preserves_previous_package_and_archives(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    artifacts = repo / ".scratch" / "acceptance"
    previous = artifacts / "packages" / "previous" / "release-manifest.json"
    archive = artifacts / "archives" / "hzloom-previous-b11b9bb.tar.gz"
    stale_log = artifacts / "logs" / "old.log"
    stale_data = artifacts / "data" / "old" / "state.json"
    for path, body in (
        (previous, "{}"),
        (archive, "archive-bytes"),
        (stale_log, "stale"),
        (stale_data, "stale"),
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    resolved, logs = cli._init_artifacts(argparse.Namespace(artifacts_dir=str(artifacts)), repo)
    assert resolved == artifacts.resolve() and logs == artifacts.resolve() / "logs"
    assert previous.read_text(encoding="utf-8") == "{}"
    assert archive.read_text(encoding="utf-8") == "archive-bytes"
    assert not stale_log.exists() and not stale_data.exists()
    assert (artifacts / "packages" / "new").is_dir()
    with pytest.raises(ReleaseAcceptanceError, match="unsafe artifacts"):
        cli._init_artifacts(argparse.Namespace(artifacts_dir="tools"), repo)
    assert (repo / "src" / "hzloom" / "api.py").is_file()


def test_safe_build_output_rejects_broad_and_scratch_root_paths(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    for path in (Path("/"), Path("/tmp"), repo / ".scratch"):
        with pytest.raises(ReleaseAcceptanceError, match="unsafe|broad|under .scratch"):
            cli._safe_build_output(path, repo)


def test_software_only_run_exits_nonzero_and_report_is_not_passed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    artifacts = repo / ".scratch" / "software-only"
    monkeypatch.setattr(cli, "collect_environment", lambda: {"platform": "test"})

    def _fake_pipeline(
        args: argparse.Namespace,
        repo_root: Path,
        artifacts: Path,
        logs: Path,
        recorder: object,
        rollback: object,
        state: dict[str, Any],
    ) -> None:
        state["status"] = "software_only"

    monkeypatch.setattr(cli, "_execute_pipeline", _fake_pipeline)
    code = cli.main(
        [
            "run",
            "--repo-root",
            str(repo),
            "--artifacts-dir",
            str(artifacts),
            "--skip-gpu",
        ]
    )
    assert code == 2
    report = json.loads((artifacts / "reports" / "report.json").read_text(encoding="utf-8"))
    assert report["status"] == "software_only"
    assert report["release_passed"] is False
    assert report["release_gate"] == "incomplete"
    assert report["software_only"] is True
    markdown = (artifacts / "reports" / "report.md").read_text(encoding="utf-8")
    assert "Release gate: **INCOMPLETE**" in markdown
    assert "NOT a passed release gate" in markdown


def test_report_paths_guard_docs_and_allow_scratch(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    artifacts = repo / ".scratch" / "acceptance"
    report = {"status": "failed"}
    args = argparse.Namespace(
        repo_root=str(repo),
        report_json=None,
        report_markdown="docs/releases/verification.md",
        allow_docs_report=False,
    )
    with pytest.raises(ReleaseAcceptanceError, match="docs/"):
        cli._write_reports(report, artifacts, args)
    safe = ".scratch/acceptance/generated-report.md"
    args.report_markdown = safe
    cli._write_reports(report, artifacts, args)
    assert (repo / safe).is_file()


def test_preserved_previous_package_reused_and_refuses_revision_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    first_sha = _init_repo(repo)
    artifacts = repo / ".scratch" / "reuse"
    logs = artifacts / "logs"
    logs.mkdir(parents=True)
    package_dir = artifacts / "packages" / "previous"
    built = build_release_package(repo, first_sha, package_dir, logs_dir=logs, label="previous")
    short = built["manifest"]["revision"]["short_sha"]
    archive_path = artifacts / "archives" / f"hzloom-previous-{short}.tar.gz"
    archive = archive_release_package(package_dir, archive_path)

    def _should_not_build(*args: object, **kwargs: object) -> dict[str, Any]:
        raise AssertionError("preserved previous package must be reused, not rebuilt")

    monkeypatch.setattr(cli, "_build_and_preserve", _should_not_build)
    reused = cli._preserved_previous_package(
        repo, revision=first_sha, artifacts=artifacts, logs=logs
    )
    assert reused["reused"] is True
    assert Path(reused["package_dir"]) == package_dir
    assert reused["archive"]["sha256"] == archive["sha256"]
    assert archive_path.is_file()

    (repo / "README.md").write_text("next\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "next"], cwd=repo, check=True)
    next_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True
    ).stdout.strip()
    with pytest.raises(
        ReleaseAcceptanceError, match="refusing to delete preserved release package"
    ):
        cli._preserved_previous_package(repo, revision=next_sha, artifacts=artifacts, logs=logs)
    assert (package_dir / "release-manifest.json").is_file() and archive_path.is_file()
