"""Structured VisualComponents schema and TemplatePack manifest contracts (HzLoom 2.0)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from hzloom.models import (
    HexColor,
    NormalizedRect,
    PreviewRenderConfig,
    TemplateDefaults,
    TemplateLayout,
)

TEMPLATE_ID_PATTERN = r"^[a-z0-9][a-z0-9_-]*$"

BackgroundMode = Literal["artwork", "blurred_cover"]
CoverShape = Literal["square", "circle", "hidden"]
SpectrumStyle = Literal["bars", "waveform", "radial", "particles"]
TextOverlayStyle = Literal["hud", "artistic", "hidden"]

_LEGACY_PREVIEW_DEFAULTS = PreviewRenderConfig()


def _validate_rect_inside_canvas(rect: NormalizedRect, field_name: str) -> None:
    if rect.x + rect.w > 1.001 or rect.y + rect.h > 1.001:
        raise ValueError(
            f"{field_name} exceeds normalized [0, 1] canvas bounds: "
            f"x+w={rect.x + rect.w:.4f}, y+h={rect.y + rect.h:.4f}"
        )


class BackgroundComponent(BaseModel):
    """Group 1: Background presentation, blur strength, and bass breathing scale."""

    model_config = ConfigDict(extra="forbid")

    mode: BackgroundMode = "blurred_cover"
    blur_strength: float = Field(default=0.65, ge=0.0, le=1.0)
    bass_zoom_strength: float = Field(default=0.80, ge=0.0, le=2.0)


class CoverComponent(BaseModel):
    """Group 2: Cover frame geometry (square / circle / hidden), layout, and halo."""

    model_config = ConfigDict(extra="forbid")

    shape: CoverShape = "square"
    rect: NormalizedRect = Field(
        default_factory=lambda: NormalizedRect(x=0.028, y=0.395, w=0.253125, h=0.450)
    )
    show_border: bool = True
    glow_enabled: bool = True

    @model_validator(mode="after")
    def _check_rect(self) -> CoverComponent:
        _validate_rect_inside_canvas(self.rect, "cover.rect")
        return self


class SpectrumComponent(BaseModel):
    """Group 3: Audio spectrum visual style, layout region, colors, and sensitivity."""

    model_config = ConfigDict(extra="forbid")

    style: SpectrumStyle = "waveform"
    rect: NormalizedRect = Field(
        default_factory=lambda: NormalizedRect(x=0.415, y=0.435, w=0.530, h=0.343)
    )
    primary_color: HexColor = "#FF0A28"
    secondary_color: HexColor = "#38E4FF"
    sensitivity: float = Field(default=1.0, ge=0.2, le=2.5)

    @model_validator(mode="after")
    def _check_rect(self) -> SpectrumComponent:
        _validate_rect_inside_canvas(self.rect, "spectrum.rect")
        return self


class TextOverlayComponent(BaseModel):
    """Group 4: Track typography overlay (Cyber HUD card / artistic title / hidden)."""

    model_config = ConfigDict(extra="forbid")

    style: TextOverlayStyle = "hud"
    rect: NormalizedRect = Field(
        default_factory=lambda: NormalizedRect(x=0.392, y=0.112, w=0.576, h=0.780)
    )
    title: str | None = Field(default=None, max_length=160)
    artist: str | None = Field(default=None, max_length=160)
    genre: str | None = Field(default=None, max_length=80)
    primary_color: HexColor = "#F5F8FF"
    show_progress: bool = True

    @model_validator(mode="after")
    def _check_rect(self) -> TextOverlayComponent:
        _validate_rect_inside_canvas(self.rect, "text_overlay.rect")
        return self


class EffectsComponent(BaseModel):
    """Group 5: Optical post-processing and ambient 3D particle controls."""

    model_config = ConfigDict(extra="forbid")

    bloom_intensity: float = Field(default=0.34, ge=0.0, le=2.0)
    floating_particles: bool = True
    bass_shake: float = Field(default=0.45, ge=0.0, le=2.0)
    chromatic_aberration: float = Field(default=0.012, ge=0.0, le=0.08)


class VisualComponents(BaseModel):
    """Unified 5-group configurable visual components contract (`VisualComponents`)."""

    model_config = ConfigDict(extra="forbid")

    background: BackgroundComponent = Field(default_factory=BackgroundComponent)
    cover: CoverComponent = Field(default_factory=CoverComponent)
    spectrum: SpectrumComponent = Field(default_factory=SpectrumComponent)
    text_overlay: TextOverlayComponent = Field(default_factory=TextOverlayComponent)
    effects: EffectsComponent = Field(default_factory=EffectsComponent)


class TemplateSceneContract(BaseModel):
    """Named Blender object and Compositor node hooks exposed by a compliant TemplatePack."""

    model_config = ConfigDict(extra="forbid")

    camera: str = "HZ_Camera"
    backdrop: str = "HZ_Backdrop"
    hud_backplate: str = "HZ_HudBackplate"
    cover_art: str = "HZ_CoverArt"
    cover_glow: str = "HZ_CoverGlow"
    particles: str = "HZ_Particles"
    progress_fill: str = "HZ_ProgressFill"
    progress_head: str = "HZ_ProgressHead"
    compositor_hud_node: str = "HZ_Comp_HudForeground"
    compositor_timecode_node: str = "HZ_Comp_Timecode"
    compositor_bloom_node: str = "HZ_Comp_Bloom"
    compositor_streaks_node: str = "HZ_Comp_Streaks"
    compositor_post_glow_node: str = "HZ_Comp_PostGlow"
    compositor_shake_node: str = "HZ_Comp_CameraShake"
    compositor_lens_node: str = "HZ_Comp_LensDist"


class TemplatePackAssets(BaseModel):
    """Optional template-bundled font, vector, and thumbnail asset paths (relative to pack root)."""

    model_config = ConfigDict(extra="forbid")

    fonts: dict[str, str] = Field(default_factory=dict)
    vectors: dict[str, str] = Field(default_factory=dict)
    preview_thumbnail: str | None = None


class TemplatePackManifest(BaseModel):
    """Standardized TemplatePack `manifest.json` contract (backward-compatible with v1.0)."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0", "2.0"] = "2.0"
    template_id: str = Field(min_length=1, pattern=TEMPLATE_ID_PATTERN)
    version: str = Field(min_length=1)
    name: str = Field(min_length=1)
    description: str = ""
    style_tags: list[str] = Field(default_factory=list)
    aspect_ratio: str = "16:9"
    default_resolution: tuple[int, int] = (1920, 1080)
    default_fps: int = Field(default=60, ge=1, le=240)
    entry_blend: str = "master.blend"
    build_script: str | None = None
    render_script: str | None = None
    layout: TemplateLayout
    defaults: TemplateDefaults = Field(default_factory=TemplateDefaults)
    default_components: VisualComponents | None = None
    assets: TemplatePackAssets = Field(default_factory=TemplatePackAssets)
    scene_contract: TemplateSceneContract = Field(default_factory=TemplateSceneContract)

    @field_validator("default_resolution")
    @classmethod
    def _validate_resolution(cls, val: tuple[int, int]) -> tuple[int, int]:
        if val[0] < 320 or val[1] < 180:
            raise ValueError(f"default_resolution must be >= 320x180, got {val}")
        return val

    def resolved_default_components(self) -> VisualComponents:
        """Return default `VisualComponents`, synthesizing from v1 layout/defaults when omitted."""
        if self.default_components is not None:
            return self.default_components.model_copy(deep=True)
        return VisualComponents(
            background=BackgroundComponent(
                mode="blurred_cover",
                blur_strength=0.65,
                bass_zoom_strength=0.80,
            ),
            cover=CoverComponent(
                shape="square",
                rect=self.layout.cover_box.model_copy(deep=True),
                show_border=True,
                glow_enabled=True,
            ),
            spectrum=SpectrumComponent(
                style="waveform",
                rect=self.layout.spectrum_box.model_copy(deep=True),
                primary_color=self.defaults.accent_color,
                secondary_color=self.defaults.secondary_color,
                sensitivity=1.0,
            ),
            text_overlay=TextOverlayComponent(
                style="hud",
                rect=self.layout.hud_panel.model_copy(deep=True),
                primary_color="#F5F8FF",
                show_progress=True,
            ),
            effects=EffectsComponent(
                bloom_intensity=self.defaults.bloom_intensity,
                floating_particles=True,
                bass_shake=self.defaults.bass_shake,
                chromatic_aberration=self.defaults.chromatic_aberration,
            ),
        )


