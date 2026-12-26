"""Seam tests for RGB reference frame & per-region visual parity comparison."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from hzloom.models import NormalizedRect
from hzloom.visual_components import VisualComponents
from hzloom.visual_diff import (
    DEFAULT_MAX_MEAN_CHANNEL_DIFF,
    DEFAULT_MAX_OUTLIER_PIXEL_RATIO,
    compare_frame_pngs,
    regions_for_visual_components,
)


def _save_rgb(path: Path, arr: np.ndarray) -> Path:
    Image.fromarray(arr.astype(np.uint8), mode="RGB").save(path, format="PNG")
    return path


def test_identical_and_within_threshold_frames_pass_full_and_region_checks(tmp_path: Path) -> None:
    base = np.full((100, 100, 3), 120, dtype=np.uint8)
    slightly_shifted = base.copy()
    slightly_shifted[:, :, 0] = 121  # 1/255 mean channel diff (< 2/255), 0% > 16/255

    base_png = _save_rgb(tmp_path / "base.png", base)
    cand_png = _save_rgb(tmp_path / "cand.png", slightly_shifted)
    regions = {
        "title": NormalizedRect(x=0.1, y=0.1, w=0.4, h=0.2),
        "cover": NormalizedRect(x=0.05, y=0.5, w=0.3, h=0.3),
        "spectrum": NormalizedRect(x=0.5, y=0.5, w=0.4, h=0.3),
    }

    report = compare_frame_pngs(base_png, cand_png, regions=regions)
    assert report.passed is True
    assert report.full_frame.mean_channel_diff <= DEFAULT_MAX_MEAN_CHANNEL_DIFF
    assert report.full_frame.outlier_pixel_ratio == 0.0
    assert set(report.regions) == {"title", "cover", "spectrum"}
    assert all(m.passed for m in report.regions.values())


def test_localized_region_regression_fails_even_when_full_frame_mean_is_small(
    tmp_path: Path,
) -> None:
    base = np.full((100, 100, 3), 30, dtype=np.uint8)
    regressed = base.copy()
    # Corrupt 4x4=16 pixels inside title region (10..30, 10..30 -> 400px -> 4% outlier inside title,
    # only 0.16% of full frame)
    regressed[12:16, 12:16, :] = 200

    base_png = _save_rgb(tmp_path / "base.png", base)
    cand_png = _save_rgb(tmp_path / "regressed.png", regressed)
    regions = {"title": NormalizedRect(x=0.1, y=0.1, w=0.2, h=0.2)}

    report = compare_frame_pngs(base_png, cand_png, regions=regions)
    assert report.full_frame.passed is True
    assert report.regions["title"].passed is False
    assert report.regions["title"].outlier_pixel_ratio > DEFAULT_MAX_OUTLIER_PIXEL_RATIO
    assert report.passed is False


def test_mean_channel_threshold_and_size_mismatch_are_rejected(tmp_path: Path) -> None:
    base = np.full((60, 80, 3), 50, dtype=np.uint8)
    shifted = np.full((60, 80, 3), 53, dtype=np.uint8)  # 3/255 mean > 2/255
    wrong_size = np.full((30, 40, 3), 50, dtype=np.uint8)

    base_png = _save_rgb(tmp_path / "base.png", base)
    shifted_png = _save_rgb(tmp_path / "shifted.png", shifted)
    wrong_png = _save_rgb(tmp_path / "wrong.png", wrong_size)

    report = compare_frame_pngs(base_png, shifted_png)
    assert report.passed is False
    assert report.full_frame.mean_channel_diff > DEFAULT_MAX_MEAN_CHANNEL_DIFF

    with pytest.raises(ValueError, match="dimensions"):
        compare_frame_pngs(base_png, wrong_png)


def test_regions_for_visual_components_extracts_title_cover_and_spectrum() -> None:
    vc = VisualComponents()
    regions = regions_for_visual_components(vc)
    assert set(regions) == {"title", "cover", "spectrum"}
    assert regions["title"] == vc.text_overlay.rect
    assert regions["cover"] == vc.cover.rect
    assert regions["spectrum"] == vc.spectrum.rect


def test_single_channel_shift_over_two_255_fails_even_when_aggregate_would_pass(
    tmp_path: Path,
) -> None:
    base = np.full((40, 40, 3), 100, dtype=np.uint8)
    red_shifted = base.copy()
    red_shifted[:, :, 0] = 105  # +5/255 on red only; aggregate mean would be 1.67/255
    equal_channels = base.copy()
    equal_channels[:] = 101  # +1/255 on every channel -> 1/255 per channel passes

    base_png = _save_rgb(tmp_path / "base.png", base)
    red_png = _save_rgb(tmp_path / "red.png", red_shifted)
    equal_png = _save_rgb(tmp_path / "equal.png", equal_channels)

    failed = compare_frame_pngs(base_png, red_png)
    assert failed.passed is False
    assert failed.full_frame.mean_channel_diff_255 == pytest.approx(5.0, abs=1e-4)

    passed = compare_frame_pngs(base_png, equal_png)
    assert passed.passed is True
    assert passed.full_frame.mean_channel_diff_255 == pytest.approx(1.0, abs=1e-4)
