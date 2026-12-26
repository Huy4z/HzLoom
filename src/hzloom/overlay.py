"""Unified 2x-supersampled transparent 2D overlay & media-prep pipeline (HzLoom 2.0).

Supports all 5 standardized VisualComponents without any headless browser dependency:
- BackgroundComponent: crisp full-bleed `artwork` or cinema-graded `blurred_cover`
- CoverComponent: `square`, anti-aliased `circle`, or `hidden` with dynamic NormalizedRect
- TextOverlayComponent: Cyber `hud` card (with minimal progress rail), calligraphic `artistic`
  typography (benchmarked against ref-02-anime-ambient), or `hidden`
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from hzloom.models import NormalizedRect, PreviewRenderConfig, TemplateLayout, TrackMetadata
from hzloom.overlay_artistic_text import render_artistic_text_layer
from hzloom.overlay_artwork import (
    composite_custom_overlay,
    draw_cover_decorations,
    prepare_cover_and_background,
)
from hzloom.overlay_hud_card import render_hud_text_layer
from hzloom.overlay_typography import (
    ARTISTIC_FONT_CANDIDATES,
    FONT_CANDIDATES,
    format_timecode,
    hex_to_rgb,
    load_overlay_font,
)
from hzloom.visual_components import CoverComponent, VisualComponents

__all__ = [
    "ARTISTIC_FONT_CANDIDATES",
    "FONT_CANDIDATES",
    "OverlayAssets",
    "build_overlay_assets",
    "compute_cover_bounds",
    "compute_progress_bar_rect",
    "format_timecode",
    "hex_to_rgb",
    "is_cyber_left_wireframe_layout",
]


@dataclass(frozen=True)
class OverlayAssets:
    """Generated transparent 2D overlay layers, timecodes, cover RGBA, and graded backdrop."""

    backplate_png: Path
    foreground_png: Path
    cover_png: Path
    background_png: Path
    timecode_pngs: dict[int, Path]


def compute_cover_bounds(
    cover: CoverComponent, width: int, height: int
) -> tuple[float, float, float, float]:
    """Return normalized (u0, v0, u1, v1) bounds enforcing 1:1 pixel-square cover aspect."""
    u0, v0, u1, v1 = cover.rect.bounds
    if cover.shape == "hidden":
        return (u0, v0, u1, v1)
    box_w_px = (u1 - u0) * float(width)
    box_h_px = (v1 - v0) * float(height)
    side_px = min(box_w_px, box_h_px)
    half_u = (side_px / float(width)) * 0.5
    half_v = (side_px / float(height)) * 0.5
    cu = 0.5 * (u0 + u1)
    cv = 0.5 * (v0 + v1)
    return (cu - half_u, cv - half_v, cu + half_u, cv + half_v)


def is_cyber_left_wireframe_layout(components: VisualComponents) -> bool:
    """Return True when HUD sits on the right and cover occupies Cyber HUD's lower-left slot."""
    return (
        components.text_overlay.style == "hud"
        and components.cover.shape != "hidden"
        and components.cover.rect.x < 0.12
        and components.cover.rect.y >= 0.32
        and components.text_overlay.rect.x >= 0.35
    )


def compute_progress_bar_rect(
    components: VisualComponents, layout: TemplateLayout | None = None
) -> NormalizedRect:
    """Compute the normalized progress rail rect shared by 2D overlay and 3D Blender playhead."""
    tr = components.text_overlay.rect
    if layout is not None:
        hp = layout.hud_panel
        if (
            abs(tr.x - hp.x) < 1e-3
            and abs(tr.y - hp.y) < 1e-3
            and abs(tr.w - hp.w) < 1e-3
            and abs(tr.h - hp.h) < 1e-3
        ):
            bar = layout.progress_bar
            if components.text_overlay.style == "hud":
                max_y = tr.y + tr.h * 0.87
                if bar.y > max_y:
                    return NormalizedRect(x=bar.x, y=max_y, w=bar.w, h=bar.h)
            return bar.model_copy(deep=True)
    if components.text_overlay.style == "hud":
        x_hud = min(0.95, tr.x + tr.w * 0.04)
        y_hud = min(0.92, tr.y + tr.h * 0.85)
        w_hud = max(0.05, min(1.0 - x_hud - 0.01, tr.w * 0.92))
        return NormalizedRect(x=x_hud, y=y_hud, w=w_hud, h=0.006)

    x_art = min(0.92, tr.x + tr.w * 0.02)
    y_art = min(0.92, tr.y + tr.h * 0.86)
    w_art = max(0.08, min(1.0 - x_art - 0.01, tr.w * 0.90))
    return NormalizedRect(x=x_art, y=y_art, w=w_art, h=0.004)


