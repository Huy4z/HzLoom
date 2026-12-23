"""Fast frame-aligned multi-band FFT audio analyzer for HzLoom 2.0."""

from __future__ import annotations

import json
import math
import subprocess
from pathlib import Path

import librosa
import mutagen
import numpy as np
from numpy.typing import NDArray
from PIL import Image
from scipy.fft import rfft, rfftfreq

from hzloom.models import (
    AudioFeatures,
    AudioStemsExtension,
    ClimaxWindow,
    TrackMetadata,
)

ANALYSIS_SR = 44100
N_FFT = 4096
DEFAULT_PALETTE = ["#FF2244", "#38E4FF", "#101420"]


def _probe_audio_stream(audio_path: Path) -> tuple[float, int, int, bool]:
    """Return (duration_sec, sample_rate, channels, has_attached_pic) via ffprobe."""
    cmd = [
        "ffprobe",
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(audio_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed for {audio_path}: {proc.stderr}")

    data = json.loads(proc.stdout)
    streams = data.get("streams", [])
    audio_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if audio_stream is None:
        raise ValueError(f"No audio stream found in {audio_path}")

    has_attached_pic = any(s.get("disposition", {}).get("attached_pic") == 1 for s in streams)
    fmt = data.get("format", {})
    duration_raw = audio_stream.get("duration") or fmt.get("duration")
    if duration_raw is None:
        raise ValueError(f"Could not determine duration for {audio_path}")

    duration_sec = float(duration_raw)
    sample_rate = int(audio_stream.get("sample_rate", ANALYSIS_SR))
    channels = int(audio_stream.get("channels", 2))
    return duration_sec, sample_rate, channels, has_attached_pic


def _extract_tag_text(tags: object, keys: tuple[str, ...]) -> str | None:
    if not isinstance(tags, dict):
        # Mutagen tag containers support mapping-style access via .get / __contains__.
        pass
    for key in keys:
        try:
            value = tags.get(key)  # type: ignore[attr-defined]
        except Exception:
            value = None
        if not value:
            continue
        if isinstance(value, (list, tuple)):
            raw = str(value[0]).strip()
        elif hasattr(value, "text") and value.text:
            raw = str(value.text[0]).strip()
        else:
            raw = str(value).strip()
        if raw:
            return raw
    return None


def _parse_filename_artist_title(stem: str) -> tuple[str, str]:
    for sep in (" - ", " — ", " – "):
        if sep in stem:
            left, right = stem.split(sep, maxsplit=1)
            artist = left.strip() or "Unknown Artist"
            title = right.strip() or stem.strip()
            return artist, title
    return "Unknown Artist", stem.strip() or "Untitled"


def extract_track_metadata(audio_path: Path) -> TrackMetadata:
    """Extract track metadata from audio tags with clean filename fallback."""
    duration_sec, sample_rate, channels, has_attached_pic = _probe_audio_stream(audio_path)

    tag_title: str | None = None
    tag_artist: str | None = None
    tag_genre: str | None = None
    has_embedded_cover = has_attached_pic

    try:
        mfile = mutagen.File(str(audio_path))
    except Exception:
        mfile = None

    if mfile is not None and getattr(mfile, "tags", None):
        tags = mfile.tags
        tag_title = _extract_tag_text(tags, ("TIT2", "title", "\xa9nam"))
        tag_artist = _extract_tag_text(tags, ("TPE1", "artist", "\xa9ART"))
        tag_genre = _extract_tag_text(tags, ("TCON", "genre", "\xa9gen"))
        try:
            tag_keys = list(tags.keys())
            cover_keys = {"covr", "METADATA_BLOCK_PICTURE"}
            if any(str(k).startswith("APIC") or str(k) in cover_keys for k in tag_keys):
                has_embedded_cover = True
        except Exception:
            pass

    fallback_artist, fallback_title = _parse_filename_artist_title(audio_path.stem)
    if tag_title and tag_artist:
        title = tag_title
        artist = tag_artist
        source = "tags"
    else:
        title = tag_title or fallback_title
        artist = tag_artist or fallback_artist
        source = "filename_fallback"

    return TrackMetadata(
        title=title,
        artist=artist,
        genre=tag_genre or "Electronic",
        duration_sec=round(duration_sec, 4),
        sample_rate=sample_rate,
        channels=channels,
        has_embedded_cover=has_embedded_cover,
        source_filename=audio_path.name,
        metadata_source=source,  # type: ignore[arg-type]
    )


def _decode_mono_f32(audio_path: Path, target_sr: int = ANALYSIS_SR) -> NDArray[np.float32]:
    """Decode any ffmpeg-supported audio file to mono float32 PCM in sub-second time."""
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-i",
        str(audio_path),
        "-f",
        "f32le",
        "-ac",
        "1",
        "-ar",
        str(target_sr),
        "pipe:1",
    ]
    proc = subprocess.run(cmd, capture_output=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(
            f"ffmpeg audio decode failed for {audio_path}: {proc.stderr.decode(errors='replace')}"
        )
    samples = np.frombuffer(proc.stdout, dtype=np.float32)
    if samples.size == 0:
        raise ValueError(f"Decoded audio is empty for {audio_path}")
    return samples.copy()


def _build_log_band_matrix(
    freqs: NDArray[np.float64],
    bands_count: int,
    f_min: float = 32.0,
    f_max: float = 15500.0,
) -> tuple[NDArray[np.float32], NDArray[np.float32]]:
    """Build a (n_bins, bands_count) perceptual filterbank matrix and band center frequencies."""
    edges = np.geomspace(f_min, f_max, bands_count + 2)
    centers = edges[1:-1]
    n_bins = freqs.shape[0]
    weights = np.zeros((n_bins, bands_count), dtype=np.float32)

    for b in range(bands_count):
        lo, mid, hi = float(edges[b]), float(edges[b + 1]), float(edges[b + 2])
        # Triangular perceptual filter across FFT bins, with nearest-bin guard for low bass.
        rising = (freqs >= lo) & (freqs <= mid)
        falling = (freqs > mid) & (freqs <= hi)
        if np.any(rising):
            weights[rising, b] = ((freqs[rising] - lo) / max(mid - lo, 1e-6)).astype(np.float32)
        if np.any(falling):
            weights[falling, b] = ((hi - freqs[falling]) / max(hi - mid, 1e-6)).astype(np.float32)
        if float(weights[:, b].sum()) < 1e-5:
            nearest = int(np.argmin(np.abs(freqs - mid)))
            weights[nearest, b] = 1.0
        else:
            # Normalize by sqrt(sum) to balance wide high bands against narrow low bands.
            weights[:, b] /= float(np.sqrt(np.sum(weights[:, b] ** 2)))

    # Pink-noise perceptual tilt (+3.6 dB/oct relative to 240 Hz) so melody & highs stay vivid.
    tilt = np.power(centers / 240.0, 0.36).astype(np.float32)
    weights *= tilt[np.newaxis, :]
    return weights, centers.astype(np.float32)


def _apply_attack_release(
    values: NDArray[np.float32],
    fps: int,
    attack_ms: float,
    release_ms: float,
) -> NDArray[np.float32]:
    """Apply fps-independent asymmetric attack/release envelope smoothing along axis 0."""
    dt_ms = 1000.0 / float(fps)
    alpha_up = float(1.0 - math.exp(-dt_ms / max(attack_ms, 1e-3)))
    alpha_down = float(1.0 - math.exp(-dt_ms / max(release_ms, 1e-3)))

    out = np.empty_like(values, dtype=np.float32)
    curr = values[0].copy()
    out[0] = curr
    for idx in range(1, values.shape[0]):
        target = values[idx]
        rising = target > curr
        alpha = np.where(rising, alpha_up, alpha_down).astype(np.float32)
        curr = curr + alpha * (target - curr)
        out[idx] = curr
    return out


def _normalize_1d(arr: NDArray[np.float32], percentile: float = 98.5) -> NDArray[np.float32]:
    scale = float(np.percentile(arr, percentile))
    if scale < 1e-6:
        scale = float(np.max(arr))
    if scale < 1e-6:
        return np.zeros_like(arr, dtype=np.float32)
    return np.clip(arr / scale, 0.0, 1.0).astype(np.float32)


def _detect_climax_window(
    loudness: NDArray[np.float32],
    sub_bass: NDArray[np.float32],
    bass: NDArray[np.float32],
    onset: NDArray[np.float32],
    beat_times: list[float],
    fps: int,
    duration_sec: float,
    climax_duration_sec: float,
) -> ClimaxWindow:
    """Locate the highest-impact interior segment of length `climax_duration_sec`."""
    num_frames = loudness.shape[0]
    effective_dur = min(climax_duration_sec, duration_sec)
    win_frames = max(1, min(num_frames, int(round(effective_dur * fps))))

    composite = (0.45 * loudness + 0.30 * (0.55 * sub_bass + 0.45 * bass) + 0.25 * onset).astype(
        np.float64
    )

    if num_frames <= win_frames:
        score = float(np.clip(np.mean(composite), 0.0, 1.0))
        return ClimaxWindow(
            start_sec=0.0,
            end_sec=round(duration_sec, 4),
            duration_sec=round(duration_sec, 4),
            energy_score=round(score, 4),
        )

    cumsum = np.concatenate([[0.0], np.cumsum(composite)])
    window_means = (cumsum[win_frames:] - cumsum[:-win_frames]) / float(win_frames)

    margin = int(0.08 * num_frames) if duration_sec >= 24.0 else 0
    lo = min(margin, max(0, window_means.shape[0] - 1))
    hi = max(lo + 1, window_means.shape[0] - margin)
    search_slice = window_means[lo:hi]

    best_rel = int(np.argmax(search_slice))
    best_frame = lo + best_rel
    best_score = float(window_means[best_frame])
    best_start_sec = best_frame / float(fps)

    # Gently snap start to an adjacent beat if it retains >=95% of peak score.
    if beat_times:
        max_start = max(0.0, duration_sec - effective_dur)
        candidates = [
            bt for bt in beat_times if abs(bt - best_start_sec) <= 0.35 and 0.0 <= bt <= max_start
        ]
        if candidates:
            nearest_bt = min(candidates, key=lambda b: abs(b - best_start_sec))
            bt_frame = min(int(round(nearest_bt * fps)), window_means.shape[0] - 1)
            if float(window_means[bt_frame]) >= best_score * 0.95:
                best_start_sec = nearest_bt
                best_score = float(window_means[bt_frame])

    end_sec = min(duration_sec, best_start_sec + effective_dur)
    return ClimaxWindow(
        start_sec=round(best_start_sec, 3),
        end_sec=round(end_sec, 3),
        duration_sec=round(end_sec - best_start_sec, 3),
        energy_score=round(float(np.clip(best_score, 0.0, 1.0)), 4),
    )


def extract_cover_palette(cover_path: Path | None) -> list[str]:
    """Extract 3 representative hex colors from a cover image, or return default palette."""
    if cover_path is None or not cover_path.is_file():
        return list(DEFAULT_PALETTE)
    try:
        with Image.open(cover_path) as img:
            rgb = img.convert("RGB").resize((64, 64))
            quantized = rgb.quantize(colors=4, method=Image.Quantize.MEDIANCUT)
            palette_raw = quantized.getpalette() or []
            colors: list[tuple[int, int, int]] = []
            for idx in range(0, min(12, len(palette_raw)), 3):
                colors.append((palette_raw[idx], palette_raw[idx + 1], palette_raw[idx + 2]))
            if not colors:
                return list(DEFAULT_PALETTE)

            # Sort vivid accent first, then secondary, then darkest background tone.
            def _sat_score(c: tuple[int, int, int]) -> float:
                hi_c, lo_c = max(c), min(c)
                return (hi_c - lo_c) * (0.4 + 0.6 * (hi_c / 255.0))

            by_vivid = sorted(colors, key=_sat_score, reverse=True)
            darkest = min(colors, key=lambda c: c[0] * 0.299 + c[1] * 0.587 + c[2] * 0.114)
            chosen = [by_vivid[0], by_vivid[min(1, len(by_vivid) - 1)], darkest]
            return [f"#{r:02X}{g:02X}{b:02X}" for r, g, b in chosen]
    except Exception:
        return list(DEFAULT_PALETTE)


def analyze_audio(
    audio_path: str | Path,
    *,
    fps: int = 60,
    bands_count: int = 64,
    climax_duration_sec: float = 5.0,
    cover_path: str | Path | None = None,
) -> AudioFeatures:
    """Analyze a local audio file into frame-aligned FFT bands, BPM, and climax window."""
    path = Path(audio_path)
    if not path.is_file():
        raise FileNotFoundError(f"Audio file not found: {path}")

    metadata = extract_track_metadata(path)
    samples = _decode_mono_f32(path, target_sr=ANALYSIS_SR)
    actual_duration = float(samples.shape[0]) / float(ANALYSIS_SR)
    duration_sec = metadata.duration_sec if metadata.duration_sec > 0 else actual_duration

    num_frames = max(1, int(round(duration_sec * fps)))
    half = N_FFT // 2
    padded = np.pad(samples, (half, half), mode="constant")
    window = np.hanning(N_FFT).astype(np.float32)

    freqs = rfftfreq(N_FFT, d=1.0 / ANALYSIS_SR)
    band_matrix, band_centers = _build_log_band_matrix(freqs, bands_count=bands_count)

    # Frame center indices in `padded` (shifted by `half`).
    frame_positions = (np.arange(num_frames, dtype=np.float64) + 0.5) * (ANALYSIS_SR / fps)
    centers = np.round(frame_positions).astype(np.int64)
    centers = np.clip(centers, 0, max(0, samples.shape[0] - 1))

    raw_bands = np.empty((num_frames, bands_count), dtype=np.float32)
    raw_rms = np.empty(num_frames, dtype=np.float32)

    chunk_size = 2048
    offsets = np.arange(N_FFT, dtype=np.int64)[np.newaxis, :]
    for start in range(0, num_frames, chunk_size):
        end = min(num_frames, start + chunk_size)
        idx_mat = centers[start:end, np.newaxis] + offsets
        frames = padded[idx_mat]
        raw_rms[start:end] = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)
        windowed = frames * window[np.newaxis, :]
        spec = np.abs(rfft(windowed, axis=1, workers=-1)).astype(np.float32)
        # Scale by 2/N_FFT so amplitudes are invariant to FFT length.
        spec *= 2.0 / float(N_FFT)
        raw_bands[start:end] = spec @ band_matrix

    # Perceptual log compression + hybrid global/per-band normalization.
    log_bands = np.log1p(raw_bands * 32.0).astype(np.float32)
    global_ref = float(np.percentile(log_bands, 98.5))
    if global_ref < 1e-6:
        global_ref = max(float(np.max(log_bands)), 1e-6)
    band_refs = np.percentile(log_bands, 98.5, axis=0).astype(np.float32)
    blended_ref = np.maximum(0.65 * global_ref + 0.35 * band_refs, 1e-6)
    norm_bands = np.clip(log_bands / blended_ref[np.newaxis, :], 0.0, 1.0).astype(np.float32)

    # Mild power shaping makes quiet noise floor clean while keeping drops dramatic.
    shaped_bands = np.power(norm_bands, 1.18).astype(np.float32)

    # Smooth temporal envelopes: fast responsive primary bands + slower dramatic peak-hold layer.
    smooth_bands = _apply_attack_release(shaped_bands, fps=fps, attack_ms=16.0, release_ms=115.0)
    peak_bands = _apply_attack_release(shaped_bands, fps=fps, attack_ms=10.0, release_ms=340.0)
    peak_bands = np.maximum(peak_bands, smooth_bands)

    # Frequency-band scalar drivers.
    sub_mask = band_centers < 85.0
    bass_mask = (band_centers >= 85.0) & (band_centers < 260.0)
    mid_mask = (band_centers >= 260.0) & (band_centers < 2600.0)
    high_mask = band_centers >= 2600.0

    sub_bass = _normalize_1d(np.mean(smooth_bands[:, sub_mask], axis=1))
    bass = _normalize_1d(np.mean(smooth_bands[:, bass_mask], axis=1))
    mids = _normalize_1d(np.mean(smooth_bands[:, mid_mask], axis=1))
    highs = _normalize_1d(np.mean(smooth_bands[:, high_mask], axis=1))

    loudness_raw = _apply_attack_release(
        np.log1p(raw_rms * 18.0).astype(np.float32), fps=fps, attack_ms=20.0, release_ms=140.0
    )
    loudness = _normalize_1d(loudness_raw, percentile=98.0)

    # Positive spectral flux emphasizing kicks & snares for micro-shake and dispersion punch.
    flux_diff = np.maximum(0.0, np.diff(shaped_bands, axis=0, prepend=shaped_bands[:1]))
    flux_weights = np.where(band_centers < 400.0, 1.8, 1.0).astype(np.float32)
    raw_onset = np.mean(flux_diff * flux_weights[np.newaxis, :], axis=1).astype(np.float32)
    onset_smooth = _apply_attack_release(raw_onset, fps=fps, attack_ms=8.0, release_ms=85.0)
    onset_strength = _normalize_1d(onset_smooth, percentile=99.0)

    # Fast BPM & beat tracking on 22.05 kHz decimated view.
    y_22k = samples[::2]
    sr_22k = ANALYSIS_SR // 2
    onset_env = librosa.onset.onset_strength(y=y_22k, sr=sr_22k, hop_length=512)
    tempo_raw, beat_frames = librosa.beat.beat_track(
        onset_envelope=onset_env, sr=sr_22k, hop_length=512
    )
    tempo_arr = np.asarray(tempo_raw, dtype=np.float64).reshape(-1)
    bpm = float(tempo_arr[0]) if tempo_arr.size > 0 and tempo_arr[0] > 0 else 120.0
    beat_times_arr = librosa.frames_to_time(beat_frames, sr=sr_22k, hop_length=512)
    beat_times = [round(float(t), 4) for t in beat_times_arr if 0.0 <= float(t) <= duration_sec]

    climax = _detect_climax_window(
        loudness=loudness,
        sub_bass=sub_bass,
        bass=bass,
        onset=onset_strength,
        beat_times=beat_times,
        fps=fps,
        duration_sec=duration_sec,
        climax_duration_sec=climax_duration_sec,
    )

    cover_palette = extract_cover_palette(Path(cover_path) if cover_path else None)

    return AudioFeatures(
        schema_version="1.0",
        fps=fps,
        num_frames=num_frames,
        bands_count=bands_count,
        metadata=metadata,
        bpm=round(bpm, 2),
        beat_times=beat_times,
        climax=climax,
        loudness=np.round(loudness, 4).tolist(),
        sub_bass=np.round(sub_bass, 4).tolist(),
        bass=np.round(bass, 4).tolist(),
        mids=np.round(mids, 4).tolist(),
        highs=np.round(highs, 4).tolist(),
        onset_strength=np.round(onset_strength, 4).tolist(),
        fft_bands=np.round(smooth_bands, 4).tolist(),
        fft_peaks=np.round(peak_bands, 4).tolist(),
        cover_palette=cover_palette,
        stems=AudioStemsExtension(),
    )
