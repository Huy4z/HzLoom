"""Cover artwork preparation, fallback music icon, graded backdrops, and cover borders."""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from hzloom.models import PreviewRenderConfig
from hzloom.visual_components import CoverComponent, VisualComponents


def _render_music_icon_backdrop(
    accent_rgb: tuple[int, int, int],
    secondary_rgb: tuple[int, int, int],
    size: int,
) -> Image.Image:
    yy, xx = np.mgrid[0:size, 0:size].astype(np.float32)
    u = (xx / float(size)) * 2.0 - 1.0
    v = (yy / float(size)) * 2.0 - 1.0
    r = np.sqrt(u * u + v * v)

    ar, ag, ab = (c / 255.0 for c in accent_rgb)
    sr, sg, sb = (c / 255.0 for c in secondary_rgb)

    base = np.zeros((size, size, 3), dtype=np.float32)
    base[:, :, 0] = 0.032 + 0.025 * np.clip(1.0 - r * 0.85, 0.0, 1.0)
    base[:, :, 1] = 0.036 + 0.022 * np.clip(1.0 - r * 0.88, 0.0, 1.0)
    base[:, :, 2] = 0.062 + 0.048 * np.clip(1.0 - r * 0.78, 0.0, 1.0)

    d_accent = np.sqrt((u - 0.25) ** 2 + (v + 0.22) ** 2)
    d_sec = np.sqrt((u + 0.32) ** 2 + (v - 0.30) ** 2)
    d_center = np.sqrt(u * u + v * v)
    glow_a = np.exp(-d_accent * d_accent * 3.0) * 0.38
    glow_s = np.exp(-d_sec * d_sec * 3.4) * 0.24
    glow_c = np.exp(-d_center * d_center * 5.0) * 0.18
    for ch, (ac, sc) in enumerate(((ar, sr), (ag, sg), (ab, sb))):
        base[:, :, ch] += glow_a * ac + glow_s * sc + glow_c * (0.6 * ac + 0.4 * sc)

    vignette = np.clip(1.05 - 0.48 * (r * r), 0.20, 1.0)
    base *= vignette[:, :, np.newaxis]
    rng = np.random.default_rng(seed=4201)
    base = np.clip(base + rng.normal(0.0, 0.009, size=base.shape).astype(np.float32), 0.0, 1.0)
    return Image.fromarray(np.clip(base * 255.0, 0, 255).astype(np.uint8), mode="RGB").convert(
        "RGBA"
    )


def _draw_music_icon_glyph(accent_rgb: tuple[int, int, int], size: int) -> Image.Image:
    s = size * 2
    icon_layer = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(icon_layer)
    cx, cy = s // 2, s // 2

    outer_r = int(s * 0.31)
    inner_r = int(s * 0.265)
    draw.ellipse(
        [cx - outer_r, cy - outer_r, cx + outer_r, cy + outer_r],
        fill=(14, 17, 26, 155),
        outline=(240, 244, 252, 95),
        width=int(s * 0.004),
    )
    draw.ellipse(
        [cx - inner_r, cy - inner_r, cx + inner_r, cy + inner_r],
        outline=(*accent_rgb, 140),
        width=int(s * 0.0025),
    )

    note_col = (244, 247, 255, 240)
    stem_w = int(s * 0.024)
    lx, rx_stem = cx - int(s * 0.072), cx + int(s * 0.095)
    lh_y, rh_y = cy + int(s * 0.115), cy + int(s * 0.080)
    tl_y, tr_y = cy - int(s * 0.120), cy - int(s * 0.158)
    draw.rectangle([lx, tl_y, lx + stem_w, lh_y], fill=note_col)
    draw.rectangle([rx_stem, tr_y, rx_stem + stem_w, rh_y], fill=note_col)
    beam_h, sub_off, sub_h = int(s * 0.036), int(s * 0.050), int(s * 0.016)
    draw.polygon(
        [
            (lx, tl_y),
            (rx_stem + stem_w, tr_y),
            (rx_stem + stem_w, tr_y + beam_h),
            (lx, tl_y + beam_h),
        ],
        fill=note_col,
    )
    draw.polygon(
        [
            (lx, tl_y + sub_off),
            (rx_stem + stem_w, tr_y + sub_off),
            (rx_stem + stem_w, tr_y + sub_off + sub_h),
            (lx, tl_y + sub_off + sub_h),
        ],
        fill=(*accent_rgb, 230),
    )
    rx, ry = int(s * 0.056), int(s * 0.042)
    for hx, hy in (
        (lx + stem_w - rx + int(s * 0.008), lh_y),
        (rx_stem + stem_w - rx + int(s * 0.008), rh_y),
    ):
        draw.ellipse([hx - rx, hy - ry, hx + rx, hy + ry], fill=note_col)
    return icon_layer.resize((size, size), Image.Resampling.LANCZOS)


