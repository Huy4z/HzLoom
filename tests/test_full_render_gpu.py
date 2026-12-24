"""Real RTX 4060 GPU smoke test for full-track MP4 render + PNG resume (#15)."""

from __future__ import annotations

import io
import math
import time
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from hzloom.ffmpeg_encoder import probe_media, validate_mp4_spec, verify_mp4_decoded_frames
from hzloom.project_models import CreateProjectRequest
from hzloom.project_service import ProjectService, UploadedPayload
from hzloom.project_store import FilesystemProjectStore
from hzloom.render_service import FullRenderRequest, RenderJobResponse, RenderService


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
