"""Clean-env software acceptance checks: launch, legacy projects/HTTP, drafts, media."""

from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path
from typing import Any

from tools.release_acceptance.capture import capture_image_metrics
from tools.release_acceptance.clean_env import (
    find_free_port,
    run_logged,
    stop_process_group,
    venv_env,
    verify_import_provenance,
)
from tools.release_acceptance.errors import ReleaseAcceptanceError
from tools.release_acceptance.http_client import expect_json, get_bytes
from tools.release_acceptance.media_metrics import extract_keyframe, probe_metrics
from tools.release_acceptance.release_inputs import sha256_file, verify_fixture_manifest
from tools.release_acceptance.reporting import CheckRecorder
from tools.release_acceptance.workspace import ReleaseWorkspace

_PNG_SIG = b"\x89PNG\r\n\x1a\n"


def _is_complete_png(path: Path) -> bool:
    if not path.is_file() or path.stat().st_size < 64:
        return False
    data = path.read_bytes()
    return data.startswith(_PNG_SIG) and b"IEND" in data[-16:]


def check_clean_import_and_server(ws: ReleaseWorkspace) -> dict[str, Any]:
    """Verify clean-venv import provenance, CLI help, and live server endpoints."""
    imported = ws.probe("verify-import", [], name="clean-import")
    resolved = verify_import_provenance(
        imported["hzloom_file"],
        venv_dir=ws.new_venv["venv_dir"],
        forbidden_roots=[ws.repo_root / "src", ws.repo_root / "tests", ws.repo_root / "tools"],
    )
    cli = run_logged(
        [str(ws.new_venv["hzloom_bin"]), "--help"],
        cwd=ws.new_package_dir,
        env=venv_env(ws.new_venv),
        log_path=ws.logs_dir / "cli-help.log",
        timeout=60,
    )
    if "gpu-check" not in cli["stdout"] or "preview" not in cli["stdout"]:
        raise ReleaseAcceptanceError("hzloom CLI help is missing gpu-check/preview commands")
    ws.extra["import_provenance"] = {
        "hzloom_file": str(resolved),
        "hzloom_version": imported.get("hzloom_version"),
        "distribution_version": imported.get("distribution_version"),
    }
    health = expect_json(ws.http("GET", "/api/health"), 200, "GET /api/health")
    if health.get("status") != "ok":
        raise ReleaseAcceptanceError(f"Health endpoint returned {health}")
    templates = expect_json(ws.http("GET", "/api/templates"), 200, "GET /api/templates")
    ids = [item["template_id"] for item in templates.get("items", [])]
    expected = set(ws.new_package["manifest"]["templates"]["template_ids"])
    if not expected.issubset(set(ids)):
        raise ReleaseAcceptanceError(
            f"Release templates missing from API: {sorted(expected - set(ids))}"
        )
    if "cyber-hud" not in ids or "anime-ambient" not in ids:
        raise ReleaseAcceptanceError(f"Legacy templates missing from API: {ids}")
    openapi = expect_json(ws.http("GET", "/openapi.json"), 200, "GET /openapi.json")
    return {
        "metrics": {
            "hzloom_file": str(resolved),
            "hzloom_version": imported.get("hzloom_version"),
            "distribution_version": imported.get("distribution_version"),
            "templates": ids,
            "openapi_paths": len(openapi.get("paths", {})),
            "cli_help_log": cli["log"],
        },
        "artifacts": [
            imported["evidence"]["output"],
            imported["evidence"]["log"],
            cli["log"],
            ws.server.log_path.as_posix() if ws.server else "",
        ],
    }


def _assert_contract(old: Any, new: Any, where: str, *, request: bool) -> None:
    if not isinstance(old, dict):
        if new != old:
            raise ReleaseAcceptanceError(f"OpenAPI contract drift at {where}: {old!r} != {new!r}")
        return
    if not isinstance(new, dict):
        raise ReleaseAcceptanceError(f"OpenAPI contract drift at {where}: expected object")
    for key, value in old.items():
        if key in {"title", "description", "summary", "examples", "example"}:
            continue
        if key == "required" and isinstance(value, list):
            current = set(new.get(key, []))
            expected = set(value)
            valid = current <= expected if request else expected <= current
            if not valid:
                raise ReleaseAcceptanceError(f"OpenAPI required fields drifted at {where}")
            continue
        if key not in new:
            raise ReleaseAcceptanceError(f"OpenAPI missing key {key} at {where}")
        _assert_contract(value, new[key], f"{where}/{key}", request=request)
    if request and "required" not in old and new.get("required"):
        raise ReleaseAcceptanceError(f"OpenAPI request field became required at {where}")