def generate_default_music_icon_cover(
    output_path: Path,
    accent_rgb: tuple[int, int, int],
    secondary_rgb: tuple[int, int, int],
    size: int = 1024,
) -> Path:
    """Render a clean default music-note icon cover when source audio has no cover art."""
    img = _render_music_icon_backdrop(accent_rgb, secondary_rgb, size)
    icon_down = _draw_music_icon_glyph(accent_rgb, size)
    Image.alpha_composite(img, icon_down).convert("RGB").save(output_path, format="PNG")
    return output_path


def apply_circle_alpha_mask(rgb_img: Image.Image) -> Image.Image:
    """Apply a 2x-supersampled anti-aliased circular alpha mask to a square cover image."""
    size = rgb_img.width
    hi = size * 2
    mask_hi = Image.new("L", (hi, hi), 0)
    pad = int(hi * 0.008)
    ImageDraw.Draw(mask_hi).ellipse([pad, pad, hi - pad, hi - pad], fill=255)
    mask = mask_hi.resize((size, size), Image.Resampling.LANCZOS)
    rgba = rgb_img.convert("RGBA")
    rgba.putalpha(mask)
    return rgba


def _compute_ambient_sky_and_glow(
    width: int,
    height: int,
    primary_rgb: tuple[int, int, int],
    secondary_rgb: tuple[int, int, int],
) -> tuple[np.ndarray, np.ndarray, np.ndarray, float]:
    yy, xx = np.mgrid[0:height, 0:width].astype(np.float32)
    u = xx / float(max(width, 1))
    v = yy / float(max(height, 1))
    pr, pg, pb = (c / 255.0 for c in primary_rgb)
    sr, sg, sb = (c / 255.0 for c in secondary_rgb)

    horizon_v = 0.48
    img = np.zeros((height, width, 3), dtype=np.float32)
    sky_grad = np.clip(1.0 - np.abs(v - horizon_v) * 2.1, 0.0, 1.0)
    water_mask = np.clip((v - horizon_v) / 0.04, 0.0, 1.0)
    ripples = 0.5 + 0.5 * np.sin(v * 210.0 + np.sin(u * 18.0 + v * 12.0) * 1.4) * np.cos(
        u * 26.0 - v * 45.0
    )

    img[:, :, 0] = 0.015 + 0.035 * sky_grad + water_mask * (0.02 + 0.035 * ripples)
    img[:, :, 1] = 0.024 + 0.055 * sky_grad + water_mask * (0.045 + 0.055 * ripples)
    img[:, :, 2] = 0.055 + 0.125 * sky_grad + water_mask * (0.11 + 0.11 * ripples)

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
    return img, u, v, horizon_v


