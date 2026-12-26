"""Shared typography, font fallback, CJK detection, color, and timecode helpers for 2D overlays."""

from __future__ import annotations

import math
from collections.abc import Mapping
from pathlib import Path

from PIL import ImageDraw, ImageFont

FONT_CANDIDATES: dict[str, tuple[str, ...]] = {
    "bold": (
        "/usr/share/fonts/truetype/lato/Lato-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ),
    "heavy": (
        "/usr/share/fonts/truetype/lato/Lato-Heavy.ttf",
        "/usr/share/fonts/truetype/lato/Lato-Black.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ),
    "semibold": (
        "/usr/share/fonts/truetype/lato/Lato-Semibold.ttf",
        "/usr/share/fonts/truetype/lato/Lato-Medium.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ),
    "regular": (
        "/usr/share/fonts/truetype/lato/Lato-Regular.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ),
    "light": (
        "/usr/share/fonts/truetype/lato/Lato-Light.ttf",
        "/usr/share/fonts/truetype/lato/Lato-Regular.ttf",
    ),
    "mono": (
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
    ),
    "cjk_bold": (
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ),
    "cjk_regular": (
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ),
}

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


def format_timecode(seconds: float) -> str:
    """Format seconds as M:SS."""
    clamped = max(0, int(math.floor(seconds)))
    mins, secs = divmod(clamped, 60)
    return f"{mins}:{secs:02d}"


def hex_to_rgb(color_hex: str) -> tuple[int, int, int]:
    """Convert `#RRGGBB` hex string to an RGB 0..255 tuple."""
    cleaned = color_hex.strip().lstrip("#")
    if len(cleaned) != 6:
        return (255, 34, 68)
    return (int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16))


def contains_cjk(text: str) -> bool:
    """Return True when text contains CJK/Hangul/Fullwidth characters."""
    for ch in text:
        code = ord(ch)
        if (
            0x3000 <= code <= 0x9FFF
            or 0xAC00 <= code <= 0xD7AF
            or 0xF900 <= code <= 0xFAFF
            or 0xFF00 <= code <= 0xFFEF
        ):
            return True
    return False


def _try_load_truetype(path: str | Path, size: int) -> ImageFont.FreeTypeFont | None:
    try:
        return ImageFont.truetype(str(path), size=size)
    except OSError:
        return None


def _load_custom_font(
    style: str,
    size: int,
    has_cjk: bool,
    custom_fonts: Mapping[str, Path],
) -> ImageFont.FreeTypeFont | None:
    if has_cjk:
        keys: tuple[str, ...] = (
            (f"cjk_{style}", "cjk_title", "cjk_display", "cjk")
            if style in {"artistic_title", "bold", "heavy", "semibold"}
            else (f"cjk_{style}", "cjk_subtitle", "cjk_regular", "cjk")
        )
    else:
        keys = (style, "display") if style == "artistic_title" else (style,)

    for key in keys:
        font_path = custom_fonts.get(key)
        if font_path is None:
            continue
        loaded = _try_load_truetype(font_path, size)
        if loaded is not None:
            return loaded
    return None


def _system_font_candidates(style: str, has_cjk: bool) -> tuple[str, ...]:
    if not has_cjk:
        return ARTISTIC_FONT_CANDIDATES.get(
            style, FONT_CANDIDATES.get(style, FONT_CANDIDATES["regular"])
        )
    if style == "artistic_title":
        return ARTISTIC_FONT_CANDIDATES["cjk_serif_bold"]
    if style == "artistic_subtitle":
        return ARTISTIC_FONT_CANDIDATES["cjk_serif_regular"]
    if style in {"bold", "heavy", "semibold"}:
        return FONT_CANDIDATES["cjk_bold"]
    return FONT_CANDIDATES["cjk_regular"]


def load_overlay_font(
    style: str,
    size: int,
    *,
    text: str = "",
    custom_fonts: Mapping[str, Path] | None = None,
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Resolve template custom font or system font with automatic CJK fallback."""
    has_cjk = bool(text and contains_cjk(text))
    if custom_fonts:
        custom = _load_custom_font(style, size, has_cjk, custom_fonts)
        if custom is not None:
            return custom
    for candidate in _system_font_candidates(style, has_cjk):
        if Path(candidate).is_file():
            loaded = _try_load_truetype(candidate, size)
            if loaded is not None:
                return loaded
    return ImageFont.load_default()


def fit_overlay_font(
    draw: ImageDraw.ImageDraw,
    text: str,
    style: str,
    max_size: int,
    min_size: int,
    max_width: int,
    *,
    custom_fonts: Mapping[str, Path] | None = None,
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Shrink font size from max_size down to min_size until text fits max_width."""
    size = max(min_size, max_size)
    while size >= min_size:
        font = load_overlay_font(style, size, text=text, custom_fonts=custom_fonts)
        bbox = draw.textbbox((0, 0), text, font=font)
        if (bbox[2] - bbox[0]) <= max_width:
            return font
        size -= 2
    return load_overlay_font(style, min_size, text=text, custom_fonts=custom_fonts)