def _render_timecode_layers(
    *,
    out: Path,
    config: PreviewRenderConfig,
    components: VisualComponents,
    w: int,
    h: int,
    time_pos: tuple[int, int],
    f_time: ImageFont.FreeTypeFont | ImageFont.ImageFont,
) -> dict[int, Path]:
    start_sec = config.start_sec if config.start_sec is not None else 0.0
    start_int = max(0, int(math.floor(start_sec)))
    end_int = max(start_int, int(math.floor(start_sec + config.duration_sec)))
    show_tc = components.text_overlay.style != "hidden" and components.text_overlay.show_progress
    tc_rgb = hex_to_rgb(components.text_overlay.primary_color)

    timecode_pngs: dict[int, Path] = {}
    if not show_tc:
        blank_tc = out / "timecode_blank.png"
        Image.new("RGBA", (config.width, config.height), (0, 0, 0, 0)).save(blank_tc, format="PNG")
        timecode_pngs[start_int] = blank_tc
        return timecode_pngs

    for sec in range(start_int, end_int + 1):
        tc_img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        ImageDraw.Draw(tc_img).text(
            time_pos, format_timecode(float(sec)), font=f_time, fill=(*tc_rgb, 238)
        )
        tc_path = out / f"timecode_{sec:04d}.png"
        tc_img.resize((config.width, config.height), Image.Resampling.LANCZOS).save(
            tc_path, format="PNG"
        )
        timecode_pngs[sec] = tc_path
    return timecode_pngs


def _render_styled_text_layer(
    *,
    back: Image.Image,
    fg: Image.Image,
    fg_draw: ImageDraw.ImageDraw,
    metadata: TrackMetadata,
    bpm: float,
    config: PreviewRenderConfig,
    components: VisualComponents,
    layout: TemplateLayout | None,
    progress_rect: NormalizedRect,
    w: int,
    h: int,
    scale: float,
    primary_rgb: tuple[int, int, int],
    secondary_rgb: tuple[int, int, int],
    custom_fonts: Mapping[str, Path] | None,
) -> tuple[Image.Image, Image.Image, tuple[int, int], ImageFont.FreeTypeFont | ImageFont.ImageFont]:
    if components.text_overlay.style == "hud":
        back, time_pos, f_time = render_hud_text_layer(
            back=back,
            fg=fg,
            fg_draw=fg_draw,
            metadata=metadata,
            bpm=bpm,
            config=config,
            components=components,
            layout=layout,
            progress_rect=progress_rect,
            w=w,
            h=h,
            scale=scale,
            accent_rgb=primary_rgb,
            secondary_rgb=secondary_rgb,
            custom_fonts=custom_fonts,
            show_left_wireframe=is_cyber_left_wireframe_layout(components),
        )
    elif components.text_overlay.style == "artistic":
        back, fg, time_pos, f_time = render_artistic_text_layer(
            back=back,
            fg=fg,
            metadata=metadata,
            components=components,
            progress_rect=progress_rect,
            w=w,
            h=h,
            scale=scale,
            secondary_rgb=secondary_rgb,
            custom_fonts=custom_fonts,
        )
    else:
        time_pos = (int(round(progress_rect.x * w)), int(round(progress_rect.y * h)))
        f_time = load_overlay_font("mono", max(10, int(24 * scale)), custom_fonts=custom_fonts)
    return back, fg, time_pos, f_time