def _assert_operation(old: dict[str, Any], new: dict[str, Any], label: str) -> None:
    expected = {(p["name"], p["in"]): p for p in old.get("parameters", [])}
    actual = {(p["name"], p["in"]): p for p in new.get("parameters", [])}
    for key, parameter in expected.items():
        if key not in actual:
            raise ReleaseAcceptanceError(f"OpenAPI missing parameter {key} in {label}")
        _assert_contract(parameter, actual[key], f"{label}/{key}", request=True)
    extra_required = [key for key, p in actual.items() if key not in expected and p.get("required")]
    if extra_required:
        raise ReleaseAcceptanceError(f"OpenAPI added required params in {label}: {extra_required}")
    if "requestBody" in old:
        _assert_contract(old["requestBody"], new["requestBody"], label, request=True)
    elif new.get("requestBody", {}).get("required"):
        raise ReleaseAcceptanceError(f"OpenAPI made requestBody required in {label}")
    _assert_contract(old["responses"], new["responses"], label, request=False)


def check_frozen_openapi_contract(ws: ReleaseWorkspace) -> dict[str, Any]:
    """Compare live OpenAPI operations and schemas against the frozen 329f6f3 contract."""
    fixture = Path(str(ws.extra["reference_media_dir"])) / "old-http-openapi.json"
    old = json.loads(fixture.read_text(encoding="utf-8"))
    new = expect_json(ws.http("GET", "/openapi.json"), 200, "GET /openapi.json")
    operation_count = 0
    for path, methods in old["paths"].items():
        for method, operation in methods.items():
            if path not in new["paths"] or method not in new["paths"][path]:
                raise ReleaseAcceptanceError(f"Frozen endpoint missing: {method.upper()} {path}")
            _assert_operation(operation, new["paths"][path][method], f"{method.upper()} {path}")
            operation_count += 1
    actual_schemas = new["components"]["schemas"]
    for key, schema in old["components"]["schemas"].items():
        if key not in actual_schemas:
            raise ReleaseAcceptanceError(f"Frozen OpenAPI schema missing: {key}")
        is_request = key.startswith(("Body_", "Update", "Create")) or key.endswith("Request")
        _assert_contract(schema, actual_schemas[key], key, request=is_request)
    return {
        "metrics": {
            "frozen_operations": operation_count,
            "frozen_schemas": len(old["components"]["schemas"]),
            "fixture_sha256": sha256_file(fixture),
        },
        "artifacts": [fixture.as_posix()],
    }


def _wait_static_index(base_url: str, timeout_sec: float = 15.0) -> Any:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        try:
            response = get_bytes(f"{base_url}/", timeout=2.0)
            if response.status == 200 and response.body:
                return response
        except ReleaseAcceptanceError:
            pass
        time.sleep(0.1)
    raise ReleaseAcceptanceError(f"Static frontend server not ready: {base_url}")


