"""Real RTX 4060 GPU smoke test for full-track MP4 render + PNG resume (#15)."""

from __future__ import annotations

import io
import math
import time
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from hzloom.api import create_app
from hzloom.ffmpeg_encoder import probe_media, validate_mp4_spec, verify_mp4_decoded_frames
from hzloom.project_models import CreateProjectRequest
from hzloom.project_service import ProjectService, UploadedPayload
from hzloom.project_store import FilesystemProjectStore
from hzloom.render_service import FullRenderRequest, RenderJobResponse, RenderService
from hzloom.render_speedup_policy import LEGACY_RENDER_SPEEDUP_POLICY, RenderSpeedupPolicy


def _synth_wav_bytes(duration_sec: float = 2.0, sr: int = 44100) -> bytes:
    n_samples = int(sr * duration_sec)
    t = np.arange(n_samples, dtype=np.float64) / sr
    sig = 0.25 * np.sin(2.0 * math.pi * 110.0 * t) + 0.15 * np.sin(2.0 * math.pi * 440.0 * t)
    stereo = np.stack([sig, sig], axis=-1).astype(np.float32)
    buf = io.BytesIO()
    sf.write(buf, stereo, sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


def _wait_render(
    render_service: RenderService, project_id: str, timeout_sec: float = 180.0
) -> RenderJobResponse:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        status = render_service.get_render_status(project_id)
        if status.render_state.status in {"completed", "failed", "cancelled"}:
            return status
        time.sleep(0.25)
    raise AssertionError("GPU full render timed out")


@pytest.mark.gpu
def test_real_rtx4060_full_render_mp4_and_resume(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    proj_svc = ProjectService(store=store)
    render_svc = RenderService(store=store)

    project = proj_svc.create_project(
        CreateProjectRequest(name="GPU Smoke", template_id="cyber-hud")
    )
    proj_svc.upload_assets(
        project.project_id,
        audio=UploadedPayload(filename="smoke.wav", data=_synth_wav_bytes(duration_sec=1.2)),
        auto_analyze=True,
    )

    # 1. Real Blender 5.x RTX 4060 + FFmpeg NVENC full-track render (1080p30, 36 frames)
    render_svc.start_render(project.project_id, FullRenderRequest(preset="1080p30", resume=True))
    result = _wait_render(render_svc, project.project_id)
    assert result.render_state.status == "completed", result.render_state.error
    assert result.render_state.output_relpath is not None

    mp4_path = store.resolve_asset_path(project.project_id, result.render_state.output_relpath)
    probe = probe_media(mp4_path)
    validate_mp4_spec(
        probe,
        expected_width=1920,
        expected_height=1080,
        expected_fps=30,
        expected_duration_sec=1.2,
    )
    verify_mp4_decoded_frames(mp4_path, expected_size=(1920, 1080), duration_sec=1.2)

    # 2. Resume run: all 36 PNG frames already on disk -> skipped_frames == 36
    mp4_path.unlink()
    render_svc.start_render(project.project_id, FullRenderRequest(preset="1080p30", resume=True))
    resumed = _wait_render(render_svc, project.project_id)
    assert resumed.render_state.status == "completed", resumed.render_state.error
    assert resumed.render_state.resumed is True
    assert resumed.render_state.skipped_frames == 36
    assert mp4_path.is_file()


def _wait_http_render(
    client: TestClient, project_id: str, timeout_sec: float = 180.0
) -> dict[str, object]:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        body = client.get(f"/api/projects/{project_id}/render").json()
        if body["render_state"]["status"] in {"completed", "failed", "cancelled"}:
            return dict(body["render_state"])
        time.sleep(0.2)
    raise AssertionError("GPU HTTP render timed out")


def _interrupt_after_min_frames(
    client: TestClient, project_id: str, min_frames: int = 3, timeout_sec: float = 120.0
) -> dict[str, object]:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        rs = client.get(f"/api/projects/{project_id}/render").json()["render_state"]
        if rs["completed_frames"] >= min_frames:
            client.post(f"/api/projects/{project_id}/render/cancel")
            return _wait_http_render(client, project_id)
        if rs["status"] in {"completed", "failed", "cancelled"}:
            return dict(rs)
        time.sleep(0.15)
    raise AssertionError("Timed out waiting for initial frames before cancel")


def _simulate_crash_with_corrupt_frame(
    store: FilesystemProjectStore, pid: str, frames_relpath: str
) -> tuple[Path, int]:
    frames_dir = store.resolve_asset_path(pid, frames_relpath)
    valid_before = sorted(frames_dir.glob("frame_*.png"))
    assert len(valid_before) >= 3
    valid_before[0].write_bytes(b"\x89PNG\r\n\x1a\ncorrupt-gpu-frame")
    (frames_dir / "frame_00029.part.png").write_bytes(b"half")
    store.update(
        pid,
        lambda p: p.model_copy(
            update={
                "render_state": p.render_state.model_copy(
                    update={"status": "rendering_frames", "phase": "rendering_frames"}
                )
            }
        ),
        bump_edit_version=False,
    )
    return frames_dir, len(valid_before) - 1


def _assert_quiescent(store1: FilesystemProjectStore, pid: str, stopped: dict[str, object]) -> None:
    folder = store1.resolve_asset_path(pid, str(stopped["frames_dir_relpath"]))
    assert not list(folder.glob("*.part.*"))
    committed = sorted(folder.glob("frame_*.png"))
    assert len(committed) == stopped["completed_frames"]
    time.sleep(0.3)
    assert sorted(folder.glob("frame_*.png")) == committed


@pytest.mark.gpu
@pytest.mark.parametrize(
    "policy",
    [
        LEGACY_RENDER_SPEEDUP_POLICY,
        RenderSpeedupPolicy(allow_benchmark_overrides=True, benchmark_execution_mode="async_png"),
    ],
    ids=["legacy", "async_png"],
)
def test_real_gpu_interrupt_restart_resume_encode_only_and_download(
    tmp_path: Path, policy: RenderSpeedupPolicy
) -> None:
    root = tmp_path / "projects"
    store1 = FilesystemProjectStore(root)
    client1 = TestClient(create_app(store=store1, render_speedup_policy=policy))
    pid = str(
        client1.post("/api/projects", json={"name": "GPU Restart Resume"}).json()["project_id"]
    )
    up = client1.post(
        f"/api/projects/{pid}/assets",
        files={"audio": ("gpu.wav", _synth_wav_bytes(duration_sec=1.2), "audio/wav")},
        data={"auto_analyze": "true"},
    )
    assert up.status_code == 200, up.text
    req = {"preset": "1080p30", "width": 640, "height": 360, "fps": 24, "resume": True}
    assert client1.post(f"/api/projects/{pid}/render", json=req).status_code == 202
    stopped = _interrupt_after_min_frames(client1, pid, min_frames=3)
    assert stopped["status"] != "failed", stopped.get("error")
    _assert_quiescent(store1, pid, stopped)
    frames_dir, expected_valid = _simulate_crash_with_corrupt_frame(
        store1, pid, str(stopped["frames_dir_relpath"])
    )

    store2 = FilesystemProjectStore(root)
    client2 = TestClient(create_app(store=store2))
    recovered = client2.get(f"/api/projects/{pid}/render").json()["render_state"]
    assert (recovered["status"], recovered["phase"]) == ("cancelled", "interrupted")
    assert recovered["valid_frames"] == expected_valid
    assert not (frames_dir / "frame_00029.part.png").exists()

    assert client2.post(f"/api/projects/{pid}/render", json=req).status_code == 202
    resumed = _wait_http_render(client2, pid)
    assert resumed["status"] == "completed", resumed.get("error")
    assert resumed["resumed"] is True and resumed["skipped_frames"] == expected_valid

    mp4_path = store2.resolve_asset_path(pid, str(resumed["output_relpath"]))
    mp4_path.unlink()
    assert (
        client2.post(f"/api/projects/{pid}/render", json={**req, "encode_only": True}).status_code
        == 202
    )
    encoded = _wait_http_render(client2, pid)
    assert encoded["status"] == "completed", encoded.get("error")
    dl = client2.get(str(encoded["output_url"]))
    assert dl.status_code == 200 and dl.headers["content-type"].startswith("video/mp4")
    probe = probe_media(mp4_path)
    validate_mp4_spec(
        probe, expected_width=640, expected_height=360, expected_fps=24, expected_duration_sec=1.2
    )
    verify_mp4_decoded_frames(mp4_path, expected_size=(640, 360), duration_sec=1.2)
