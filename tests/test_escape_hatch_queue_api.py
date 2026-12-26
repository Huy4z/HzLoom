"""HTTP seam tests for queued BlenderEscapeHatch assembly, timeout, and occupancy."""

from __future__ import annotations

import io
import math
import os
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
from fastapi.testclient import TestClient

from hzloom.api import create_app
from hzloom.project_store import FilesystemProjectStore
from hzloom.visual_components import VisualComponents

_MINIMAL_PNG = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    b"\x00\x00\x00\x1cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0"
    b"0123456789abcdef"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _synth_wav_bytes(duration_sec: float = 2.0, sr: int = 44100) -> bytes:
    n = int(sr * duration_sec)
    t = np.arange(n, dtype=np.float64) / sr
    sig = 0.25 * np.sin(2.0 * math.pi * 220.0 * t)
    buf = io.BytesIO()
    sf.write(buf, np.stack([sig, sig], axis=-1).astype(np.float32), sr, format="WAV")
    return buf.getvalue()


def _create_project(client: TestClient, name: str) -> str:
    pid = str(client.post("/api/projects", json={"name": name}).json()["project_id"])
    resp = client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": ("song.wav", _synth_wav_bytes(), "audio/wav")},
        data={"auto_analyze": "true"},
    )
    assert resp.status_code == 200
    return pid


class _GatedPreviewRunner:
    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        self.active = 0
        self.max_concurrent = 0
        self._lock = threading.Lock()

    def _enter(self) -> None:
        with self._lock:
            self.active += 1
            self.max_concurrent = max(self.max_concurrent, self.active)

    def _exit(self) -> None:
        with self._lock:
            self.active -= 1

    def render_frame(self, **kwargs: Any) -> None:
        self._enter()
        try:
            self.started.set()
            assert self.release.wait(timeout=5.0)
            out: Path = kwargs["output_png"]
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(_MINIMAL_PNG)
        finally:
            self._exit()

    def render_clip(self, **kwargs: Any) -> None:
        out: Path = kwargs["output_mp4"]
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"\x00\x00\x00\x18ftypmp42fake")


class _TrackedEscapeRunner:
    def __init__(self, preview_runner: _GatedPreviewRunner | None = None) -> None:
        self.preview_runner = preview_runner
        self.started = threading.Event()
        self.release = threading.Event()
        self.block_export = False
        self.saw_concurrent_preview = False
        self.calls: list[dict[str, Any]] = []
        self._on_pid: Callable[[int], Callable[[], None] | None] | None = None
        self.pid_registered = False

    @contextmanager
    def execution_context(
        self,
        *,
        on_process_started: Callable[[int], Callable[[], None] | None] | None = None,
        **_kwargs: Any,
    ) -> Iterator[None]:
        prev = self._on_pid
        self._on_pid = on_process_started
        try:
            yield
        finally:
            self._on_pid = prev

    def export_scene(
        self,
        *,
        project_id: str,
        template_id: str,
        components: VisualComponents,
        audio_path: Path,
        audio_features_path: Path,
        cover_path: Path | None,
        background_path: Path | None,
        output_blend: Path,
        hud_dir: Path,
        preview_time_sec: float,
    ) -> None:
        del audio_path, audio_features_path, cover_path, background_path, preview_time_sec
        if self.preview_runner is not None and self.preview_runner.active > 0:
            self.saw_concurrent_preview = True
        self.calls.append({"project_id": project_id, "template_id": template_id})
        cleanup = self._on_pid(os.getpid()) if self._on_pid is not None else None
        if cleanup is not None:
            self.pid_registered = True
        try:
            self.started.set()
            if self.block_export:
                assert self.release.wait(timeout=5.0)
            hud_dir.mkdir(parents=True, exist_ok=True)
            for name in (
                "hud_backplate.png",
                "hud_foreground.png",
                "cover_resolved.png",
                "background_resolved.png",
                "timecode_0000.png",
            ):
                (hud_dir / name).write_bytes(_MINIMAL_PNG)
            output_blend.parent.mkdir(parents=True, exist_ok=True)
            output_blend.write_bytes(
                f"BLENDER-ASSEMBLED:{template_id}:{components.spectrum.style}".encode()
            )
        finally:
            if cleanup is not None:
                cleanup()


