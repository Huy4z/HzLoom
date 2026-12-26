"""Release-blocking rollback drill: new release edits, clean queue stop, old release read-back."""

from __future__ import annotations

import copy
import hashlib
from pathlib import Path
from typing import Any

from tools.release_acceptance.clean_env import ensure_clean_directory, launch_api_server
from tools.release_acceptance.errors import ReleaseAcceptanceError
from tools.release_acceptance.gpu_rendering import (
    assert_gpu_idle,
    render_payload,
    wait_for_gpu_idle,
)
from tools.release_acceptance.http_client import (
    expect_json,
    request_json,
    wait_for_render_progress,
    wait_for_render_terminal,
)
from tools.release_acceptance.release_inputs import copy_legacy_fixtures
from tools.release_acceptance.reporting import CheckRecorder
from tools.release_acceptance.workspace import ReleaseWorkspace


def _lookup(payload: dict[str, Any], dotted_path: str) -> Any:
    current: Any = payload
    for part in dotted_path.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def collect_edit_values(snapshot: dict[str, Any], paths: list[str]) -> list[dict[str, Any]]:
    """Extract expected path/value pairs from a project+notes snapshot."""
    return [{"path": path, "value": _lookup(snapshot, path)} for path in paths]


def verify_preserved_edits(
    expected: dict[str, Any],
    actual_project: dict[str, Any],
    actual_notes: str,
    *,
    actual_notes_version: int | None = None,
) -> None:
    """Fail closed when any user edit, notes, or tracked version changed after rollback."""
    mismatches = [
        {
            "path": item["path"],
            "expected": item["value"],
            "actual": _lookup(actual_project, item["path"]),
        }
        for item in expected["edits"]
        if _lookup(actual_project, item["path"]) != item["value"]
    ]
    if mismatches:
        raise ReleaseAcceptanceError(f"rollback edits not preserved: {mismatches}")
    if actual_notes != expected["notes"]:
        raise ReleaseAcceptanceError(
            f"rollback notes not preserved: expected {expected['notes']!r}, got {actual_notes!r}"
        )
    if (
        "edit_version" in expected
        and actual_project.get("edit_version") != expected["edit_version"]
    ):
        raise ReleaseAcceptanceError(
            "rollback edit_version not preserved: "
            f"expected {expected['edit_version']!r}, got {actual_project.get('edit_version')!r}"
        )
    if "notes_version" in expected and actual_notes_version != expected["notes_version"]:
        raise ReleaseAcceptanceError(
            "rollback notes_version not preserved: "
            f"expected {expected['notes_version']!r}, got {actual_notes_version!r}"
        )


def _get_snapshot(base_url: str, project_id: str) -> dict[str, Any]:
    detail = expect_json(
        request_json("GET", f"{base_url}/api/projects/{project_id}"),
        200,
        f"GET {project_id}",
    )
    notes = expect_json(
        request_json("GET", f"{base_url}/api/projects/{project_id}/notes"),
        200,
        f"GET notes {project_id}",
    )
    return {"project": detail, "notes": notes}


def _patch_rollback_edits(
    base_url: str,
    project_id: str,
    updates: dict[str, Any],
    *,
    notes_text: str | None = None,
) -> dict[str, Any]:
    before = _get_snapshot(base_url, project_id)
    payload = {"expected_edit_version": before["project"]["edit_version"], **updates}
    after = expect_json(
        request_json("PATCH", f"{base_url}/api/projects/{project_id}", payload=payload),
        200,
        f"rollback PATCH {project_id}",
    )
    snapshot = {
        "project": after,
        "notes": before["notes"]["content"],
        "notes_version": before["notes"]["notes_version"],
    }
    if notes_text is not None:
        saved = expect_json(
            request_json(
                "PUT",
                f"{base_url}/api/projects/{project_id}/notes",
                payload={
                    "content": notes_text,
                    "expected_notes_version": before["notes"]["notes_version"],
                },
            ),
            200,
            f"rollback PUT notes {project_id}",
        )
        snapshot["notes"] = saved["content"]
        snapshot["notes_version"] = saved["notes_version"]
    return snapshot


def _edited_components(project: dict[str, Any]) -> dict[str, Any]:
    visual = copy.deepcopy(project["visual_components"])
    visual["spectrum"]["style"] = "bars"
    visual["spectrum"]["primary_color"] = "#22DDAA"
    visual["text_overlay"]["title"] = "Rollback Keep Title"
    return visual


