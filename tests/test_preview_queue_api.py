"""HTTP API seam tests for shared GPU preview queue, coalescing, cancel, and sync timeout."""

from __future__ import annotations

import io
import math
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
from fastapi.testclient import TestClient

from hzloom.api import create_app
from hzloom.project_store import FilesystemProjectStore
from hzloom.visual_components import VisualComponents


def _synth_wav_bytes(duration_sec: float = 12.0, sr: int = 44100) -> bytes:
    n_samples = int(sr * duration_sec)
    t = np.arange(n_samples, dtype=np.float64) / sr
    sig = 0.05 * np.sin(2.0 * math.pi * 440.0 * t)
    stereo = np.stack([sig, sig], axis=-1).astype(np.float32)
    buf = io.BytesIO()
    sf.write(buf, stereo, sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


def _create_analyzed_project(client: TestClient, name: str) -> dict[str, Any]:
    created = client.post("/api/projects", json={"name": name}).json()
    pid = str(created["project_id"])
    up = client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": (f"{name}.wav", _synth_wav_bytes(), "audio/wav")},
    )
    assert up.status_code == 200
    return dict(up.json())


class _GatedPreviewRunner:
    """Controllable preview runner recording concurrency and gating specified calls."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.active = 0
        self.max_active = 0
        self.events: list[dict[str, Any]] = []
        self.gate_first = threading.Event()
        self.first_started = threading.Event()
        self.block_first = False
        self.sleep_sec = 0.0

    def _enter(self, kind: str, payload: dict[str, Any]) -> bool:
        with self._lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            should_block = self.block_first and len(self.events) == 0
            self.events.append({"kind": kind, **payload})
        if should_block:
            self.first_started.set()
            assert self.gate_first.wait(timeout=5.0)
        if self.sleep_sec > 0:
            time.sleep(self.sleep_sec)
        return should_block

    def _exit(self) -> None:
        with self._lock:
            self.active -= 1

    def render_frame(
        self,
        *,
        project_id: str,
        template_id: str,
        components: VisualComponents,
        audio_path: Path,
        audio_features_path: Path,
        cover_path: Path | None,
        background_path: Path | None,
        output_png: Path,
        frame_time_sec: float,
        width: int,
        height: int,
        custom_scene_blend: Path | None = None,
        cancel_event: threading.Event | None = None,
        stall_timeout_sec: float | None = None,
        on_process_started: Callable[[int], Callable[[], None] | None] | None = None,
    ) -> None:
        del audio_path, audio_features_path, cover_path, background_path
        del cancel_event, stall_timeout_sec, on_process_started
        self._enter(
            "frame",
            {
                "project_id": project_id,
                "template_id": template_id,
                "spectrum_style": components.spectrum.style,
                "frame_time_sec": frame_time_sec,
                "custom_scene_blend": custom_scene_blend,
            },
        )
        try:
            output_png.parent.mkdir(parents=True, exist_ok=True)
            output_png.write_bytes(f"\x89PNG\r\n\x1a\nFRAME_{len(self.events)}".encode())
        finally:
            self._exit()

    def render_clip(
        self,
        *,
        project_id: str,
        template_id: str,
        components: VisualComponents,
        audio_path: Path,
        audio_features_path: Path,
        cover_path: Path | None,
        background_path: Path | None,
        output_mp4: Path,
        start_sec: float,
        duration_sec: float,
        width: int,
        height: int,
        fps: int,
        custom_scene_blend: Path | None = None,
        cancel_event: threading.Event | None = None,
        stall_timeout_sec: float | None = None,
        on_process_started: Callable[[int], Callable[[], None] | None] | None = None,
    ) -> None:
        del audio_path, audio_features_path, cover_path, background_path, width, height, fps
        del cancel_event, stall_timeout_sec, on_process_started
        self._enter(
            "clip",
            {
                "project_id": project_id,
                "template_id": template_id,
                "spectrum_style": components.spectrum.style,
                "start_sec": start_sec,
                "duration_sec": duration_sec,
                "custom_scene_blend": custom_scene_blend,
            },
        )
        try:
            output_mp4.parent.mkdir(parents=True, exist_ok=True)
            output_mp4.write_bytes(f"\x00\x00\x00\x18ftypmp42CLIP_{len(self.events)}".encode())
        finally:
            self._exit()


def _poll_until_done(client: TestClient, project_id: str, job_id: str) -> dict[str, Any]:
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        resp = client.get(f"/api/projects/{project_id}/preview/jobs/{job_id}")
        assert resp.status_code == 200
        body = dict(resp.json())
        if body["status"] in ("completed", "failed", "cancelled"):
            return body
        time.sleep(0.01)
    raise AssertionError(f"Preview job {job_id} did not finish in time")


def test_async_preview_jobs_serialize_fifo_with_queue_position_and_coalescing(
    tmp_path: Path,
) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    runner = _GatedPreviewRunner()
    runner.block_first = True
    client = TestClient(create_app(store=store, preview_runner=runner))

    proj_a = _create_analyzed_project(client, "Track A")
    proj_b = _create_analyzed_project(client, "Track B")
    pid_a, pid_b = str(proj_a["project_id"]), str(proj_b["project_id"])

    r1 = client.post(
        f"/api/projects/{pid_a}/preview/jobs/frame",
        json={"frame_time_sec": 3.5, "expected_edit_version": proj_a["edit_version"]},
    )
    assert r1.status_code == 202
    job1 = r1.json()
    assert runner.first_started.wait(timeout=5.0)

    r2 = client.post(
        f"/api/projects/{pid_b}/preview/jobs/clip",
        json={"start_sec": 2.0, "duration_sec": 5.0},
    )
    assert r2.status_code == 202
    job2 = r2.json()
    assert job2["status"] == "queued"
    assert job2["queue_position"] == 1
    assert job2["ahead_count"] == 1

    # Duplicate identical in-flight request coalesces onto job2
    r2_dup = client.post(
        f"/api/projects/{pid_b}/preview/jobs/clip",
        json={"start_sec": 2.0, "duration_sec": 5.0},
    )
    assert r2_dup.status_code == 202
    assert r2_dup.json()["job_id"] == job2["job_id"]
    assert r2_dup.json()["coalesced"] is True

    runner.gate_first.set()
    done1 = _poll_until_done(client, pid_a, job1["job_id"])
    done2 = _poll_until_done(client, pid_b, job2["job_id"])

    assert done1["status"] == "completed"
    assert done2["status"] == "completed"
    assert done1["artifact"]["kind"] == "frame"
    assert done2["artifact"]["kind"] == "clip"
    assert client.get(done1["artifact"]["url"]).status_code == 200
    assert client.get(done2["artifact"]["url"]).status_code == 200
    assert runner.max_active == 1
    assert [(e["project_id"], e["kind"]) for e in runner.events] == [
        (pid_a, "frame"),
        (pid_b, "clip"),
    ]


def test_cached_preview_returns_immediately_and_force_refresh_coalesces(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    runner = _GatedPreviewRunner()
    client = TestClient(create_app(store=store, preview_runner=runner))

    proj_a = _create_analyzed_project(client, "Cached A")
    proj_b = _create_analyzed_project(client, "Blocker B")
    pid_a, pid_b = str(proj_a["project_id"]), str(proj_b["project_id"])

    # Warm cache for proj_a
    warm = client.post(f"/api/projects/{pid_a}/preview/jobs/frame", json={"frame_time_sec": 4.0})
    done_warm = _poll_until_done(client, pid_a, warm.json()["job_id"])
    assert done_warm["status"] == "completed"
    assert done_warm["artifact"]["cache_hit"] is False
    assert len(runner.events) == 1

    # Block GPU with proj_b
    runner.block_first = True
    runner.events.clear()
    blocker = client.post(f"/api/projects/{pid_b}/preview/jobs/frame", json={"frame_time_sec": 2.0})
    assert runner.first_started.wait(timeout=5.0)

    # Cached request for proj_a returns immediately (200) without waiting for proj_b
    hit = client.post(f"/api/projects/{pid_a}/preview/jobs/frame", json={"frame_time_sec": 4.0})
    assert hit.status_code == 200
    hit_body = hit.json()
    assert hit_body["status"] == "completed"
    assert hit_body["cache_hit"] is True
    assert hit_body["artifact"]["cache_hit"] is True

    # Force refresh skips cache and queues; duplicate force refresh coalesces
    f1 = client.post(
        f"/api/projects/{pid_a}/preview/jobs/frame",
        json={"frame_time_sec": 4.0, "force": True},
    )
    f2 = client.post(
        f"/api/projects/{pid_a}/preview/jobs/frame",
        json={"frame_time_sec": 4.0, "force": True},
    )
    assert f1.status_code == 202
    assert f2.json()["job_id"] == f1.json()["job_id"]
    assert f2.json()["coalesced"] is True

    runner.gate_first.set()
    _poll_until_done(client, pid_b, blocker.json()["job_id"])
    done_force = _poll_until_done(client, pid_a, f1.json()["job_id"])
    assert done_force["status"] == "completed"
    assert done_force["artifact"]["cache_hit"] is False
    assert len(runner.events) == 2


def test_cancel_queued_preview_preserves_other_tasks_and_releases_occupancy(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    runner = _GatedPreviewRunner()
    runner.block_first = True
    client = TestClient(create_app(store=store, preview_runner=runner))

    pid_a = str(_create_analyzed_project(client, "Running A")["project_id"])
    pid_b = str(_create_analyzed_project(client, "Cancel B")["project_id"])
    pid_c = str(_create_analyzed_project(client, "Keep C")["project_id"])

    j_a = client.post(f"/api/projects/{pid_a}/preview/jobs/frame", json={"frame_time_sec": 2.0})
    assert runner.first_started.wait(timeout=5.0)
    j_b = client.post(f"/api/projects/{pid_b}/preview/jobs/clip", json={"start_sec": 1.0})
    j_c = client.post(f"/api/projects/{pid_c}/preview/jobs/frame", json={"frame_time_sec": 3.0})

    # While queued, proj_b cannot be deleted (409 project_in_use)
    del_busy = client.delete(f"/api/projects/{pid_b}")
    assert del_busy.status_code == 409
    assert del_busy.json()["code"] == "project_in_use"

    # Cancel queued job for proj_b -> only proj_b cancelled, occupancy released
    cancel_resp = client.post(f"/api/projects/{pid_b}/preview/jobs/{j_b.json()['job_id']}/cancel")
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["status"] == "cancelled"

    del_after = client.delete(f"/api/projects/{pid_b}")
    assert del_after.status_code == 204

    # proj_c moved up to queue_position=1 and both proj_a and proj_c complete cleanly
    c_status = client.get(f"/api/projects/{pid_c}/preview/jobs/{j_c.json()['job_id']}").json()
    assert c_status["queue_position"] == 1

    runner.gate_first.set()
    assert _poll_until_done(client, pid_a, j_a.json()["job_id"])["status"] == "completed"
    assert _poll_until_done(client, pid_c, j_c.json()["job_id"])["status"] == "completed"
    assert [e["project_id"] for e in runner.events] == [pid_a, pid_c]


def test_saved_version_conflict_and_stale_completion_does_not_clobber_current_preview(
    tmp_path: Path,
) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    runner = _GatedPreviewRunner()
    runner.block_first = True
    client = TestClient(create_app(store=store, preview_runner=runner))

    proj = _create_analyzed_project(client, "Versioned Track")
    pid = str(proj["project_id"])
    v1 = int(proj["edit_version"])

    # Stale expected_edit_version returns 409 project_edit_conflict
    stale = client.post(
        f"/api/projects/{pid}/preview/jobs/frame",
        json={"frame_time_sec": 3.0, "expected_edit_version": v1 + 99},
    )
    assert stale.status_code == 409
    assert stale.json()["code"] == "project_edit_conflict"

    # Start preview pinned at v1 (spectrum=waveform)
    j1 = client.post(
        f"/api/projects/{pid}/preview/jobs/frame",
        json={"frame_time_sec": 3.0, "expected_edit_version": v1},
    ).json()
    assert runner.first_started.wait(timeout=5.0)

    # User edits project to v2 (spectrum=bars) while j1 is running
    vc = dict(proj["visual_components"])
    vc["spectrum"] = {**vc["spectrum"], "style": "bars"}
    patched = client.patch(
        f"/api/projects/{pid}",
        json={"visual_components": vc, "expected_edit_version": v1},
    )
    assert patched.status_code == 200
    v2 = int(patched.json()["edit_version"])
    assert v2 == v1 + 1

    runner.gate_first.set()
    done1 = _poll_until_done(client, pid, j1["job_id"])
    assert done1["status"] == "completed"
    assert done1["source_edit_version"] == v1
    assert runner.events[0]["spectrum_style"] == "waveform"

    # Stale job must NOT bump edit_version and must NOT set current_frame_preview for v2
    latest = store.get(pid)
    assert latest.edit_version == v2
    assert latest.current_frame_preview is None
    # Yet the job's own published artifact URL remains safely readable
    assert client.get(done1["artifact"]["url"]).status_code == 200


def test_legacy_sync_preview_timeout_withdraws_only_own_wait_and_preserves_shared_or_started(
    tmp_path: Path,
) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    runner = _GatedPreviewRunner()
    runner.block_first = True
    app = create_app(
        store=store,
        preview_runner=runner,
        preview_sync_queue_timeout_sec=0.08,
    )
    client = TestClient(app)

    pid_a = str(_create_analyzed_project(client, "Sync Blocker")["project_id"])
    pid_b = str(_create_analyzed_project(client, "Sync Unshared")["project_id"])
    pid_c = str(_create_analyzed_project(client, "Sync Shared")["project_id"])

    j_block = client.post(f"/api/projects/{pid_a}/preview/jobs/frame", json={"frame_time_sec": 2.0})
    assert runner.first_started.wait(timeout=5.0)

    # 1. Unshared legacy sync call times out -> 503, withdraws queued task & releases occupancy
    r_unshared = client.post(f"/api/projects/{pid_b}/preview/frame", json={"frame_time_sec": 3.0})
    assert r_unshared.status_code == 503
    assert r_unshared.json()["code"] == "preview_queue_timeout"
    assert client.delete(f"/api/projects/{pid_b}").status_code == 204

    # 2. Shared with async job -> legacy sync times out (503), async job still completes!
    j_shared = client.post(
        f"/api/projects/{pid_c}/preview/jobs/frame", json={"frame_time_sec": 4.0}
    ).json()
    r_shared_sync = client.post(
        f"/api/projects/{pid_c}/preview/frame", json={"frame_time_sec": 4.0}
    )
    assert r_shared_sync.status_code == 503

    runner.gate_first.set()
    _poll_until_done(client, pid_a, j_block.json()["job_id"])
    done_shared = _poll_until_done(client, pid_c, j_shared["job_id"])
    assert done_shared["status"] == "completed"

    # 3. Already-started legacy sync call taking longer than queue timeout succeeds (200)!
    runner.block_first = False
    runner.sleep_sec = 0.16
    r_started = client.post(
        f"/api/projects/{pid_c}/preview/frame", json={"frame_time_sec": 5.0, "force": True}
    )
    assert r_started.status_code == 200
    assert r_started.json()["kind"] == "frame"


def test_running_preview_cancel_discards_staged_file_and_concurrent_sync_coalesces(
    tmp_path: Path,
) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    runner = _GatedPreviewRunner()
    runner.block_first = True
    app = create_app(store=store, preview_runner=runner)
    client = TestClient(app)

    pid = str(_create_analyzed_project(client, "Running Cancel")["project_id"])
    j1 = client.post(f"/api/projects/{pid}/preview/jobs/frame", json={"frame_time_sec": 3.0}).json()
    assert runner.first_started.wait(timeout=5.0)

    cancel = client.post(f"/api/projects/{pid}/preview/jobs/{j1['job_id']}/cancel")
    assert cancel.status_code == 200
    assert cancel.json()["status"] == "cancelling"

    runner.gate_first.set()
    done = _poll_until_done(client, pid, j1["job_id"])
    assert done["status"] == "cancelled"
    assert done["artifact"] is None
    assert store.get(pid).published_previews == []

    # Concurrent identical legacy sync requests coalesce onto 1 GPU run
    runner.block_first = False
    runner.sleep_sec = 0.08
    runner.events.clear()
    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(
            client.post, f"/api/projects/{pid}/preview/frame", json={"frame_time_sec": 4.5}
        )
        f2 = pool.submit(
            client.post, f"/api/projects/{pid}/preview/frame", json={"frame_time_sec": 4.5}
        )
        res1, res2 = f1.result(), f2.result()
    assert res1.status_code == 200
    assert res2.status_code == 200
    assert res1.json()["cache_key"] == res2.json()["cache_key"]
    assert len(runner.events) == 1


def test_queued_preview_blocks_asset_replace_and_detects_external_scene_change(
    tmp_path: Path,
) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    runner = _GatedPreviewRunner()
    runner.block_first = True
    client = TestClient(create_app(store=store, preview_runner=runner))

    pid_a = str(_create_analyzed_project(client, "Blocker")["project_id"])
    pid_b = str(_create_analyzed_project(client, "Scene Change")["project_id"])
    scene_path = store.resolve_asset_path(pid_b, "scene.blend")
    scene_path.write_bytes(b"BLENDER-v1-initial")

    j_a = client.post(f"/api/projects/{pid_a}/preview/jobs/frame", json={"frame_time_sec": 2.0})
    assert runner.first_started.wait(timeout=5.0)

    j_b = client.post(
        f"/api/projects/{pid_b}/preview/jobs/frame",
        json={"frame_time_sec": 3.0, "use_custom_scene": True},
    ).json()
    assert j_b["status"] == "queued"

    # Active jobs listing & cross-project lookup protection
    active_list = client.get(f"/api/projects/{pid_b}/preview/jobs?active_only=true").json()
    assert [item["job_id"] for item in active_list["items"]] == [j_b["job_id"]]
    assert client.get(f"/api/projects/{pid_a}/preview/jobs/{j_b['job_id']}").status_code == 404

    # Replacing leased audio while queued returns 409
    replace_resp = client.post(
        f"/api/projects/{pid_b}/assets",
        files={"audio": ("new.wav", _synth_wav_bytes(), "audio/wav")},
    )
    assert replace_resp.status_code == 409

    # External edit mutates pinned scene.blend while queued -> fails cleanly asking to resubmit
    scene_path.write_bytes(b"BLENDER-v2-externally-edited-content")
    runner.gate_first.set()
    _poll_until_done(client, pid_a, j_a.json()["job_id"])
    done_b = _poll_until_done(client, pid_b, j_b["job_id"])
    assert done_b["status"] == "failed"
    assert "重新提交" in str(done_b["error"])
