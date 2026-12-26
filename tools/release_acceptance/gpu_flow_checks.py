"""Real GPU checks for queue cancel/resume, AI-disabled flow, and legacy CLI preview."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from tools.release_acceptance.capture import (
    capture_image_metrics,
    capture_preview_png,
    verify_media_artifact,
)
from tools.release_acceptance.clean_env import run_logged, venv_env
from tools.release_acceptance.errors import ReleaseAcceptanceError
from tools.release_acceptance.gpu_rendering import (
    assert_gpu_idle,
    complete_and_verify_mp4,
    render_payload,
    wait_for_gpu_idle,
)
from tools.release_acceptance.http_client import (
    expect_json,
    request_multipart,
    wait_for_render_progress,
    wait_for_render_terminal,
)
from tools.release_acceptance.release_inputs import sha256_file, write_synthetic_wav
from tools.release_acceptance.reporting import CheckRecorder
from tools.release_acceptance.workspace import ReleaseWorkspace


def _live_occupancy_records(project_dir: Path) -> list[dict[str, Any]]:
    path = project_dir / ".runtime" / "occupancy.json"
    if not path.is_file():
        return []
    try:
        records = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    live: list[dict[str, Any]] = []
    for record in records if isinstance(records, list) else []:
        pid = record.get("pid") if isinstance(record, dict) else None
        if not isinstance(pid, int):
            continue
        stat = Path(f"/proc/{pid}/stat")
        if not stat.is_file():
            continue
        try:
            raw = stat.read_text(encoding="utf-8")
            state_char = raw[raw.rfind(")") + 2 :].split()[0]
        except (OSError, IndexError):
            continue
        if state_char != "Z":
            live.append(record)
    return live


def _wait_occupancy_released(project_dir: Path, *, timeout_sec: float = 10.0) -> None:
    deadline = time.monotonic() + timeout_sec
    live = _live_occupancy_records(project_dir)
    while live and time.monotonic() < deadline:
        time.sleep(0.1)
        live = _live_occupancy_records(project_dir)
    if live:
        raise ReleaseAcceptanceError(f"Project occupancy not released: {live}")


def _create_generated_project(
    ws: ReleaseWorkspace, *, name: str, wav: dict[str, Any]
) -> tuple[str, int]:
    created = expect_json(
        ws.http("POST", "/api/projects", payload={"name": name, "template_id": "cyber-hud"}),
        201,
        f"create {name}",
    )
    project_id = str(created["project_id"])
    upload = request_multipart(
        f"{ws.base_url()}/api/projects/{project_id}/assets",
        fields={"auto_analyze": "true"},
        files={
            "audio": (
                "Release Artist - Release Tone.wav",
                Path(wav["path"]).read_bytes(),
                "audio/wav",
            )
        },
    )
    uploaded = expect_json(upload, 200, f"upload audio {name}")
    edit_version = int(uploaded["edit_version"])
    return project_id, edit_version


def _cancel_active_render(ws: ReleaseWorkspace, project_id: str) -> dict[str, Any]:
    payload = render_payload(resume=True)
    expect_json(
        ws.http("POST", f"/api/projects/{project_id}/render", payload=payload),
        202,
        "start resume render",
    )
    progress = wait_for_render_progress(
        ws.base_url(), project_id, min_frames=3, timeout_sec=120.0, poll_sec=0.1
    )
    if progress["status"] in {"completed", "failed", "cancelled"}:
        raise ReleaseAcceptanceError(f"Render finished before cancel: {progress}")
    delete = ws.http("DELETE", f"/api/projects/{project_id}")
    if delete.status != 409 or delete.json().get("code") != "project_in_use":
        raise ReleaseAcceptanceError(
            f"Delete during active render should be 409 in use, got {delete.status} {delete.json()}"
        )
    job_id = str(progress.get("job_id") or "")
    query = f"?job_id={job_id}" if job_id else ""
    cancel = expect_json(
        ws.http("POST", f"/api/projects/{project_id}/render/cancel{query}"),
        200,
        "cancel render",
    )
    terminal = wait_for_render_terminal(ws.base_url(), project_id, timeout_sec=120.0, poll_sec=0.1)
    state = terminal
    if state["status"] != "cancelled" or state["phase"] != "cancelled":
        raise ReleaseAcceptanceError(f"Render cancel state mismatch: {state}")
    _wait_occupancy_released(ws.project_path(project_id))
    wait_for_gpu_idle("render cancellation")
    frames_dir = ws.project_path(project_id, str(state["frames_dir_relpath"]))
    valid_frames = sorted(
        path.name
        for path in frames_dir.glob("frame_*.png")
        if path.stat().st_size >= 64
        and path.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
        and b"IEND" in path.read_bytes()[-16:]
    )
    if len(valid_frames) < 3:
        raise ReleaseAcceptanceError(f"Expected >=3 valid frames after cancel, got {valid_frames}")
    return {
        "cancel_response": cancel,
        "state": state,
        "terminal": terminal,
        "valid_frames_before_resume": len(valid_frames),
        "delete_blocked_status": delete.status,
    }


def _start_followup_render(
    ws: ReleaseWorkspace, project_id: str, *, timeout_sec: float = 20.0
) -> None:
    deadline = time.monotonic() + timeout_sec
    while True:
        response = ws.http(
            "POST", f"/api/projects/{project_id}/render", payload=render_payload(resume=False)
        )
        if response.status == 202:
            return
        if response.status != 409 or time.monotonic() >= deadline:
            raise ReleaseAcceptanceError(
                f"Could not start follow-up render: {response.status} {response.json()}"
            )
        time.sleep(0.25)


def _verify_cancel_preserves_published_output(
    ws: ReleaseWorkspace, project_id: str, state: dict[str, Any], mp4_path: Path
) -> dict[str, Any]:
    output_url = str(state.get("output_url") or "")
    output_relpath = str(state.get("output_relpath") or "")
    if not output_url or not output_relpath:
        raise ReleaseAcceptanceError(f"Completed render missing published output metadata: {state}")
    before_sha = sha256_file(mp4_path)
    _wait_occupancy_released(ws.project_path(project_id))
    _start_followup_render(ws, project_id)
    progress = wait_for_render_progress(
        ws.base_url(), project_id, min_frames=2, timeout_sec=120.0, poll_sec=0.1
    )
    if progress["status"] in {"completed", "failed", "cancelled"}:
        raise ReleaseAcceptanceError(f"Follow-up render ended before cancel: {progress}")
    job_id = str(progress.get("job_id") or "")
    query = f"?job_id={job_id}" if job_id else ""
    expect_json(
        ws.http("POST", f"/api/projects/{project_id}/render/cancel{query}"),
        200,
        "cancel follow-up render",
    )
    terminal = wait_for_render_terminal(ws.base_url(), project_id, timeout_sec=120.0, poll_sec=0.1)
    if terminal["status"] != "cancelled" or terminal["phase"] != "cancelled":
        raise ReleaseAcceptanceError(f"Follow-up render cancel state mismatch: {terminal}")
    _wait_occupancy_released(ws.project_path(project_id))
    wait_for_gpu_idle("follow-up cancellation")
    download = ws.http_bytes(output_url)
    if download.status != 200 or not download.body:
        raise ReleaseAcceptanceError(
            f"Previously published MP4 unavailable after cancel: {download.status} {output_url}"
        )
    preserved_path = ws.media_dir / "resume" / "after-cancel.mp4"
    preserved_path.parent.mkdir(parents=True, exist_ok=True)
    preserved_path.write_bytes(download.body)
    after_sha = sha256_file(preserved_path)
    if after_sha != before_sha:
        raise ReleaseAcceptanceError(
            f"Previously published MP4 changed after cancelled render: {before_sha} -> {after_sha}"
        )
    detail = expect_json(ws.http("GET", f"/api/projects/{project_id}"), 200, "GET after cancel")
    filename = output_relpath.rsplit("/", 1)[-1]
    published = detail.get("published_outputs") or []
    if not any(item.get("filename") == filename for item in published):
        raise ReleaseAcceptanceError(f"Published output record lost after cancel: {published}")
    return {
        "output_url": output_url,
        "sha256_before": before_sha,
        "sha256_after": after_sha,
        "preserved_path": str(preserved_path),
        "cancelled_followup_state": terminal,
        "published_record_present": True,
    }


def check_queue_cancel_resume(ws: ReleaseWorkspace) -> dict[str, Any]:
    """Real cancel blocks delete, releases processes, and resume reuses verified frames."""
    assert_gpu_idle("queue cancel and resume")
    wav = write_synthetic_wav(ws.data_dir / "generated" / "resume-tone.wav")
    project_id, edit_version = _create_generated_project(ws, name="Release Resume Check", wav=wav)
    cancelled = _cancel_active_render(ws, project_id)
    resumed = complete_and_verify_mp4(
        ws,
        name="resume",
        project_id=project_id,
        payload=render_payload(resume=True),
        source_audio=Path(wav["path"]),
        duration=float(wav["duration_sec"]),
    )
    state = resumed["state"]
    if not state.get("resumed"):
        raise ReleaseAcceptanceError(f"Resume run did not report resumed=true: {state}")
    if int(state.get("skipped_frames", 0)) != cancelled["valid_frames_before_resume"]:
        raise ReleaseAcceptanceError(
            f"Resume skipped {state.get('skipped_frames')} != "
            f"{cancelled['valid_frames_before_resume']} verified frames"
        )
    project_after = expect_json(
        ws.http("GET", f"/api/projects/{project_id}"), 200, "reopen resumed project"
    )
    if int(project_after["edit_version"]) != edit_version:
        raise ReleaseAcceptanceError("Background render mutated project edit_version")
    preserved = _verify_cancel_preserves_published_output(
        ws, project_id, state, Path(str(resumed["mp4_path"]))
    )
    return {
        "metrics": {
            "project_id": project_id,
            "generated_wav": wav,
            "cancelled": cancelled,
            "resumed": resumed,
            "edit_version_unchanged": edit_version,
            "previous_output_preserved_after_cancel": preserved,
            "pipeline_logs": project_after.get("pipeline_logs", [])[-5:],
        },
        "artifacts": [*resumed["media"]["artifacts"], preserved["preserved_path"]],
    }


def _prepare_manual_project(ws: ReleaseWorkspace) -> dict[str, Any]:
    wav = write_synthetic_wav(ws.data_dir / "generated" / "ai-disabled-tone.wav")
    created = expect_json(
        ws.http(
            "POST",
            "/api/projects",
            payload={"name": "AI Disabled Flow", "template_id": "cyber-hud"},
        ),
        201,
        "create AI-disabled project",
    )
    project_id = str(created["project_id"])
    upload = request_multipart(
        f"{ws.base_url()}/api/projects/{project_id}/assets",
        fields={"auto_analyze": "true"},
        files={
            "audio": (
                "Manual Artist - Manual Tone.wav",
                Path(wav["path"]).read_bytes(),
                "audio/wav",
            )
        },
    )
    detail = expect_json(upload, 200, "upload AI-disabled audio")
    visual = json.loads(json.dumps(detail["visual_components"]))
    visual["spectrum"]["style"] = "bars"
    visual["spectrum"]["primary_color"] = "#33DDAA"
    visual["text_overlay"]["title"] = "Manual AI-disabled Title"
    patched = expect_json(
        ws.http(
            "PATCH",
            f"/api/projects/{project_id}",
            payload={
                "expected_edit_version": detail["edit_version"],
                "name": "AI Disabled Edited",
                "track": {"title": "Manual Edit Title", "artist": "Manual Artist"},
                "visual_components": visual,
            },
        ),
        200,
        "patch AI-disabled project",
    )
    notes_text = "# Manual AI-disabled notes\nNo LLM configured; manual flow continues.\n"
    notes = expect_json(
        ws.http(
            "PUT",
            f"/api/projects/{project_id}/notes",
            payload={"content": notes_text},
        ),
        200,
        "save manual notes",
    )
    return {
        "project_id": project_id,
        "wav": wav,
        "edit_version": patched["edit_version"],
        "notes_version": notes["notes_version"],
        "notes_text": notes_text,
        "expected_visual": visual,
    }


def _assert_ai_disabled_no_writes(ws: ReleaseWorkspace, prepared: dict[str, Any]) -> dict[str, Any]:
    project_id = prepared["project_id"]
    config = expect_json(ws.http("GET", "/api/llm/config"), 200, "GET llm config")
    if config.get("configured") or config.get("auto_kickstart") or config.get("has_api_key"):
        raise ReleaseAcceptanceError(f"Clean LLM config expected unconfigured: {config}")
    tune_propose = expect_json(
        ws.http(
            "POST",
            f"/api/projects/{project_id}/ai-tune/propose",
            payload={"instruction": "make the colors brighter"},
        ),
        200,
        "ai-tune propose unconfigured",
    )
    tune = expect_json(
        ws.http(
            "POST",
            f"/api/projects/{project_id}/ai-tune",
            payload={"instruction": "make the colors brighter"},
        ),
        200,
        "ai-tune unconfigured",
    )
    kickstart = expect_json(
        ws.http("POST", f"/api/projects/{project_id}/ai-kickstart", payload={}),
        200,
        "ai-kickstart unconfigured",
    )
    after = expect_json(ws.http("GET", f"/api/projects/{project_id}"), 200, "GET after AI calls")
    notes = expect_json(ws.http("GET", f"/api/projects/{project_id}/notes"), 200, "GET notes")
    if tune_propose.get("status") != "unconfigured" or tune_propose.get("can_apply"):
        raise ReleaseAcceptanceError(f"AI tune proposal should be unconfigured: {tune_propose}")
    if tune.get("status") != "unconfigured" or tune.get("applied"):
        raise ReleaseAcceptanceError(f"Legacy AI tune should be unconfigured: {tune}")
    if (
        after["edit_version"] != prepared["edit_version"]
        or after["track"]["title"] != "Manual Edit Title"
        or after["track"]["artist"] != "Manual Artist"
        or after["name"] != "AI Disabled Edited"
        or after["visual_components"] != prepared["expected_visual"]
        or notes["content"] != prepared["notes_text"]
    ):
        raise ReleaseAcceptanceError("AI disabled calls mutated manual project data")
    return {
        "config": config,
        "tune_propose_status": tune_propose.get("status"),
        "tune_status": tune.get("status"),
        "kickstart_ai_state": kickstart.get("ai_kickstart"),
        "manual_edits_preserved": True,
        "notes_version": notes["notes_version"],
    }


def check_ai_disabled_full_flow(ws: ReleaseWorkspace) -> dict[str, Any]:
    """Complete create/edit/notes/preview/render flow with AI unconfigured and disabled."""
    assert_gpu_idle("AI-disabled full flow")
    prepared = _prepare_manual_project(ws)
    guard = _assert_ai_disabled_no_writes(ws, prepared)
    project_id = prepared["project_id"]
    preview = capture_preview_png(
        ws,
        name="ai-disabled-preview",
        project_id=project_id,
        payload={"frame_time_sec": 0.5, "width": 640, "height": 360, "use_custom_scene": False},
        dest_path=ws.keyframes_dir / "ai-disabled" / "preview_t0.500.png",
    )
    preview_img = capture_image_metrics(
        ws, name="ai-disabled-preview-image", image_path=Path(preview["path"])
    )
    if preview_img["std_rgb"] <= 5.0:
        raise ReleaseAcceptanceError(f"AI-disabled preview looks blank: {preview_img}")
    rendered = complete_and_verify_mp4(
        ws,
        name="ai-disabled",
        project_id=project_id,
        payload=render_payload(resume=True),
        source_audio=Path(prepared["wav"]["path"]),
        duration=float(prepared["wav"]["duration_sec"]),
    )
    notes = expect_json(ws.http("GET", f"/api/projects/{project_id}/notes"), 200, "GET final notes")
    final_project = expect_json(
        ws.http("GET", f"/api/projects/{project_id}"), 200, "GET final project"
    )
    if (
        notes["content"] != prepared["notes_text"]
        or notes["notes_version"] != prepared["notes_version"]
    ):
        raise ReleaseAcceptanceError("Manual notes changed during preview/render")
    if final_project["edit_version"] != prepared["edit_version"]:
        raise ReleaseAcceptanceError("Background render mutated manual edit_version")
    return {
        "metrics": {
            "prepared": {
                "project_id": project_id,
                "wav": prepared["wav"],
                "edit_version": prepared["edit_version"],
                "notes_version": prepared["notes_version"],
            },
            "ai_disabled_guard": guard,
            "preview_png": preview,
            "preview_image": preview_img,
            "render": rendered,
            "final_notes_sha256": sha256_file(
                ws.project_path(project_id, str(final_project["notes_relpath"]))
            ),
        },
        "artifacts": [
            *rendered["media"]["artifacts"],
            preview["path"],
            str(preview_img["evidence"]["output"]),
        ],
    }


def _run_cli_preview(
    ws: ReleaseWorkspace, audio: Path, output_dir: Path
) -> tuple[dict[str, Any], dict[str, Any]]:
    run = run_logged(
        [
            str(ws.new_venv["hzloom_bin"]),
            "preview",
            str(audio),
            "--output-dir",
            str(output_dir),
            "--width",
            "640",
            "--height",
            "360",
            "--fps",
            "24",
            "--duration",
            "1.0",
            "--samples",
            "4",
        ],
        cwd=ws.new_package_dir,
        env=venv_env(ws.new_venv),
        log_path=ws.logs_dir / "cli-preview.log",
        timeout=300,
    )
    return run, json.loads(run["stdout"])


def check_legacy_cli_preview(ws: ReleaseWorkspace) -> dict[str, Any]:
    """Run legacy `hzloom preview` CLI entry from the clean venv on real GPU."""
    assert_gpu_idle("legacy CLI preview")
    audio = ws.project_path("legacy-analyzed", "inputs/audio.wav")
    output_dir = ws.artifacts_dir / "gpu" / "cli-preview"
    run, payload = _run_cli_preview(ws, audio, output_dir)
    preview_mp4 = Path(str(payload["preview_mp4"]))
    preview_png = Path(str(payload["preview_frame_png"]))
    if not preview_mp4.is_file() or not preview_png.is_file():
        raise ReleaseAcceptanceError(f"CLI preview outputs missing: {payload}")
    media = verify_media_artifact(
        ws,
        name="cli-preview",
        mp4_path=preview_mp4,
        source_audio=audio,
        width=640,
        height=360,
        fps=24,
        duration=1.0,
        screenshot_dir=ws.keyframes_dir / "cli-preview",
    )
    image = capture_image_metrics(ws, name="cli-preview-frame-image", image_path=preview_png)
    if image["std_rgb"] <= 5.0:
        raise ReleaseAcceptanceError(f"CLI preview frame looks blank: {image}")
    return {
        "metrics": {
            "cli_output": payload,
            "media": media,
            "preview_frame_image": image,
        },
        "artifacts": [
            run["log"],
            preview_png.as_posix(),
            preview_mp4.as_posix(),
            *media["artifacts"],
            str(image["evidence"]["output"]),
        ],
    }


def run_flow_gpu_checks(ws: ReleaseWorkspace, recorder: CheckRecorder) -> None:
    """Run queue/resume, AI-disabled, and legacy CLI GPU checks."""
    checks = [
        ("queue_cancel_resume_gpu", lambda: check_queue_cancel_resume(ws)),
        ("ai_disabled_full_flow_gpu", lambda: check_ai_disabled_full_flow(ws)),
        ("legacy_cli_preview_gpu", lambda: check_legacy_cli_preview(ws)),
    ]
    for name, check in checks:
        recorder.run(name, check)
