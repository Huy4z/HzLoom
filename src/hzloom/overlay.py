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
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from hzloom.hud import (
    FONT_CANDIDATES,
    CyberHudAssets,
    _contains_cjk,
    _draw_chamfer_icon,
    _draw_diagonal_hatches,
    _generate_default_music_icon_cover,
    format_timecode,
    hex_to_rgb,
)
from hzloom.models import NormalizedRect, PreviewRenderConfig, TemplateLayout, TrackMetadata
from hzloom.visual_components import CoverComponent, VisualComponents

OverlayAssets = CyberHudAssets

ARTISTIC_FONT_CANDIDATES: dict[str, tuple[str, ...]] = {
    "artistic_title": (
        "/usr/share/fonts/opentype/urw-base35/Z003-MediumItalic.otf",
        "/usr/share/fonts/opentype/urw-base35/P052-BoldItalic.otf",
        "/usr/share/fonts/opentype/urw-base35/C059-BdIta.otf",
        "/usr/share/fonts/opentype/urw-base35/NimbusRoman-BoldItalic.otf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif-BoldItalic.ttf",
    ),
    "artistic_subtitle": (
        "/usr/share/fonts/opentype/urw-base35/P052-Italic.otf",
        "/usr/share/fonts/opentype/urw-base35/C059-Italic.otf",
        "/usr/share/fonts/opentype/urw-base35/NimbusRoman-Italic.otf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Italic.ttf",
    ),
    "cjk_serif_bold": (
        "/usr/share/fonts/opentype/noto/NotoSerifCJK-Bold.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
    ),
    "cjk_serif_regular": (
        "/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
    ),
}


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
            # Keep space inside the HUD box beneath the rail for timecodes when panel is compact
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