def _expected_entry(snapshot: dict[str, Any], paths: list[str]) -> dict[str, Any]:
    return {
        "edits": collect_edit_values(snapshot["project"], paths),
        "notes": snapshot["notes"],
        "edit_version": snapshot["project"]["edit_version"],
        "notes_version": snapshot["notes_version"],
    }


def apply_user_edits(base_url: str, project_ids: list[str]) -> dict[str, Any]:
    """Apply user edits through the new release to legacy project copies."""
    analyzed_before = _get_snapshot(base_url, "legacy-analyzed")
    analyzed = _patch_rollback_edits(
        base_url,
        "legacy-analyzed",
        {
            "name": "Rollback Edited Analyzed",
            "track": {
                "title": "Rollback Keep Title",
                "artist": "Rollback Artist",
                "genre": "Synthwave",
            },
            "visual_components": _edited_components(analyzed_before["project"]),
        },
        notes_text="# Rollback Notes\nKeep this user edit after rollback.\n",
    )
    draft = _patch_rollback_edits(
        base_url, "legacy-draft-minimal", {"name": "Rollback Edited Draft"}
    )
    archived = _patch_rollback_edits(
        base_url, "legacy-archived", {"name": "Rollback Edited Archived"}
    )
    analyzed_paths = [
        "name",
        "track.title",
        "track.artist",
        "track.genre",
        "visual_components.spectrum.style",
        "visual_components.spectrum.primary_color",
        "visual_components.text_overlay.title",
    ]
    expected = {
        "legacy-analyzed": _expected_entry(analyzed, analyzed_paths),
        "legacy-draft-minimal": _expected_entry(draft, ["name"]),
        "legacy-archived": _expected_entry(archived, ["name", "archived"]),
    }
    return {
        "project_ids_checked": project_ids,
        "expected": expected,
        "versions": {pid: entry["edit_version"] for pid, entry in expected.items()},
        "notes_versions": {pid: entry["notes_version"] for pid, entry in expected.items()},
    }


def _stop_new_queue_cleanly(ws: ReleaseWorkspace, base_url: str, project_id: str) -> dict[str, Any]:
    assert_gpu_idle("rollback new release queue start")
    expect_json(
        request_json(
            "POST",
            f"{base_url}/api/projects/{project_id}/render",
            payload=render_payload(resume=True),
        ),
        202,
        "rollback start render",
    )
    progress = wait_for_render_progress(
        base_url, project_id, min_frames=1, timeout_sec=120.0, poll_sec=0.1
    )
    if progress["status"] in {"completed", "failed", "cancelled"}:
        raise ReleaseAcceptanceError(f"Rollback render ended before stop: {progress}")
    blocked_delete = request_json("DELETE", f"{base_url}/api/projects/{project_id}")
    if blocked_delete.status != 409:
        raise ReleaseAcceptanceError(
            f"Active rollback render did not block delete with 409: {blocked_delete.status}"
        )
    job_id = str(progress.get("job_id") or "")
    query = f"?job_id={job_id}" if job_id else ""
    request_json("POST", f"{base_url}/api/projects/{project_id}/render/cancel{query}")
    terminal = wait_for_render_terminal(base_url, project_id, timeout_sec=120.0, poll_sec=0.1)
    state = terminal
    if state["status"] != "cancelled" or state["phase"] != "cancelled":
        raise ReleaseAcceptanceError(f"Rollback queue did not stop cleanly: {state}")
    wait_for_gpu_idle("rollback new release queue stop")
    return {
        "active_job_id": progress.get("job_id"),
        "cancel_state": state,
        "delete_blocked_status": blocked_delete.status,
        "stopped_cleanly": True,
    }


