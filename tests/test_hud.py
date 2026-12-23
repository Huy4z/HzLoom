"""Tests for 2D Cyber HUD transparent layer and procedural cover generation seam."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from pydantic import ValidationError

from hzloom.hud import build_cyber_hud_assets, format_timecode
from hzloom.models import PreviewRenderConfig, TrackMetadata


def test_preview_render_config_rejects_invalid_hex_colors() -> None:
    with pytest.raises(ValidationError):
        PreviewRenderConfig(accent_color="#ZZZZZZ")
    with pytest.raises(ValidationError):
        PreviewRenderConfig(secondary_color="not-a-color")


def test_format_timecode_handles_minutes_and_seconds() -> None:
    assert format_timecode(0.0) == "0:00"
    assert format_timecode(71.564) == "1:11"
    assert format_timecode(238.08) == "3:58"


def test_build_cyber_hud_assets_generates_crisp_transparent_layers_and_fallback_cover(
    tmp_path: Path,
) -> None:
    meta = TrackMetadata(
        title="A Place Of Our Own",
        artist="Peppsen",
        genre="Electronic",
        duration_sec=238.08,
        sample_rate=48000,
        channels=2,
        has_embedded_cover=False,
        source_filename="Peppsen - A Place Of Our Own.mp3",
        metadata_source="filename_fallback",
    )
    cfg = PreviewRenderConfig(width=1920, height=1080, fps=60, start_sec=71.564, duration_sec=5.0)

    assets = build_cyber_hud_assets(
        output_dir=tmp_path,
        metadata=meta,
        bpm=99.38,
        config=cfg,
    )

    assert assets.backplate_png.is_file()
    assert assets.foreground_png.is_file()
    assert assets.cover_png.is_file()
    assert assets.background_png.is_file()
    assert len(assets.timecode_pngs) >= 5  # Covers each integer second of the 5s window

    for layer_path in (assets.backplate_png, assets.foreground_png):
        with Image.open(layer_path) as img:
            assert img.mode == "RGBA"
            assert img.size == (1920, 1080)
            arr = np.asarray(img)
            # Must contain both transparent regions (for 3D scene/spectrum) and visible artwork.
            alpha = arr[:, :, 3]
            assert int(np.min(alpha)) == 0
            assert int(np.max(alpha)) > 180

    with Image.open(assets.foreground_png) as fg_img:
        fg_arr = np.asarray(fg_img)
        # Center transport area beneath progress bar must remain clean/empty (no media buttons).
        center_band = fg_arr[
            int(1080 * 0.82) : int(1080 * 0.88), int(1920 * 0.56) : int(1920 * 0.80)
        ]
        assert int(np.max(center_band[:, :, 3])) == 0

    with Image.open(assets.cover_png) as cover_img:
        assert cover_img.size == (1024, 1024)
        assert float(np.std(np.asarray(cover_img.convert("RGB")))) > 18.0