def _compose_overlay_layers(
    *,
    metadata: TrackMetadata,
    bpm: float,
    config: PreviewRenderConfig,
    components: VisualComponents,
    layout: TemplateLayout | None,
    primary_rgb: tuple[int, int, int],
    secondary_rgb: tuple[int, int, int],
    custom_fonts: Mapping[str, Path] | None,
    custom_vectors: Mapping[str, Path] | None,
) -> tuple[Image.Image, Image.Image, tuple[int, int], ImageFont.FreeTypeFont | ImageFont.ImageFont]:
    w, h, scale = config.width * 2, config.height * 2, (config.width / 1920.0) * 2
    back = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    fg = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    fg_draw = ImageDraw.Draw(fg)
    back = draw_cover_decorations(
        back=back,
        fg_draw=fg_draw,
        cover=components.cover,
        cover_bounds=compute_cover_bounds(components.cover, config.width, config.height),
        width_ss=w,
        height_ss=h,
        scale=scale,
        accent_rgba=(*primary_rgb, 240),
        cyber_style=(components.text_overlay.style == "hud"),
    )
    back, fg, time_pos, f_time = _render_styled_text_layer(
        back=back,
        fg=fg,
        fg_draw=fg_draw,
        metadata=metadata,
        bpm=bpm,
        config=config,
        components=components,
        layout=layout,
        progress_rect=compute_progress_bar_rect(components, layout),
        w=w,
        h=h,
        scale=scale,
        primary_rgb=primary_rgb,
        secondary_rgb=secondary_rgb,
        custom_fonts=custom_fonts,
    )
    if custom_vectors:
        back = composite_custom_overlay(back, custom_vectors.get("backplate_overlay"))
        fg = composite_custom_overlay(fg, custom_vectors.get("foreground_overlay"))
    return back, fg, time_pos, f_time


def build_overlay_assets(
    *,
    output_dir: str | Path,
    metadata: TrackMetadata,
    bpm: float,
    config: PreviewRenderConfig,
    components: VisualComponents,
    layout: TemplateLayout | None = None,
    custom_fonts: Mapping[str, Path] | None = None,
    custom_vectors: Mapping[str, Path] | None = None,
) -> OverlayAssets:
    """Build 2x-supersampled transparent 2D overlay layers, cover RGBA, and graded backdrop."""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    primary_rgb = hex_to_rgb(components.spectrum.primary_color)
    secondary_rgb = hex_to_rgb(components.spectrum.secondary_color)
    cover_png, bg_png = prepare_cover_and_background(
        output_dir=out,
        config=config,
        components=components,
        primary_rgb=primary_rgb,
        secondary_rgb=secondary_rgb,
    )
    back, fg, time_pos, f_time = _compose_overlay_layers(
        metadata=metadata,
        bpm=bpm,
        config=config,
        components=components,
        layout=layout,
        primary_rgb=primary_rgb,
        secondary_rgb=secondary_rgb,
        custom_fonts=custom_fonts,
        custom_vectors=custom_vectors,
    )
    backplate_png, foreground_png = out / "hud_backplate.png", out / "hud_foreground.png"
    size = (config.width, config.height)
    back.resize(size, Image.Resampling.LANCZOS).save(backplate_png, format="PNG")
    fg.resize(size, Image.Resampling.LANCZOS).save(foreground_png, format="PNG")
    timecode_pngs = _render_timecode_layers(
        out=out,
        config=config,
        components=components,
        w=config.width * 2,
        h=config.height * 2,
        time_pos=time_pos,
        f_time=f_time,
    )
    return OverlayAssets(
        backplate_png=backplate_png,
        foreground_png=foreground_png,
        cover_png=cover_png,
        background_png=bg_png,
        timecode_pngs=timecode_pngs,
    )