def _read_old_release_and_verify(base_url: str, expected: dict[str, Any]) -> dict[str, Any]:
    health = expect_json(request_json("GET", f"{base_url}/api/health"), 200, "old health")
    listing = expect_json(
        request_json("GET", f"{base_url}/api/projects?include_archived=true"), 200, "old list"
    )
    listed = {item["project_id"] for item in listing.get("items", [])}
    if not set(expected).issubset(listed):
        raise ReleaseAcceptanceError(
            f"Old release list missing projects: {sorted(set(expected) - listed)}"
        )
    verified: dict[str, Any] = {}
    for project_id, entry in expected.items():
        snapshot = _get_snapshot(base_url, project_id)
        notes_payload = snapshot["notes"]
        notes_content = str(notes_payload["content"])
        verify_preserved_edits(
            entry,
            snapshot["project"],
            notes_content,
            actual_notes_version=notes_payload.get("notes_version"),
        )
        verified[project_id] = {
            "name": snapshot["project"].get("name"),
            "edit_version": snapshot["project"].get("edit_version"),
            "notes_version": notes_payload.get("notes_version"),
            "notes_sha256": hashlib.sha256(notes_content.encode()).hexdigest(),
        }
    audio = request_json("GET", f"{base_url}/api/projects/legacy-analyzed/files/audio")
    if audio.status != 200 or not audio.body:
        raise ReleaseAcceptanceError(f"Old release could not read legacy audio: {audio.status}")
    features = expect_json(
        request_json("GET", f"{base_url}/api/projects/legacy-analyzed/audio-features"),
        200,
        "old features",
    )
    manual = expect_json(
        request_json("GET", f"{base_url}/api/projects/legacy-manual-scene/escape-hatch"),
        200,
        "old manual scene",
    )
    if not manual.get("is_custom_edited"):
        raise ReleaseAcceptanceError("Old release lost legacy manual scene protection")
    return {
        "health": health,
        "projects_read": verified,
        "legacy_audio_bytes": len(audio.body),
        "features_frames": features.get("num_frames"),
        "manual_scene_protected": True,
    }


def _old_release_patch_name(
    base_url: str, expected: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any], int]:
    before = _get_snapshot(base_url, "legacy-analyzed")
    edit_before = before["project"]["edit_version"]
    notes_before = before["notes"]["notes_version"]
    saved = expect_json(
        request_json(
            "PATCH",
            f"{base_url}/api/projects/legacy-analyzed",
            payload={
                "name": "Rollback Previous Save",
                "expected_edit_version": edit_before,
            },
        ),
        200,
        "old release save",
    )
    if saved.get("edit_version") != edit_before + 1:
        raise ReleaseAcceptanceError(
            f"Old release did not bump edit_version: before={edit_before}, saved={saved}"
        )
    updated = copy.deepcopy(expected)
    entry = updated["legacy-analyzed"]
    for item in entry["edits"]:
        if item["path"] == "name":
            item["value"] = "Rollback Previous Save"
    entry["edit_version"] = edit_before + 1
    entry["notes_version"] = notes_before
    after_patch = _get_snapshot(base_url, "legacy-analyzed")
    verify_preserved_edits(
        entry,
        after_patch["project"],
        str(after_patch["notes"]["content"]),
        actual_notes_version=after_patch["notes"].get("notes_version"),
    )
    return updated, saved, edit_before


def _old_release_save_preserves_edits(base_url: str, expected: dict[str, Any]) -> dict[str, Any]:
    updated, saved, edit_before = _old_release_patch_name(base_url, expected)
    entry = updated["legacy-analyzed"]
    notes_before = int(entry["notes_version"])
    new_notes = str(entry["notes"]) + "\nOld release notes save after rollback.\n"
    saved_notes = expect_json(
        request_json(
            "PUT",
            f"{base_url}/api/projects/legacy-analyzed/notes",
            payload={"content": new_notes, "expected_notes_version": notes_before},
        ),
        200,
        "old release notes save",
    )
    if saved_notes.get("notes_version") != notes_before + 1:
        raise ReleaseAcceptanceError(
            f"Old release did not bump notes_version: before={notes_before}, saved={saved_notes}"
        )
    entry["notes"] = new_notes
    entry["notes_version"] = notes_before + 1
    final = _get_snapshot(base_url, "legacy-analyzed")
    verify_preserved_edits(
        entry,
        final["project"],
        str(final["notes"]["content"]),
        actual_notes_version=final["notes"].get("notes_version"),
    )
    return {
        "old_saved_name": saved.get("name"),
        "edit_version_before": edit_before,
        "edit_version_after": saved.get("edit_version"),
        "notes_version_before": notes_before,
        "notes_version_after": saved_notes.get("notes_version"),
        "preserved_after_old_save": True,
        "notes_sha256": hashlib.sha256(new_notes.encode()).hexdigest(),
    }


