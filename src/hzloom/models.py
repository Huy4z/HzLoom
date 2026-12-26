"""Domain models for HzLoom 2.0 (aligned with GLOSSARY.md and Spec #10)."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, Field, model_validator

HexColor = Annotated[str, Field(pattern=r"^#[0-9A-Fa-f]{6}$")]


class NormalizedRect(BaseModel):
    """Resolution-independent top-left normalized bounding box in [0, 1]."""

    x: float = Field(ge=0.0, le=1.0)
    y: float = Field(ge=0.0, le=1.0)
    w: float = Field(gt=0.0, le=1.0)
    h: float = Field(gt=0.0, le=1.0)

    @property
    def bounds(self) -> tuple[float, float, float, float]:
        """Return (u0, v0, u1, v1) normalized coordinates."""
        return (self.x, self.y, self.x + self.w, self.y + self.h)


class TemplateLayout(BaseModel):
    """Standardized component layout rectangles loaded from a TemplatePack manifest."""

    hud_panel: NormalizedRect
    cover_box: NormalizedRect
    mini_eq_box: NormalizedRect
    spectrum_box: NormalizedRect
    progress_bar: NormalizedRect


class TemplateDefaults(BaseModel):
    """Default visual tuning parameters from a TemplatePack manifest."""

    accent_color: HexColor = "#FF0A28"
    secondary_color: HexColor = "#38E4FF"
    bloom_intensity: float = Field(default=0.34, ge=0.0, le=2.0)
    chromatic_aberration: float = Field(default=0.012, ge=0.0, le=0.08)
    bass_shake: float = Field(default=0.45, ge=0.0, le=2.0)


class TemplateManifest(BaseModel):
    """Metadata and layout contract for a Blender TemplatePack (`manifest.json`)."""

    template_id: str = Field(min_length=1)
    version: str = Field(min_length=1)
    name: str = Field(min_length=1)
    description: str = ""
    aspect_ratio: str = "16:9"
    default_resolution: tuple[int, int] = (1920, 1080)
    default_fps: int = 60
    layout: TemplateLayout
    defaults: TemplateDefaults = Field(default_factory=TemplateDefaults)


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
    cover_palette: list[HexColor] = Field(default_factory=lambda: ["#FF0A28", "#38E4FF", "#101420"])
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
    """Configuration for rendering single-frame or short audio-synced TruePreview outputs."""

    template_id: str = "cyber-hud"
    width: int = Field(default=1920, ge=320, le=3840)
    height: int = Field(default=1080, ge=180, le=2160)
    fps: int = Field(default=60, ge=24, le=120)
    start_sec: float | None = Field(default=None, ge=0.0)
    duration_sec: float = Field(default=5.0, gt=0.0, le=60.0)
    eevee_samples: int = Field(default=16, ge=1, le=128)
    png_compression: int = Field(default=15, ge=0, le=100)
    cover_path: str | None = None
    background_path: str | None = None
    accent_color: HexColor = "#FF0A28"
    secondary_color: HexColor = "#38E4FF"
    bloom_intensity: float = Field(default=0.34, ge=0.0, le=2.0)
    chromatic_aberration: float = Field(default=0.012, ge=0.0, le=0.08)
    bass_shake: float = Field(default=0.45, ge=0.0, le=2.0)
    genre_label: str | None = None
    hud_tag: str = "HZLOOM // BLENDER 5.x GPU ENGINE"


class TruePreviewResult(BaseModel):
    """Structured output manifest for a complete HzLoom TruePreview run."""

    output_dir: str
    audio_features_json: str
    scene_blend: str
    preview_frame_png: str
    preview_mp4: str
    gpu: GpuProbeResult
    media: MediaProbeResult
    climax_start_sec: float
    climax_end_sec: float
    bpm: float
    timings_sec: dict[str, float]