def generate_default_ambient_backdrop(
    width: int,
    height: int,
    primary_rgb: tuple[int, int, int],
    secondary_rgb: tuple[int, int, int],
) -> Image.Image:
    """Generate a dreamy night-sky & luminous water-horizon artwork fallback for artwork mode."""
    img, u, v, horizon_v = _compute_ambient_sky_and_glow(width, height, primary_rgb, secondary_rgb)
    rng = np.random.default_rng(seed=9102)
    star_count = max(120, (width * height) // 12000)
    sx = rng.integers(0, width, size=star_count)
    sy = rng.integers(0, max(1, int(height * horizon_v)), size=star_count)
    sbright = rng.uniform(0.35, 0.95, size=star_count).astype(np.float32)
    for x_i, y_i, b_val in zip(sx, sy, sbright, strict=True):
        img[y_i, x_i, 0] = min(1.0, img[y_i, x_i, 0] + b_val * 0.85)
        img[y_i, x_i, 1] = min(1.0, img[y_i, x_i, 1] + b_val * 0.92)
        img[y_i, x_i, 2] = min(1.0, img[y_i, x_i, 2] + b_val)

    uc = u * 2.0 - 1.0
    vc = v * 2.0 - 1.0
    vig = np.clip(1.04 - 0.32 * (uc * uc + vc * vc), 0.35, 1.0)
    img *= vig[:, :, np.newaxis]
    return Image.fromarray(np.clip(img * 255.0, 0, 255).astype(np.uint8), mode="RGB")


def cover_fit_resize(img: Image.Image, target_w: int, target_h: int) -> Image.Image:
    """Center-crop and resize an image to cover target_w x target_h."""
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


def _resolve_square_cover(
    output_dir: Path,
    config: PreviewRenderConfig,
    primary_rgb: tuple[int, int, int],
    secondary_rgb: tuple[int, int, int],
) -> Image.Image:
    if config.cover_path and Path(config.cover_path).is_file():
        with Image.open(config.cover_path) as raw:
            rgb = raw.convert("RGB")
            side = min(rgb.width, rgb.height)
            left = (rgb.width - side) // 2
            top = (rgb.height - side) // 2
            return rgb.crop((left, top, left + side, top + side)).resize(
                (1024, 1024), Image.Resampling.LANCZOS
            )
    raw_cover_path = output_dir / "_cover_raw_square.png"
    generate_default_music_icon_cover(raw_cover_path, primary_rgb, secondary_rgb, size=1024)
    try:
        with Image.open(raw_cover_path) as gen:
            return gen.convert("RGB").copy()
    finally:
        raw_cover_path.unlink(missing_ok=True)


def _resolve_base_background(
    config: PreviewRenderConfig,
    mode: str,
    cover_sq: Image.Image,
    primary_rgb: tuple[int, int, int],
    secondary_rgb: tuple[int, int, int],
) -> Image.Image:
    has_bg = bool(config.background_path and Path(config.background_path).is_file())
    has_cov = bool(config.cover_path and Path(config.cover_path).is_file())
    if mode == "artwork":
        if has_bg and config.background_path:
            with Image.open(config.background_path) as src_bg:
                return cover_fit_resize(src_bg, config.width, config.height)
        if has_cov and config.cover_path:
            with Image.open(config.cover_path) as src_cov:
                return cover_fit_resize(src_cov, config.width, config.height)
        return generate_default_ambient_backdrop(
            config.width, config.height, primary_rgb, secondary_rgb
        )
    if has_cov:
        return cover_fit_resize(cover_sq, config.width, config.height)
    if has_bg and config.background_path:
        with Image.open(config.background_path) as src_bg:
            return cover_fit_resize(src_bg, config.width, config.height)
    return cover_fit_resize(cover_sq, config.width, config.height)


def _grade_background(
    base_bg: Image.Image,
    mode: str,
    width: int,
    height: int,
    primary_rgb: tuple[int, int, int],
    secondary_rgb: tuple[int, int, int],
) -> Image.Image:
    arr = np.asarray(base_bg, dtype=np.float32) / 255.0
    yy, xx = np.mgrid[0:height, 0:width].astype(np.float32)
    u = (xx / float(width)) * 2.0 - 1.0
    v = (yy / float(height)) * 2.0 - 1.0
    r2 = u * u + v * v

    if mode == "blurred_cover":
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
        vig = np.clip(1.03 - 0.16 * r2, 0.74, 1.0)
        arr *= vig[:, :, np.newaxis]
    return Image.fromarray(np.clip(arr * 255.0, 0, 255).astype(np.uint8), mode="RGB")


def prepare_cover_and_background(
    *,
    output_dir: Path,
    config: PreviewRenderConfig,
    components: VisualComponents,
    primary_rgb: tuple[int, int, int],
    secondary_rgb: tuple[int, int, int],
) -> tuple[Path, Path]:
    """Generate resolved RGBA cover PNG and graded RGB background PNG."""
    cover_png = output_dir / "cover_resolved.png"
    bg_png = output_dir / "background_resolved.png"

    cover_sq = _resolve_square_cover(output_dir, config, primary_rgb, secondary_rgb)
    cover_out = (
        apply_circle_alpha_mask(cover_sq)
        if components.cover.shape == "circle"
        else cover_sq.convert("RGBA")
    )
    cover_out.save(cover_png, format="PNG")

    bg_cfg = components.background
    base_bg = _resolve_base_background(config, bg_cfg.mode, cover_sq, primary_rgb, secondary_rgb)
    if bg_cfg.blur_strength > 0.0:
        blur_radius = max(0.5, bg_cfg.blur_strength * 40.0 * (config.width / 1920.0))
        base_bg = base_bg.filter(ImageFilter.GaussianBlur(radius=blur_radius))

    graded = _grade_background(
        base_bg, bg_cfg.mode, config.width, config.height, primary_rgb, secondary_rgb
    )
    graded.save(bg_png, format="PNG")
    return cover_png, bg_png


def _draw_circle_cover_border(
    fg_draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    scale: float,
    border_w: int,
    accent_rgba: tuple[int, int, int, int],
    cyber_style: bool,
) -> None:
    cx0, cy0, cx1, cy1 = box
    fg_draw.ellipse([cx0, cy0, cx1, cy1], outline=(248, 252, 255, 240), width=border_w)
    ring_pad = int(12 * scale)
    outer_box = [cx0 - ring_pad, cy0 - ring_pad, cx1 + ring_pad, cy1 + ring_pad]
    if cyber_style:
        fg_draw.arc(outer_box, start=205, end=290, fill=accent_rgba, width=max(2, int(3 * scale)))
        fg_draw.arc(
            outer_box,
            start=25,
            end=110,
            fill=(255, 255, 255, 185),
            width=max(2, int(2.4 * scale)),
        )
    else:
        fg_draw.ellipse(outer_box, outline=(*accent_rgba[:3], 120), width=max(1, int(1.8 * scale)))


def _draw_square_cover_border(
    fg_draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    scale: float,
    border_w: int,
    accent_rgba: tuple[int, int, int, int],
    cyber_style: bool,
) -> None:
    cx0, cy0, cx1, cy1 = box
    fg_draw.rectangle([cx0, cy0, cx1, cy1], outline=(250, 252, 255, 245), width=border_w)
    if not cyber_style:
        return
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


def draw_cover_decorations(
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
    box = (cx0, cy0, cx1, cy1)
    if cover.shape == "circle":
        _draw_circle_cover_border(fg_draw, box, scale, border_w, accent_rgba, cyber_style)
    else:
        _draw_square_cover_border(fg_draw, box, scale, border_w, accent_rgba, cyber_style)
    return back


def composite_custom_overlay(layer: Image.Image, overlay_path: Path | None) -> Image.Image:
    """Alpha-composite an optional template-bundled RGBA vector overlay onto layer."""
    if overlay_path is None or not overlay_path.is_file():
        return layer
    try:
        with Image.open(overlay_path) as extra:
            rgba = extra.convert("RGBA").resize(layer.size, Image.Resampling.LANCZOS)
            return Image.alpha_composite(layer, rgba)
    except OSError:
        return layer
