"""API seam tests for shared GPU render queue, phases, verified publish, cancel & stall."""

from __future__ import annotations

import io
import math
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
from fastapi.testclient import TestClient
from PIL import Image
from test_render_api import _write_matching_legacy_fingerprint

from hzloom.api import create_app
from hzloom.ffmpeg_encoder import MediaValidationError
from hzloom.output_verification import OutputVerificationResult
from hzloom.process_control import run_monitored_subprocess
from hzloom.project_occupancy import is_process_alive
from hzloom.project_store import FilesystemProjectStore
from hzloom.visual_components import VisualComponents


def _synth_wav_bytes(duration_sec: float = 1.0, sr: int = 44100) -> bytes:
    n_samples = int(sr * duration_sec)
    t = np.arange(n_samples, dtype=np.float64) / sr
    sig = 0.2 * np.sin(2.0 * math.pi * 220.0 * t)
    buf = io.BytesIO()
    sf.write(
        buf, np.stack([sig, sig], axis=-1).astype(np.float32), sr, format="WAV", subtype="PCM_16"
    )
    return buf.getvalue()


_PNG_BYTES_CACHE: dict[tuple[int, int], bytes] = {}


def _write_png(path: Path, size: tuple[int, int] = (1920, 1080)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    cached = _PNG_BYTES_CACHE.get(size)
    if cached is None:
        buf = io.BytesIO()
        Image.new("RGB", size, color=(32, 128, 220)).save(buf, format="PNG", compress_level=1)
        cached = buf.getvalue()
        _PNG_BYTES_CACHE[size] = cached
    path.write_bytes(cached)


def _create_project(client: TestClient, name: str, duration_sec: float = 1.0) -> str:
    pid = str(client.post("/api/projects", json={"name": name}).json()["project_id"])
    up = client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": (f"{name}.wav", _synth_wav_bytes(duration_sec), "audio/wav")},
        data={"auto_analyze": "true"},
    )
    assert up.status_code == 200
    return pid


