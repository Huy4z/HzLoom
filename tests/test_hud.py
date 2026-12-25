"""Tests for the unified 2D overlay, typography, timecode, and fallback cover seam."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from pydantic import ValidationError

from hzloom.models import PreviewRenderConfig, TrackMetadata
from hzloom.overlay import OverlayAssets, build_overlay_assets, format_timecode, hex_to_rgb
from hzloom.template_registry import load_template_pack
from hzloom.visual_components import resolve_visual_components


def test_preview_render_config_rejects_invalid_hex_colors() -> None:
    with pytest.raises(ValidationError):
        PreviewRenderConfig(accent_color="#ZZZZZZ")
    with pytest.raises(ValidationError):
        PreviewRenderConfig(secondary_color="not-a-color")


def test_format_timecode_and_hex_to_rgb_handle_standard_values() -> None:
    assert format_timecode(0.0) == "0:00"
    assert format_timecode(71.564) == "1:11"
    assert format_timecode(238.08) == "3:58"
    assert hex_to_rgb("#38E4FF") == (56, 228, 255)
    assert hex_to_rgb("bad") == (255, 34, 68)


def test_legacy_hud_module_is_removed_after_unification() -> None:
    assert importlib.util.find_spec("hzloom.hud") is None
    assert OverlayAssets.__module__ == "hzloom.overlay"


def _sample_metadata(
    title: str = "A Place Of Our Own",
    artist: str = "Peppsen",
) -> TrackMetadata:
    return TrackMetadata(
        title=title,
        artist=artist,
        genre="Electronic",
        duration_sec=238.08,
        sample_rate=48000,
        channels=2,
        has_embedded_cover=False,
        source_filename=f"{artist} - {title}.mp3",
        metadata_source="filename_fallback",
    )


def test_unified_overlay_generates_cyber_hud_layers_and_fallback_cover(
    tmp_path: Path,
) -> None:
    pack = load_template_pack("cyber-hud")
    cfg = PreviewRenderConfig(width=1920, height=1080, fps=60, start_sec=71.564, duration_sec=5.0)
    components = resolve_visual_components(pack.manifest, preview_config=cfg)
    assets = build_overlay_assets(
        output_dir=tmp_path,
        metadata=_sample_metadata(),
        bpm=99.38,
        config=cfg,
        components=components,
        layout=pack.manifest.layout,
    )
    assert isinstance(assets, OverlayAssets)
    assert assets.backplate_png.is_file()
    assert assets.foreground_png.is_file()
    assert assets.cover_png.is_file()
    assert assets.background_png.is_file()
    assert len(assets.timecode_pngs) >= 5

    for layer_path in (assets.backplate_png, assets.foreground_png):
        with Image.open(layer_path) as img:
            assert img.mode == "RGBA"
            assert img.size == (1920, 1080)
            alpha = np.asarray(img)[:, :, 3]
            assert int(np.min(alpha)) == 0
            assert int(np.max(alpha)) > 180

    with Image.open(assets.foreground_png) as fg_img:
        fg_arr = np.asarray(fg_img)
        center_band = fg_arr[
            int(1080 * 0.82) : int(1080 * 0.88), int(1920 * 0.56) : int(1920 * 0.80)
        ]
        assert int(np.max(center_band[:, :, 3])) == 0

    with Image.open(assets.cover_png) as cover_img:
        assert cover_img.size == (1024, 1024)
        assert float(np.std(np.asarray(cover_img.convert("RGB")))) > 18.0


def test_unified_overlay_renders_cjk_and_english_titles_in_hud_and_artistic_styles(
    tmp_path: Path,
) -> None:
    for tid, title, artist in (
        ("cyber-hud", "夜空星河 Night Sky", "星尘乐团"),
        ("anime-ambient", "星屑圆舞曲 Waltz", "青空乐团"),
    ):
        pack = load_template_pack(tid)
        cfg = PreviewRenderConfig(
            template_id=tid, width=640, height=360, fps=30, start_sec=5.0, duration_sec=1.0
        )
        vc = resolve_visual_components(pack.manifest, preview_config=cfg)
        assets = build_overlay_assets(
            output_dir=tmp_path / tid,
            metadata=_sample_metadata(title=title, artist=artist),
            bpm=120.0,
            config=cfg,
            components=vc,
            layout=pack.manifest.layout,
        )
        with Image.open(assets.foreground_png) as fg_img:
            tr = vc.text_overlay.rect
            arr = np.asarray(fg_img)
            y0, y1 = int(360 * tr.y), int(360 * (tr.y + tr.h))
            x0, x1 = int(640 * tr.x), int(640 * (tr.x + tr.w))
            assert int(np.max(arr[y0:y1, x0:x1, 3])) > 180