def _load_overlay_font(
    style: str,
    size: int,
    *,
    text: str = "",
    custom_fonts: Mapping[str, Path] | None = None,
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    has_cjk = bool(text and _contains_cjk(text))
    if custom_fonts:
        if has_cjk:
            cjk_keys: tuple[str, ...] = (
                (f"cjk_{style}", "cjk_title", "cjk_display", "cjk")
                if style in {"artistic_title", "bold", "heavy", "semibold"}
                else (f"cjk_{style}", "cjk_subtitle", "cjk_regular", "cjk")
            )
            for ckey in cjk_keys:
                if ckey in custom_fonts:
                    try:
                        return ImageFont.truetype(str(custom_fonts[ckey]), size=size)
                    except OSError:
                        pass
        else:
            latin_keys = (style, "display") if style == "artistic_title" else (style,)
            for custom_key in latin_keys:
                if custom_key in custom_fonts:
                    try:
                        return ImageFont.truetype(str(custom_fonts[custom_key]), size=size)
                    except OSError:
                        pass

    if has_cjk:
        if style == "artistic_title":
            candidates = ARTISTIC_FONT_CANDIDATES["cjk_serif_bold"]
        elif style == "artistic_subtitle":
            candidates = ARTISTIC_FONT_CANDIDATES["cjk_serif_regular"]
        elif style in {"bold", "heavy", "semibold"}:
            candidates = FONT_CANDIDATES["cjk_bold"]
        else:
            candidates = FONT_CANDIDATES["cjk_regular"]
    else:
        candidates = ARTISTIC_FONT_CANDIDATES.get(
            style, FONT_CANDIDATES.get(style, FONT_CANDIDATES["regular"])
        )

    for candidate in candidates:
        if Path(candidate).is_file():
            try:
                return ImageFont.truetype(candidate, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _fit_overlay_font(
    draw: ImageDraw.ImageDraw,
    text: str,
    style: str,
    max_size: int,
    min_size: int,
    max_width: int,
    *,
    custom_fonts: Mapping[str, Path] | None = None,
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    size = max(min_size, max_size)
    while size >= min_size:
        font = _load_overlay_font(style, size, text=text, custom_fonts=custom_fonts)
        bbox = draw.textbbox((0, 0), text, font=font)
        if (bbox[2] - bbox[0]) <= max_width:
            return font
        size -= 2
    return _load_overlay_font(style, min_size, text=text, custom_fonts=custom_fonts)


def _apply_circle_alpha_mask(rgb_img: Image.Image) -> Image.Image:
    """Apply a 2x-supersampled anti-aliased circular alpha mask to a square cover image."""
    size = rgb_img.width
    ss = 2
    hi = size * ss
    mask_hi = Image.new("L", (hi, hi), 0)
    mdraw = ImageDraw.Draw(mask_hi)
    pad = int(hi * 0.008)
    mdraw.ellipse([pad, pad, hi - pad, hi - pad], fill=255)
    mask = mask_hi.resize((size, size), Image.Resampling.LANCZOS)
    rgba = rgb_img.convert("RGBA")
    rgba.putalpha(mask)
    return rgba


def _generate_default_ambient_backdrop(
    width: int,
    height: int,
    primary_rgb: tuple[int, int, int],
    secondary_rgb: tuple[int, int, int],
) -> Image.Image:
    """Generate a dreamy night-sky & luminous water-horizon artwork fallback for artwork mode."""
    yy, xx = np.mgrid[0:height, 0:width].astype(np.float32)
    u = xx / float(max(width, 1))
    v = yy / float(max(height, 1))

    pr, pg, pb = (c / 255.0 for c in primary_rgb)
    sr, sg, sb = (c / 255.0 for c in secondary_rgb)

    horizon_v = 0.48
    img = np.zeros((height, width, 3), dtype=np.float32)

    # Deep nocturnal sky above horizon, shimmering mirrored water below horizon.
    sky_grad = np.clip(1.0 - np.abs(v - horizon_v) * 2.1, 0.0, 1.0)
    water_mask = np.clip((v - horizon_v) / 0.04, 0.0, 1.0)
    ripples = 0.5 + 0.5 * np.sin(v * 210.0 + np.sin(u * 18.0 + v * 12.0) * 1.4) * np.cos(
        u * 26.0 - v * 45.0
    )

    img[:, :, 0] = 0.015 + 0.035 * sky_grad + water_mask * (0.02 + 0.035 * ripples)
    img[:, :, 1] = 0.024 + 0.055 * sky_grad + water_mask * (0.045 + 0.055 * ripples)
    img[:, :, 2] = 0.055 + 0.125 * sky_grad + water_mask * (0.11 + 0.11 * ripples)

    # Central ethereal luminous orb reflection on the horizon (crisp core + deep cobalt aura).
    d_core = np.sqrt(((u - 0.52) * 1.55) ** 2 + ((v - horizon_v) * 1.15) ** 2)
    core_glow = np.exp(-d_core * d_core * 18.0) * 0.58
    wide_aura = np.exp(-d_core * d_core * 3.4) * 0.24
    pillar = np.exp(-(((u - 0.52) * 26.0) ** 2)) * np.exp(-((v - 0.34) ** 2) * 9.0) * 0.24
    water_shimmer = (
        water_mask
        * np.exp(-(((u - 0.52) * 4.6) ** 2))
        * np.exp(-((v - horizon_v) * 2.8))
        * (0.28 + 0.26 * ripples)
    )

    for ch, (pc, sc) in enumerate(((pr, sr), (pg, sg), (pb, sb))):
        tint = 0.45 * pc + 0.55 * sc
        img[:, :, ch] += core_glow * (0.65 + 0.35 * tint)
        img[:, :, ch] += wide_aura * sc + pillar * (0.5 + 0.5 * sc) + water_shimmer * tint

    # Subtle distant starfield above horizon.
    rng = np.random.default_rng(seed=9102)
    star_count = max(120, (width * height) // 12000)
    sx = rng.integers(0, width, size=star_count)
    sy = rng.integers(0, max(1, int(height * horizon_v)), size=star_count)
    sbright = rng.uniform(0.35, 0.95, size=star_count).astype(np.float32)
    for x_i, y_i, b_val in zip(sx, sy, sbright, strict=True):
        img[y_i, x_i, 0] = min(1.0, img[y_i, x_i, 0] + b_val * 0.85)
        img[y_i, x_i, 1] = min(1.0, img[y_i, x_i, 1] + b_val * 0.92)
        img[y_i, x_i, 2] = min(1.0, img[y_i, x_i, 2] + b_val)

    # Gentle outer vignette.
    uc = u * 2.0 - 1.0
    vc = v * 2.0 - 1.0
    vig = np.clip(1.04 - 0.32 * (uc * uc + vc * vc), 0.35, 1.0)
    img *= vig[:, :, np.newaxis]

    return Image.fromarray(np.clip(img * 255.0, 0, 255).astype(np.uint8), mode="RGB")


def _cover_fit_resize(img: Image.Image, target_w: int, target_h: int) -> Image.Image:
    rgb = img.convert("RGB")
    target_ratio = target_w / float(target_h)
    src_ratio = rgb.width / float(rgb.height)
    if src_ratio > target_ratio:
        new_w = max(1, int(round(rgb.height * target_ratio)))
        x0 = (rgb.width - new_w) // 2
        rgb = rgb.crop((x0, 0, x0 + new_w, rgb.height))
    else:
        new_h = max(1, int(round(rgb.width / target_ratio)))
        y0 = (rgb.height - new_h) // 2
        rgb = rgb.crop((0, y0, rgb.width, y0 + new_h))
    return rgb.resize((target_w, target_h), Image.Resampling.LANCZOS)


def _prepare_cover_and_background(
    *,
    output_dir: Path,
    config: PreviewRenderConfig,
    components: VisualComponents,
    primary_rgb: tuple[int, int, int],
    secondary_rgb: tuple[int, int, int],
) -> tuple[Path, Path]:
    cover_png = output_dir / "cover_resolved.png"
    bg_png = output_dir / "background_resolved.png"

    # 1. Build 1024x1024 square source cover (or minimalist default music icon)
    raw_cover_rgb_path = output_dir / "_cover_raw_square.png"
    if config.cover_path and Path(config.cover_path).is_file():
        with Image.open(config.cover_path) as raw:
            rgb = raw.convert("RGB")
            side = min(rgb.width, rgb.height)
            left = (rgb.width - side) // 2
            top = (rgb.height - side) // 2
            cover_sq = rgb.crop((left, top, left + side, top + side)).resize(
                (1024, 1024), Image.Resampling.LANCZOS
            )
    else:
        _generate_default_music_icon_cover(
            raw_cover_rgb_path, primary_rgb, secondary_rgb, size=1024
        )
        with Image.open(raw_cover_rgb_path) as gen:
            cover_sq = gen.convert("RGB").copy()

    # Apply requested cover shape mask (always output RGBA for alpha-blended Blender shader)
    if components.cover.shape == "circle":
        cover_out = _apply_circle_alpha_mask(cover_sq)
    else:
        cover_out = cover_sq.convert("RGBA")
    cover_out.save(cover_png, format="PNG")
    raw_cover_rgb_path.unlink(missing_ok=True)

    # 2. Build background according to BackgroundComponent (mode + blur_strength)
    bg_cfg = components.background
    has_explicit_bg = bool(config.background_path and Path(config.background_path).is_file())
    has_explicit_cover = bool(config.cover_path and Path(config.cover_path).is_file())

    if bg_cfg.mode == "artwork":
        if has_explicit_bg and config.background_path:
            with Image.open(config.background_path) as src_bg:
                base_bg = _cover_fit_resize(src_bg, config.width, config.height)
        elif has_explicit_cover and config.cover_path:
            with Image.open(config.cover_path) as src_cov:
                base_bg = _cover_fit_resize(src_cov, config.width, config.height)
        else:
            base_bg = _generate_default_ambient_backdrop(
                config.width, config.height, primary_rgb, secondary_rgb
            )
    else:
        # `blurred_cover` mode prefers cover art (falling back to background_path if no cover art).
        if has_explicit_cover:
            base_bg = _cover_fit_resize(cover_sq, config.width, config.height)
        elif has_explicit_bg and config.background_path:
            with Image.open(config.background_path) as src_bg:
                base_bg = _cover_fit_resize(src_bg, config.width, config.height)
        else:
            base_bg = _cover_fit_resize(cover_sq, config.width, config.height)

    # Apply Gaussian blur proportional to blur_strength (0.0 => zero blur, pixel-crisp artwork!)
    scale_res = config.width / 1920.0
    if bg_cfg.blur_strength > 0.0:
        blur_radius = max(0.5, bg_cfg.blur_strength * 40.0 * scale_res)
        base_bg = base_bg.filter(ImageFilter.GaussianBlur(radius=blur_radius))

    arr = np.asarray(base_bg, dtype=np.float32) / 255.0
    yy, xx = np.mgrid[0 : config.height, 0 : config.width].astype(np.float32)
    u = (xx / float(config.width)) * 2.0 - 1.0
    v = (yy / float(config.height)) * 2.0 - 1.0
    r2 = u * u + v * v

    if bg_cfg.mode == "blurred_cover":
        # Deep dark-mode cinema grade + corner bokeh color pockets so OLED HUD pops cleanly.
        luma = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
        arr = np.clip(luma[:, :, np.newaxis] + (arr - luma[:, :, np.newaxis]) * 1.60, 0.0, 1.0)
        arr = np.power(arr, 1.32) * 0.58
        vig = np.clip(0.95 - 0.48 * r2, 0.16, 0.96)
        arr *= vig[:, :, np.newaxis]

        pr, pg, pb = (c / 255.0 for c in primary_rgb)
        sr, sg, sb = (c / 255.0 for c in secondary_rgb)
        c1 = np.exp(-((u + 0.68) ** 2 + (v + 0.55) ** 2) * 2.4) * 0.24
        c2 = np.exp(-((u - 0.80) ** 2 + (v - 0.48) ** 2) * 2.6) * 0.20
        c3 = np.exp(-((u - 0.20) ** 2 + (v + 0.72) ** 2) * 3.0) * 0.09
        arr[:, :, 0] += (c1 + c2) * pr + c3 * sr
        arr[:, :, 1] += (c1 + c2) * pg + c3 * sg
        arr[:, :, 2] += (c1 + c2) * pb + c3 * sb
    else:
        # Preserve illustration fidelity & sharpness with gentle edge vignette only.
        vig = np.clip(1.03 - 0.16 * r2, 0.74, 1.0)
        arr *= vig[:, :, np.newaxis]

    Image.fromarray(np.clip(arr * 255.0, 0, 255).astype(np.uint8), mode="RGB").save(
        bg_png, format="PNG"
    )
    return cover_png, bg_png


def _draw_cover_decorations(
    *,
    back: Image.Image,
    fg_draw: ImageDraw.ImageDraw,
    cover: CoverComponent,
    cover_bounds: tuple[float, float, float, float],
    width_ss: int,
    height_ss: int,
    scale: float,
    accent_rgba: tuple[int, int, int, int],
    cyber_style: bool,
) -> Image.Image:
    """Draw cover drop shadow on backplate and optional square/circle border on foreground."""
    if cover.shape == "hidden":
        return back

    cx0 = int(round(cover_bounds[0] * width_ss))
    cy0 = int(round(cover_bounds[1] * height_ss))
    cx1 = int(round(cover_bounds[2] * width_ss))
    cy1 = int(round(cover_bounds[3] * height_ss))

    shadow = Image.new("RGBA", (width_ss, height_ss), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(shadow)
    if cover.shape == "circle":
        pad = int(10 * scale)
        sdraw.ellipse([cx0 - pad, cy0 - pad, cx1 + pad, cy1 + pad], fill=(0, 0, 0, 135))
    else:
        sdraw.rectangle(
            [
                cx0 - int(8 * scale),
                cy0 - int(4 * scale),
                cx1 + int(12 * scale),
                cy1 + int(16 * scale),
            ],
            fill=(0, 0, 0, 145),
        )
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=max(1, int(16 * scale))))
    back = Image.alpha_composite(back, shadow)

    if not cover.show_border:
        return back

    border_w = max(3, int((5.0 if cyber_style else 3.2) * scale))
    if cover.shape == "circle":
        fg_draw.ellipse([cx0, cy0, cx1, cy1], outline=(248, 252, 255, 240), width=border_w)
        ring_pad = int(12 * scale)
        outer_box = [cx0 - ring_pad, cy0 - ring_pad, cx1 + ring_pad, cy1 + ring_pad]
        if cyber_style:
            fg_draw.arc(
                outer_box, start=205, end=290, fill=accent_rgba, width=max(2, int(3 * scale))
            )
            fg_draw.arc(
                outer_box,
                start=25,
                end=110,
                fill=(255, 255, 255, 185),
                width=max(2, int(2.4 * scale)),
            )
        else:
            fg_draw.ellipse(
                outer_box, outline=(*accent_rgba[:3], 120), width=max(1, int(1.8 * scale))
            )
    else:
        fg_draw.rectangle([cx0, cy0, cx1, cy1], outline=(250, 252, 255, 245), width=border_w)
        if cyber_style:
            pad_o = int(12 * scale)
            arm = max(12, min(int(64 * scale), (cx1 - cx0) // 3))
            fg_draw.line(
                [(cx0 - pad_o, cy0 - pad_o), (cx0 + arm, cy0 - pad_o)],
                fill=accent_rgba,
                width=max(2, int(2.6 * scale)),
            )
            fg_draw.line(
                [(cx0 - pad_o, cy0 - pad_o), (cx0 - pad_o, cy0 + arm)],
                fill=accent_rgba,
                width=max(2, int(2.6 * scale)),
            )
            fg_draw.line(
                [(cx1 + pad_o, cy1 + pad_o), (cx1 - arm, cy1 + pad_o)],
                fill=(255, 255, 255, 185),
                width=max(2, int(2.2 * scale)),
            )
            fg_draw.line(
                [(cx1 + pad_o, cy1 + pad_o), (cx1 + pad_o, cy1 - arm)],
                fill=(255, 255, 255, 185),
                width=max(2, int(2.2 * scale)),
            )
    return back


def _render_hud_text_layer(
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
    accent_rgb: tuple[int, int, int],
    secondary_rgb: tuple[int, int, int],
    custom_fonts: Mapping[str, Path] | None,
) -> tuple[Image.Image, tuple[int, int], ImageFont.FreeTypeFont | ImageFont.ImageFont]:
    """Render Cyber HUD glass backplate + typography inside `components.text_overlay.rect`."""
    accent_rgba = (*accent_rgb, 240)
    text_rgb = hex_to_rgb(components.text_overlay.primary_color)

    def px(u: float) -> int:
        return int(round(u * w))

    def py(v: float) -> int:
        return int(round(v * h))

    tr = components.text_overlay.rect
    hx0, hy0, hx1, hy1 = px(tr.x), py(tr.y), px(tr.x + tr.w), py(tr.y + tr.h)
    panel_w = max(8, hx1 - hx0)
    panel_h = max(8, hy1 - hy0)
    # Local HUD typography scale adapts cleanly when user resizes the HUD card.
    hud_s = scale * min(panel_w / max(1.0, 0.576 * w), panel_h / max(1.0, 0.780 * h))
    hud_s = max(scale * 0.28, min(scale * 1.35, hud_s))

    # 1. Soft outer drop shadow + deep smoked obsidian glass fill in backplate
    shadow_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(shadow_layer).rounded_rectangle(
        [
            hx0 - int(10 * scale),
            hy0 - int(6 * scale),
            hx1 + int(10 * scale),
            hy1 + int(14 * scale),
        ],
        radius=max(2, int(8 * scale)),
        fill=(0, 0, 0, 115),
    )
    shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=max(1, int(18 * scale))))
    back = Image.alpha_composite(back, shadow_layer)

    py_grid, px_grid = np.mgrid[0:panel_h, 0:panel_w].astype(np.float32)
    gu = px_grid / float(panel_w)
    gv = py_grid / float(panel_h)
    panel_rgba = np.zeros((panel_h, panel_w, 4), dtype=np.float32)
    sheen = np.exp(-((gu * 0.95 + gv * 1.2) ** 2) * 3.8) * 14.0
    accent_kiss = np.exp(-((gu - 0.10) ** 2 + (gv - 0.80) ** 2) * 4.2) * 15.0
    panel_rgba[:, :, 0] = 7.0 + sheen * 0.8 + accent_kiss * (accent_rgb[0] / 255.0) * 0.75
    panel_rgba[:, :, 1] = 8.5 + sheen * 0.9 + accent_kiss * (accent_rgb[1] / 255.0) * 0.75
    panel_rgba[:, :, 2] = 14.0 + sheen * 1.1 + accent_kiss * (accent_rgb[2] / 255.0) * 0.75
    panel_rgba[:, :, 3] = 152.0 + 28.0 * gv
    panel_img = Image.fromarray(np.clip(panel_rgba, 0, 255).astype(np.uint8), mode="RGBA")
    back.alpha_composite(panel_img, dest=(hx0, hy0))

    bdraw = ImageDraw.Draw(back)

    # Spectrum baseline & subtle guide lines for linear spectrum styles inside spectrum.rect
    if components.spectrum.style in {"bars", "waveform"}:
        sx0, sy0, sx1, sy1 = (
            px(components.spectrum.rect.x),
            py(components.spectrum.rect.y),
            px(components.spectrum.rect.x + components.spectrum.rect.w),
            py(components.spectrum.rect.y + components.spectrum.rect.h),
        )
        for frac in (0.25, 0.50, 0.75):
            gy = int(sy0 + (sy1 - sy0) * frac)
            bdraw.line(
                [(sx0, gy), (sx1, gy)], fill=(255, 255, 255, 20), width=max(1, int(1.2 * scale))
            )
        bdraw.line(
            [(sx0, sy1), (sx1, sy1)], fill=(255, 255, 255, 115), width=max(2, int(2.0 * scale))
        )

    # Progress bar empty rail (live glowing fill & playhead rendered in Blender 3D)
    prx0 = px(progress_rect.x)
    pry = py(progress_rect.y)
    prx1 = px(progress_rect.x + progress_rect.w)
    if components.text_overlay.show_progress:
        rail_h = max(2, int(3.0 * scale))
        bdraw.rounded_rectangle(
            [prx0, pry - rail_h, prx1, pry + rail_h],
            radius=rail_h,
            fill=(255, 255, 255, 58),
        )

    # 2. Outer frame & corner brackets on foreground
    fg_draw.rectangle(
        [hx0, hy0, hx1, hy1], outline=(255, 255, 255, 52), width=max(1, int(1.5 * scale))
    )
    fg_draw.line(
        [(hx0, hy0), (hx1, hy0)], fill=(255, 255, 255, 110), width=max(2, int(2.0 * scale))
    )
    brk = max(10, int(28 * hud_s))
    bw = max(2, int(3.2 * scale))
    for bx, by, dx, dy, col in (
        (hx0, hy0, 1, 1, (255, 255, 255, 235)),
        (hx1, hy0, -1, 1, accent_rgba),
        (hx0, hy1, 1, -1, accent_rgba),
        (hx1, hy1, -1, -1, (255, 255, 255, 235)),
    ):
        fg_draw.line([(bx, by), (bx + dx * brk, by)], fill=col, width=bw)
        fg_draw.line([(bx, by), (bx, by + dy * brk)], fill=col, width=bw)

    # 3. Header metadata proportionally placed inside HUD panel
    title_str = components.text_overlay.title or metadata.title
    artist_str = components.text_overlay.artist or metadata.artist
    genre_str = components.text_overlay.genre or config.genre_label or metadata.genre

    icon_sz = max(14, int(42 * hud_s))
    col1_x = hx0 + int(panel_w * 0.040)
    col2_x = hx0 + int(panel_w * 0.608)
    f_label = _load_overlay_font("semibold", max(8, int(18 * hud_s)), custom_fonts=custom_fonts)
    f_mono_sm = _load_overlay_font("mono", max(8, int(14 * hud_s)), custom_fonts=custom_fonts)

    tr_y = hy0 + int(panel_h * 0.038)
    _draw_chamfer_icon(fg_draw, col1_x, tr_y, icon_sz, "track", accent_rgba)
    lbl_x = col1_x + icon_sz + int(16 * hud_s)
    fg_draw.text(
        (lbl_x, tr_y - int(2 * hud_s)), "TRACK NAME", font=f_label, fill=(215, 224, 238, 200)
    )
    fg_draw.rectangle(
        [lbl_x, tr_y + int(28 * hud_s), lbl_x + int(76 * hud_s), tr_y + int(33 * hud_s)],
        fill=accent_rgba,
    )
    line_end_x = hx0 + int(panel_w * 0.56)
    if line_end_x > lbl_x + int(88 * hud_s):
        fg_draw.line(
            [
                (lbl_x + int(84 * hud_s), tr_y + int(31 * hud_s)),
                (line_end_x, tr_y + int(31 * hud_s)),
            ],
            fill=(255, 255, 255, 48),
            width=max(1, int(1.4 * scale)),
        )

    title_max_w = max(40, int(panel_w * 0.54))
    f_title = _fit_overlay_font(
        fg_draw,
        title_str,
        "bold",
        max_size=max(14, int(46 * hud_s)),
        min_size=max(10, int(22 * hud_s)),
        max_width=title_max_w,
        custom_fonts=custom_fonts,
    )
    fg_draw.text(
        (col1_x + int(4 * hud_s), hy0 + int(panel_h * 0.119)),
        title_str,
        font=f_title,
        fill=(*text_rgb, 248),
    )

    ar_y = hy0 + int(panel_h * 0.222)
    _draw_chamfer_icon(fg_draw, col1_x, ar_y, icon_sz, "artist", accent_rgba)
    fg_draw.text((lbl_x, ar_y - int(2 * hud_s)), "ARTIST", font=f_label, fill=(215, 224, 238, 200))
    fg_draw.rectangle(
        [lbl_x, ar_y + int(28 * hud_s), lbl_x + int(54 * hud_s), ar_y + int(33 * hud_s)],
        fill=(235, 240, 250, 200),
    )
    f_artist = _fit_overlay_font(
        fg_draw,
        artist_str,
        "semibold",
        max_size=max(12, int(36 * hud_s)),
        min_size=max(10, int(18 * hud_s)),
        max_width=title_max_w,
        custom_fonts=custom_fonts,
    )
    fg_draw.text(
        (col1_x + int(4 * hud_s), hy0 + int(panel_h * 0.299)),
        artist_str,
        font=f_artist,
        fill=(*text_rgb, 236),
    )

    # Genre & BPM column (only when panel is wide enough)
    if panel_w >= int(0.32 * w):
        _draw_chamfer_icon(fg_draw, col2_x, tr_y, icon_sz, "genre", accent_rgba)
        g_lbl_x = col2_x + icon_sz + int(16 * hud_s)
        fg_draw.text(
            (g_lbl_x, tr_y - int(2 * hud_s)),
            "GENRE // BPM",
            font=f_label,
            fill=(215, 224, 238, 200),
        )
        fg_draw.rectangle(
            [g_lbl_x, tr_y + int(28 * hud_s), g_lbl_x + int(68 * hud_s), tr_y + int(33 * hud_s)],
            fill=(*secondary_rgb, 215),
        )
        genre_line = f"/ {genre_str}  ///  {round(bpm)} BPM"
        f_genre = _fit_overlay_font(
            fg_draw,
            genre_line,
            "regular",
            max_size=max(11, int(26 * hud_s)),
            min_size=max(9, int(15 * hud_s)),
            max_width=max(30, hx1 - col2_x - int(16 * hud_s)),
            custom_fonts=custom_fonts,
        )
        fg_draw.text(
            (col2_x + int(2 * hud_s), hy0 + int(panel_h * 0.131)),
            genre_line,
            font=f_genre,
            fill=(236, 242, 252, 232),
        )
        sr_khz = metadata.sample_rate / 1000.0
        telem1 = f"SR {sr_khz:.1f} kHz  //  CH {metadata.channels}  //  BT.709"
        telem2 = "ENGINE  BLENDER 5.x EEVEE // AgX"
        fg_draw.text(
            (col2_x + int(2 * hud_s), hy0 + int(panel_h * 0.235)),
            telem1,
            font=f_mono_sm,
            fill=(185, 198, 220, 155),
        )
        fg_draw.text(
            (col2_x + int(2 * hud_s), hy0 + int(panel_h * 0.272)),
            telem2,
            font=f_mono_sm,
            fill=(185, 198, 220, 125),
        )
        _draw_diagonal_hatches(
            fg_draw,
            col2_x + int(2 * hud_s),
            hy0 + int(panel_h * 0.315),
            hx1 - int(panel_w * 0.055),
            hy0 + int(panel_h * 0.333),
            step=max(6, int(14 * hud_s)),
            slant=max(4, int(9 * hud_s)),
            width=max(1, int(1.6 * scale)),
            color=(255, 255, 255, 70),
        )

    # Minimal progress footer: current timecode (left) + total duration (right), ZERO media buttons
    f_time = _load_overlay_font("mono", max(10, int(24 * hud_s)), custom_fonts=custom_fonts)
    time_h = max(12, int(26 * hud_s))
    time_y = min(pry + max(6, int(26 * hud_s)), hy1 - time_h - max(4, int(10 * hud_s)))
    if components.text_overlay.show_progress:
        total_str = format_timecode(metadata.duration_sec)
        tb = fg_draw.textbbox((0, 0), total_str, font=f_time)
        fg_draw.text(
            (prx1 - (tb[2] - tb[0]), time_y),
            total_str,
            font=f_time,
            fill=(*text_rgb, 224),
        )

    # 4. Left Cyber wireframe header & mini-EQ accent only for Cyber HUD's standard layout
    if is_cyber_left_wireframe_layout(components) and layout is not None:
        lx0, ly0, lx1 = px(0.028), py(0.142), px(0.374)
        fg_draw.line(
            [(lx0, ly0), (lx1, ly0)], fill=(255, 255, 255, 130), width=max(1, int(1.6 * scale))
        )
        for tick_i in range(0, 24):
            tx = lx0 + int((lx1 - lx0) * tick_i / 23.0)
            th = int((14 if tick_i % 4 == 0 else 7) * scale)
            fg_draw.line(
                [(tx, ly0 - th), (tx, ly0)],
                fill=(255, 255, 255, 145 if tick_i % 4 == 0 else 75),
                width=max(1, int(1.4 * scale)),
            )
        fg_draw.text(
            (lx0 + int(4 * scale), py(0.160)),
            config.hud_tag,
            font=f_mono_sm,
            fill=(232, 238, 248, 200),
        )
        _draw_diagonal_hatches(
            fg_draw,
            px(0.268),
            py(0.158),
            lx1 - int(6 * scale),
            py(0.180),
            step=max(6, int(12 * scale)),
            slant=max(4, int(9 * scale)),
            width=max(2, int(2.0 * scale)),
            color=(255, 255, 255, 140),
        )
        start_sec = config.start_sec if config.start_sec is not None else 0.0
        end_sec = min(metadata.duration_sec, start_sec + config.duration_sec)
        seg_label = (
            f"PREVIEW // {format_timecode(start_sec)} -> {format_timecode(end_sec)}"
            f"   |   {bpm:.1f} BPM"
        )
        fg_draw.text(
            (lx0 + int(4 * scale), py(0.198)), seg_label, font=f_mono_sm, fill=(195, 208, 228, 170)
        )
        fg_draw.line(
            [(lx0, py(0.236)), (px(0.285), py(0.236))],
            fill=(255, 255, 255, 110),
            width=max(1, int(1.5 * scale)),
        )
        fg_draw.line(
            [(px(0.285), py(0.236)), (px(0.298), py(0.258))],
            fill=(255, 255, 255, 110),
            width=max(1, int(1.5 * scale)),
        )
        fg_draw.line(
            [(px(0.298), py(0.258)), (px(0.298), py(0.365))],
            fill=(255, 255, 255, 110),
            width=max(1, int(1.5 * scale)),
        )
        fg_draw.rectangle([px(0.362), py(0.215), px(0.367), py(0.292)], fill=(255, 255, 255, 210))
        fg_draw.rectangle([px(0.362), py(0.305), px(0.367), py(0.340)], fill=accent_rgba)
        fg_draw.ellipse([px(0.360), py(0.352), px(0.369), py(0.368)], fill=(255, 255, 255, 200))

        vert_text = "/// AUDIO MATRIX ///"
        f_vert = _load_overlay_font("mono", max(8, int(16 * scale)), custom_fonts=custom_fonts)
        vb = fg_draw.textbbox((0, 0), vert_text, font=f_vert)
        v_w = int(math.ceil(vb[2] - vb[0])) + 16
        v_h = int(math.ceil(vb[3] - vb[1])) + 16
        v_img = Image.new("RGBA", (v_w, v_h), (0, 0, 0, 0))
        ImageDraw.Draw(v_img).text((8, 6), vert_text, font=f_vert, fill=(235, 240, 252, 205))
        fg.alpha_composite(v_img.rotate(-90, expand=True), dest=(px(0.289), py(0.395)))

        _draw_diagonal_hatches(
            fg_draw,
            px(0.366),
            py(0.455),
            px(0.378),
            py(0.765),
            step=max(6, int(13 * scale)),
            slant=max(4, int(10 * scale)),
            width=max(2, int(1.8 * scale)),
            color=(255, 255, 255, 115),
            vertical=True,
        )
        meq = layout.mini_eq_box.bounds
        fg_draw.line(
            [(px(meq[0]), py(meq[3])), (px(meq[2]), py(meq[3]))],
            fill=(255, 255, 255, 160),
            width=max(2, int(2.0 * scale)),
        )

    return back, (prx0, time_y), f_time


def _render_artistic_text_layer(
    *,
    back: Image.Image,
    fg: Image.Image,
    metadata: TrackMetadata,
    components: VisualComponents,
    progress_rect: NormalizedRect,
    w: int,
    h: int,
    scale: float,
    secondary_rgb: tuple[int, int, int],
    custom_fonts: Mapping[str, Path] | None,
) -> tuple[Image.Image, Image.Image, tuple[int, int], ImageFont.FreeTypeFont | ImageFont.ImageFont]:
    """Render ethereal calligraphic serif title & subtitle (zero opaque HUD box)."""
    tr = components.text_overlay.rect
    tx0 = int(round(tr.x * w))
    ty0 = int(round(tr.y * h))
    tx1 = int(round((tr.x + tr.w) * w))
    ty1 = int(round((tr.y + tr.h) * h))
    box_w = max(40, tx1 - tx0)
    box_h = max(40, ty1 - ty0)

    title_str = components.text_overlay.title or metadata.title
    base_artist = components.text_overlay.artist or metadata.artist
    artist_str = (
        f"{base_artist}  /  {components.text_overlay.genre}"
        if components.text_overlay.genre
        else base_artist
    )
    text_rgb = hex_to_rgb(components.text_overlay.primary_color)

    measure = ImageDraw.Draw(fg)
    max_title_px = max(24, min(int(box_h * 0.48), int(112 * scale)))
    min_title_px = max(14, int(30 * scale))
    f_title = _fit_overlay_font(
        measure,
        title_str,
        "artistic_title",
        max_size=max_title_px,
        min_size=min_title_px,
        max_width=int(box_w * 0.96),
        custom_fonts=custom_fonts,
    )

    max_sub_px = max(16, min(int(box_h * 0.28), int(62 * scale)))
    min_sub_px = max(12, int(20 * scale))
    f_sub = _fit_overlay_font(
        measure,
        artist_str,
        "artistic_subtitle",
        max_size=max_sub_px,
        min_size=min_sub_px,
        max_width=int(box_w * 0.90),
        custom_fonts=custom_fonts,
    )

    t_bbox = measure.textbbox((0, 0), title_str, font=f_title)
    t_h = max(1, t_bbox[3] - t_bbox[1])
    s_bbox = measure.textbbox((0, 0), artist_str, font=f_sub)
    s_h = max(1, s_bbox[3] - s_bbox[1])

    title_x = tx0 + int(box_w * 0.015)
    title_y = ty0 + int(max(0, (box_h - (t_h + s_h + int(24 * scale))) * 0.32))
    sub_x = title_x + int(box_w * 0.032)
    sub_y = title_y + t_h + int(16 * scale)

    # 1. Subtle dark shadow behind calligraphy so white glyphs stay crisp over bright art
    shadow_img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    sh_draw = ImageDraw.Draw(shadow_img)
    sh_off = max(2, int(3.5 * scale))
    sh_draw.text(
        (title_x + sh_off, title_y + sh_off), title_str, font=f_title, fill=(4, 10, 28, 175)
    )
    sh_draw.text((sub_x + sh_off, sub_y + sh_off), artist_str, font=f_sub, fill=(4, 10, 28, 155))
    shadow_img = shadow_img.filter(ImageFilter.GaussianBlur(radius=max(2, int(7.5 * scale))))
    fg = Image.alpha_composite(fg, shadow_img)

    # 2. Ethereal dreamy echo/ghost calligraphy tucked behind subtitle (ref-02 signature!)
    echo_img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ec_draw = ImageDraw.Draw(echo_img)
    echo_font = _load_overlay_font(
        "artistic_subtitle",
        max(12, int(max_sub_px * 0.58)),
        text=artist_str,
        custom_fonts=custom_fonts,
    )
    ec_draw.text(
        (sub_x + int(16 * scale), sub_y - int(8 * scale)),
        artist_str,
        font=echo_font,
        fill=(*secondary_rgb, 145),
    )
    ec_draw.text(
        (sub_x + int(28 * scale), sub_y + int(14 * scale)),
        artist_str,
        font=echo_font,
        fill=(*secondary_rgb, 100),
    )
    echo_img = echo_img.filter(ImageFilter.GaussianBlur(radius=max(1, int(2.6 * scale))))
    fg = Image.alpha_composite(fg, echo_img)

    # 3. Soft atmospheric luminous optical outer halo tinted with secondary_rgb
    glow_img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    gl_draw = ImageDraw.Draw(glow_img)
    gl_draw.text((title_x, title_y), title_str, font=f_title, fill=(*secondary_rgb, 195))
    gl_draw.text((sub_x, sub_y), artist_str, font=f_sub, fill=(*secondary_rgb, 170))
    glow_img = glow_img.filter(ImageFilter.GaussianBlur(radius=max(2, int(11 * scale))))
    fg = Image.alpha_composite(fg, glow_img)

    # 4. Crisp luminous foreground typography
    crisp_draw = ImageDraw.Draw(fg)
    crisp_draw.text((title_x, title_y), title_str, font=f_title, fill=(*text_rgb, 255))
    crisp_draw.text(
        (sub_x, sub_y),
        artist_str,
        font=f_sub,
        fill=(
            int(text_rgb[0] * 0.90 + secondary_rgb[0] * 0.10),
            int(text_rgb[1] * 0.92 + secondary_rgb[1] * 0.08),
            int(text_rgb[2] * 0.95 + secondary_rgb[2] * 0.05),
            234,
        ),
    )

    # Optional subtle minimalist progress hairline (rail drawn on backplate behind 3D playhead)
    f_time = _load_overlay_font("mono", max(9, int(18 * scale)), custom_fonts=custom_fonts)
    prx0 = int(round(progress_rect.x * w))
    pry = int(round(progress_rect.y * h))
    prx1 = int(round((progress_rect.x + progress_rect.w) * w))
    time_y = pry + max(4, int(14 * scale))

    if components.text_overlay.show_progress:
        rail_h = max(1, int(2.0 * scale))
        ImageDraw.Draw(back).rounded_rectangle(
            [prx0, pry - rail_h, prx1, pry + rail_h],
            radius=rail_h,
            fill=(255, 255, 255, 72),
        )
        total_str = format_timecode(metadata.duration_sec)
        tb = crisp_draw.textbbox((0, 0), total_str, font=f_time)
        crisp_draw.text(
            (prx1 - (tb[2] - tb[0]), time_y),
            total_str,
            font=f_time,
            fill=(*text_rgb, 215),
        )

    return back, fg, (prx0, time_y), f_time


def _composite_custom_overlay(layer: Image.Image, overlay_path: Path | None) -> Image.Image:
    if overlay_path is None or not overlay_path.is_file():
        return layer
    try:
        with Image.open(overlay_path) as extra:
            rgba = extra.convert("RGBA").resize(layer.size, Image.Resampling.LANCZOS)
            return Image.alpha_composite(layer, rgba)
    except OSError:
        return layer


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
    accent_rgba = (*primary_rgb, 240)

    cover_png, bg_png = _prepare_cover_and_background(
        output_dir=out,
        config=config,
        components=components,
        primary_rgb=primary_rgb,
        secondary_rgb=secondary_rgb,
    )

    ss = 2
    w, h = config.width * ss, config.height * ss
    scale = (config.width / 1920.0) * ss

    back = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    fg = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    fg_draw = ImageDraw.Draw(fg)

    cover_bounds = compute_cover_bounds(components.cover, config.width, config.height)
    back = _draw_cover_decorations(
        back=back,
        fg_draw=fg_draw,
        cover=components.cover,
        cover_bounds=cover_bounds,
        width_ss=w,
        height_ss=h,
        scale=scale,
        accent_rgba=accent_rgba,
        cyber_style=(components.text_overlay.style == "hud"),
    )

    progress_rect = compute_progress_bar_rect(components, layout)
    time_pos = (int(round(progress_rect.x * w)), int(round(progress_rect.y * h)))
    f_time = _load_overlay_font("mono", max(10, int(24 * scale)), custom_fonts=custom_fonts)

    if components.text_overlay.style == "hud":
        back, time_pos, f_time = _render_hud_text_layer(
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
        )
    elif components.text_overlay.style == "artistic":
        back, fg, time_pos, f_time = _render_artistic_text_layer(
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

    if custom_vectors:
        back = _composite_custom_overlay(back, custom_vectors.get("backplate_overlay"))
        fg = _composite_custom_overlay(fg, custom_vectors.get("foreground_overlay"))

    backplate_png = out / "hud_backplate.png"
    back.resize((config.width, config.height), Image.Resampling.LANCZOS).save(
        backplate_png, format="PNG"
    )

    foreground_png = out / "hud_foreground.png"
    fg.resize((config.width, config.height), Image.Resampling.LANCZOS).save(
        foreground_png, format="PNG"
    )

    # Per-second dynamic timecode overlays (transparent when progress bar is disabled/hidden)
    start_sec = config.start_sec if config.start_sec is not None else 0.0
    start_int = max(0, int(math.floor(start_sec)))
    end_int = max(start_int, int(math.floor(start_sec + config.duration_sec)))
    show_tc = components.text_overlay.style != "hidden" and components.text_overlay.show_progress
    tc_rgb = hex_to_rgb(components.text_overlay.primary_color)

    timecode_pngs: dict[int, Path] = {}
    if show_tc:
        for sec in range(start_int, end_int + 1):
            tc_img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            ImageDraw.Draw(tc_img).text(
                time_pos,
                format_timecode(float(sec)),
                font=f_time,
                fill=(*tc_rgb, 238),
            )
            tc_path = out / f"timecode_{sec:04d}.png"
            tc_img.resize((config.width, config.height), Image.Resampling.LANCZOS).save(
                tc_path, format="PNG"
            )
            timecode_pngs[sec] = tc_path
    else:
        blank_tc = out / "timecode_blank.png"
        Image.new("RGBA", (config.width, config.height), (0, 0, 0, 0)).save(blank_tc, format="PNG")
        timecode_pngs[start_int] = blank_tc

    return OverlayAssets(
        backplate_png=backplate_png,
        foreground_png=foreground_png,
        cover_png=cover_png,
        background_png=bg_png,
        timecode_pngs=timecode_pngs,
    )
