"""Shared real GPU idle checks, render start/poll completion, and project metadata helpers."""

from __future__ import annotations

import json
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from tools.release_acceptance.capture import download_render_output, verify_media_artifact
from tools.release_acceptance.errors import ReleaseAcceptanceError
from tools.release_acceptance.http_client import expect_json, wait_for_render_terminal
from tools.release_acceptance.workspace import ReleaseWorkspace


def active_render_pids() -> dict[str, list[int]]:
    """Return PIDs of running blender/ffmpeg executables (never matches shell text)."""
    active: dict[str, list[int]] = {}
    for name in ("blender", "ffmpeg"):
        proc = subprocess.run(["pgrep", "-x", name], capture_output=True, text=True, check=False)
        pids = [int(line) for line in proc.stdout.split() if line.strip().isdigit()]
        if pids:
            active[name] = pids
    return active


def assert_gpu_idle(label: str) -> dict[str, Any]:
    """Fail closed when external Blender/FFmpeg processes are active before GPU checks."""
    active = active_render_pids()
    if active:
        raise ReleaseAcceptanceError(
            f"GPU not idle before {label}: active render processes {active}"
        )
    return {"label": label, "checked_at": datetime.now(UTC).isoformat(), "active": active}


def wait_for_gpu_idle(label: str, *, timeout_sec: float = 15.0) -> dict[str, Any]:
    """Wait for our stopped jobs to leave no blender/ffmpeg process behind."""
    deadline = time.monotonic() + timeout_sec
    active = active_render_pids()
    while active and time.monotonic() < deadline:
        time.sleep(0.2)
        active = active_render_pids()
    if active:
        raise ReleaseAcceptanceError(f"GPU render processes still active after {label}: {active}")
    return {"label": label, "idle_after_sec": round(timeout_sec, 3), "active": active}


def render_payload(
    *,
    width: int = 640,
    height: int = 360,
    fps: int = 24,
    preset: str = "1080p30",
    **extra: Any,
) -> dict[str, Any]:
    """Build a legacy-compatible full render request payload."""
    return {"preset": preset, "width": width, "height": height, "fps": fps, **extra}


def complete_render(
    ws: ReleaseWorkspace,
    *,
    project_id: str,
    payload: dict[str, Any],
    name: str,
    timeout_sec: float = 300.0,
    base_url: str | None = None,
) -> dict[str, Any]:
    """Start a render, wait until terminal, and require completed status."""
    base = base_url or ws.base_url()
    started = expect_json(
        ws.http("POST", f"/api/projects/{project_id}/render", payload=payload, base_url=base),
        202,
        context=f"start render {name}",
    )
    state = wait_for_render_terminal(
        base,
        project_id,
        timeout_sec=timeout_sec,
        poll_sec=0.25,
    )
    if state["status"] != "completed":
        raise ReleaseAcceptanceError(
            f"Render {name} did not complete: status={state['status']} error={state.get('error')}"
        )
    return {"start": started, "final": state, "state": state}


def project_json(ws: ReleaseWorkspace, project_id: str) -> dict[str, Any]:
    """Load a project.json copy from the acceptance projects dir."""
    path = ws.project_path(project_id, "project.json")
    if not path.is_file():
        raise ReleaseAcceptanceError(f"Project JSON missing for {project_id}: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def project_audio_path(ws: ReleaseWorkspace, project_id: str) -> Path:
    """Resolve the project audio file path from its stored asset reference."""
    project = project_json(ws, project_id)
    relpath = project.get("assets", {}).get("audio_relpath")
    if not relpath:
        raise ReleaseAcceptanceError(f"Project {project_id} has no audio_relpath")
    path = ws.project_path(project_id, str(relpath))
    if not path.is_file():
        raise ReleaseAcceptanceError(f"Project {project_id} audio missing: {path}")
    return path


def project_duration(ws: ReleaseWorkspace, project_id: str, fallback: float = 1.0) -> float:
    """Return the analyzed audio duration for expected media checks."""
    project = project_json(ws, project_id)
    overview = project.get("audio_overview") or {}
    track = project.get("track", {})
    return float(overview.get("duration_sec") or track.get("duration_sec") or fallback)


def complete_and_verify_mp4(
    ws: ReleaseWorkspace,
    *,
    name: str,
    project_id: str,
    payload: dict[str, Any],
    source_audio: Path,
    duration: float,
    width: int = 640,
    height: int = 360,
    fps: int = 24,
) -> dict[str, Any]:
    """Complete a render, download its MP4, and run media/alignment/keyframe verification."""
    result = complete_render(ws, project_id=project_id, payload=payload, name=name)
    state = result["state"]
    mp4_path = ws.media_dir / name / "final.mp4"
    download = download_render_output(ws, name=name, state=state, dest_path=mp4_path)
    media = verify_media_artifact(
        ws,
        name=name,
        mp4_path=mp4_path,
        source_audio=source_audio,
        width=width,
        height=height,
        fps=fps,
        duration=duration,
        screenshot_dir=ws.keyframes_dir / name,
    )
    return {
        "render_result": result,
        "state": state,
        "download": download,
        "media": media,
        "mp4_path": str(mp4_path),
    }