def check_frontend_dist_launch(ws: ReleaseWorkspace) -> dict[str, Any]:
    """Serve the built web-dist with clean-venv Python and verify entry and assets."""
    web_dist = ws.new_package_dir / "web-dist"
    port = find_free_port()
    log_path = ws.logs_dir / "frontend-static-server.log"
    handle = log_path.open("wb")
    process = subprocess.Popen(
        [
            str(ws.new_venv["python"]),
            "-m",
            "http.server",
            str(port),
            "--bind",
            "127.0.0.1",
            "--directory",
            str(web_dist),
        ],
        cwd=ws.new_package_dir,
        env=venv_env(ws.new_venv),
        stdout=handle,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        index = _wait_static_index(base)
        html = index.body.decode("utf-8", errors="replace")
        assets = sorted(set(re.findall(r'(?:src|href)="(/assets/[^"]+)"', html)))
        if "/assets/" not in html or not assets:
            raise ReleaseAcceptanceError("Frontend dist index.html has no built assets")
        checked: list[dict[str, Any]] = []
        for asset in assets[:8]:
            response = get_bytes(f"{base}{asset}", timeout=5.0)
            if response.status != 200 or not response.body:
                raise ReleaseAcceptanceError(f"Frontend asset not served: {asset}")
            checked.append({"path": asset, "status": response.status, "size": len(response.body)})
        return {
            "metrics": {
                "index_bytes": len(index.body),
                "index_header": html.splitlines()[0][:120],
                "assets": checked,
                "content_type": index.headers.get("content-type"),
            },
            "artifacts": [log_path.as_posix(), (web_dist / "index.html").as_posix()],
        }
    finally:
        stop_process_group(process, grace_sec=2.0)
        handle.close()


def _check_legacy_reads(ws: ReleaseWorkspace) -> dict[str, Any]:
    projects = expect_json(
        ws.http("GET", "/api/projects?include_archived=true"), 200, "GET projects"
    )
    ids = {item["project_id"] for item in projects.get("items", [])}
    required = {
        "legacy-draft-minimal",
        "legacy-analyzed",
        "legacy-archived",
        "legacy-manual-scene",
        "legacy-partial-render",
    }
    if not required.issubset(ids):
        raise ReleaseAcceptanceError(f"Legacy projects missing from list: {sorted(required - ids)}")
    default_ids = {
        item["project_id"]
        for item in expect_json(ws.http("GET", "/api/projects"), 200, "GET projects default")[
            "items"
        ]
    }
    if "legacy-archived" in default_ids:
        raise ReleaseAcceptanceError("Archived legacy project leaked into default project list")
    draft = expect_json(ws.http("GET", "/api/projects/legacy-draft-minimal"), 200, "GET draft")
    if draft["status"] != "draft" or draft["template_id"] != "cyber-hud":
        raise ReleaseAcceptanceError(f"Minimal draft defaults not filled: {draft}")
    if not draft.get("uses_default_music_icon"):
        raise ReleaseAcceptanceError("Minimal draft default music icon flag missing")
    analyzed = expect_json(ws.http("GET", "/api/projects/legacy-analyzed"), 200, "GET analyzed")
    if analyzed["status"] != "analyzed":
        raise ReleaseAcceptanceError(f"Analyzed fixture status changed: {analyzed['status']}")
    asset_checks: list[dict[str, Any]] = []
    for asset in ("audio", "cover", "background"):
        url = analyzed["asset_urls"][asset]
        download = ws.http_bytes(url)
        if download.status != 200 or not download.body:
            raise ReleaseAcceptanceError(f"Legacy asset download failed: {asset}")
        asset_checks.append({"asset": asset, "bytes": len(download.body)})
    features = expect_json(
        ws.http("GET", "/api/projects/legacy-analyzed/audio-features"), 200, "GET features"
    )
    if features.get("num_frames") != 30:
        raise ReleaseAcceptanceError(f"Legacy audio features changed: {features.get('num_frames')}")
    expect_json(ws.http("GET", "/api/projects/legacy-analyzed/notes"), 200, "GET notes")
    archived = expect_json(ws.http("GET", "/api/projects/legacy-archived"), 200, "GET archived")
    if not archived.get("archived") or archived.get("template_id") != "anime-ambient":
        raise ReleaseAcceptanceError("Archived legacy fixture metadata mismatch")
    return {
        "projects_listed": sorted(required),
        "assets": asset_checks,
        "features_frames": features.get("num_frames"),
    }


def _check_manual_scene_protection(ws: ReleaseWorkspace) -> dict[str, Any]:
    status = expect_json(
        ws.http("GET", "/api/projects/legacy-manual-scene/escape-hatch"),
        200,
        "GET escape-hatch",
    )
    if not status.get("is_custom_edited") or not status.get("use_custom_scene_for_render"):
        raise ReleaseAcceptanceError("Legacy hand-edited scene was not detected as protected")
    scene = ws.project_path("legacy-manual-scene", "scene.blend")
    before = sha256_file(scene)
    export = ws.http("POST", "/api/projects/legacy-manual-scene/escape-hatch/export", payload={})
    if export.status != 409:
        raise ReleaseAcceptanceError(
            f"Legacy manual scene export should be 409, got {export.status}"
        )
    reassemble = ws.http(
        "POST",
        "/api/projects/legacy-manual-scene/escape-hatch/reassemble",
        payload={"confirm": False},
    )
    if reassemble.status != 400:
        raise ReleaseAcceptanceError(
            f"Unconfirmed reassemble should be 400, got {reassemble.status}"
        )
    if sha256_file(scene) != before:
        raise ReleaseAcceptanceError("Legacy manual scene bytes changed after protection checks")
    return {"scene_sha256": before}


def _check_partial_render_fixture(ws: ReleaseWorkspace) -> dict[str, Any]:
    state = expect_json(
        ws.http("GET", "/api/projects/legacy-partial-render/render"), 200, "GET partial render"
    )["render_state"]
    if (state["status"], state["completed_frames"], state["total_frames"]) != (
        "cancelled",
        3,
        24,
    ):
        raise ReleaseAcceptanceError(f"Legacy partial render state mismatch: {state}")
    frames_dir = ws.project_path("legacy-partial-render", str(state["frames_dir_relpath"]))
    valid = sorted(path.name for path in frames_dir.glob("frame_*.png") if _is_complete_png(path))
    if valid != ["frame_00001.png", "frame_00002.png", "frame_00003.png"]:
        raise ReleaseAcceptanceError(f"Legacy partial frames mismatch: {valid}")
    rerun = ws.http(
        "POST",
        "/api/projects/legacy-partial-render/steps/encode/rerun",
        payload={"preset": "1080p30", "width": 640, "height": 360, "fps": 24},
    )
    if rerun.status != 400 or "missing 21 valid PNG frames" not in str(rerun.json().get("detail")):
        raise ReleaseAcceptanceError(f"Legacy encode-only guard mismatch: {rerun.status}")
    return {"valid_frames": valid, "encode_only_rejected": True}


def _check_legacy_writes(ws: ReleaseWorkspace) -> dict[str, Any]:
    draft = expect_json(ws.http("GET", "/api/projects/legacy-draft-minimal"), 200, "GET draft")
    patched = expect_json(
        ws.http(
            "PATCH",
            "/api/projects/legacy-draft-minimal",
            payload={
                "name": "Legacy Minimal Draft Renamed",
                "expected_edit_version": draft["edit_version"],
            },
        ),
        200,
        "PATCH draft",
    )
    if patched["name"] != "Legacy Minimal Draft Renamed":
        raise ReleaseAcceptanceError("Legacy draft rename did not persist")
    reopened = expect_json(
        ws.http("GET", "/api/projects/legacy-draft-minimal"), 200, "reopen draft"
    )
    if reopened["name"] != "Legacy Minimal Draft Renamed" or reopened["template_id"] != "cyber-hud":
        raise ReleaseAcceptanceError("Legacy draft reopen lost saved values or defaults")
    legacy_patch = expect_json(
        ws.http(
            "PATCH",
            "/api/projects/legacy-analyzed",
            payload={"name": "Legacy Analyzed Compat Name"},
        ),
        200,
        "legacy PATCH without edit version",
    )
    if legacy_patch["name"] != "Legacy Analyzed Compat Name":
        raise ReleaseAcceptanceError("Legacy PATCH without edit version failed")
    notes_content = "Legacy compatibility notes preserved.\n"
    saved_notes = expect_json(
        ws.http(
            "PUT",
            "/api/projects/legacy-analyzed/notes",
            payload={"content": notes_content},
        ),
        200,
        "PUT legacy notes",
    )
    if saved_notes.get("content") != notes_content:
        raise ReleaseAcceptanceError("Legacy notes save response mismatch")
    notes_file = ws.project_path("legacy-analyzed", "notes.md")
    if notes_file.read_text(encoding="utf-8") != notes_content:
        raise ReleaseAcceptanceError("Legacy notes.md file not persisted")
    return {
        "draft_name": reopened["name"],
        "analyzed_name": legacy_patch["name"],
        "notes_sha256": sha256_file(notes_file),
    }


def _probe_legacy_models(ws: ReleaseWorkspace) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for project_id in ("legacy-draft-minimal", "legacy-analyzed", "legacy-manual-scene"):
        path = ws.legacy_fixtures_source / "cases" / project_id / "project.json"
        results.append(
            ws.probe(
                "legacy-model-check",
                ["--project-json", str(path)],
                name=f"legacy-model-{project_id}",
            )
        )
    return results


def check_legacy_project_read_write(ws: ReleaseWorkspace) -> dict[str, Any]:
    """Verify legacy fixture reads, asset access, protection, partial frames, and writes."""
    reads = _check_legacy_reads(ws)
    protection = _check_manual_scene_protection(ws)
    partial = _check_partial_render_fixture(ws)
    writes = _check_legacy_writes(ws)
    models = _probe_legacy_models(ws)
    model_by_id = {item["project_id"]: item for item in models}
    if model_by_id["legacy-draft-minimal"]["uses_default_music_icon"] is not True:
        raise ReleaseAcceptanceError("Installed model check failed for minimal draft")
    return {
        "metrics": {
            "reads": reads,
            "manual_scene": protection,
            "partial_render": partial,
            "writes": writes,
            "installed_model_checks": model_by_id,
        },
        "artifacts": [
            ws.probes_dir.joinpath(f"legacy-model-{pid}.json").as_posix()
            for pid in ("legacy-draft-minimal", "legacy-analyzed", "legacy-manual-scene")
        ],
    }


def _check_edit_conflict(ws: ReleaseWorkspace) -> dict[str, Any]:
    current = expect_json(ws.http("GET", "/api/projects/legacy-archived"), 200, "GET archived")
    edit_version = current["edit_version"]
    first = expect_json(
        ws.http(
            "PATCH",
            "/api/projects/legacy-archived",
            payload={"name": "Archived Tab One Save", "expected_edit_version": edit_version},
        ),
        200,
        "first tab save",
    )
    stale = ws.http(
        "PATCH",
        "/api/projects/legacy-archived",
        payload={"name": "Archived Tab Two Stale", "expected_edit_version": edit_version},
    )
    if stale.status != 409:
        raise ReleaseAcceptanceError(f"Stale edit_version save should be 409, got {stale.status}")
    conflict = stale.json()
    if conflict.get("code") != "project_edit_conflict":
        raise ReleaseAcceptanceError(f"Unexpected edit conflict payload: {conflict}")
    latest_name = conflict.get("latest_project", {}).get("name")
    if (
        latest_name != "Archived Tab One Save"
        or conflict.get("current_edit_version") != first["edit_version"]
    ):
        raise ReleaseAcceptanceError(f"409 latest project did not preserve first save: {conflict}")
    return {"first": first, "stale": stale}


def _check_notes_conflict(ws: ReleaseWorkspace) -> dict[str, Any]:
    notes = expect_json(ws.http("GET", "/api/projects/legacy-archived/notes"), 200, "GET notes")
    notes_version = notes["notes_version"]
    first_notes = expect_json(
        ws.http(
            "PUT",
            "/api/projects/legacy-archived/notes",
            payload={"content": "Tab one notes", "expected_notes_version": notes_version},
        ),
        200,
        "first notes save",
    )
    stale_notes = ws.http(
        "PUT",
        "/api/projects/legacy-archived/notes",
        payload={"content": "Tab two stale notes", "expected_notes_version": notes_version},
    )
    if stale_notes.status != 409 or stale_notes.json().get("code") != "notes_edit_conflict":
        raise ReleaseAcceptanceError(
            f"Stale notes save should be 409 conflict: {stale_notes.status}"
        )
    if stale_notes.json().get("latest_notes", {}).get("content") != "Tab one notes":
        raise ReleaseAcceptanceError("409 notes conflict did not return latest saved notes")
    return {"first_notes": first_notes, "stale_notes": stale_notes}


def check_draft_recovery_conflicts(ws: ReleaseWorkspace) -> dict[str, Any]:
    """Verify stale edit/notes saves return 409 without overwriting and preserve latest state."""
    edit = _check_edit_conflict(ws)
    notes = _check_notes_conflict(ws)
    first, stale = edit["first"], edit["stale"]
    reread = expect_json(ws.http("GET", "/api/projects/legacy-archived"), 200, "GET archived again")
    if reread["name"] != "Archived Tab One Save" or reread["edit_version"] != first["edit_version"]:
        raise ReleaseAcceptanceError("Saved tab edit was overwritten by stale request")
    frontend = ws.new_package["manifest"].get("frontend_checks", {})
    if frontend.get("ran") and not frontend.get("passed"):
        raise ReleaseAcceptanceError("Frontend draft test suite did not pass during package build")
    return {
        "metrics": {
            "edit_conflict_status": stale.status,
            "edit_version_after_first": first["edit_version"],
            "notes_version_after_first": notes["first_notes"]["notes_version"],
            "notes_conflict_status": notes["stale_notes"].status,
            "draft_recovery_semantics": "latest saved edits preserved; stale drafts rejected",
            "frontend_draft_tests": frontend,
        },
        "artifacts": [str(frontend.get("log"))] if frontend.get("log") else [],
    }


def check_reference_media_compat(ws: ReleaseWorkspace) -> dict[str, Any]:
    """Verify retained reference MP4s decode and manual-edit marker stays visible in clean env."""
    ref_dir = Path(str(ws.extra["reference_media_dir"]))
    specs = [
        ("anime-short", 24, 1.0, 24),
        ("cyber-short", 60, 3.0, 180),
        ("hand-edited", 24, 1.0, 24),
    ]
    results: dict[str, Any] = {}
    artifacts: list[str] = []
    for name, fps, duration, frames in specs:
        media_path = ref_dir / f"{name}.mp4"
        metrics = probe_metrics(
            media_path,
            raw_json_path=ws.media_dir / f"reference-{name}" / "ffprobe.json",
            metrics_path=ws.media_dir / f"reference-{name}" / "media_metrics.json",
        )
        if metrics["nb_video_frames"] != frames or metrics["fps"] != float(fps):
            raise ReleaseAcceptanceError(f"Reference media metrics changed for {name}: {metrics}")
        validated = ws.probe(
            "media-check",
            [
                "--media",
                str(media_path),
                "--expected-width",
                "640",
                "--expected-height",
                "360",
                "--expected-fps",
                str(fps),
                "--expected-duration",
                str(duration),
            ],
            name=f"reference-{name}-media-check",
        )
        results[name] = {"metrics": metrics, "decoded": validated["decoded"]}
        artifacts.extend([str(ws.probes_dir / f"reference-{name}-media-check.json")])
    manual_png = ws.keyframes_dir / "reference_media" / "hand-edited-mid.png"
    frame = extract_keyframe(ref_dir / "hand-edited.mp4", 0.5, manual_png)
    image = capture_image_metrics(ws, name="reference-hand-edited-image", image_path=manual_png)
    if not image.get("green_dominant"):
        raise ReleaseAcceptanceError("Retained hand-edited video lost its green creator marker")
    results["hand_edited_marker"] = {"frame": frame, "image_metrics": image}
    artifacts.extend([frame["path"], str(image["evidence"]["output"])])
    return {"metrics": results, "artifacts": artifacts}


def check_source_fixtures_unchanged(ws: ReleaseWorkspace) -> dict[str, Any]:
    """Verify original legacy fixtures were never mutated by any acceptance step."""
    manifest = verify_fixture_manifest(ws.legacy_fixtures_source)
    return {
        "metrics": {
            "baseline_commit": manifest.get("baseline_commit"),
            "project_ids": manifest.get("project_ids"),
            "manifest_sha256": sha256_file(ws.legacy_fixtures_source / "MANIFEST.json"),
        },
        "artifacts": [str(ws.legacy_fixtures_source / "MANIFEST.json")],
    }


def run_software_checks(ws: ReleaseWorkspace, recorder: CheckRecorder) -> None:
    """Run all clean-env software checks through the fail-closed recorder."""
    checks = [
        ("clean_import_and_launch", lambda: check_clean_import_and_server(ws)),
        ("frozen_legacy_http_contract", lambda: check_frozen_openapi_contract(ws)),
        ("frontend_dist_launch", lambda: check_frontend_dist_launch(ws)),
        ("legacy_project_read_write", lambda: check_legacy_project_read_write(ws)),
        ("draft_recovery", lambda: check_draft_recovery_conflicts(ws)),
        ("reference_media_compat", lambda: check_reference_media_compat(ws)),
    ]
    for name, check in checks:
        recorder.run(name, check)
