"""Cyber HUD vector badge icons and diagonal hatch stroke primitives."""

from __future__ import annotations

from PIL import ImageDraw


def _draw_track_badge(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    size: int,
    dark: tuple[int, int, int, int],
    accent_rgba: tuple[int, int, int, int],
) -> None:
    draw.line(
        [(x + int(size * 0.2), y + int(size * 0.2)), (x + int(size * 0.8), y + int(size * 0.8))],
        fill=dark,
        width=max(3, size // 8),
    )
    draw.rectangle(
        [x + int(size * 0.56), y + int(size * 0.18), x + int(size * 0.82), y + int(size * 0.36)],
        fill=accent_rgba,
    )
    draw.rectangle(
        [x + int(size * 0.18), y + int(size * 0.64), x + int(size * 0.44), y + int(size * 0.82)],
        fill=dark,
    )


def _draw_artist_badge(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    size: int,
    dark: tuple[int, int, int, int],
    accent_rgba: tuple[int, int, int, int],
) -> None:
    cx = x + size // 2
    r_head = int(size * 0.18)
    draw.ellipse(
        [cx - r_head, y + int(size * 0.16), cx + r_head, y + int(size * 0.16) + 2 * r_head],
        fill=dark,
    )
    shoulders = [
        (x + int(size * 0.16), y + size - int(size * 0.14)),
        (x + int(size * 0.28), y + int(size * 0.58)),
        (x + int(size * 0.72), y + int(size * 0.58)),
        (x + int(size * 0.84), y + size - int(size * 0.14)),
    ]
    draw.polygon(shoulders, fill=dark)
    draw.rectangle(
        [x + int(size * 0.68), y + int(size * 0.14), x + int(size * 0.86), y + int(size * 0.26)],
        fill=accent_rgba,
    )


def _draw_genre_badge(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    size: int,
    dark: tuple[int, int, int, int],
    accent_rgba: tuple[int, int, int, int],
) -> None:
    bar_w, gap = max(4, size // 7), max(3, size // 11)
    bx0 = x + int(size * 0.18)
    for idx, h_frac in enumerate((0.42, 0.70, 0.54, 0.34)):
        bx = bx0 + idx * (bar_w + gap)
        bh = int(size * h_frac)
        by = y + int(size * 0.84) - bh
        draw.rectangle(
            [bx, by, bx + bar_w, y + int(size * 0.84)],
            fill=accent_rgba if idx == 1 else dark,
        )


def draw_chamfer_icon(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    size: int,
    kind: str,
    accent_rgba: tuple[int, int, int, int],
) -> None:
    """Draw sharp cyber-HUD vector badges inspired by ref-01-cyber-hud."""
    c = int(size * 0.22)
    outer = [
        (x + c, y),
        (x + size, y),
        (x + size, y + size - c),
        (x + size - c, y + size),
        (x, y + size),
        (x, y + c),
    ]
    draw.polygon(outer, fill=(242, 245, 252, 240))
    dark = (14, 17, 24, 240)
    if kind == "track":
        _draw_track_badge(draw, x, y, size, dark, accent_rgba)
    elif kind == "artist":
        _draw_artist_badge(draw, x, y, size, dark, accent_rgba)
    else:
        _draw_genre_badge(draw, x, y, size, dark, accent_rgba)


def draw_diagonal_hatches(
    draw: ImageDraw.ImageDraw,
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    step: int,
    slant: int,
    width: int,
    color: tuple[int, int, int, int],
    vertical: bool = False,
) -> None:
    """Draw decorative slanted cyber-HUD hatch strokes."""
    if not vertical:
        x = x0
        while x <= x1:
            draw.line([(x, y1), (x + slant, y0)], fill=color, width=width)
            x += step
        return
    y = y0
    while y <= y1:
        draw.line([(x0, y + slant), (x1, y)], fill=color, width=width)
        y += step
