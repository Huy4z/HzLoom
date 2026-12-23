"""2x-supersampled transparent 2D Cyber HUD overlay & fallback cover generator."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from hzloom.models import PreviewRenderConfig, TemplateLayout, TemplateManifest, TrackMetadata


def _load_layout_from_manifest(template_id: str) -> TemplateLayout:
    repo_root = Path(__file__).resolve().parents[2]
    manifest_path = repo_root / "templates" / template_id / "manifest.json"
    if not manifest_path.is_file():
        manifest_path = Path.cwd() / "templates" / template_id / "manifest.json"
    manifest = TemplateManifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))
    return manifest.layout


FONT_CANDIDATES = {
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


@dataclass(frozen=True)
class CyberHudAssets:
    """Generated transparent 2D HUD layers, timecodes, cover, and backdrop images."""

    backplate_png: Path
    foreground_png: Path
    cover_png: Path
    background_png: Path
    timecode_pngs: dict[int, Path]


def format_timecode(seconds: float) -> str:
    """Format seconds as M:SS."""
    clamped = max(0, int(math.floor(seconds)))
    mins, secs = divmod(clamped, 60)
    return f"{mins}:{secs:02d}"


def hex_to_rgb(color_hex: str) -> tuple[int, int, int]:
    cleaned = color_hex.strip().lstrip("#")
    if len(cleaned) != 6:
        return (255, 34, 68)
    return (int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16))


def _contains_cjk(text: str) -> bool:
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


def _load_font(
    style: str, size: int, text: str = ""
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    effective_style = style
    if text and _contains_cjk(text):
        effective_style = "cjk_bold" if style in {"bold", "heavy", "semibold"} else "cjk_regular"
    for candidate in FONT_CANDIDATES.get(effective_style, FONT_CANDIDATES["regular"]):
        if Path(candidate).is_file():
            try:
                return ImageFont.truetype(candidate, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _fit_font(
    draw: ImageDraw.ImageDraw,
    text: str,
    style: str,
    max_size: int,
    min_size: int,
    max_width: int,
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    size = max_size
    while size >= min_size:
        font = _load_font(style, size, text=text)
        bbox = draw.textbbox((0, 0), text, font=font)
        if (bbox[2] - bbox[0]) <= max_width:
            return font
        size -= 2
    return _load_font(style, min_size, text=text)


def _draw_chamfer_icon(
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
    white = (242, 245, 252, 240)
    dark = (14, 17, 24, 240)
    draw.polygon(outer, fill=white)

    if kind == "track":
        # Diagonal cyber slash + inner accent bars evoking audio waveform.
        draw.line(
            [
                (x + int(size * 0.2), y + int(size * 0.2)),
                (x + int(size * 0.8), y + int(size * 0.8)),
            ],
            fill=dark,
            width=max(3, size // 8),
        )
        draw.rectangle(
            [
                x + int(size * 0.56),
                y + int(size * 0.18),
                x + int(size * 0.82),
                y + int(size * 0.36),
            ],
            fill=accent_rgba,
        )
        draw.rectangle(
            [
                x + int(size * 0.18),
                y + int(size * 0.64),
                x + int(size * 0.44),
                y + int(size * 0.82),
            ],
            fill=dark,
        )
    elif kind == "artist":
        # Geometric silhouette badge.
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
            [
                x + int(size * 0.68),
                y + int(size * 0.14),
                x + int(size * 0.86),
                y + int(size * 0.26),
            ],
            fill=accent_rgba,
        )
    else:
        # Genre / equalizer tag icon.
        bar_w = max(4, size // 7)
        gap = max(3, size // 11)
        bx0 = x + int(size * 0.18)
        heights = (0.42, 0.70, 0.54, 0.34)
        for idx, h_frac in enumerate(heights):
            bx = bx0 + idx * (bar_w + gap)
            bh = int(size * h_frac)
            by = y + int(size * 0.84) - bh
            fill_col = accent_rgba if idx == 1 else dark
            draw.rectangle([bx, by, bx + bar_w, y + int(size * 0.84)], fill=fill_col)


def _draw_transport_icons(draw: ImageDraw.ImageDraw, cx: int, cy: int, scale: float) -> None:
    """Draw crisp minimal media transport glyphs (shuffle, prev, play/pause, next, repeat)."""
    col = (232, 236, 245, 225)
    dim = (195, 204, 220, 185)
    s = int(20 * scale)
    lw = max(2, int(3.2 * scale))

    # Center Play/Pause Circle
    r = int(22 * scale)
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=col, width=lw)
    bar_w = max(3, int(4.5 * scale))
    bar_h = int(16 * scale)
    draw.rectangle(
        [cx - int(7 * scale), cy - bar_h // 2, cx - int(7 * scale) + bar_w, cy + bar_h // 2],
        fill=col,
    )
    draw.rectangle(
        [cx + int(7 * scale) - bar_w, cy - bar_h // 2, cx + int(7 * scale), cy + bar_h // 2],
        fill=col,
    )

    # Prev button
    px = cx - int(66 * scale)
    draw.rectangle(
        [px - int(10 * scale), cy - int(10 * scale), px - int(7 * scale), cy + int(10 * scale)],
        fill=col,
    )
    draw.polygon(
        [
            (px - int(4 * scale), cy),
            (px + int(10 * scale), cy - int(10 * scale)),
            (px + int(10 * scale), cy + int(10 * scale)),
        ],
        fill=col,
    )

    # Next button
    nx = cx + int(66 * scale)
    draw.rectangle(
        [nx + int(7 * scale), cy - int(10 * scale), nx + int(10 * scale), cy + int(10 * scale)],
        fill=col,
    )
    draw.polygon(
        [
            (nx + int(4 * scale), cy),
            (nx - int(10 * scale), cy - int(10 * scale)),
            (nx - int(10 * scale), cy + int(10 * scale)),
        ],
        fill=col,
    )

    # Shuffle (left)
    sx = cx - int(124 * scale)
    draw.line(
        [
            (sx - s // 2, cy - int(7 * scale)),
            (sx - int(2 * scale), cy - int(7 * scale)),
            (sx + int(3 * scale), cy + int(7 * scale)),
            (sx + s // 2, cy + int(7 * scale)),
        ],
        fill=dim,
        width=max(2, int(2.6 * scale)),
    )
    draw.line(
        [
            (sx - s // 2, cy + int(7 * scale)),
            (sx - int(2 * scale), cy + int(7 * scale)),
            (sx + int(3 * scale), cy - int(7 * scale)),
            (sx + s // 2, cy - int(7 * scale)),
        ],
        fill=dim,
        width=max(2, int(2.6 * scale)),
    )

    # Repeat (right)
    rx = cx + int(124 * scale)
    rw, rh = int(12 * scale), int(7 * scale)
    draw.rounded_rectangle(
        [rx - rw, cy - rh, rx + rw, cy + rh],
        radius=int(4 * scale),
        outline=dim,
        width=max(2, int(2.6 * scale)),
    )


def _draw_diagonal_hatches(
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
    if not vertical:
        x = x0
        while x <= x1:
            draw.line([(x, y1), (x + slant, y0)], fill=color, width=width)
            x += step
    else:
        y = y0
        while y <= y1:
            draw.line([(x0, y + slant), (x1, y)], fill=color, width=width)
            y += step


def _generate_procedural_cover(
    output_path: Path,
    metadata: TrackMetadata,
    accent_rgb: tuple[int, int, int],
    secondary_rgb: tuple[int, int, int],
    size: int = 1024,
) -> Path:
    """Synthesize a high-craft studio electronic-label cover art when no cover image is supplied."""
    yy, xx = np.mgrid[0:size, 0:size].astype(np.float32)
    u = (xx / float(size)) * 2.0 - 1.0
    v = (yy / float(size)) * 2.0 - 1.0
    r = np.sqrt(u * u + v * v)

    # Rich deep nocturnal obsidian-indigo base with crimson/cyan atmospheric glow pockets.
    ar, ag, ab = (c / 255.0 for c in accent_rgb)
    sr, sg, sb = (c / 255.0 for c in secondary_rgb)

    base = np.zeros((size, size, 3), dtype=np.float32)
    base[:, :, 0] = 0.018 + 0.022 * np.clip(1.0 - r * 0.85, 0.0, 1.0)
    base[:, :, 1] = 0.020 + 0.016 * np.clip(1.0 - r * 0.9, 0.0, 1.0)
    base[:, :, 2] = 0.042 + 0.045 * np.clip(1.0 - r * 0.75, 0.0, 1.0)

    # Upper-right crimson nebula glow & lower-left cool cyan atmospheric rim.
    d_crimson = np.sqrt((u - 0.30) ** 2 + (v + 0.24) ** 2)
    d_cyan = np.sqrt((u + 0.44) ** 2 + (v - 0.36) ** 2)
    d_center = np.sqrt(u * u + (v + 0.06) ** 2)

    crimson_glow = np.exp(-d_crimson * d_crimson * 3.6) * 0.72
    cyan_glow = np.exp(-d_cyan * d_cyan * 4.2) * 0.44
    core_halo = np.exp(-((d_center - 0.39) ** 2) * 85.0) * 0.88
    core_corona = np.exp(-d_center * d_center * 10.5) * 0.28

    # Diagonal anamorphic light beam sweeping through the eclipse.
    diag = np.abs(u * 0.52 + (v + 0.06) * 0.85)
    streak = np.exp(-diag * diag * 155.0) * np.exp(-d_center * 1.6) * 0.55

    # Horizontal glossy horizon glow.
    horizon_dist = np.abs(v - 0.27)
    horizon = np.exp(-horizon_dist * horizon_dist * 220.0) * (0.42 + 0.35 * np.exp(-u * u * 2.8))

    for ch, (ac, sc) in enumerate(((ar, sr), (ag, sg), (ab, sb))):
        base[:, :, ch] += (
            crimson_glow * ac
            + cyan_glow * sc
            + core_halo * (0.78 * ac + 0.22)
            + core_corona * (0.55 * ac + 0.45 * sc)
            + streak * (0.80 * ac + 0.20)
            + horizon * (0.45 * ac + 0.55 * sc)
        )

    # Deep obsidian eclipsing sphere core for crisp high-contrast drama.
    eclipse_mask = np.clip((0.375 - d_center) * 58.0, 0.0, 1.0)
    base *= 1.0 - 0.93 * eclipse_mask[:, :, np.newaxis]

    # Razor-crisp luminous crescent rim on top-right of eclipse.
    rim_angle = np.arctan2(v + 0.06, u)
    rim_weight = np.clip(np.cos(rim_angle + 0.65), 0.0, 1.0) ** 1.8
    rim_ring = np.exp(-((d_center - 0.382) ** 2) * 2400.0) * rim_weight
    base[:, :, 0] += rim_ring * (0.35 + 0.65 * ar) * 1.45
    base[:, :, 1] += rim_ring * (0.35 + 0.65 * ag) * 1.25
    base[:, :, 2] += rim_ring * (0.45 + 0.55 * ab) * 1.30

    # Rich vignette + deterministic fine film grain (breaks gradient banding).
    vignette = np.clip(1.04 - 0.56 * (r * r), 0.14, 1.0)
    base *= vignette[:, :, np.newaxis]
    rng = np.random.default_rng(seed=4201)
    grain = rng.normal(0.0, 0.012, size=base.shape).astype(np.float32)
    base = np.clip(base + grain, 0.0, 1.0)

    # Rich punchy contrast curve (deep blacks, saturated midtones).
    base = np.power(np.clip(base, 0.0, 1.0), 1.15)
    rgb = np.clip(base * 255.0, 0, 255).astype(np.uint8)
    img = Image.fromarray(rgb, mode="RGB").convert("RGBA")

    # Overlay precision geometric album-cover graphics & release typography.
    overlay = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    cx, cy = size // 2, int(size * 0.47)

    # Orbital hairlines & reticle ticks.
    for radius, alpha in (
        (int(size * 0.255), 88),
        (int(size * 0.315), 44),
        (int(size * 0.375), 28),
    ):
        draw.ellipse(
            [cx - radius, cy - radius, cx + radius, cy + radius],
            outline=(240, 245, 255, alpha),
            width=2,
        )

    for deg in range(0, 360, 15):
        rad = math.radians(deg)
        r0 = size * (0.305 if deg % 45 == 0 else 0.311)
        r1 = size * 0.323
        x0, y0 = cx + int(r0 * math.cos(rad)), cy + int(r0 * math.sin(rad))
        x1, y1 = cx + int(r1 * math.cos(rad)), cy + int(r1 * math.sin(rad))
        col = (*accent_rgb, 190) if deg % 90 == 0 else (235, 240, 255, 95)
        draw.line([(x0, y0), (x1, y1)], fill=col, width=3 if deg % 45 == 0 else 2)

    # Diagonal framing accents & corner brackets inside cover.
    pad = 44
    brk = 34
    for bx, by, sx, sy in (
        (pad, pad, 1, 1),
        (size - pad, pad, -1, 1),
        (pad, size - pad, 1, -1),
        (size - pad, size - pad, -1, -1),
    ):
        draw.line([(bx, by), (bx + sx * brk, by)], fill=(255, 255, 255, 165), width=3)
        draw.line([(bx, by), (bx, by + sy * brk)], fill=(255, 255, 255, 165), width=3)

    # Clean studio release typography along bottom band.
    artist_upper = metadata.artist.upper()
    title_upper = metadata.title.upper()
    f_artist = _fit_font(
        draw, artist_upper, "heavy", max_size=50, min_size=26, max_width=size - 160
    )
    f_title = _fit_font(draw, title_upper, "light", max_size=30, min_size=18, max_width=size - 160)
    f_meta = _load_font("mono", 18)

    abbox = draw.textbbox((0, 0), artist_upper, font=f_artist)
    aw = abbox[2] - abbox[0]
    draw.text(
        ((size - aw) // 2, int(size * 0.78)), artist_upper, font=f_artist, fill=(248, 250, 255, 238)
    )

    # Crisp crimson accent divider.
    draw.rectangle(
        [size // 2 - 42, int(size * 0.848), size // 2 + 42, int(size * 0.853)],
        fill=(*accent_rgb, 235),
    )

    tbbox = draw.textbbox((0, 0), title_upper, font=f_title)
    tw = tbbox[2] - tbbox[0]
    draw.text(
        ((size - tw) // 2, int(size * 0.868)), title_upper, font=f_title, fill=(215, 224, 240, 210)
    )

    draw.text((pad + 14, pad + 10), "HZ // 01", font=f_meta, fill=(230, 236, 250, 150))
    draw.text((size - pad - 115, pad + 10), "STEREO 48K", font=f_meta, fill=(230, 236, 250, 140))

    final = Image.alpha_composite(img, overlay).convert("RGB")
    final.save(output_path, format="PNG")
    return output_path


def _prepare_cover_and_background(
    output_dir: Path,
    metadata: TrackMetadata,
    config: PreviewRenderConfig,
    accent_rgb: tuple[int, int, int],
    secondary_rgb: tuple[int, int, int],
) -> tuple[Path, Path]:
    cover_png = output_dir / "cover_resolved.png"
    bg_png = output_dir / "background_resolved.png"

    if config.cover_path and Path(config.cover_path).is_file():
        with Image.open(config.cover_path) as raw:
            rgb = raw.convert("RGB")
            side = min(rgb.width, rgb.height)
            left = (rgb.width - side) // 2
            top = (rgb.height - side) // 2
            cropped = rgb.crop((left, top, left + side, top + side)).resize(
                (1024, 1024), Image.Resampling.LANCZOS
            )
            cropped.save(cover_png, format="PNG")
    else:
        _generate_procedural_cover(cover_png, metadata, accent_rgb, secondary_rgb, size=1024)

    bg_source = (
        Path(config.background_path)
        if config.background_path and Path(config.background_path).is_file()
        else cover_png
    )
    with Image.open(bg_source) as raw_bg:
        rgb_bg = raw_bg.convert("RGB")
        # Cover-fit 16:9 crop, then grade + rich optical Gaussian blur for lush depth backdrop.
        target_ratio = config.width / float(config.height)
        src_ratio = rgb_bg.width / float(rgb_bg.height)
        if src_ratio > target_ratio:
            new_w = int(rgb_bg.height * target_ratio)
            x0 = (rgb_bg.width - new_w) // 2
            rgb_bg = rgb_bg.crop((x0, 0, x0 + new_w, rgb_bg.height))
        else:
            new_h = int(rgb_bg.width / target_ratio)
            y0 = (rgb_bg.height - new_h) // 2
            rgb_bg = rgb_bg.crop((0, y0, rgb_bg.width, y0 + new_h))

        resized_bg = rgb_bg.resize((config.width, config.height), Image.Resampling.LANCZOS)
        blurred = resized_bg.filter(ImageFilter.GaussianBlur(radius=26))

        # Subtle atmospheric dark-crimson/indigo color grade + radial vignette so HUD pops cleanly.
        arr = np.asarray(blurred, dtype=np.float32) / 255.0
        yy, xx = np.mgrid[0 : config.height, 0 : config.width].astype(np.float32)
        u = (xx / float(config.width)) * 2.0 - 1.0
        v = (yy / float(config.height)) * 2.0 - 1.0
        r2 = u * u + v * v

        # Deep rich dark-mode cinema grade + radial vignette so OLED crimson/white HUD pops.
        luma = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
        arr = np.clip(luma[:, :, np.newaxis] + (arr - luma[:, :, np.newaxis]) * 1.65, 0.0, 1.0)
        arr = np.power(arr, 1.35) * 0.58
        vig = np.clip(0.95 - 0.48 * r2, 0.16, 0.96)
        arr *= vig[:, :, np.newaxis]

        # Rich crimson & deep-indigo bokeh energy pockets near outer corners (echoing ref-01).
        ar, ag, ab = (c / 255.0 for c in accent_rgb)
        sr, sg, sb = (c / 255.0 for c in secondary_rgb)
        corner_red = np.exp(-((u + 0.68) ** 2 + (v + 0.55) ** 2) * 2.4) * 0.26
        corner_red2 = np.exp(-((u - 0.80) ** 2 + (v - 0.48) ** 2) * 2.6) * 0.22
        corner_cyan = np.exp(-((u - 0.20) ** 2 + (v + 0.72) ** 2) * 3.0) * 0.09
        arr[:, :, 0] += (corner_red + corner_red2) * ar + corner_cyan * sr
        arr[:, :, 1] += (corner_red + corner_red2) * ag + corner_cyan * sg
        arr[:, :, 2] += (corner_red + corner_red2) * ab + corner_cyan * sb

        graded = Image.fromarray(np.clip(arr * 255.0, 0, 255).astype(np.uint8), mode="RGB")
        graded.save(bg_png, format="PNG")

    return cover_png, bg_png


def build_cyber_hud_assets(
    *,
    output_dir: str | Path,
    metadata: TrackMetadata,
    bpm: float,
    config: PreviewRenderConfig,
    layout: TemplateLayout | None = None,
) -> CyberHudAssets:
    """Render 2x-supersampled transparent Cyber HUD backplate, foreground, timecodes, and cover."""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    resolved_layout = layout or _load_layout_from_manifest(config.template_id)
    hud_panel = resolved_layout.hud_panel.bounds
    cover_box = resolved_layout.cover_box.bounds
    mini_eq_box = resolved_layout.mini_eq_box.bounds
    spectrum_box = resolved_layout.spectrum_box.bounds
    progress_rail = resolved_layout.progress_bar.bounds

    accent_rgb = hex_to_rgb(config.accent_color)
    secondary_rgb = hex_to_rgb(config.secondary_color)
    accent_rgba = (*accent_rgb, 240)

    cover_png, bg_png = _prepare_cover_and_background(
        out, metadata, config, accent_rgb, secondary_rgb
    )

    ss = 2
    w, h = config.width * ss, config.height * ss
    scale = (config.width / 1920.0) * ss

    def px(u: float) -> int:
        return int(round(u * w))

    def py(v: float) -> int:
        return int(round(v * h))

    # ------------------------------------------------------------------
    # 1. HUD BACKPLATE (sits behind 3D spectrum, in front of background)
    # ------------------------------------------------------------------
    back = Image.new("RGBA", (w, h), (0, 0, 0, 0))

    hx0, hy0, hx1, hy1 = px(hud_panel[0]), py(hud_panel[1]), px(hud_panel[2]), py(hud_panel[3])

    # Soft outer shadow under right HUD glass panel.
    shadow_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(shadow_layer)
    sdraw.rounded_rectangle(
        [hx0 - int(10 * scale), hy0 - int(6 * scale), hx1 + int(10 * scale), hy1 + int(14 * scale)],
        radius=int(8 * scale),
        fill=(0, 0, 0, 115),
    )
    # Also drop shadow under left cover box.
    cx0, cy0, cx1, cy1 = px(cover_box[0]), py(cover_box[1]), px(cover_box[2]), py(cover_box[3])
    sdraw.rectangle(
        [cx0 - int(8 * scale), cy0 - int(4 * scale), cx1 + int(12 * scale), cy1 + int(16 * scale)],
        fill=(0, 0, 0, 145),
    )
    shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=int(18 * scale)))
    back = Image.alpha_composite(back, shadow_layer)

    # Deep smoked obsidian glass fill for HUD card (hue-neutral accent reflection).
    panel_w, panel_h = hx1 - hx0, hy1 - hy0
    py_grid, px_grid = np.mgrid[0:panel_h, 0:panel_w].astype(np.float32)
    gu = px_grid / max(panel_w, 1)
    gv = py_grid / max(panel_h, 1)
    panel_rgba = np.zeros((panel_h, panel_w, 4), dtype=np.float32)
    sheen = np.exp(-((gu * 0.95 + gv * 1.2) ** 2) * 3.8) * 14.0
    accent_kiss = np.exp(-((gu - 0.10) ** 2 + (gv - 0.80) ** 2) * 4.2) * 15.0
    panel_rgba[:, :, 0] = 7.0 + sheen * 0.8 + accent_kiss * (accent_rgb[0] / 255.0) * 0.75
    panel_rgba[:, :, 1] = 8.5 + sheen * 0.9 + accent_kiss * (accent_rgb[1] / 255.0) * 0.75
    panel_rgba[:, :, 2] = 14.0 + sheen * 1.1 + accent_kiss * (accent_rgb[2] / 255.0) * 0.75
    panel_rgba[:, :, 3] = 152.0 + 28.0 * gv
    panel_img = Image.fromarray(np.clip(panel_rgba, 0, 255).astype(np.uint8), mode="RGBA")
    back.alpha_composite(panel_img, dest=(hx0, hy0))

    # Keep left side open & airy (no boxy gray card!), just subtle cover drop-shadow above.
    bdraw = ImageDraw.Draw(back)
    bdraw.rectangle([cx0, cy0, cx1, cy1], fill=(0, 0, 0, 0))

    # Subtle spectrum stage horizontal guide hairlines & floor baseline.
    sx0, sy0, sx1, sy1 = (
        px(spectrum_box[0]),
        py(spectrum_box[1]),
        px(spectrum_box[2]),
        py(spectrum_box[3]),
    )
    for frac in (0.25, 0.50, 0.75):
        gy = int(sy0 + (sy1 - sy0) * frac)
        bdraw.line([(sx0, gy), (sx1, gy)], fill=(255, 255, 255, 20), width=max(1, int(1.2 * scale)))
    bdraw.line([(sx0, sy1), (sx1, sy1)], fill=(255, 255, 255, 115), width=max(2, int(2.0 * scale)))

    # Progress bar empty rail (live glowing fill & playhead rendered in Blender 3D).
    prx0, pry, prx1 = px(progress_rail[0]), py(progress_rail[1]), px(progress_rail[2])
    rail_h = max(3, int(3.0 * scale))
    bdraw.rounded_rectangle(
        [prx0, pry - rail_h, prx1, pry + rail_h],
        radius=rail_h,
        fill=(255, 255, 255, 58),
    )

    backplate_png = out / "hud_backplate.png"
    back.resize((config.width, config.height), Image.Resampling.LANCZOS).save(
        backplate_png, format="PNG"
    )

    # ------------------------------------------------------------------
    # 2. HUD FOREGROUND (crisp vector borders, icons, typography, wireframes)
    # ------------------------------------------------------------------
    fg = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(fg)

    # Outer hairline frame of right HUD card + sharp corner brackets.
    draw.rectangle(
        [hx0, hy0, hx1, hy1], outline=(255, 255, 255, 52), width=max(1, int(1.5 * scale))
    )
    draw.line([(hx0, hy0), (hx1, hy0)], fill=(255, 255, 255, 110), width=max(2, int(2.0 * scale)))
    brk = int(28 * scale)
    bw = max(2, int(3.2 * scale))
    for bx, by, dx, dy, col in (
        (hx0, hy0, 1, 1, (255, 255, 255, 235)),
        (hx1, hy0, -1, 1, accent_rgba),
        (hx0, hy1, 1, -1, accent_rgba),
        (hx1, hy1, -1, -1, (255, 255, 255, 235)),
    ):
        draw.line([(bx, by), (bx + dx * brk, by)], fill=col, width=bw)
        draw.line([(bx, by), (bx, by + dy * brk)], fill=col, width=bw)

    # Right HUD Header Metadata: Track Name, Artist, Genre / BPM.
    icon_sz = int(42 * scale)
    col1_x = px(0.415)
    col2_x = px(0.742)
    f_label = _load_font("semibold", int(18 * scale))
    f_mono_sm = _load_font("mono", int(14 * scale))

    # --- Track Name ---
    tr_y = py(0.142)
    _draw_chamfer_icon(draw, col1_x, tr_y, icon_sz, "track", accent_rgba)
    lbl_x = col1_x + icon_sz + int(16 * scale)
    draw.text((lbl_x, tr_y - int(2 * scale)), "TRACK NAME", font=f_label, fill=(215, 224, 238, 200))
    draw.rectangle(
        [lbl_x, tr_y + int(28 * scale), lbl_x + int(76 * scale), tr_y + int(33 * scale)],
        fill=accent_rgba,
    )
    draw.line(
        [(lbl_x + int(84 * scale), tr_y + int(31 * scale)), (px(0.715), tr_y + int(31 * scale))],
        fill=(255, 255, 255, 48),
        width=max(1, int(1.4 * scale)),
    )

    title_max_w = px(0.718) - col1_x
    f_title = _fit_font(
        draw,
        metadata.title,
        "bold",
        max_size=int(46 * scale),
        min_size=int(24 * scale),
        max_width=title_max_w,
    )
    draw.text(
        (col1_x + int(4 * scale), py(0.205)),
        metadata.title,
        font=f_title,
        fill=(250, 252, 255, 248),
    )

    # --- Artist ---
    ar_y = py(0.285)
    _draw_chamfer_icon(draw, col1_x, ar_y, icon_sz, "artist", accent_rgba)
    draw.text((lbl_x, ar_y - int(2 * scale)), "ARTIST", font=f_label, fill=(215, 224, 238, 200))
    draw.rectangle(
        [lbl_x, ar_y + int(28 * scale), lbl_x + int(54 * scale), ar_y + int(33 * scale)],
        fill=(235, 240, 250, 200),
    )
    artist_max_w = px(0.718) - col1_x
    f_artist = _fit_font(
        draw,
        metadata.artist,
        "semibold",
        max_size=int(36 * scale),
        min_size=int(20 * scale),
        max_width=artist_max_w,
    )
    draw.text(
        (col1_x + int(4 * scale), py(0.345)),
        metadata.artist,
        font=f_artist,
        fill=(238, 243, 252, 238),
    )

    # --- Genre & BPM ---
    _draw_chamfer_icon(draw, col2_x, tr_y, icon_sz, "genre", accent_rgba)
    g_lbl_x = col2_x + icon_sz + int(16 * scale)
    draw.text(
        (g_lbl_x, tr_y - int(2 * scale)), "GENRE // BPM", font=f_label, fill=(215, 224, 238, 200)
    )
    draw.rectangle(
        [g_lbl_x, tr_y + int(28 * scale), g_lbl_x + int(68 * scale), tr_y + int(33 * scale)],
        fill=(*secondary_rgb, 215),
    )
    genre_str = config.genre_label or metadata.genre
    genre_line = f"/ {genre_str}  ///  {round(bpm)} BPM"
    f_genre = _fit_font(
        draw,
        genre_line,
        "regular",
        max_size=int(26 * scale),
        min_size=int(16 * scale),
        max_width=px(0.945) - col2_x,
    )
    draw.text(
        (col2_x + int(2 * scale), py(0.214)), genre_line, font=f_genre, fill=(236, 242, 252, 232)
    )

    # Subtle telemetry block under Genre.
    sr_khz = metadata.sample_rate / 1000.0
    telem1 = f"SR {sr_khz:.1f} kHz  //  CH {metadata.channels}  //  BT.709"
    telem2 = "ENGINE  BLENDER 5.x EEVEE // AgX"
    draw.text(
        (col2_x + int(2 * scale), py(0.295)), telem1, font=f_mono_sm, fill=(185, 198, 220, 155)
    )
    draw.text(
        (col2_x + int(2 * scale), py(0.324)), telem2, font=f_mono_sm, fill=(185, 198, 220, 125)
    )
    _draw_diagonal_hatches(
        draw,
        col2_x + int(2 * scale),
        py(0.358),
        px(0.935),
        py(0.372),
        step=int(14 * scale),
        slant=int(9 * scale),
        width=max(1, int(1.6 * scale)),
        color=(255, 255, 255, 70),
    )

    # Total Duration right-aligned + Transport icons centered.
    f_time = _load_font("mono", int(24 * scale))
    total_str = format_timecode(metadata.duration_sec)
    tb = draw.textbbox((0, 0), total_str, font=f_time)
    draw.text(
        (prx1 - (tb[2] - tb[0]), py(0.836)),
        total_str,
        font=f_time,
        fill=(228, 234, 245, 220),
    )
    _draw_transport_icons(draw, (prx0 + prx1) // 2, py(0.850), scale=scale)

    # ------------------------------------------------------------------
    # 3. LEFT COVER FRAME & CYBER WIREFRAME BRACKETS
    # ------------------------------------------------------------------
    # Top wireframe ruler & telemetry above cover.
    lx0, ly0, lx1 = px(0.028), py(0.142), px(0.374)
    draw.line([(lx0, ly0), (lx1, ly0)], fill=(255, 255, 255, 130), width=max(1, int(1.6 * scale)))
    for tick_i in range(0, 24):
        tx = lx0 + int((lx1 - lx0) * tick_i / 23.0)
        th = int((14 if tick_i % 4 == 0 else 7) * scale)
        draw.line(
            [(tx, ly0 - th), (tx, ly0)],
            fill=(255, 255, 255, 145 if tick_i % 4 == 0 else 75),
            width=max(1, int(1.4 * scale)),
        )

    # Micro header text + diagonal hatch accent strip.
    draw.text(
        (lx0 + int(4 * scale), py(0.160)), config.hud_tag, font=f_mono_sm, fill=(232, 238, 248, 200)
    )
    _draw_diagonal_hatches(
        draw,
        px(0.268),
        py(0.158),
        lx1 - int(6 * scale),
        py(0.180),
        step=int(12 * scale),
        slant=int(9 * scale),
        width=max(2, int(2.0 * scale)),
        color=(255, 255, 255, 140),
    )

    start_sec = config.start_sec if config.start_sec is not None else 0.0
    end_sec = min(metadata.duration_sec, start_sec + config.duration_sec)
    seg_label = (
        f"PREVIEW // {format_timecode(start_sec)} -> {format_timecode(end_sec)}   |   {bpm:.1f} BPM"
    )
    draw.text(
        (lx0 + int(4 * scale), py(0.198)), seg_label, font=f_mono_sm, fill=(195, 208, 228, 170)
    )
    draw.line(
        [(lx0, py(0.236)), (px(0.285), py(0.236))],
        fill=(255, 255, 255, 110),
        width=max(1, int(1.5 * scale)),
    )
    draw.line(
        [(px(0.285), py(0.236)), (px(0.298), py(0.258))],
        fill=(255, 255, 255, 110),
        width=max(1, int(1.5 * scale)),
    )
    draw.line(
        [(px(0.298), py(0.258)), (px(0.298), py(0.365))],
        fill=(255, 255, 255, 110),
        width=max(1, int(1.5 * scale)),
    )

    # Small vertical tech accent bars near upper-right of left module (echoing ref-01).
    draw.rectangle([px(0.362), py(0.215), px(0.367), py(0.292)], fill=(255, 255, 255, 210))
    draw.rectangle([px(0.362), py(0.305), px(0.367), py(0.340)], fill=accent_rgba)
    draw.ellipse([px(0.360), py(0.352), px(0.369), py(0.368)], fill=(255, 255, 255, 200))

    # Crisp white border frame around Square Cover Art (interior remains transparent).
    border_w = max(4, int(5.0 * scale))
    draw.rectangle([cx0, cy0, cx1, cy1], outline=(250, 252, 255, 245), width=border_w)
    # Outer technical hairline bracket wrapping cover.
    pad_o = int(12 * scale)
    draw.line(
        [(cx0 - pad_o, cy0 - pad_o), (cx0 + int(64 * scale), cy0 - pad_o)],
        fill=accent_rgba,
        width=max(2, int(2.6 * scale)),
    )
    draw.line(
        [(cx0 - pad_o, cy0 - pad_o), (cx0 - pad_o, cy0 + int(64 * scale))],
        fill=accent_rgba,
        width=max(2, int(2.6 * scale)),
    )
    draw.line(
        [(cx1 + pad_o, cy1 + pad_o), (cx1 - int(64 * scale), cy1 + pad_o)],
        fill=(255, 255, 255, 185),
        width=max(2, int(2.2 * scale)),
    )
    draw.line(
        [(cx1 + pad_o, cy1 + pad_o), (cx1 + pad_o, cy1 - int(64 * scale))],
        fill=(255, 255, 255, 185),
        width=max(2, int(2.2 * scale)),
    )

    # Vertical rotated label & diagonal hatch bar next to mini-EQ (between cover and right HUD).
    vert_text = "/// AUDIO MATRIX ///"
    f_vert = _load_font("mono", int(16 * scale))
    vb = draw.textbbox((0, 0), vert_text, font=f_vert)
    v_w = int(math.ceil(vb[2] - vb[0])) + 16
    v_h = int(math.ceil(vb[3] - vb[1])) + 16
    v_img = Image.new("RGBA", (v_w, v_h), (0, 0, 0, 0))
    ImageDraw.Draw(v_img).text((8, 6), vert_text, font=f_vert, fill=(235, 240, 252, 205))
    v_rot = v_img.rotate(-90, expand=True)
    fg.alpha_composite(v_rot, dest=(px(0.289), py(0.395)))

    _draw_diagonal_hatches(
        draw,
        px(0.366),
        py(0.455),
        px(0.378),
        py(0.765),
        step=int(13 * scale),
        slant=int(10 * scale),
        width=max(2, int(1.8 * scale)),
        color=(255, 255, 255, 115),
        vertical=True,
    )
    # Mini-EQ baseline.
    draw.line(
        [(px(mini_eq_box[0]), py(mini_eq_box[3])), (px(mini_eq_box[2]), py(mini_eq_box[3]))],
        fill=(255, 255, 255, 160),
        width=max(2, int(2.0 * scale)),
    )

    foreground_png = out / "hud_foreground.png"
    fg.resize((config.width, config.height), Image.Resampling.LANCZOS).save(
        foreground_png, format="PNG"
    )

    # ------------------------------------------------------------------
    # 4. PER-SECOND DYNAMIC TIMECODE OVERLAYS (for accurate live MM:SS)
    # ------------------------------------------------------------------
    start_int = max(0, int(math.floor(start_sec)))
    end_int = max(start_int, int(math.floor(start_sec + config.duration_sec)))
    timecode_pngs: dict[int, Path] = {}
    for sec in range(start_int, end_int + 1):
        tc_img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        tc_draw = ImageDraw.Draw(tc_img)
        tc_draw.text(
            (prx0, py(0.836)), format_timecode(float(sec)), font=f_time, fill=(242, 246, 255, 238)
        )
        tc_path = out / f"timecode_{sec:04d}.png"
        tc_img.resize((config.width, config.height), Image.Resampling.LANCZOS).save(
            tc_path, format="PNG"
        )
        timecode_pngs[sec] = tc_path

    return CyberHudAssets(
        backplate_png=backplate_png,
        foreground_png=foreground_png,
        cover_png=cover_png,
        background_png=bg_png,
        timecode_pngs=timecode_pngs,
    )
