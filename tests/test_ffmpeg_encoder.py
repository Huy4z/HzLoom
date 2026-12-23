"""Tests for FFmpeg NVENC (BT.709) encoding and ffprobe media validation seam."""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from PIL import Image

from hzloom.ffmpeg_encoder import (
    MediaValidationError,
    encode_frames_nvenc,
    probe_media,
    validate_mp4_spec,
)


def _create_synthetic_frames_and_audio(
    tmp_path: Path, *, width: int = 640, height: int = 360, fps: int = 30, duration_sec: float = 1.0
) -> tuple[Path, Path]:
    frames_dir = tmp_path / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    n_frames = int(round(duration_sec * fps))
    for i in range(n_frames):
        arr = np.zeros((height, width, 3), dtype=np.uint8)
        arr[:, :, 0] = (40 + i * 5) % 255
        arr[:, :, 1] = 28
        arr[:, :, 2] = 72
        # Add crisp bright rectangle to guarantee non-black content
        arr[height // 3 : 2 * height // 3, width // 4 : 3 * width // 4, :] = (240, 40, 70)
        Image.fromarray(arr, mode="RGB").save(frames_dir / f"frame_{i + 1:05d}.png")

    sr = 48000
    t = np.arange(int(sr * (duration_sec + 2.0)), dtype=np.float32) / sr
    tone = 0.25 * np.sin(2.0 * math.pi * 440.0 * t).astype(np.float32)
    audio_path = tmp_path / "tone.wav"
    sf.write(str(audio_path), np.stack([tone, tone], axis=-1), sr, subtype="PCM_16")
    return frames_dir, audio_path


@pytest.mark.gpu
def test_encode_frames_nvenc_produces_bt709_h264_synced_mp4(tmp_path: Path) -> None:
    frames_dir, audio_path = _create_synthetic_frames_and_audio(
        tmp_path, width=640, height=360, fps=30, duration_sec=1.0
    )
    out_mp4 = tmp_path / "preview.mp4"

    probe = encode_frames_nvenc(
        frames_dir=frames_dir,
        audio_path=audio_path,
        output_mp4=out_mp4,
        fps=30,
        start_sec=0.5,
        duration_sec=1.0,
    )

    assert out_mp4.is_file()
    assert probe.video_codec == "h264"
    assert probe.pixel_format == "yuv420p"
    assert probe.width == 640
    assert probe.height == 360
    assert abs(probe.fps - 30.0) < 0.05
    assert probe.color_space == "bt709"
    assert probe.color_primaries == "bt709"
    assert probe.color_transfer == "bt709"
    assert probe.color_range == "tv"
    assert probe.audio_codec == "aac"
    assert probe.av_sync_delta_sec is not None
    assert probe.av_sync_delta_sec <= 0.10

    # Validation helper passes on compliant MP4 and rejects mismatched expectations.
    validate_mp4_spec(
        probe, expected_width=640, expected_height=360, expected_fps=30, expected_duration_sec=1.0
    )
    with pytest.raises(MediaValidationError, match="resolution"):
        validate_mp4_spec(
            probe,
            expected_width=1920,
            expected_height=1080,
            expected_fps=30,
            expected_duration_sec=1.0,
        )

    # Re-probing directly from file yields identical metadata.
    reprobed = probe_media(out_mp4)
    assert reprobed.color_primaries == "bt709"
    assert reprobed.nb_video_frames == 30
