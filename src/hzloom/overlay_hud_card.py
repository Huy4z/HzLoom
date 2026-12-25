"""2D Cyber HUD glass card, telemetry, and wireframe overlay renderer."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from hzloom.models import NormalizedRect, PreviewRenderConfig, TemplateLayout, TrackMetadata
from hzloom.overlay_hud_badges import draw_chamfer_icon, draw_diagonal_hatches
from hzloom.overlay_typography import (
    fit_overlay_font,
    format_timecode,
    hex_to_rgb,
    load_overlay_font,
)
from hzloom.visual_components import VisualComponents


@dataclass(frozen=True)
class _HudPanelMetrics:
    hx0: int
    hy0: int
    hx1: int
    hy1: int
    panel_w: int
    panel_h: int
    hud_s: float
    w: int
    h: int
    scale: float


@dataclass(frozen=True)
class _HudRenderStyle:
    accent_rgba: tuple[int, int, int, int]
    secondary_rgb: tuple[int, int, int]
    text_rgb: tuple[int, int, int]
    f_label: ImageFont.FreeTypeFont | ImageFont.ImageFont
    f_mono_sm: ImageFont.FreeTypeFont | ImageFont.ImageFont
    custom_fonts: Mapping[str, Path] | None


def _draw_hud_glass_fill(
    back: Image.Image, m: _HudPanelMetrics, accent_rgb: tuple[int, int, int]
) -> Image.Image:
    shadow_layer = Image.new("RGBA", (m.w, m.h), (0, 0, 0, 0))
    ImageDraw.Draw(shadow_layer).rounded_rectangle(
        [
            m.hx0 - int(10 * m.scale),
            m.hy0 - int(6 * m.scale),
            m.hx1 + int(10 * m.scale),
            m.hy1 + int(14 * m.scale),
        ],
        radius=max(2, int(8 * m.scale)),
        fill=(0, 0, 0, 115),
    )
    shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=max(1, int(18 * m.scale))))
    back = Image.alpha_composite(back, shadow_layer)

    py_grid, px_grid = np.mgrid[0 : m.panel_h, 0 : m.panel_w].astype(np.float32)
    gu, gv = px_grid / float(m.panel_w), py_grid / float(m.panel_h)
    panel_rgba = np.zeros((m.panel_h, m.panel_w, 4), dtype=np.float32)
    sheen = np.exp(-((gu * 0.95 + gv * 1.2) ** 2) * 3.8) * 14.0
    accent_kiss = np.exp(-((gu - 0.10) ** 2 + (gv - 0.80) ** 2) * 4.2) * 15.0
    panel_rgba[:, :, 0] = 7.0 + sheen * 0.8 + accent_kiss * (accent_rgb[0] / 255.0) * 0.75
    panel_rgba[:, :, 1] = 8.5 + sheen * 0.9 + accent_kiss * (accent_rgb[1] / 255.0) * 0.75
    panel_rgba[:, :, 2] = 14.0 + sheen * 1.1 + accent_kiss * (accent_rgb[2] / 255.0) * 0.75
    panel_rgba[:, :, 3] = 152.0 + 28.0 * gv
    panel_img = Image.fromarray(np.clip(panel_rgba, 0, 255).astype(np.uint8), mode="RGBA")
    back.alpha_composite(panel_img, dest=(m.hx0, m.hy0))
    return back


def _draw_hud_guides_and_rail(
    back: Image.Image,
    m: _HudPanelMetrics,
    components: VisualComponents,
    progress_rect: NormalizedRect,
) -> tuple[int, int, int]:
    bdraw = ImageDraw.Draw(back)
    if components.spectrum.style in {"bars", "waveform"}:
        sr = components.spectrum.rect
        sx0, sy0 = int(round(sr.x * m.w)), int(round(sr.y * m.h))
        sx1, sy1 = int(round((sr.x + sr.w) * m.w)), int(round((sr.y + sr.h) * m.h))
        for frac in (0.25, 0.50, 0.75):
            gy = int(sy0 + (sy1 - sy0) * frac)
            bdraw.line(
                [(sx0, gy), (sx1, gy)], fill=(255, 255, 255, 20), width=max(1, int(1.2 * m.scale))
            )
        bdraw.line(
            [(sx0, sy1), (sx1, sy1)], fill=(255, 255, 255, 115), width=max(2, int(2.0 * m.scale))
        )

    prx0, pry = int(round(progress_rect.x * m.w)), int(round(progress_rect.y * m.h))
    prx1 = int(round((progress_rect.x + progress_rect.w) * m.w))
    if components.text_overlay.show_progress:
        rail_h = max(2, int(3.0 * m.scale))
        bdraw.rounded_rectangle(
            [prx0, pry - rail_h, prx1, pry + rail_h], radius=rail_h, fill=(255, 255, 255, 58)
        )
    return prx0, pry, prx1


def _draw_hud_outer_frame(
    fg_draw: ImageDraw.ImageDraw, m: _HudPanelMetrics, accent_rgba: tuple[int, int, int, int]
) -> None:
    fg_draw.rectangle(
        [m.hx0, m.hy0, m.hx1, m.hy1],
        outline=(255, 255, 255, 52),
        width=max(1, int(1.5 * m.scale)),
    )
    fg_draw.line(
        [(m.hx0, m.hy0), (m.hx1, m.hy0)],
        fill=(255, 255, 255, 110),
        width=max(2, int(2.0 * m.scale)),
    )
    brk, bw = max(10, int(28 * m.hud_s)), max(2, int(3.2 * m.scale))
    for bx, by, dx, dy, col in (
        (m.hx0, m.hy0, 1, 1, (255, 255, 255, 235)),
        (m.hx1, m.hy0, -1, 1, accent_rgba),
        (m.hx0, m.hy1, 1, -1, accent_rgba),
        (m.hx1, m.hy1, -1, -1, (255, 255, 255, 235)),
    ):
        fg_draw.line([(bx, by), (bx + dx * brk, by)], fill=col, width=bw)
        fg_draw.line([(bx, by), (bx, by + dy * brk)], fill=col, width=bw)


def _draw_hud_track_block(
    fg_draw: ImageDraw.ImageDraw,
    m: _HudPanelMetrics,
    title_str: str,
    style: _HudRenderStyle,
) -> tuple[int, int, int, int, int]:
    icon_sz = max(14, int(42 * m.hud_s))
    col1_x = m.hx0 + int(m.panel_w * 0.040)
    tr_y = m.hy0 + int(m.panel_h * 0.038)
    lbl_x = col1_x + icon_sz + int(16 * m.hud_s)
    title_max_w = max(40, int(m.panel_w * 0.54))

    draw_chamfer_icon(fg_draw, col1_x, tr_y, icon_sz, "track", style.accent_rgba)
    fg_draw.text(
        (lbl_x, tr_y - int(2 * m.hud_s)),
        "TRACK NAME",
        font=style.f_label,
        fill=(215, 224, 238, 200),
    )
    fg_draw.rectangle(
        [lbl_x, tr_y + int(28 * m.hud_s), lbl_x + int(76 * m.hud_s), tr_y + int(33 * m.hud_s)],
        fill=style.accent_rgba,
    )
    line_end_x = m.hx0 + int(m.panel_w * 0.56)
    if line_end_x > lbl_x + int(88 * m.hud_s):
        fg_draw.line(
            [
                (lbl_x + int(84 * m.hud_s), tr_y + int(31 * m.hud_s)),
                (line_end_x, tr_y + int(31 * m.hud_s)),
            ],
            fill=(255, 255, 255, 48),
            width=max(1, int(1.4 * m.scale)),
        )
    f_title = fit_overlay_font(
        fg_draw,
        title_str,
        "bold",
        max_size=max(14, int(46 * m.hud_s)),
        min_size=max(10, int(22 * m.hud_s)),
        max_width=title_max_w,
        custom_fonts=style.custom_fonts,
    )
    fg_draw.text(
        (col1_x + int(4 * m.hud_s), m.hy0 + int(m.panel_h * 0.119)),
        title_str,
        font=f_title,
        fill=(*style.text_rgb, 248),
    )
    return icon_sz, col1_x, tr_y, lbl_x, title_max_w


def _draw_hud_artist_block(
    fg_draw: ImageDraw.ImageDraw,
    m: _HudPanelMetrics,
    artist_str: str,
    style: _HudRenderStyle,
    icon_sz: int,
    col1_x: int,
    lbl_x: int,
    title_max_w: int,
) -> None:
    ar_y = m.hy0 + int(m.panel_h * 0.222)
    draw_chamfer_icon(fg_draw, col1_x, ar_y, icon_sz, "artist", style.accent_rgba)
    fg_draw.text(
        (lbl_x, ar_y - int(2 * m.hud_s)), "ARTIST", font=style.f_label, fill=(215, 224, 238, 200)
    )
    fg_draw.rectangle(
        [lbl_x, ar_y + int(28 * m.hud_s), lbl_x + int(54 * m.hud_s), ar_y + int(33 * m.hud_s)],
        fill=(235, 240, 250, 200),
    )
    f_artist = fit_overlay_font(
        fg_draw,
        artist_str,
        "semibold",
        max_size=max(12, int(36 * m.hud_s)),
        min_size=max(10, int(18 * m.hud_s)),
        max_width=title_max_w,
        custom_fonts=style.custom_fonts,
    )
    fg_draw.text(
        (col1_x + int(4 * m.hud_s), m.hy0 + int(m.panel_h * 0.299)),
        artist_str,
        font=f_artist,
        fill=(*style.text_rgb, 236),
    )


def _draw_hud_telemetry(
    fg_draw: ImageDraw.ImageDraw,
    m: _HudPanelMetrics,
    col2_x: int,
    metadata: TrackMetadata,
    style: _HudRenderStyle,
) -> None:
    telem1 = f"SR {metadata.sample_rate / 1000.0:.1f} kHz  //  CH {metadata.channels}  //  BT.709"
    fg_draw.text(
        (col2_x + int(2 * m.hud_s), m.hy0 + int(m.panel_h * 0.235)),
        telem1,
        font=style.f_mono_sm,
        fill=(185, 198, 220, 155),
    )
    fg_draw.text(
        (col2_x + int(2 * m.hud_s), m.hy0 + int(m.panel_h * 0.272)),
        "ENGINE  BLENDER 5.x EEVEE // AgX",
        font=style.f_mono_sm,
        fill=(185, 198, 220, 125),
    )
    draw_diagonal_hatches(
        fg_draw,
        col2_x + int(2 * m.hud_s),
        m.hy0 + int(m.panel_h * 0.315),
        m.hx1 - int(m.panel_w * 0.055),
        m.hy0 + int(m.panel_h * 0.333),
        step=max(6, int(14 * m.hud_s)),
        slant=max(4, int(9 * m.hud_s)),
        width=max(1, int(1.6 * m.scale)),
        color=(255, 255, 255, 70),
    )


def _draw_hud_genre_column(
    fg_draw: ImageDraw.ImageDraw,
    m: _HudPanelMetrics,
    icon_sz: int,
    tr_y: int,
    metadata: TrackMetadata,
    bpm: float,
    genre_str: str,
    style: _HudRenderStyle,
) -> None:
    if m.panel_w < int(0.32 * m.w):
        return
    col2_x = m.hx0 + int(m.panel_w * 0.608)
    draw_chamfer_icon(fg_draw, col2_x, tr_y, icon_sz, "genre", style.accent_rgba)
    g_lbl_x = col2_x + icon_sz + int(16 * m.hud_s)
    fg_draw.text(
        (g_lbl_x, tr_y - int(2 * m.hud_s)),
        "GENRE // BPM",
        font=style.f_label,
        fill=(215, 224, 238, 200),
    )
    fg_draw.rectangle(
        [g_lbl_x, tr_y + int(28 * m.hud_s), g_lbl_x + int(68 * m.hud_s), tr_y + int(33 * m.hud_s)],
        fill=(*style.secondary_rgb, 215),
    )
    genre_line = f"/ {genre_str}  ///  {round(bpm)} BPM"
    f_genre = fit_overlay_font(
        fg_draw,
        genre_line,
        "regular",
        max_size=max(11, int(26 * m.hud_s)),
        min_size=max(9, int(15 * m.hud_s)),
        max_width=max(30, m.hx1 - col2_x - int(16 * m.hud_s)),
        custom_fonts=style.custom_fonts,
    )
    fg_draw.text(
        (col2_x + int(2 * m.hud_s), m.hy0 + int(m.panel_h * 0.131)),
        genre_line,
        font=f_genre,
        fill=(236, 242, 252, 232),
    )
    _draw_hud_telemetry(fg_draw, m, col2_x, metadata, style)


def _draw_cyber_left_wireframe(
    fg: Image.Image,
    fg_draw: ImageDraw.ImageDraw,
    m: _HudPanelMetrics,
    metadata: TrackMetadata,
    bpm: float,
    config: PreviewRenderConfig,
    layout: TemplateLayout,
    style: _HudRenderStyle,
) -> None:
    lx0, ly0, lx1 = int(round(0.028 * m.w)), int(round(0.142 * m.h)), int(round(0.374 * m.w))
    fg_draw.line(
        [(lx0, ly0), (lx1, ly0)], fill=(255, 255, 255, 130), width=max(1, int(1.6 * m.scale))
    )
    for tick_i in range(24):
        tx = lx0 + int((lx1 - lx0) * tick_i / 23.0)
        th = int((14 if tick_i % 4 == 0 else 7) * m.scale)
        fg_draw.line(
            [(tx, ly0 - th), (tx, ly0)],
            fill=(255, 255, 255, 145 if tick_i % 4 == 0 else 75),
            width=max(1, int(1.4 * m.scale)),
        )
    fg_draw.text(
        (lx0 + int(4 * m.scale), int(round(0.160 * m.h))),
        config.hud_tag,
        font=style.f_mono_sm,
        fill=(232, 238, 248, 200),
    )
    draw_diagonal_hatches(
        fg_draw,
        int(round(0.268 * m.w)),
        int(round(0.158 * m.h)),
        lx1 - int(6 * m.scale),
        int(round(0.180 * m.h)),
        step=max(6, int(12 * m.scale)),
        slant=max(4, int(9 * m.scale)),
        width=max(2, int(2.0 * m.scale)),
        color=(255, 255, 255, 140),
    )
    start_sec = config.start_sec if config.start_sec is not None else 0.0
    end_sec = min(metadata.duration_sec, start_sec + config.duration_sec)
    seg = (
        f"PREVIEW // {format_timecode(start_sec)} -> {format_timecode(end_sec)}   |   {bpm:.1f} BPM"
    )
    fg_draw.text(
        (lx0 + int(4 * m.scale), int(round(0.198 * m.h))),
        seg,
        font=style.f_mono_sm,
        fill=(195, 208, 228, 170),
    )
    _draw_cyber_wireframe_accents(fg, fg_draw, m, layout, style)


def _draw_cyber_wireframe_accents(
    fg: Image.Image,
    fg_draw: ImageDraw.ImageDraw,
    m: _HudPanelMetrics,
    layout: TemplateLayout,
    style: _HudRenderStyle,
) -> None:
    def px(u: float) -> int:
        return int(round(u * m.w))

    def py(v: float) -> int:
        return int(round(v * m.h))

    line_w = max(1, int(1.5 * m.scale))
    fg_draw.line(
        [(px(0.028), py(0.236)), (px(0.285), py(0.236))], fill=(255, 255, 255, 110), width=line_w
    )
    fg_draw.line(
        [(px(0.285), py(0.236)), (px(0.298), py(0.258))], fill=(255, 255, 255, 110), width=line_w
    )
    fg_draw.line(
        [(px(0.298), py(0.258)), (px(0.298), py(0.365))], fill=(255, 255, 255, 110), width=line_w
    )
    fg_draw.rectangle([px(0.362), py(0.215), px(0.367), py(0.292)], fill=(255, 255, 255, 210))
    fg_draw.rectangle([px(0.362), py(0.305), px(0.367), py(0.340)], fill=style.accent_rgba)
    fg_draw.ellipse([px(0.360), py(0.352), px(0.369), py(0.368)], fill=(255, 255, 255, 200))

    vert_text = "/// AUDIO MATRIX ///"
    f_vert = load_overlay_font("mono", max(8, int(16 * m.scale)), custom_fonts=style.custom_fonts)
    vb = fg_draw.textbbox((0, 0), vert_text, font=f_vert)
    v_w, v_h = int(math.ceil(vb[2] - vb[0])) + 16, int(math.ceil(vb[3] - vb[1])) + 16
    v_img = Image.new("RGBA", (v_w, v_h), (0, 0, 0, 0))
    ImageDraw.Draw(v_img).text((8, 6), vert_text, font=f_vert, fill=(235, 240, 252, 205))
    fg.alpha_composite(v_img.rotate(-90, expand=True), dest=(px(0.289), py(0.395)))
    draw_diagonal_hatches(
        fg_draw,
        px(0.366),
        py(0.455),
        px(0.378),
        py(0.765),
        step=max(6, int(13 * m.scale)),
        slant=max(4, int(10 * m.scale)),
        width=max(2, int(1.8 * m.scale)),
        color=(255, 255, 255, 115),
        vertical=True,
    )
    meq = layout.mini_eq_box.bounds
    fg_draw.line(
        [(px(meq[0]), py(meq[3])), (px(meq[2]), py(meq[3]))],
        fill=(255, 255, 255, 160),
        width=max(2, int(2.0 * m.scale)),
    )


def _build_hud_metrics_and_style(
    components: VisualComponents,
    w: int,
    h: int,
    scale: float,
    accent_rgb: tuple[int, int, int],
    secondary_rgb: tuple[int, int, int],
    custom_fonts: Mapping[str, Path] | None,
) -> tuple[_HudPanelMetrics, _HudRenderStyle]:
    tr = components.text_overlay.rect
    hx0, hy0 = int(round(tr.x * w)), int(round(tr.y * h))
    hx1, hy1 = int(round((tr.x + tr.w) * w)), int(round((tr.y + tr.h) * h))
    panel_w, panel_h = max(8, hx1 - hx0), max(8, hy1 - hy0)
    raw_s = scale * min(panel_w / max(1.0, 0.576 * w), panel_h / max(1.0, 0.780 * h))
    hud_s = max(scale * 0.28, min(scale * 1.35, raw_s))
    m = _HudPanelMetrics(hx0, hy0, hx1, hy1, panel_w, panel_h, hud_s, w, h, scale)
    style = _HudRenderStyle(
        accent_rgba=(*accent_rgb, 240),
        secondary_rgb=secondary_rgb,
        text_rgb=hex_to_rgb(components.text_overlay.primary_color),
        f_label=load_overlay_font("semibold", max(8, int(18 * hud_s)), custom_fonts=custom_fonts),
        f_mono_sm=load_overlay_font("mono", max(8, int(14 * hud_s)), custom_fonts=custom_fonts),
        custom_fonts=custom_fonts,
    )
    return m, style


def render_hud_text_layer(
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
    show_left_wireframe: bool,
) -> tuple[Image.Image, tuple[int, int], ImageFont.FreeTypeFont | ImageFont.ImageFont]:
    """Render Cyber HUD glass backplate + typography inside `components.text_overlay.rect`."""
    m, style = _build_hud_metrics_and_style(
        components, w, h, scale, accent_rgb, secondary_rgb, custom_fonts
    )
    back = _draw_hud_glass_fill(back, m, accent_rgb)
    prx0, pry, prx1 = _draw_hud_guides_and_rail(back, m, components, progress_rect)
    _draw_hud_outer_frame(fg_draw, m, style.accent_rgba)
    icon_sz, col1_x, tr_y, lbl_x, title_max_w = _draw_hud_track_block(
        fg_draw, m, components.text_overlay.title or metadata.title, style
    )
    _draw_hud_artist_block(
        fg_draw,
        m,
        components.text_overlay.artist or metadata.artist,
        style,
        icon_sz,
        col1_x,
        lbl_x,
        title_max_w,
    )
    genre_str = components.text_overlay.genre or config.genre_label or metadata.genre
    _draw_hud_genre_column(fg_draw, m, icon_sz, tr_y, metadata, bpm, genre_str, style)
    f_time = load_overlay_font("mono", max(10, int(24 * m.hud_s)), custom_fonts=custom_fonts)
    time_h = max(12, int(26 * m.hud_s))
    time_y = min(pry + max(6, int(26 * m.hud_s)), m.hy1 - time_h - max(4, int(10 * m.hud_s)))
    if components.text_overlay.show_progress:
        total_str = format_timecode(metadata.duration_sec)
        tb = fg_draw.textbbox((0, 0), total_str, font=f_time)
        fg_draw.text(
            (prx1 - (tb[2] - tb[0]), time_y), total_str, font=f_time, fill=(*style.text_rgb, 224)
        )
    if show_left_wireframe and layout is not None:
        _draw_cyber_left_wireframe(fg, fg_draw, m, metadata, bpm, config, layout, style)
    return back, (prx0, time_y), f_time
