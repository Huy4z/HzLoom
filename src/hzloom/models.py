"""Domain models for HzLoom 2.0 (aligned with GLOSSARY.md and Spec #10)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator


class TrackMetadata(BaseModel):
    """Extracted metadata for a local audio track (with filename fallback)."""

    title: str = Field(min_length=1)
    artist: str = Field(min_length=1)
    genre: str = Field(default="Electronic", min_length=1)
    duration_sec: float = Field(gt=0.0)
    sample_rate: int = Field(gt=0)
    channels: int = Field(default=2, ge=1)
    has_embedded_cover: bool = False
    source_filename: str = Field(min_length=1)
    metadata_source: Literal["tags", "filename_fallback"] = "filename_fallback"


class ClimaxWindow(BaseModel):
    """Automatically detected highest-energy preview segment."""

    start_sec: float = Field(ge=0.0)
    end_sec: float = Field(gt=0.0)
    duration_sec: float = Field(gt=0.0)
    energy_score: float = Field(ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _validate_bounds(self) -> ClimaxWindow:
        if self.end_sec <= self.start_sec:
            raise ValueError("climax end_sec must be greater than start_sec")
        return self


class AudioStemsExtension(BaseModel):
    """Reserved extension slot for optional Demucs 4-stem audio separation."""

    enabled: bool = False
    drums: list[float] | None = None
    bass: list[float] | None = None
    vocals: list[float] | None = None
    other: list[float] | None = None


class AudioFeatures(BaseModel):
    """Structured frame-aligned audio analysis output (`AudioFeatures`)."""

    schema_version: str = "1.0"
    fps: int = Field(ge=1, le=240)
    num_frames: int = Field(ge=1)
    bands_count: int = Field(ge=8, le=256)
    metadata: TrackMetadata
    bpm: float = Field(gt=0.0)
    beat_times: list[float] = Field(default_factory=list)
    climax: ClimaxWindow
    loudness: list[float]
    sub_bass: list[float]
    bass: list[float]
    mids: list[float]
    highs: list[float]
    onset_strength: list[float]
    fft_bands: list[list[float]]
    fft_peaks: list[list[float]]
    cover_palette: list[str] = Field(default_factory=lambda: ["#FF2244", "#38E4FF", "#101420"])
    stems: AudioStemsExtension = Field(default_factory=AudioStemsExtension)

    @model_validator(mode="after")
    def _validate_frame_alignment(self) -> AudioFeatures:
        expected = self.num_frames
        scalar_series = {
            "loudness": self.loudness,
            "sub_bass": self.sub_bass,
            "bass": self.bass,
            "mids": self.mids,
            "highs": self.highs,
            "onset_strength": self.onset_strength,
        }
        for name, values in scalar_series.items():
            if len(values) != expected:
                raise ValueError(f"{name} length {len(values)} != num_frames {expected}")
        if len(self.fft_bands) != expected or len(self.fft_peaks) != expected:
            raise ValueError("fft_bands and fft_peaks must match num_frames")
        if self.fft_bands and len(self.fft_bands[0]) != self.bands_count:
            raise ValueError("fft_bands width must match bands_count")
        if self.fft_peaks and len(self.fft_peaks[0]) != self.bands_count:
            raise ValueError("fft_peaks width must match bands_count")
        return self


class GpuProbeResult(BaseModel):
    """Runtime verification of Blender 5.x GPU execution device."""

    blender_path: str
    blender_version: str
    gpu_backend: str
    gpu_renderer: str
    gpu_vendor: str
    is_nvidia_discrete: bool
    is_software_fallback: bool


class MediaProbeResult(BaseModel):
    """Verified media specification extracted via ffprobe."""

    path: str
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    fps: float = Field(gt=0.0)
    video_codec: str
    pixel_format: str
    color_space: str | None = None
    color_primaries: str | None = None
    color_transfer: str | None = None
    color_range: str | None = None
    video_duration_sec: float = Field(gt=0.0)
    nb_video_frames: int = Field(ge=1)
    audio_codec: str | None = None
    audio_sample_rate: int | None = None
    audio_channels: int | None = None
    audio_duration_sec: float | None = None
    av_sync_delta_sec: float | None = None


class PreviewRenderConfig(BaseModel):
    """Configuration for rendering single-frame or short audio-synced previews."""

    template_id: str = "cyber-hud"
    width: int = Field(default=1920, ge=320, le=3840)
    height: int = Field(default=1080, ge=180, le=2160)
    fps: int = Field(default=60, ge=24, le=120)
    start_sec: float | None = Field(default=None, ge=0.0)
    duration_sec: float = Field(default=5.0, gt=0.0, le=60.0)
    eevee_samples: int = Field(default=16, ge=1, le=128)
    cover_path: str | None = None
    background_path: str | None = None
    accent_color: str = "#FF2244"
    secondary_color: str = "#38E4FF"
    bloom_intensity: float = Field(default=0.55, ge=0.0, le=2.0)
    chromatic_aberration: float = Field(default=0.012, ge=0.0, le=0.08)
    bass_shake: float = Field(default=0.45, ge=0.0, le=2.0)
    genre_label: str | None = None
    hud_tag: str = "HZLOOM // BLENDER 5.x GPU ENGINE"
