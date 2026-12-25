"""Calligraphic artistic text overlay renderer (zero opaque HUD box)."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from hzloom.models import NormalizedRect, TrackMetadata
from hzloom.overlay_typography import (
    fit_overlay_font,
    format_timecode,
    hex_to_rgb,
    load_overlay_font,
)
from hzloom.visual_components import VisualComponents


def _composite_artistic_shadow_and_echo(
    fg: Image.Image,
    title_str: str,
    artist_str: str,
    f_title: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    f_sub: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_sub_px: int,
    coords: tuple[int, int, int, int],
    w: int,
    h: int,
    scale: float,
    secondary_rgb: tuple[int, int, int],
    custom_fonts: Mapping[str, Path] | None,
) -> Image.Image:
    title_x, title_y, sub_x, sub_y = coords
    shadow_img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    sh_draw = ImageDraw.Draw(shadow_img)
    sh_off = max(2, int(3.5 * scale))
    sh_draw.text(
        (title_x + sh_off, title_y + sh_off), title_str, font=f_title, fill=(4, 10, 28, 175)
    )
    sh_draw.text((sub_x + sh_off, sub_y + sh_off), artist_str, font=f_sub, fill=(4, 10, 28, 155))
    fg = Image.alpha_composite(
        fg, shadow_img.filter(ImageFilter.GaussianBlur(radius=max(2, int(7.5 * scale))))
    )

    echo_img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ec_draw = ImageDraw.Draw(echo_img)
    echo_font = load_overlay_font(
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
    return Image.alpha_composite(
        fg, echo_img.filter(ImageFilter.GaussianBlur(radius=max(1, int(2.6 * scale))))
    )


def _composite_artistic_glow_and_foreground(
    fg: Image.Image,
    title_str: str,
    artist_str: str,
    f_title: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    f_sub: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    coords: tuple[int, int, int, int],
    w: int,
    h: int,
    scale: float,
    text_rgb: tuple[int, int, int],
    secondary_rgb: tuple[int, int, int],
) -> Image.Image:
    title_x, title_y, sub_x, sub_y = coords
    glow_img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    gl_draw = ImageDraw.Draw(glow_img)
    gl_draw.text((title_x, title_y), title_str, font=f_title, fill=(*secondary_rgb, 195))
    gl_draw.text((sub_x, sub_y), artist_str, font=f_sub, fill=(*secondary_rgb, 170))
    fg = Image.alpha_composite(
        fg, glow_img.filter(ImageFilter.GaussianBlur(radius=max(2, int(11 * scale))))
    )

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
    return fg


def _measure_artistic_typography(
    fg: Image.Image,
    components: VisualComponents,
    metadata: TrackMetadata,
    w: int,
    h: int,
    scale: float,
    custom_fonts: Mapping[str, Path] | None,
) -> tuple[
    str,
    str,
    ImageFont.FreeTypeFont | ImageFont.ImageFont,
    ImageFont.FreeTypeFont | ImageFont.ImageFont,
    int,
    tuple[int, int, int, int],
]:
    tr = components.text_overlay.rect
    tx0, ty0 = int(round(tr.x * w)), int(round(tr.y * h))
    tx1, ty1 = int(round((tr.x + tr.w) * w)), int(round((tr.y + tr.h) * h))
    box_w, box_h = max(40, tx1 - tx0), max(40, ty1 - ty0)

    title_str = components.text_overlay.title or metadata.title
    base_artist = components.text_overlay.artist or metadata.artist
    artist_str = (
        f"{base_artist}  /  {components.text_overlay.genre}"
        if components.text_overlay.genre
        else base_artist
    )
    measure = ImageDraw.Draw(fg)
    max_title_px = max(24, min(int(box_h * 0.48), int(112 * scale)))
    f_title = fit_overlay_font(
        measure,
        title_str,
        "artistic_title",
        max_size=max_title_px,
        min_size=max(14, int(30 * scale)),
        max_width=int(box_w * 0.96),
        custom_fonts=custom_fonts,
    )
    max_sub_px = max(16, min(int(box_h * 0.28), int(62 * scale)))
    f_sub = fit_overlay_font(
        measure,
        artist_str,
        "artistic_subtitle",
        max_size=max_sub_px,
        min_size=max(12, int(20 * scale)),
        max_width=int(box_w * 0.90),
        custom_fonts=custom_fonts,
    )
    t_bbox = measure.textbbox((0, 0), title_str, font=f_title)
    s_bbox = measure.textbbox((0, 0), artist_str, font=f_sub)
    t_h = max(1, int(t_bbox[3] - t_bbox[1]))
    s_h = max(1, int(s_bbox[3] - s_bbox[1]))
    title_x = tx0 + int(box_w * 0.015)
    title_y = ty0 + int(max(0, (box_h - (t_h + s_h + int(24 * scale))) * 0.32))
    coords = (title_x, title_y, title_x + int(box_w * 0.032), title_y + t_h + int(16 * scale))
    return title_str, artist_str, f_title, f_sub, max_sub_px, coords


def render_artistic_text_layer(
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
    text_rgb = hex_to_rgb(components.text_overlay.primary_color)
    title_str, artist_str, f_title, f_sub, max_sub_px, coords = _measure_artistic_typography(
        fg, components, metadata, w, h, scale, custom_fonts
    )
    fg = _composite_artistic_shadow_and_echo(
        fg,
        title_str,
        artist_str,
        f_title,
        f_sub,
        max_sub_px,
        coords,
        w,
        h,
        scale,
        secondary_rgb,
        custom_fonts,
    )
    fg = _composite_artistic_glow_and_foreground(
        fg, title_str, artist_str, f_title, f_sub, coords, w, h, scale, text_rgb, secondary_rgb
    )

    f_time = load_overlay_font("mono", max(9, int(18 * scale)), custom_fonts=custom_fonts)
    prx0 = int(round(progress_rect.x * w))
    pry = int(round(progress_rect.y * h))
    prx1 = int(round((progress_rect.x + progress_rect.w) * w))
    time_y = pry + max(4, int(14 * scale))

    if components.text_overlay.show_progress:
        rail_h = max(1, int(2.0 * scale))
        ImageDraw.Draw(back).rounded_rectangle(
            [prx0, pry - rail_h, prx1, pry + rail_h], radius=rail_h, fill=(255, 255, 255, 72)
        )
        crisp_draw = ImageDraw.Draw(fg)
        total_str = format_timecode(metadata.duration_sec)
        tb = crisp_draw.textbbox((0, 0), total_str, font=f_time)
        crisp_draw.text(
            (prx1 - (tb[2] - tb[0]), time_y), total_str, font=f_time, fill=(*text_rgb, 215)
        )

    return back, fg, (prx0, time_y), f_time
