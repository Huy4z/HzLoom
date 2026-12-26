"""Regression tests for orphan render recovery, public speedup guards, and cleanup."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from test_render_resume_and_recovery import (
    _png_bytes,
    _ResumeRecordingRunner,
    _wait_terminal,
    _wav_bytes,
)

from hzloom.api import create_app
from hzloom.gpu_queue import SharedGpuQueue
from hzloom.output_verification import OutputVerificationResult
from hzloom.project_models import CreateProjectRequest
from hzloom.project_service import ProjectService, UploadedPayload
from hzloom.project_store import FilesystemProjectStore
from hzloom.render_models import FullRenderRequest
from hzloom.render_service import RenderService

_REQUEST: dict[str, Any] = {"preset": "1080p30", "width": 320, "height": 180, "fps": 15}


def _wait_terminal_state(store: FilesystemProjectStore, pid: str, timeout_sec: float = 8.0) -> Any:
    deadline = time.monotonic() + timeout_sec
    last: Any = None
    while time.monotonic() < deadline:
        last = store.get(pid).render_state
        if last.status in {"completed", "cancelled", "failed"}:
            return last
        time.sleep(0.01)
    raise AssertionError(f"render did not finish: {last}")


def _seed_live_inflight_project(tmp_path: Path) -> tuple[FilesystemProjectStore, str, Path]:
    root = tmp_path / "projects"
    store = FilesystemProjectStore(root)
    client = TestClient(create_app(store=store, render_runner=_ResumeRecordingRunner()))
    pid = str(client.post("/api/projects", json={"name": "Orphan"}).json()["project_id"])
    up = client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": ("tone.wav", _wav_bytes(1.0), "audio/wav")},
        data={"auto_analyze": "true"},
    )
    assert up.status_code == 200
    runner = _ResumeRecordingRunner(cancel_after_frame=5)
    client = TestClient(create_app(store=store, render_runner=runner))
    assert client.post(f"/api/projects/{pid}/render", json=_REQUEST).status_code == 202
    done = _wait_terminal(client, pid)["render_state"]
    frames_dir = store.resolve_asset_path(pid, done["frames_dir_relpath"])
    store.update(
        pid,
        lambda p: p.model_copy(
            update={
                "render_state": p.render_state.model_copy(
                    update={
                        "status": "rendering_frames",
                        "phase": "rendering_frames",
                        "finished_at": None,
                    }
                ),
                "steps": p.steps.model_copy(update={"render": "running"}),
            }
        ),
        bump_edit_version=False,
    )
    return store, pid, frames_dir


def test_live_orphan_transitions_once_external_pid_exits_without_restart(
    tmp_path: Path,
) -> None:
    root = tmp_path / "projects"
    store1, pid, frames_dir = _seed_live_inflight_project(tmp_path)
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        store1.register_tracked_process(
            pid, pid=child.pid, kind="render_process", holder=f"orphan render PID {child.pid}"
        )
        store2 = FilesystemProjectStore(root)
        client2 = TestClient(create_app(store=store2, render_runner=_ResumeRecordingRunner()))
        live_state = client2.get(f"/api/projects/{pid}/render").json()["render_state"]
        assert (live_state["status"], live_state["recovery_status"]) == (
            "rendering_frames",
            "running_external",
        )
    finally:
        child.terminate()
        child.wait(timeout=5)

    response = client2.get(f"/api/projects/{pid}/render")
    state = response.json()["render_state"]
    assert (state["status"], state["phase"], state["recovery_status"]) == (
        "cancelled",
        "interrupted",
        "resumable",
    )
    assert state["can_resume"] is True
    assert state["valid_frames"] == 5
    assert response.json()["steps"]["render"] == "pending"
    assert store2.get(pid).render_state.phase == "interrupted"
    assert (frames_dir / "frame_00001.png").is_file()
    assert json.loads((frames_dir / "render_manifest.json").read_text())["status"] == "interrupted"


def _create_project_with_audio(store: FilesystemProjectStore, name: str) -> str:
    service = ProjectService(store=store)
    project = service.create_project(CreateProjectRequest(name=name))
    service.upload_assets(
        project.project_id,
        audio=UploadedPayload(filename="tone.wav", data=_wav_bytes(1.0)),
        auto_analyze=True,
    )
    return project.project_id


class _GuardedStore(FilesystemProjectStore):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.guarded_calls: list[tuple[str, tuple[str, ...]]] = []

    def acquire_guarded_project_occupancy(
        self,
        project_id: str,
        *,
        kind: str,
        holder: str,
        holder_fn: Any = None,
        is_alive: Any = None,
        blocking_kinds: Any = None,
        include_blocking_leases: bool = False,
    ) -> Any:
        del include_blocking_leases
        self.guarded_calls.append((kind, tuple(blocking_kinds or ())))
        return self.acquire_project_occupancy(
            project_id, kind=kind, holder=holder, holder_fn=holder_fn, is_alive=is_alive
        )


def test_preview_and_render_start_paths_use_guarded_occupancy_excluding_cache_cleanup(
    tmp_path: Path,
) -> None:
    store = _GuardedStore(tmp_path / "projects")

    class _PreviewRunner:
        def render_frame(self, **kwargs: Any) -> None:
            out: Path = kwargs["output_png"]
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(_png_bytes((320, 180)))

        def render_clip(self, **kwargs: Any) -> None:
            raise AssertionError(f"unexpected render_clip call: {kwargs}")

    client = TestClient(
        create_app(
            store=store,
            preview_runner=_PreviewRunner(),
            render_runner=_ResumeRecordingRunner(),
        )
    )
    pid = str(client.post("/api/projects", json={"name": "Guarded"}).json()["project_id"])
    up = client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": ("tone.wav", _wav_bytes(1.0), "audio/wav")},
        data={"auto_analyze": "true"},
    )
    assert up.status_code == 200
    preview = client.post(
        f"/api/projects/{pid}/preview/frame",
        json={"frame_time_sec": 0.2, "width": 320, "height": 180},
    )
    assert preview.status_code == 200
    render = client.post(f"/api/projects/{pid}/render", json=_REQUEST)
    assert render.status_code == 202
    assert _wait_terminal(client, pid)["render_state"]["status"] == "completed"
    assert ("preview_job", ("cache_cleanup",)) in store.guarded_calls
    assert ("render", ("cache_cleanup",)) in store.guarded_calls


def test_public_render_downgrades_explicit_compression_on_unverified_paths(tmp_path: Path) -> None:
    from test_render_speedup_rollback import _create_project_with_custom_scene, _SpyRenderRunner

    store, pid = _create_project_with_custom_scene(tmp_path, duration_sec=1.0)
    runner = _SpyRenderRunner()
    client = TestClient(create_app(store=store, render_runner=runner))
    cases = [
        {"preset": "1080p60", "width": 320, "height": 180, "fps": 15, "scene_source": "workbench"},
        {"preset": "4k60", "width": 320, "height": 180, "fps": 15, "scene_source": "workbench"},
        {
            "preset": "1080p60",
            "width": 320,
            "height": 180,
            "fps": 15,
            "scene_source": "custom_scene",
        },
        {
            "preset": "1080p60",
            "width": 1920,
            "height": 1080,
            "fps": 60,
            "scene_source": "workbench",
        },
    ]
    for payload in cases:
        response = client.post(
            f"/api/projects/{pid}/render",
            json={**payload, "resume": False, "png_compression": 5},
        )
        assert response.status_code == 202
        state = _wait_terminal(client, pid)["render_state"]
        assert state["status"] == "completed"
        assert state["png_compression"] == 15
    assert set(runner.seen_compressions) == {15}


class _HookRecordingVerifier:
    def __init__(self) -> None:
        self.hooks: list[object] = []
        self.released: list[bool] = []

    def verify_mp4(
        self,
        *,
        mp4_path: Path,
        expected_width: int,
        expected_height: int,
        expected_fps: int,
        expected_duration_sec: float,
        cancel_event: threading.Event,
        on_process_started: Callable[[int], Callable[[], None] | None] | None = None,
    ) -> OutputVerificationResult:
        del mp4_path, cancel_event
        self.hooks.append(on_process_started)
        if callable(on_process_started):
            release = on_process_started(os.getpid())
            if callable(release):
                release()
            self.released.append(callable(release))
        return OutputVerificationResult(
            width=expected_width,
            height=expected_height,
            fps=float(expected_fps),
            nb_video_frames=max(1, int(round(expected_duration_sec * expected_fps))),
            duration_sec=expected_duration_sec,
            summary="hook-verified",
        )


def test_encode_verification_receives_pid_tracking_hook(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    pid = _create_project_with_audio(store, "Verify Hook")
    verifier = _HookRecordingVerifier()
    client = TestClient(
        create_app(store=store, render_runner=_ResumeRecordingRunner(), render_verifier=verifier)
    )
    assert client.post(f"/api/projects/{pid}/render", json=_REQUEST).status_code == 202
    done = _wait_terminal(client, pid)["render_state"]
    assert done["status"] == "completed"
    assert len(verifier.hooks) == 1 and callable(verifier.hooks[0])
    assert verifier.released == [True]


def test_release_plan_error_still_releases_lease_occupancy_and_slot(
    tmp_path: Path, monkeypatch: Any
) -> None:

    from hzloom import render_service as render_service_module

    store = FilesystemProjectStore(tmp_path / "projects")
    queue = SharedGpuQueue()
    gate = threading.Event()
    started = threading.Event()

    def _blocker(_cancel: threading.Event) -> None:
        started.set()
        gate.wait(timeout=5.0)

    queue.submit("blocker", "preview_frame", _blocker)
    assert started.wait(timeout=2.0)
    service = RenderService(store=store, runner=_ResumeRecordingRunner(), gpu_queue=queue)
    pid = _create_project_with_audio(store, "Release Error")
    response = service.start_render(pid, FullRenderRequest(**_REQUEST))
    job_id = response.render_state.job_id
    assert job_id is not None

    def _boom(*_args: Any, **_kwargs: Any) -> Any:
        raised.append(True)
        raise RuntimeError("state write failed")

    raised: list[bool] = []
    monkeypatch.setattr(render_service_module, "update_render_project", _boom)
    try:
        queue.cancel_task(job_id)
    finally:
        gate.set()
    assert raised == [True]
    assert store.active_project_occupancies(pid) == []
    assert pid not in service._active_jobs


def test_enqueue_submit_failure_releases_lease_and_occupancy(
    tmp_path: Path, monkeypatch: Any
) -> None:
    import pytest

    store = FilesystemProjectStore(tmp_path / "projects")
    queue = SharedGpuQueue()
    service = RenderService(store=store, runner=_ResumeRecordingRunner(), gpu_queue=queue)
    pid = _create_project_with_audio(store, "Enqueue Failure")

    def _boom(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("queue submit failed")

    monkeypatch.setattr(queue, "submit", _boom)
    with pytest.raises(RuntimeError, match="queue submit failed"):
        service.start_render(pid, FullRenderRequest(**_REQUEST))
    assert store.active_project_occupancies(pid) == []
    assert pid not in service._active_jobs


def test_terminal_render_state_releases_active_slot_and_occupancy_before_visible(
    tmp_path: Path, monkeypatch: Any
) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    queue = SharedGpuQueue()
    runner = _ResumeRecordingRunner(cancel_after_frame=3)
    service = RenderService(store=store, runner=runner, gpu_queue=queue)
    pid = _create_project_with_audio(store, "Terminal Release Race")

    orig_release = RenderService._release_plan

    def _delayed_release(self: RenderService, plan: Any) -> None:
        time.sleep(0.06)
        orig_release(self, plan)

    monkeypatch.setattr(RenderService, "_release_plan", _delayed_release)

    service.start_render(pid, FullRenderRequest(**_REQUEST))
    deadline = time.monotonic() + 5.0
    state = service.get_render_status(pid).render_state
    while state.status not in {"completed", "cancelled", "failed"} and time.monotonic() < deadline:
        time.sleep(0.005)
        state = service.get_render_status(pid).render_state
    assert state.status == "cancelled"
    assert store.active_project_occupancies(pid) == []

    # Immediate restart after observing terminal status must never hit RenderConflictError.
    runner.cancel_after_frame = None
    restarted = service.start_render(pid, FullRenderRequest(**_REQUEST, resume=True))
    assert restarted.render_state.status in {"queued", "rendering_frames", "encoding", "completed"}
    done = _wait_terminal_state(store, pid)
    assert done.status == "completed"
    assert service.get_render_status(pid).render_state.status == "completed"
    assert store.active_project_occupancies(pid) == []
    assert pid not in service._active_jobs


def test_gpu_queue_wait_for_result_completes_after_on_release() -> None:
    queue = SharedGpuQueue()
    released = False

    def _on_release() -> None:
        nonlocal released
        time.sleep(0.04)
        released = True

    try:
        sub = queue.submit("proj-release", "full_render", lambda _ev: "ok", on_release=_on_release)
        snap = queue.wait_for_result(sub.task_id, timeout_sec=5.0)
        assert snap.status == "completed"
        assert released is True
    finally:
        queue.shutdown(wait=True)


def test_stale_inflight_read_does_not_report_cancelled_after_job_fails(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    queue = SharedGpuQueue()
    service = RenderService(store=store, runner=_ResumeRecordingRunner(), gpu_queue=queue)
    pid = _create_project_with_audio(store, "Stale Inflight Read")

    try:
        service.start_render(pid, FullRenderRequest(**_REQUEST))
        done = _wait_terminal_state(store, pid)
        assert done.status == "completed"
        failed_project = store.update(
            pid,
            lambda p: p.model_copy(
                update={
                    "render_state": p.render_state.model_copy(
                        update={"status": "failed", "phase": "failed", "error": "boom"}
                    )
                }
            ),
            bump_edit_version=False,
        )
        stale_inflight = failed_project.model_copy(
            update={
                "render_state": failed_project.render_state.model_copy(
                    update={"status": "rendering_frames", "phase": "cancelling", "error": None}
                )
            }
        )
        enriched = service.enrich_project(stale_inflight)
        assert enriched.render_state.status == "failed"
        assert enriched.render_state.phase == "failed"
        assert enriched.render_state.error == "boom"
    finally:
        queue.shutdown(wait=True)