def test_scene_assembly_shares_gpu_queue_blocks_delete_and_tracks_process(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    preview_runner = _GatedPreviewRunner()
    escape_runner = _TrackedEscapeRunner(preview_runner)
    app = create_app(
        store=store,
        preview_runner=preview_runner,
        escape_hatch_runner=escape_runner,
    )
    client = TestClient(app)
    pid_a = _create_project(client, "Track A")
    pid_b = _create_project(client, "Track B")

    job_a = client.post(f"/api/projects/{pid_a}/preview/jobs/frame", json={"frame_time_sec": 0.5})
    assert job_a.status_code == 202
    assert preview_runner.started.wait(timeout=3.0)

    with ThreadPoolExecutor(max_workers=1) as pool:
        fut_b = pool.submit(client.post, f"/api/projects/{pid_b}/escape-hatch/export")
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            tasks = app.state.gpu_queue.list_project_tasks(pid_b, active_only=True)
            if tasks and tasks[0].kind == "scene_assembly":
                break
            time.sleep(0.01)
        tasks = app.state.gpu_queue.list_project_tasks(pid_b, active_only=True)
        assert len(tasks) == 1 and tasks[0].kind == "scene_assembly"
        assert tasks[0].status == "queued"

        del_while_queued = client.delete(f"/api/projects/{pid_b}")
        assert del_while_queued.status_code == 409
        assert del_while_queued.json()["code"] == "project_in_use"

        preview_runner.release.set()
        exp_resp = fut_b.result(timeout=5.0)

    assert exp_resp.status_code == 200
    assert escape_runner.saw_concurrent_preview is False
    assert escape_runner.pid_registered is True
    saved = store.get(pid_b)
    assert saved.escape_hatch.bound_template_id == saved.template_id
    assert saved.escape_hatch.bound_visual_components == saved.visual_components
    assert client.delete(f"/api/projects/{pid_b}").status_code == 204


def test_sync_assembly_queue_timeout_withdraws_only_unshared_waiter(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    preview_runner = _GatedPreviewRunner()
    escape_runner = _TrackedEscapeRunner(preview_runner)
    app = create_app(
        store=store,
        preview_runner=preview_runner,
        escape_hatch_runner=escape_runner,
        escape_hatch_sync_queue_timeout_sec=0.12,
    )
    client = TestClient(app)
    pid_a = _create_project(client, "Blocker")
    pid_b = _create_project(client, "Timeout Assembly")

    assert (
        client.post(
            f"/api/projects/{pid_a}/preview/jobs/frame", json={"frame_time_sec": 0.5}
        ).status_code
        == 202
    )
    assert preview_runner.started.wait(timeout=3.0)

    timed_out = client.post(f"/api/projects/{pid_b}/escape-hatch/export")
    assert timed_out.status_code == 503
    assert timed_out.json()["code"] == "scene_assembly_queue_timeout"
    assert app.state.gpu_queue.list_project_tasks(pid_b, active_only=True) == []

    preview_runner.release.set()
    time.sleep(0.05)
    assert len(escape_runner.calls) == 0


def test_sync_assembly_timeout_does_not_cancel_already_started_or_shared_work(
    tmp_path: Path,
) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    escape_runner = _TrackedEscapeRunner()
    escape_runner.block_export = True
    app = create_app(
        store=store,
        escape_hatch_runner=escape_runner,
        escape_hatch_sync_queue_timeout_sec=0.08,
    )
    client = TestClient(app)
    pid = _create_project(client, "Already Started")

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(client.post, f"/api/projects/{pid}/escape-hatch/export")
        assert escape_runner.started.wait(timeout=3.0)
        # Second identical caller coalesces onto the already-running task
        f2 = pool.submit(client.post, f"/api/projects/{pid}/escape-hatch/export")
        time.sleep(0.15)
        escape_runner.release.set()
        r1, r2 = f1.result(timeout=5.0), f2.result(timeout=5.0)

    assert r1.status_code == 200
    assert r2.status_code == 200
    assert len(escape_runner.calls) == 1