def _deep_merge_dict(base: dict[str, Any], patch: Mapping[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = dict(base)
    for key, value in patch.items():
        existing = merged.get(key)
        if isinstance(existing, dict) and isinstance(value, Mapping):
            merged[key] = _deep_merge_dict(existing, value)
        else:
            merged[key] = value
    return merged


def resolve_visual_components(
    manifest: TemplatePackManifest,
    *,
    overrides: VisualComponents | Mapping[str, Any] | None = None,
    preview_config: PreviewRenderConfig | None = None,
) -> VisualComponents:
    """Resolve final validated `VisualComponents` from template defaults, legacy config, & patch.

    Legacy `PreviewRenderConfig` fields only override template defaults when their values differ
    from `PreviewRenderConfig`'s built-in defaults (preventing JSON round-trips from clobbering
    non-Cyber-HUD templates with Cyber-HUD colors or bloom defaults).
    """
    if isinstance(overrides, VisualComponents):
        return overrides.model_copy(deep=True)

    base = manifest.resolved_default_components().model_dump()

    if preview_config is not None:
        if preview_config.accent_color != _LEGACY_PREVIEW_DEFAULTS.accent_color:
            base["spectrum"]["primary_color"] = preview_config.accent_color
        if preview_config.secondary_color != _LEGACY_PREVIEW_DEFAULTS.secondary_color:
            base["spectrum"]["secondary_color"] = preview_config.secondary_color
        if preview_config.bloom_intensity != _LEGACY_PREVIEW_DEFAULTS.bloom_intensity:
            base["effects"]["bloom_intensity"] = preview_config.bloom_intensity
        if preview_config.chromatic_aberration != _LEGACY_PREVIEW_DEFAULTS.chromatic_aberration:
            base["effects"]["chromatic_aberration"] = preview_config.chromatic_aberration
        if preview_config.bass_shake != _LEGACY_PREVIEW_DEFAULTS.bass_shake:
            base["effects"]["bass_shake"] = preview_config.bass_shake
        if preview_config.genre_label is not None:
            base["text_overlay"]["genre"] = preview_config.genre_label

    if overrides is not None:
        base = _deep_merge_dict(base, overrides)

    return VisualComponents.model_validate(base)
