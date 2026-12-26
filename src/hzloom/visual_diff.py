"""Reusable RGB keyframe and per-region visual parity comparison (HzLoom Spec #34)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image

from hzloom.models import NormalizedRect
from hzloom.visual_components import VisualComponents

DEFAULT_MAX_MEAN_CHANNEL_DIFF = 2.0 / 255.0
DEFAULT_OUTLIER_CHANNEL_DELTA = 16.0 / 255.0
DEFAULT_MAX_OUTLIER_PIXEL_RATIO = 0.01


@dataclass(frozen=True)
class RegionDiffMetrics:
    """RGB error statistics for either the full frame or a normalized sub-region."""

    name: str
    mean_channel_diff: float
    outlier_pixel_ratio: float
    max_channel_diff: float
    passed: bool

    @property
    def mean_channel_diff_255(self) -> float:
        return self.mean_channel_diff * 255.0

    @property
    def max_channel_diff_255(self) -> float:
        return self.max_channel_diff * 255.0


@dataclass(frozen=True)
class FrameComparisonReport:
    """Full-frame and per-region RGB comparison report between baseline and candidate PNGs."""

    baseline_path: Path
    candidate_path: Path
    full_frame: RegionDiffMetrics
    regions: dict[str, RegionDiffMetrics]
    passed: bool

    def format_summary(self) -> str:
        """Render a concise tabular summary of numeric RGB diffs."""
        rows = [self.full_frame, *self.regions.values()]
        lines = [f"Frame diff: {self.baseline_path.name} vs {self.candidate_path.name}"]
        for row in rows:
            status = "PASS" if row.passed else "FAIL"
            lines.append(
                f"  [{status}] {row.name:10s} "
                f"mean={row.mean_channel_diff_255:.4f}/255 "
                f"outlier(>16/255)={row.outlier_pixel_ratio * 100.0:.3f}% "
                f"max={row.max_channel_diff_255:.1f}/255"
            )
        return "\n".join(lines)


def load_rgb_float(path: str | Path) -> np.ndarray:
    """Load an image file as an HxWx3 float32 RGB array normalized to [0, 1]."""
    with Image.open(path) as img:
        return np.asarray(img.convert("RGB"), dtype=np.float32) / 255.0


def _crop_normalized_rect(arr: np.ndarray, rect: NormalizedRect) -> np.ndarray:
    height, width = arr.shape[:2]
    x0 = max(0, min(width - 1, int(round(rect.x * width))))
    y0 = max(0, min(height - 1, int(round(rect.y * height))))
    x1 = max(x0 + 1, min(width, int(round((rect.x + rect.w) * width))))
    y1 = max(y0 + 1, min(height, int(round((rect.y + rect.h) * height))))
    return arr[y0:y1, x0:x1, :]


def compare_rgb_arrays(
    baseline: np.ndarray,
    candidate: np.ndarray,
    *,
    name: str = "full_frame",
    max_mean_channel_diff: float = DEFAULT_MAX_MEAN_CHANNEL_DIFF,
    outlier_channel_delta: float = DEFAULT_OUTLIER_CHANNEL_DELTA,
    max_outlier_pixel_ratio: float = DEFAULT_MAX_OUTLIER_PIXEL_RATIO,
) -> RegionDiffMetrics:
    """Compare two [0, 1]-normalized HxWx3 RGB arrays against Spec #34 parity thresholds."""
    if baseline.shape != candidate.shape:
        raise ValueError(
            f"Image dimensions do not match for {name!r}: {baseline.shape} vs {candidate.shape}"
        )
    abs_diff = np.abs(baseline - candidate)
    mean_diff = float(np.max(np.mean(abs_diff, axis=(0, 1))))
    max_per_pixel = np.max(abs_diff, axis=-1)
    outlier_ratio = float(np.mean(max_per_pixel > outlier_channel_delta))
    max_diff = float(np.max(abs_diff))
    passed = mean_diff <= max_mean_channel_diff and outlier_ratio <= max_outlier_pixel_ratio
    return RegionDiffMetrics(
        name=name,
        mean_channel_diff=mean_diff,
        outlier_pixel_ratio=outlier_ratio,
        max_channel_diff=max_diff,
        passed=passed,
    )


def regions_for_visual_components(components: VisualComponents) -> dict[str, NormalizedRect]:
    """Return canonical title, cover, and spectrum normalized regions for parity checks."""
    return {
        "title": components.text_overlay.rect.model_copy(deep=True),
        "cover": components.cover.rect.model_copy(deep=True),
        "spectrum": components.spectrum.rect.model_copy(deep=True),
    }


def compare_frame_pngs(
    baseline_png: str | Path,
    candidate_png: str | Path,
    *,
    regions: Mapping[str, NormalizedRect] | None = None,
    max_mean_channel_diff: float = DEFAULT_MAX_MEAN_CHANNEL_DIFF,
    outlier_channel_delta: float = DEFAULT_OUTLIER_CHANNEL_DELTA,
    max_outlier_pixel_ratio: float = DEFAULT_MAX_OUTLIER_PIXEL_RATIO,
) -> FrameComparisonReport:
    """Compare two rendered PNG keyframes over full frame and optional normalized regions."""
    base_path = Path(baseline_png)
    cand_path = Path(candidate_png)
    base_arr = load_rgb_float(base_path)
    cand_arr = load_rgb_float(cand_path)
    full_metrics = compare_rgb_arrays(
        base_arr,
        cand_arr,
        name="full_frame",
        max_mean_channel_diff=max_mean_channel_diff,
        outlier_channel_delta=outlier_channel_delta,
        max_outlier_pixel_ratio=max_outlier_pixel_ratio,
    )
    region_metrics: dict[str, RegionDiffMetrics] = {}
    for region_name, rect in (regions or {}).items():
        region_metrics[region_name] = compare_rgb_arrays(
            _crop_normalized_rect(base_arr, rect),
            _crop_normalized_rect(cand_arr, rect),
            name=region_name,
            max_mean_channel_diff=max_mean_channel_diff,
            outlier_channel_delta=outlier_channel_delta,
            max_outlier_pixel_ratio=max_outlier_pixel_ratio,
        )
    overall_pass = full_metrics.passed and all(m.passed for m in region_metrics.values())
    return FrameComparisonReport(
        baseline_path=base_path,
        candidate_path=cand_path,
        full_frame=full_metrics,
        regions=region_metrics,
        passed=overall_pass,
    )