def _prepare_rollback_state(ws: ReleaseWorkspace) -> dict[str, Any]:
    root = ws.data_dir / "rollback"
    ensure_clean_directory(root, ws.artifacts_dir, repo_root=ws.repo_root)
    projects_dir = root / "projects"
    config_dir = root / "config"
    copied = copy_legacy_fixtures(ws.legacy_fixtures_source, projects_dir)
    return {
        "root": str(root),
        "projects_dir": str(projects_dir),
        "config_dir": str(config_dir),
        "fixture_copy": copied,
    }


def _new_release_rollback_phase(ws: ReleaseWorkspace, state: dict[str, Any]) -> dict[str, Any]:
    assert_gpu_idle("rollback new release")
    server = launch_api_server(
        ws.new_venv,
        ws.new_package_dir,
        projects_dir=state["projects_dir"],
        config_dir=state["config_dir"],
        log_path=ws.logs_dir / "rollback-new-server.log",
        timeout_sec=30.0,
    )
    try:
        health = expect_json(
            request_json("GET", f"{server.base_url}/api/health"), 200, "new rollback health"
        )
        edits = apply_user_edits(
            server.base_url, ["legacy-analyzed", "legacy-draft-minimal", "legacy-archived"]
        )
        state["expected"] = edits["expected"]
        queue = _stop_new_queue_cleanly(ws, server.base_url, "legacy-analyzed")
    finally:
        stopped = server.stop(grace_sec=10.0)
    if stopped["returncode"] not in (0, -15):
        raise ReleaseAcceptanceError(f"New rollback server exit code {stopped['returncode']}")
    wait_for_gpu_idle("rollback new release server stop")
    return {
        "metrics": {
            "health": health,
            "edits": edits,
            "queue_stop": queue,
            "server_exit": stopped,
        },
        "artifacts": [
            str(Path(str(state["root"])) / "projects"),
            str(ws.logs_dir / "rollback-new-server.log"),
        ],
    }


def _previous_release_rollback_phase(ws: ReleaseWorkspace, state: dict[str, Any]) -> dict[str, Any]:
    assert_gpu_idle("rollback previous release")
    server = launch_api_server(
        ws.previous_venv,
        ws.previous_package_dir,
        projects_dir=state["projects_dir"],
        config_dir=state["config_dir"],
        log_path=ws.logs_dir / "rollback-previous-server.log",
        timeout_sec=30.0,
    )
    try:
        readback = _read_old_release_and_verify(server.base_url, state["expected"])
        old_save = _old_release_save_preserves_edits(server.base_url, state["expected"])
    finally:
        stopped = server.stop(grace_sec=10.0)
    if stopped["returncode"] not in (0, -15):
        raise ReleaseAcceptanceError(f"Previous rollback server exit code {stopped['returncode']}")
    wait_for_gpu_idle("rollback previous release server stop")
    return {
        "metrics": {
            "readback": readback,
            "old_save": old_save,
            "server_exit": stopped,
        },
        "artifacts": [str(ws.logs_dir / "rollback-previous-server.log")],
    }


def run_rollback_drill(ws: ReleaseWorkspace, recorder: CheckRecorder) -> dict[str, Any]:
    """Execute the release-blocking rollback drill and return its structured verdict."""
    state: dict[str, Any] = {}
    recorder.run("rollback_prepare_legacy_copies", lambda: _prepare_and_store(ws, state))
    recorder.run(
        "rollback_new_release_apply_edits_stop_queue",
        lambda: _new_release_rollback_phase(ws, state),
    )
    recorder.run(
        "rollback_previous_release_boot_read_preserve_edits",
        lambda: _previous_release_rollback_phase(ws, state),
    )
    return {"verdict": "passed", "checks": recorder.checks}


def _prepare_and_store(ws: ReleaseWorkspace, state: dict[str, Any]) -> dict[str, Any]:
    prepared = _prepare_rollback_state(ws)
    state.update(prepared)
    return {
        "metrics": {
            "root": prepared["root"],
            "project_ids": prepared["fixture_copy"]["project_ids"],
            "source_manifest_sha256": prepared["fixture_copy"]["source_manifest_sha256"],
        },
        "artifacts": [str(Path(prepared["projects_dir"]))],
    }
