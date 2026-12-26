"""API seam tests for strict encode-only matching, startup recovery, and E2E restart-resume."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from test_render_resume_and_recovery import (
    _create_project_with_audio,
    _png_bytes,
    _ResumeRecordingRunner,
    _wait_terminal,
    _wav_bytes,
)

from hzloom.api import create_app
from hzloom.project_models import RenderState
from hzloom.project_store import FilesystemProjectStore


def _make_render_req(extra: dict[str, Any] | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "preset": "1080p30",
        "width": 320,
        "height": 180,
        "fps": 15,
        "resume": True,
    }
    if extra:
        payload.update(extra)
    return payload


def _seed_interrupted_project(
    store: FilesystemProjectStore,
    runner: _ResumeRecordingRunner,
    *,
    name: str,
    cancel_after: int | None,
    forced_status: str,
    forced_phase: str,
    dead_pid: bool = True,
) -> tuple[str, Path]:
    client = TestClient(create_app(store=store, render_runner=runner))
    pid = _create_project_with_audio(client, name=name, duration_sec=2.0, freq_hz=220.0)
    runner.cancel_after_frame = cancel_after
    assert client.post(f"/api/projects/{pid}/render", json=_make_render_req()).status_code == 202
    done = _wait_terminal(client, pid)
    frames_dir = store.resolve_asset_path(pid, done["render_state"]["frames_dir_relpath"])

    def _force_inflight(latest: Any) -> Any:
        rs = latest.render_state.model_copy(
            update={"status": forced_status, "phase": forced_phase, "finished_at": None}
        )
        return latest.model_copy(
            update={
                "render_state": rs,
                "steps": latest.steps.model_copy(update={"render": "running"}),
            }
        )

    store.update(pid, _force_inflight, bump_edit_version=False)
    if dead_pid:
        occ_path = store.resolve_asset_path(pid, ".runtime/occupancy.json")
        occ_path.parent.mkdir(parents=True, exist_ok=True)
        occ_path.write_text(
            json.dumps(
                [
                    {
                        "pid": 99999999,
                        "start_ticks": 12345,
                        "kind": "render_process",
                        "holder": "dead render process",
                    }
                ]
            ),
            encoding="utf-8",
        )
    return pid, frames_dir


def test_strict_encode_only_rejects_corrupt_frames_and_audio_mismatch(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    runner = _ResumeRecordingRunner()
    client = TestClient(create_app(store=store, render_runner=runner))
    pid = _create_project_with_audio(client, duration_sec=2.0, freq_hz=220.0)
    assert client.post(f"/api/projects/{pid}/render", json=_make_render_req()).status_code == 202
    job1 = _wait_terminal(client, pid)["render_state"]
    frames_dir = store.resolve_asset_path(pid, job1["frames_dir_relpath"])

    # Corrupt 1 frame -> encode-only rejected with 400 + exact missing count
    saved_f1 = (frames_dir / "frame_00001.png").read_bytes()
    (frames_dir / "frame_00001.png").write_bytes(b"\x89PNG\r\n\x1a\ncorrupt")
    bad = client.post(f"/api/projects/{pid}/render", json=_make_render_req({"encode_only": True}))
    assert bad.status_code == 400
    assert bad.json()["code"] == "encode_frames_incomplete"
    assert "missing 1 valid PNG frames" in bad.json()["detail"]

    # Restore frame 1 -> encode-only succeeds without calling render_frames
    (frames_dir / "frame_00001.png").write_bytes(saved_f1)
    runner.render_calls.clear()
    ok = client.post(f"/api/projects/{pid}/render", json=_make_render_req({"encode_only": True}))
    assert ok.status_code == 202
    assert _wait_terminal(client, pid)["render_state"]["status"] == "completed"
    assert len(runner.render_calls) == 0

    # Replace audio -> default encode-only rejected with 409 mismatch
    up2 = client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": ("v2.wav", _wav_bytes(2.0, freq_hz=440.0), "audio/wav")},
        data={"auto_analyze": "true"},
    )
    assert up2.status_code == 200
    mismatch = client.post(
        f"/api/projects/{pid}/render", json=_make_render_req({"encode_only": True})
    )
    assert mismatch.status_code == 409
    assert mismatch.json()["code"] == "encode_input_mismatch"
    assert job1["job_id"] in mismatch.json()["available_source_job_ids"]


def _upload_audio(client: TestClient, pid: str, filename: str, data: bytes) -> None:
    resp = client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": (filename, data, "audio/wav")},
        data={"auto_analyze": "true"},
    )
    assert resp.status_code == 200, resp.text


def test_explicit_source_job_id_uses_bound_audio_and_rejects_bad_combos(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    runner = _ResumeRecordingRunner()
    client = TestClient(create_app(store=store, render_runner=runner))
    v1_bytes = _wav_bytes(2.0, freq_hz=220.0)
    v2_bytes = _wav_bytes(2.0, freq_hz=440.0)
    pid = str(client.post("/api/projects", json={"name": "Bound Audio"}).json()["project_id"])
    _upload_audio(client, pid, "v1.wav", v1_bytes)
    assert client.post(f"/api/projects/{pid}/render", json=_make_render_req()).status_code == 202
    job1 = _wait_terminal(client, pid)["render_state"]
    job1_id = job1["job_id"]

    _upload_audio(client, pid, "v2.wav", v2_bytes)
    status_body = client.get(f"/api/projects/{pid}/render").json()["render_state"]
    older = [j for j in status_body["recoverable_jobs"] if j["job_id"] == job1_id]
    assert len(older) == 1 and older[0]["can_encode_only"] is True
    assert older[0]["matches_current_inputs"] is False

    bad_id = client.post(
        f"/api/projects/{pid}/render", json={"encode_only": True, "source_job_id": "render-missing"}
    )
    bad_preset = client.post(
        f"/api/projects/{pid}/render",
        json={"encode_only": True, "preset": "4k30", "source_job_id": job1_id},
    )
    assert (bad_id.status_code, bad_preset.status_code) == (400, 409)

    runner.render_calls.clear()
    runner.encoded_audio_bytes.clear()
    reenc = client.post(
        f"/api/projects/{pid}/render", json={"encode_only": True, "source_job_id": job1_id}
    )
    assert reenc.status_code == 202
    assert _wait_terminal(client, pid)["render_state"]["status"] == "completed"
    assert len(runner.render_calls) == 0 and runner.encoded_audio_bytes[-1] == v1_bytes

    frames_dir = store.resolve_asset_path(pid, job1["frames_dir_relpath"])
    (frames_dir / "bound_audio.wav").write_bytes(b"tampered-audio")
    tampered = client.post(
        f"/api/projects/{pid}/render", json={"encode_only": True, "source_job_id": job1_id}
    )
    assert tampered.status_code == 409 and tampered.json()["code"] == "encode_audio_mismatch"


def test_startup_recovery_marks_queued_job_needs_resubmit_without_auto_rerun(
    tmp_path: Path,
) -> None:
    root = tmp_path / "projects"
    store1 = FilesystemProjectStore(root)
    client1 = TestClient(create_app(store=store1, render_runner=_ResumeRecordingRunner()))
    pid_q = _create_project_with_audio(client1, name="Queued Crash", duration_sec=2.0)
    edit_ver_q = store1.get(pid_q).edit_version
    store1.update(
        pid_q,
        lambda p: p.model_copy(
            update={
                "render_state": RenderState(
                    job_id="render-qcrash",
                    status="queued",
                    phase="queued",
                    preset="1080p30",
                    width=320,
                    height=180,
                    fps=15,
                    total_frames=30,
                ),
                "steps": p.steps.model_copy(update={"render": "running"}),
            }
        ),
        bump_edit_version=False,
    )

    store2 = FilesystemProjectStore(root)
    fresh_runner = _ResumeRecordingRunner()
    client2 = TestClient(create_app(store=store2, render_runner=fresh_runner))

    assert fresh_runner.render_calls == []
    assert fresh_runner.encoded_audio_bytes == []
    rs_q = client2.get(f"/api/projects/{pid_q}/render").json()["render_state"]
    assert rs_q["status"] == "cancelled"
    assert rs_q["phase"] == "needs_resubmit"
    assert rs_q["recovery_status"] == "needs_resubmit"
    assert store2.get(pid_q).edit_version == edit_ver_q


def test_startup_recovery_reconciles_interrupted_render_and_encode_without_auto_rerun(
    tmp_path: Path,
) -> None:
    root = tmp_path / "projects"
    store1 = FilesystemProjectStore(root)
    seed_runner = _ResumeRecordingRunner()

    pid_r, fdir_r = _seed_interrupted_project(
        store1,
        seed_runner,
        name="Partial Crash",
        cancel_after=7,
        forced_status="rendering_frames",
        forced_phase="rendering_frames",
    )
    (fdir_r / "frame_00007.png").write_bytes(b"\x89PNG\r\n\x1a\nbroken")
    (fdir_r / "frame_00008.part.png").write_bytes(b"half")

    pid_e, _fdir_e = _seed_interrupted_project(
        store1,
        seed_runner,
        name="Encode Crash",
        cancel_after=None,
        forced_status="encoding",
        forced_phase="encoding",
    )
    stale_tmp = store1.resolve_asset_path(pid_e, "output/.tmp_final_1080p30_dead.mp4")
    stale_tmp.parent.mkdir(parents=True, exist_ok=True)
    stale_tmp.write_bytes(b"partial-mp4")

    store2 = FilesystemProjectStore(root)
    fresh_runner = _ResumeRecordingRunner()
    client2 = TestClient(create_app(store=store2, render_runner=fresh_runner))
    assert fresh_runner.render_calls == [] and fresh_runner.encoded_audio_bytes == []

    rs_r = client2.get(f"/api/projects/{pid_r}/render").json()["render_state"]
    assert (rs_r["status"], rs_r["phase"], rs_r["recovery_status"]) == (
        "cancelled",
        "interrupted",
        "resumable",
    )
    assert (rs_r["can_resume"], rs_r["valid_frames"], rs_r["missing_frames"]) == (True, 6, 24)
    assert not (fdir_r / "frame_00008.part.png").exists()

    rs_e = client2.get(f"/api/projects/{pid_e}/render").json()["render_state"]
    assert (rs_e["status"], rs_e["phase"], rs_e["recovery_status"]) == (
        "cancelled",
        "interrupted",
        "encode_ready",
    )
    assert (rs_e["can_encode_only"], rs_e["valid_frames"], rs_e["missing_frames"]) == (True, 30, 0)
    assert not stale_tmp.exists()


def test_startup_recovery_protects_live_tracked_render_process_until_exit(
    tmp_path: Path,
) -> None:
    root = tmp_path / "projects"
    store1 = FilesystemProjectStore(root)
    seed_runner = _ResumeRecordingRunner()
    pid, _frames_dir = _seed_interrupted_project(
        store1,
        seed_runner,
        name="Live Subprocess",
        cancel_after=5,
        forced_status="rendering_frames",
        forced_phase="rendering_frames",
        dead_pid=False,
    )
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        store1.register_tracked_process(
            pid, pid=child.pid, kind="render_process", holder=f"live render PID {child.pid}"
        )
        store2 = FilesystemProjectStore(root)
        client2 = TestClient(create_app(store=store2, render_runner=_ResumeRecordingRunner()))
        rs_live = client2.get(f"/api/projects/{pid}/render").json()["render_state"]
        assert rs_live["status"] == "rendering_frames"
        assert rs_live["recovery_status"] == "running_external"
        assert client2.delete(f"/api/projects/{pid}").status_code == 409
        assert (
            client2.post(f"/api/projects/{pid}/render", json=_make_render_req()).status_code == 409
        )
    finally:
        child.terminate()
        child.wait(timeout=5)

    # After process exits, next restart reconciles cleanly to interrupted + resumable
    store3 = FilesystemProjectStore(root)
    client3 = TestClient(create_app(store=store3, render_runner=_ResumeRecordingRunner()))
    rs_after = client3.get(f"/api/projects/{pid}/render").json()["render_state"]
    assert rs_after["status"] == "cancelled"
    assert rs_after["phase"] == "interrupted"
    assert rs_after["can_resume"] is True
    assert rs_after["valid_frames"] == 5


def test_e2e_interrupt_restart_resume_encode_only_and_mp4_download(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    store1 = FilesystemProjectStore(root)
    runner1 = _ResumeRecordingRunner()
    pid, frames_dir = _seed_interrupted_project(
        store1,
        runner1,
        name="E2E Restart Resume",
        cancel_after=5,
        forced_status="rendering_frames",
        forced_phase="rendering_frames",
    )
    # Leave corrupt frame 2 and partial file before simulated crash
    (frames_dir / "frame_00002.png").write_bytes(_png_bytes((640, 360)))
    (frames_dir / "frame_00006.part.png").write_bytes(b"partial")

    # Restart cleanly -> no auto-rerun, shows interrupted + 4 valid / 26 missing
    store2 = FilesystemProjectStore(root)
    runner2 = _ResumeRecordingRunner()
    client2 = TestClient(create_app(store=store2, render_runner=runner2))
    assert runner2.render_calls == []
    before = client2.get(f"/api/projects/{pid}/render").json()["render_state"]
    assert before["phase"] == "interrupted"
    assert before["can_resume"] is True
    assert before["valid_frames"] == 4
    assert before["missing_frames"] == 26

    # Resume -> renders ONLY missing/invalid frames [2, 6..30]
    res = client2.post(f"/api/projects/{pid}/render", json=_make_render_req())
    assert res.status_code == 202
    done = _wait_terminal(client2, pid)["render_state"]
    assert done["status"] == "completed"
    assert done["skipped_frames"] == 4
    assert runner2.rendered_indices == [2, *range(6, 31)]
    assert client2.get(done["output_url"]).status_code == 200

    # Delete MP4 and re-encode only -> 0 render calls, downloadable MP4 restored
    store2.resolve_asset_path(pid, done["output_relpath"]).unlink()
    runner2.render_calls.clear()
    reenc = client2.post(
        f"/api/projects/{pid}/steps/encode/rerun",
        json={"preset": "1080p30", "width": 320, "height": 180, "fps": 15},
    )
    assert reenc.status_code == 202
    done2 = _wait_terminal(client2, pid)["render_state"]
    assert done2["status"] == "completed"
    assert len(runner2.render_calls) == 0
    dl = client2.get(done2["output_url"])
    assert dl.status_code == 200 and b"ftypmp42" in dl.content


def test_startup_recovery_explains_not_resumable_reason_and_step_rerun_supports_source_job_id(
    tmp_path: Path,
) -> None:
    root = tmp_path / "projects"
    store1 = FilesystemProjectStore(root)
    runner1 = _ResumeRecordingRunner()
    pid, _fdir = _seed_interrupted_project(
        store1,
        runner1,
        name="Changed Before Restart",
        cancel_after=6,
        forced_status="rendering_frames",
        forced_phase="rendering_frames",
    )
    # Switch template before restart -> interrupted job no longer matches current inputs
    store1.update(
        pid,
        lambda p: p.model_copy(update={"template_id": "anime-ambient"}),
        bump_edit_version=True,
    )

    store2 = FilesystemProjectStore(root)
    runner2 = _ResumeRecordingRunner()
    client2 = TestClient(create_app(store=store2, render_runner=runner2))
    rs = client2.get(f"/api/projects/{pid}/render").json()["render_state"]
    assert (rs["phase"], rs["recovery_status"], rs["can_resume"]) == (
        "interrupted",
        "not_resumable",
        False,
    )
    assert "模板" in (rs["resume_reason"] or "")

    # Complete anime-ambient job, then switch back to cyber-hud & rerun encode by source_job_id
    assert client2.post(f"/api/projects/{pid}/render", json=_make_render_req()).status_code == 202
    done_job = _wait_terminal(client2, pid)["render_state"]
    assert (
        client2.patch(f"/api/projects/{pid}", json={"template_id": "cyber-hud"}).status_code == 200
    )
    runner2.render_calls.clear()
    rerun = client2.post(
        f"/api/projects/{pid}/steps/encode/rerun",
        json={
            "preset": "1080p30",
            "width": 320,
            "height": 180,
            "fps": 15,
            "source_job_id": done_job["job_id"],
        },
    )
    assert rerun.status_code == 202
    assert _wait_terminal(client2, pid)["render_state"]["status"] == "completed"
    assert len(runner2.render_calls) == 0


def test_explicit_source_job_id_rejects_scene_source_mismatch(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    runner = _ResumeRecordingRunner()
    client = TestClient(create_app(store=store, render_runner=runner))
    pid = _create_project_with_audio(client, name="Scene Mismatch", duration_sec=1.0)
    assert client.post(f"/api/projects/{pid}/render", json=_make_render_req()).status_code == 202
    job_wb = _wait_terminal(client, pid)["render_state"]
    store.resolve_asset_path(pid, "scene.blend").write_bytes(b"BLENDER-CUSTOM")

    bad_source = client.post(
        f"/api/projects/{pid}/render",
        json={
            "encode_only": True,
            "source_job_id": job_wb["job_id"],
            "use_custom_scene": True,
        },
    )
    assert bad_source.status_code == 409
    assert bad_source.json()["code"] == "encode_job_parameter_mismatch"


def test_interrupted_job_with_zero_valid_frames_is_not_resumable_with_reason(
    tmp_path: Path,
) -> None:
    root = tmp_path / "projects"
    store1 = FilesystemProjectStore(root)
    pid, frames_dir = _seed_interrupted_project(
        store1,
        _ResumeRecordingRunner(),
        name="All Corrupt",
        cancel_after=2,
        forced_status="rendering_frames",
        forced_phase="rendering_frames",
    )
    (frames_dir / "frame_00001.png").write_bytes(b"\x89PNG\r\n\x1a\nbroken-1")
    (frames_dir / "frame_00002.png").write_bytes(b"\x89PNG\r\n\x1a\nbroken-2")

    store2 = FilesystemProjectStore(root)
    client2 = TestClient(create_app(store=store2, render_runner=_ResumeRecordingRunner()))
    rs = client2.get(f"/api/projects/{pid}/render").json()["render_state"]
    assert (rs["status"], rs["phase"], rs["recovery_status"]) == (
        "cancelled",
        "interrupted",
        "not_resumable",
    )
    assert rs["can_resume"] is False
    assert rs["valid_frames"] == 0
    assert rs["invalid_frames"] == 2
    assert rs["resume_reason"] and "损坏" in rs["resume_reason"]