def _wait_terminal(client: TestClient, pid: str, timeout_sec: float = 5.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_sec
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        last = dict(client.get(f"/api/projects/{pid}/render").json())
        if last["render_state"]["status"] in {"completed", "cancelled", "failed"}:
            return last
        time.sleep(0.015)
    raise AssertionError(f"Render did not finish for {pid}; last={last}")


class _SharedActivityTracker:
    """Tracks concurrent GPU usage across preview and render test doubles."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.active = 0
        self.max_active = 0
        self.events: list[tuple[str, str]] = []

    def enter(self, kind: str, pid: str) -> None:
        with self._lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            self.events.append((kind, pid))

    def exit(self) -> None:
        with self._lock:
            self.active -= 1


class _ControllablePreviewRunner:
    def __init__(self, tracker: _SharedActivityTracker) -> None:
        self._tracker = tracker

    def render_frame(self, *, project_id: str, output_png: Path, **_kw: Any) -> None:
        self._tracker.enter("preview_frame", project_id)
        try:
            time.sleep(0.02)
            _write_png(output_png)
        finally:
            self._tracker.exit()

    def render_clip(self, *, project_id: str, output_mp4: Path, **_kw: Any) -> None:
        self._tracker.enter("preview_clip", project_id)
        try:
            output_mp4.parent.mkdir(parents=True, exist_ok=True)
            output_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42preview-clip")
        finally:
            self._tracker.exit()


class _ControllableRenderRunner:
    """Controllable full render runner with optional gating, subprocess, and failure hooks."""

    def __init__(
        self,
        tracker: _SharedActivityTracker | None = None,
        *,
        gate_projects: set[str] | None = None,
        gate_encode_projects: set[str] | None = None,
        fail_encode: bool = False,
        mp4_tag: bytes = b"v1-valid-payload",
        silent_subproc_stage: str | None = None,
        stall_stage: str | None = None,
        per_frame_delay_sec: float = 0.0,
    ) -> None:
        self._tracker = tracker or _SharedActivityTracker()
        self.gate_projects = gate_projects or set()
        self.gate_encode_projects = gate_encode_projects or set()
        self.fail_encode = fail_encode
        self.mp4_tag = mp4_tag
        self.silent_subproc_stage = silent_subproc_stage
        self.stall_stage = stall_stage
        self.per_frame_delay_sec = per_frame_delay_sec
        self.render_started = threading.Event()
        self.encode_started = threading.Event()
        self.release_render = threading.Event()
        self.release_encode = threading.Event()
        self.spawned_pids: list[int] = []

    def _run_silent_child(self, cancel_event: threading.Event) -> None:
        script = (
            "import os, signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
            "print(f'READY:{os.getpid()}', flush=True); time.sleep(30)"
        )

        def _on_line(line: str) -> bool:
            if line.startswith("READY:"):
                self.spawned_pids.append(int(line.split(":", 1)[1]))
            return False

        run_monitored_subprocess(
            [sys.executable, "-c", script],
            cancel_event=cancel_event,
            stall_timeout_sec=10.0,
            terminate_grace_sec=0.3,
            on_output_line=_on_line,
        )

    def render_frames(
        self,
        *,
        project_id: str,
        template_id: str,
        components: VisualComponents,
        audio_path: Path,
        audio_features_path: Path,
        cover_path: Path | None,
        background_path: Path | None,
        frames_dir: Path,
        width: int,
        height: int,
        fps: int,
        duration_sec: float,
        resume: bool,
        cancel_event: threading.Event,
        on_progress: Callable[[int, int, int], None],
        custom_scene_blend: Path | None = None,
    ) -> tuple[int, int]:
        del template_id, components, audio_path, audio_features_path
        del cover_path, background_path, resume, custom_scene_blend
        self._tracker.enter("full_render", project_id)
        try:
            self.render_started.set()
            if self.silent_subproc_stage == "render":
                self._run_silent_child(cancel_event)
            if self.stall_stage == "render":
                while not cancel_event.is_set():
                    time.sleep(0.01)
                raise InterruptedError("Stalled render stopped")
            if project_id in self.gate_projects:
                while not self.release_render.is_set():
                    if cancel_event.is_set():
                        raise InterruptedError("Render cancelled")
                    time.sleep(0.01)
            total = max(1, int(round(duration_sec * fps)))
            for idx in range(1, total + 1):
                if cancel_event.is_set():
                    raise InterruptedError("Render cancelled")
                if self.per_frame_delay_sec > 0:
                    time.sleep(self.per_frame_delay_sec)
                _write_png(frames_dir / f"frame_{idx:05d}.png", size=(width, height))
                on_progress(idx, total, 0)
            return total, 0
        finally:
            self._tracker.exit()

    def encode_mp4(
        self,
        *,
        frames_dir: Path,
        audio_path: Path,
        output_mp4: Path,
        fps: int,
        duration_sec: float,
        cancel_event: threading.Event,
    ) -> None:
        del frames_dir, audio_path, fps, duration_sec
        self._tracker.enter("encode", output_mp4.parent.parent.name)
        try:
            self.encode_started.set()
            if self.silent_subproc_stage == "encode":
                self._run_silent_child(cancel_event)
            if self.stall_stage == "encode":
                while not cancel_event.is_set():
                    time.sleep(0.01)
                raise InterruptedError("Stalled encode stopped")
            if output_mp4.parent.parent.name in self.gate_encode_projects:
                while not self.release_encode.is_set():
                    if cancel_event.is_set():
                        raise InterruptedError("Encode cancelled")
                    time.sleep(0.01)
            if self.fail_encode:
                output_mp4.write_bytes(b"corrupt-partial-bytes")
                raise RuntimeError("Simulated NVENC failure")
            output_mp4.parent.mkdir(parents=True, exist_ok=True)
            output_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42-" + self.mp4_tag)
        finally:
            self._tracker.exit()


class _ControllableVerifier:
    def __init__(self, *, fail: bool = False, gate: threading.Event | None = None) -> None:
        self.fail = fail
        self.gate = gate
        self.entered = threading.Event()
        self.calls = 0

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
        del mp4_path, on_process_started
        self.calls += 1
        self.entered.set()
        if self.gate is not None:
            self.gate.wait(timeout=5.0)
        if cancel_event.is_set():
            raise InterruptedError("Verification cancelled")
        if self.fail:
            raise MediaValidationError("Simulated MP4 verification failure")
        return OutputVerificationResult(
            width=expected_width,
            height=expected_height,
            fps=float(expected_fps),
            nb_video_frames=max(1, int(round(expected_duration_sec * expected_fps))),
            duration_sec=expected_duration_sec,
            summary="verified-ok",
        )


def test_shared_gpu_queue_serializes_preview_full_render_and_encode_only_fifo(
    tmp_path: Path,
) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    tracker = _SharedActivityTracker()
    preview_runner = _ControllablePreviewRunner(tracker)
    render_runner = _ControllableRenderRunner(tracker)
    client = TestClient(
        create_app(store=store, preview_runner=preview_runner, render_runner=render_runner)
    )
    pid_a = _create_project(client, "Track A")
    pid_b = _create_project(client, "Track B")
    pid_c = _create_project(client, "Track C")
    render_runner.gate_projects.add(pid_a)

    # Pre-populate frames for C so encode-only can run via shared queue
    c_frames = store.resolve_asset_path(pid_c, "render/frames_1080p30")
    for idx in range(1, 31):
        _write_png(c_frames / f"frame_{idx:05d}.png")
    _write_matching_legacy_fingerprint(
        store, pid_c, c_frames, preset="1080p30", width=1920, height=1080, fps=30
    )

    r_a = client.post(f"/api/projects/{pid_a}/render", json={"preset": "1080p30"})
    assert r_a.status_code == 202
    assert render_runner.render_started.wait(timeout=3.0)

    p_b = client.post(f"/api/projects/{pid_b}/preview/jobs/frame", json={"frame_time_sec": 0.4})
    assert p_b.status_code == 202
    assert p_b.json()["queue_position"] == 1

    r_c = client.post(
        f"/api/projects/{pid_c}/render", json={"preset": "1080p30", "encode_only": True}
    )
    assert r_c.status_code == 202
    rs_c = r_c.json()["render_state"]
    assert rs_c["status"] == "queued"
    assert rs_c["phase"] == "queued"
    assert rs_c["queue_position"] == 2
    assert rs_c["ahead_count"] == 2

    render_runner.release_render.set()
    done_a = _wait_terminal(client, pid_a)
    done_c = _wait_terminal(client, pid_c)
    assert done_a["render_state"]["status"] == "completed"
    assert done_a["render_state"]["phase"] == "completed"
    assert done_c["render_state"]["status"] == "completed"
    assert done_c["render_state"]["queue_wait_sec"] >= 0.0
    assert tracker.max_active == 1
    assert tracker.events == [
        ("full_render", pid_a),
        ("encode", pid_a),
        ("preview_frame", pid_b),
        ("encode", pid_c),
    ]


def test_verification_failure_and_encode_failure_preserve_previous_mp4(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    runner = _ControllableRenderRunner(mp4_tag=b"GOOD-V1")
    verifier = _ControllableVerifier(fail=False)
    client = TestClient(create_app(store=store, render_runner=runner, render_verifier=verifier))
    pid = _create_project(client, "Protected Track")

    assert client.post(f"/api/projects/{pid}/render", json={"preset": "1080p30"}).status_code == 202
    first = _wait_terminal(client, pid)
    first_url = first["render_state"]["output_url"]
    assert first["render_state"]["status"] == "completed"
    assert b"GOOD-V1" in client.get(first_url).content

    # 1. Verification fails -> staged MP4 discarded, previous MP4 remains downloadable
    runner.mp4_tag = b"BAD-VERIFY-V2"
    verifier.fail = True
    assert client.post(f"/api/projects/{pid}/render", json={"preset": "1080p30"}).status_code == 202
    failed_verify = _wait_terminal(client, pid)
    assert failed_verify["render_state"]["status"] == "failed"
    assert failed_verify["render_state"]["phase"] == "failed"
    assert failed_verify["render_state"]["output_url"] == first_url
    assert b"GOOD-V1" in client.get(first_url).content
    assert list(store.resolve_asset_path(pid, "output").glob(".tmp_*")) == []

    # 2. Encoding fails -> previous MP4 still downloadable
    verifier.fail = False
    runner.fail_encode = True
    assert client.post(f"/api/projects/{pid}/render", json={"preset": "1080p30"}).status_code == 202
    failed_encode = _wait_terminal(client, pid)
    assert failed_encode["render_state"]["status"] == "failed"
    assert b"GOOD-V1" in client.get(first_url).content


def test_cancel_vs_publish_race_produces_single_consistent_outcome(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    runner = _ControllableRenderRunner(mp4_tag=b"FIRST-OK")
    verifier = _ControllableVerifier(fail=False)
    client = TestClient(create_app(store=store, render_runner=runner, render_verifier=verifier))
    pid = _create_project(client, "Race Track")

    # Seed published v1 MP4
    assert client.post(f"/api/projects/{pid}/render", json={"preset": "1080p30"}).status_code == 202
    first = _wait_terminal(client, pid)
    first_url = first["render_state"]["output_url"]
    assert b"FIRST-OK" in client.get(first_url).content

    # Gate right inside verification, then race cancel vs release+begin_commit
    gate = threading.Event()
    verifier.gate = gate
    verifier.entered.clear()
    runner.mp4_tag = b"RACED-V2"
    assert client.post(f"/api/projects/{pid}/render", json={"preset": "1080p30"}).status_code == 202
    assert verifier.entered.wait(timeout=3.0)

    mid = client.get(f"/api/projects/{pid}/render").json()["render_state"]
    assert mid["phase"] == "verifying"
    assert mid["status"] == "encoding"

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_release = pool.submit(gate.set)
        f_cancel = pool.submit(client.post, f"/api/projects/{pid}/render/cancel")
        f_release.result()
        assert f_cancel.result().status_code == 200

    final = _wait_terminal(client, pid)
    rs = final["render_state"]
    assert rs["status"] in {"completed", "cancelled"}
    assert rs["phase"] == rs["status"]
    mp4_bytes = client.get(rs["output_url"]).content
    if rs["status"] == "completed":
        assert b"RACED-V2" in mp4_bytes
    else:
        assert b"FIRST-OK" in mp4_bytes
    assert list(store.resolve_asset_path(pid, "output").glob(".tmp_*")) == []


def test_real_cancel_of_silent_render_and_active_encode_holds_occupancy_until_exit(
    tmp_path: Path,
) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    for stage in ("render", "encode"):
        runner = _ControllableRenderRunner(silent_subproc_stage=stage)
        client = TestClient(create_app(store=store, render_runner=runner))
        pid = _create_project(client, f"Silent-{stage}")

        assert (
            client.post(f"/api/projects/{pid}/render", json={"preset": "1080p30"}).status_code
            == 202
        )
        wait_evt = runner.render_started if stage == "render" else runner.encode_started
        assert wait_evt.wait(timeout=3.0)
        deadline = time.monotonic() + 2.0
        while not runner.spawned_pids and time.monotonic() < deadline:
            time.sleep(0.01)
        assert len(runner.spawned_pids) == 1
        child_pid = runner.spawned_pids[0]

        cancel_resp = client.post(f"/api/projects/{pid}/render/cancel")
        assert cancel_resp.status_code == 200
        assert cancel_resp.json()["render_state"]["phase"] == "cancelling"
        # While child ignores SIGTERM during grace window, project cannot be deleted
        assert client.delete(f"/api/projects/{pid}").status_code == 409

        final = _wait_terminal(client, pid)
        assert final["render_state"]["status"] == "cancelled"
        assert final["render_state"]["phase"] == "cancelled"
        assert not is_process_alive(child_pid)
        # After confirmed OS exit, occupancy is released and delete succeeds
        assert client.delete(f"/api/projects/{pid}").status_code == 204


def test_two_projects_targeted_cancel_and_auto_advance(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    runner = _ControllableRenderRunner()
    client = TestClient(create_app(store=store, render_runner=runner))
    pid_a = _create_project(client, "Project A")
    pid_b = _create_project(client, "Project B")
    pid_c = _create_project(client, "Project C")
    runner.gate_projects.add(pid_a)

    job_a = client.post(f"/api/projects/{pid_a}/render", json={"preset": "1080p30"}).json()
    assert runner.render_started.wait(timeout=3.0)
    job_b = client.post(f"/api/projects/{pid_b}/render", json={"preset": "1080p30"}).json()
    job_c = client.post(f"/api/projects/{pid_c}/render", json={"preset": "1080p30"}).json()
    assert job_b["render_state"]["queue_position"] == 1
    assert job_c["render_state"]["queue_position"] == 2

    # Wrong job_id does NOT cancel Project A
    wrong = client.post(f"/api/projects/{pid_a}/render/cancel?job_id=render-wrong")
    assert wrong.status_code == 200
    assert wrong.json()["render_state"]["phase"] != "cancelling"

    # Cancelling queued Project B removes only B, frees B for delete, and moves C up to position 1
    cancel_b = client.post(
        f"/api/projects/{pid_b}/render/cancel?job_id={job_b['render_state']['job_id']}"
    )
    assert cancel_b.status_code == 200
    assert cancel_b.json()["render_state"]["status"] == "cancelled"
    assert client.delete(f"/api/projects/{pid_b}").status_code == 204
    assert client.get(f"/api/projects/{pid_c}/render").json()["render_state"]["queue_position"] == 1

    # Finishing A automatically starts and completes C
    runner.release_render.set()
    assert _wait_terminal(client, pid_a)["render_state"]["status"] == "completed"
    assert _wait_terminal(client, pid_c)["render_state"]["status"] == "completed"
    assert job_a["render_state"]["job_id"] != job_c["render_state"]["job_id"]


def test_stall_timeout_fails_hung_job_and_releases_queue_slot(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    runner = _ControllableRenderRunner(stall_stage="render")
    client = TestClient(
        create_app(
            store=store,
            render_runner=runner,
            render_stall_timeout_sec=0.18,
            render_terminate_grace_sec=0.1,
        )
    )
    pid_a = _create_project(client, "Hung A")
    pid_b = _create_project(client, "Queued B")

    assert (
        client.post(f"/api/projects/{pid_a}/render", json={"preset": "1080p30"}).status_code == 202
    )
    assert runner.render_started.wait(timeout=3.0)
    assert (
        client.post(f"/api/projects/{pid_b}/render", json={"preset": "1080p30"}).status_code == 202
    )

    done_a = _wait_terminal(client, pid_a)
    assert done_a["render_state"]["status"] == "failed"
    assert done_a["render_state"]["phase"] == "failed"
    assert "无实质进展" in (done_a["render_state"]["error"] or "")

    # Release stall mode for B and verify A freed the queue slot cleanly
    runner.stall_stage = None
    done_b = _wait_terminal(client, pid_b)
    assert done_b["render_state"]["status"] in {"completed", "failed"}
    assert client.delete(f"/api/projects/{pid_a}").status_code == 204


def test_queue_wait_and_steady_progress_do_not_trigger_stall_timeout(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    # 30 frames * 0.01s = ~0.30s total execution > 0.14s stall timeout, with steady progress
    runner = _ControllableRenderRunner(per_frame_delay_sec=0.01)
    client = TestClient(
        create_app(
            store=store,
            render_runner=runner,
            render_stall_timeout_sec=0.14,
            render_terminate_grace_sec=0.1,
        )
    )
    p1 = _create_project(client, "Steady P1", duration_sec=1.0)
    p2 = _create_project(client, "Queued P2", duration_sec=1.0)

    assert client.post(f"/api/projects/{p1}/render", json={"preset": "1080p30"}).status_code == 202
    assert runner.render_started.wait(timeout=3.0)
    assert client.post(f"/api/projects/{p2}/render", json={"preset": "1080p30"}).status_code == 202

    done_p1 = _wait_terminal(client, p1)
    done_p2 = _wait_terminal(client, p2)
    assert done_p1["render_state"]["status"] == "completed"
    assert done_p2["render_state"]["status"] == "completed"
    assert done_p2["render_state"]["queue_wait_sec"] >= 0.14
    assert done_p1["render_state"]["execution_elapsed_sec"] >= 0.14


def test_cancel_vs_publish_deterministic_both_outcomes(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    runner = _ControllableRenderRunner(mp4_tag=b"BASELINE-V1")
    verifier = _ControllableVerifier(fail=False)
    app = create_app(store=store, render_runner=runner, render_verifier=verifier)
    client = TestClient(app)
    pid = _create_project(client, "Deterministic Race")

    assert client.post(f"/api/projects/{pid}/render", json={"preset": "1080p30"}).status_code == 202
    v1_url = _wait_terminal(client, pid)["render_state"]["output_url"]
    assert b"BASELINE-V1" in client.get(v1_url).content

    # Outcome A: cancel beats begin_commit -> cancelled, v1 preserved
    gate_a = threading.Event()
    verifier.gate = gate_a
    verifier.entered.clear()
    runner.mp4_tag = b"SHOULD-NOT-PUBLISH"
    assert client.post(f"/api/projects/{pid}/render", json={"preset": "1080p30"}).status_code == 202
    assert verifier.entered.wait(timeout=3.0)
    assert client.post(f"/api/projects/{pid}/render/cancel").status_code == 200
    gate_a.set()
    res_a = _wait_terminal(client, pid)["render_state"]
    assert res_a["status"] == "cancelled"
    assert b"BASELINE-V1" in client.get(v1_url).content

    # Outcome B: begin_commit beats cancel -> completed, v2 published despite late cancel
    verifier.gate = None
    runner.mp4_tag = b"PUBLISHED-V2"
    commit_won = threading.Event()
    allow_replace = threading.Event()
    orig_begin_commit = app.state.gpu_queue.begin_commit

    def _wrapped_begin_commit(task_id: str) -> bool:
        ok = orig_begin_commit(task_id)
        if ok:
            commit_won.set()
            allow_replace.wait(timeout=3.0)
        return ok

    app.state.gpu_queue.begin_commit = _wrapped_begin_commit
    assert client.post(f"/api/projects/{pid}/render", json={"preset": "1080p30"}).status_code == 202
    assert commit_won.wait(timeout=3.0)
    late_cancel = client.post(f"/api/projects/{pid}/render/cancel")
    assert late_cancel.status_code == 200
    assert late_cancel.json()["render_state"]["phase"] != "cancelling"
    allow_replace.set()
    res_b = _wait_terminal(client, pid)["render_state"]
    assert res_b["status"] == "completed"
    assert b"PUBLISHED-V2" in client.get(res_b["output_url"]).content
