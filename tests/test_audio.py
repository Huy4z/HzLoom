"""Tests for the fast multi-band FFT audio analysis public seam."""

from __future__ import annotations

import math
import time
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from hzloom.audio import analyze_audio

REAL_TEST_MP3 = Path("temp/Peppsen - A Place Of Our Own.mp3")


def _write_synthetic_track(path: Path, sr: int = 44100, duration_sec: float = 14.0) -> None:
    """Create a 14s synthetic track: quiet 0-5s, loud 120 BPM drop 6-11s, quiet outro."""
    n_samples = int(sr * duration_sec)
    t = np.arange(n_samples, dtype=np.float64) / sr

    # Quiet intro/outro pad (440 Hz low amplitude)
    sig = 0.04 * np.sin(2.0 * math.pi * 440.0 * t)

    # Loud climax region 6.0s -> 11.0s with 120 BPM (0.5s period) kick + bass + synth + hihat
    climax_mask = (t >= 6.0) & (t < 11.0)
    tc = t[climax_mask] - 6.0
    beat_phase = tc % 0.5
    kick_env = np.exp(-beat_phase * 18.0)
    kick = 0.75 * kick_env * np.sin(2.0 * math.pi * (55.0 + 70.0 * np.exp(-beat_phase * 35.0)) * tc)
    lead = 0.28 * np.sin(2.0 * math.pi * 880.0 * tc) + 0.18 * np.sin(2.0 * math.pi * 1320.0 * tc)
    hihat_phase = (tc + 0.25) % 0.5
    hihat = 0.16 * np.exp(-hihat_phase * 40.0) * np.sin(2.0 * math.pi * 6500.0 * tc)
    sig[climax_mask] += kick + lead + hihat

    sig = np.clip(sig, -0.98, 0.98).astype(np.float32)
    stereo = np.stack([sig, sig], axis=-1)
    sf.write(str(path), stereo, sr, subtype="PCM_16")


def test_analyze_audio_extracts_frame_aligned_spectrum_and_climax_on_synthetic_wav(
    tmp_path: Path,
) -> None:
    wav_path = tmp_path / "Synth Artist - Drop Test.wav"
    _write_synthetic_track(wav_path, duration_sec=14.0)

    features = analyze_audio(wav_path, fps=60, bands_count=64, climax_duration_sec=5.0)

    assert features.metadata.artist == "Synth Artist"
    assert features.metadata.title == "Drop Test"
    assert features.metadata.metadata_source == "filename_fallback"
    assert features.metadata.has_embedded_cover is False
    assert abs(features.metadata.duration_sec - 14.0) < 0.05

    assert features.fps == 60
    assert features.bands_count == 64
    assert abs(features.num_frames - 840) <= 2
    assert len(features.fft_bands) == features.num_frames
    assert len(features.fft_peaks) == features.num_frames
    assert features.stems.enabled is False
    assert features.stems.drums is None

    # Climax detector should locate the loud 6s-11s region, not the quiet intro.
    assert 5.0 <= features.climax.start_sec <= 7.0
    assert abs(features.climax.duration_sec - 5.0) < 0.05
    assert features.climax.energy_score > 0.4

    # All normalized envelopes must stay within [0, 1] and climax energy > intro energy.
    intro_loud = float(np.mean(features.loudness[:180]))
    climax_start_idx = int(features.climax.start_sec * features.fps)
    climax_loud = float(np.mean(features.loudness[climax_start_idx : climax_start_idx + 240]))
    assert climax_loud > intro_loud * 2.5
    assert 0.0 <= min(features.loudness) <= max(features.loudness) <= 1.0
    assert features.bpm > 0.0


@pytest.mark.skipif(not REAL_TEST_MP3.exists(), reason="Real test MP3 not present")
def test_analyze_audio_handles_real_untagged_mp3_within_seconds() -> None:
    t0 = time.perf_counter()
    features = analyze_audio(REAL_TEST_MP3, fps=60, bands_count=64, climax_duration_sec=5.0)
    elapsed = time.perf_counter() - t0

    assert elapsed < 12.0, f"Audio analysis too slow: {elapsed:.2f}s"
    assert features.metadata.artist == "Peppsen"
    assert features.metadata.title == "A Place Of Our Own"
    assert features.metadata.metadata_source == "filename_fallback"
    assert features.metadata.has_embedded_cover is False
    assert 235.0 <= features.metadata.duration_sec <= 242.0
    assert 55.0 <= features.bpm <= 220.0
    assert len(features.beat_times) >= 50

    assert abs(features.climax.duration_sec - 5.0) < 0.05
    assert 15.0 <= features.climax.start_sec <= features.metadata.duration_sec - 15.0

    # Verify the climax slice has genuine rhythmic and spectral variation.
    start_f = int(features.climax.start_sec * features.fps)
    end_f = start_f + int(5.0 * features.fps)
    climax_matrix = np.asarray(features.fft_bands[start_f:end_f], dtype=np.float32)
    assert climax_matrix.shape == (300, 64)
    assert float(np.std(climax_matrix)) > 0.08
    assert float(np.max(climax_matrix)) > 0.55
