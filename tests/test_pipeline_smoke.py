"""End-to-end real hardware smoke test (Ubuntu 26.04 + Blender 5.x RTX 4060 + FFmpeg NVENC)."""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from hzloom.models import PreviewRenderConfig
from hzloom.pipeline import run_preview_pipeline


def _write_short_beat_wav(path: Path, sr: int = 44100, duration_sec: float = 4.0) -> None:
    n = int(sr * duration_sec)
    t = np.arange(n, dtype=np.float64) / sr
    beat_phase = t % 0.5
    kick = 0.72 * np.exp(-beat_phase * 18.0) * np.sin(2.0 * math.pi * 60.0 * t)
    synth = 0.25 * np.sin(2.0 * math.pi * 520.0 * t) + 0.14 * np.sin(2.0 * math.pi * 4200.0 * t)
    sig = np.clip(kick + synth, -0.95, 0.95).astype(np.float32)
    sf.write(str(path), np.stack([sig, sig], axis=-1), sr, subtype="PCM_16")


@pytest.mark.gpu
def test_end_to_end_pipeline_rejects_start_beyond_track_duration(tmp_path: Path) -> None:
    audio_path = tmp_path / "Short Artist - Bounds.wav"
    _write_short_beat_wav(audio_path, duration_sec=2.0)
    cfg = PreviewRenderConfig(width=640, height=360, fps=24, start_sec=5.0, duration_sec=1.0)
    with pytest.raises(ValueError, match="start_sec"):
        run_preview_pipeline(audio_path=audio_path, output_dir=tmp_path / "bad", config=cfg)


@pytest.mark.gpu
def test_end_to_end_real_gpu_pipeline_produces_verified_single_frame_and_bt709_mp4(
    tmp_path: Path,
) -> None:
    audio_path = tmp_path / "Smoke Artist - Neon Pulse.wav"
    _write_short_beat_wav(audio_path, duration_sec=4.0)
    out_dir = tmp_path / "run"

    cfg = PreviewRenderConfig(
        width=640,
        height=360,
        fps=24,
        duration_sec=1.0,
        eevee_samples=4,
    )
    result = run_preview_pipeline(audio_path=audio_path, output_dir=out_dir, config=cfg)

    assert Path(result.audio_features_json).is_file()
    assert Path(result.scene_blend).is_file()
    assert Path(result.preview_frame_png).is_file()
    assert Path(result.preview_mp4).is_file()

    assert result.gpu.blender_version.startswith("5.")
    assert result.gpu.is_nvidia_discrete is True
    assert result.gpu.is_software_fallback is False

    assert result.media.video_codec == "h264"
    assert result.media.width == 640
    assert result.media.height == 360
    assert abs(result.media.fps - 24.0) < 0.1
    assert result.media.color_space == "bt709"
    assert result.media.color_primaries == "bt709"
    assert result.media.color_transfer == "bt709"
    assert result.media.color_range == "tv"
    assert result.media.audio_codec == "aac"
    assert result.media.av_sync_delta_sec is not None
    assert result.media.av_sync_delta_sec <= 0.12
