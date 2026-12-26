"""#32 adoption gate evaluator and lossless PNG pixel parity checker."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from statistics import median
from typing import Any, Literal

from hzloom.visual_diff import compare_frame_pngs

DEFAULT_MIN_MEDIAN_REDUCTION_PCT = 10.0
DEFAULT_MAX_PEAK_DISK_RATIO = 1.5
DEFAULT_MIN_PAIRED_RUNS = 3


@dataclass(frozen=True)
class ExportRunMetrics:
    """Measured timings and disk footprint for one isolated export run."""

    run_name: str
    condition: str
    png_compression: int
    pair_index: int
    total_sec: float
    blender_sec: float
    ffmpeg_sec: float
    verify_sec: float
    png_bytes: int
    peak_frames_and_temp_bytes: int
    frames_rendered: int
    steady_fps: float | None = None
    frame_period_p50_ms: float | None = None
    frame_period_p95_ms: float | None = None
    audio_max_offset_ms: float | None = None
    mp4_valid: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class AdoptionGateThresholds:
    """Quantitative adoption thresholds defined by Spec #34 / Issue #32."""

    min_median_reduction_pct: float = DEFAULT_MIN_MEDIAN_REDUCTION_PCT
    max_peak_disk_ratio: float = DEFAULT_MAX_PEAK_DISK_RATIO
    min_paired_runs: int = DEFAULT_MIN_PAIRED_RUNS


@dataclass(frozen=True)
class AdoptionDecision:
    """Structured #32 Go/No-Go decision comparing candidate runs against baseline 15."""

    passed: bool
    verdict: Literal["adopt", "retain_baseline"]
    failed_gates: list[str]
    paired_run_count: int
    baseline_median_total_sec: float
    candidate_median_total_sec: float
    median_reduction_sec: float
    median_reduction_pct: float
    baseline_spread_sec: float
    baseline_spread_pct: float
    candidate_spread_sec: float
    candidate_spread_pct: float
    all_pairs_faster: bool
    paired_deltas_sec: list[float]
    exceeds_baseline_noise: bool
    non_overlapping_ranges: bool
    baseline_noise_warning: bool
    baseline_peak_disk_bytes: int
    candidate_peak_disk_bytes: int
    peak_disk_ratio: float
    baseline_median_ffmpeg_sec: float
    candidate_median_ffmpeg_sec: float
    ffmpeg_delta_sec: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PixelParityResult:
    """Exact decoded RGB comparison for a single frame index."""

    frame_index: int
    exact_match: bool
    mean_channel_diff_255: float
    max_channel_diff_255: float
    outlier_pixel_ratio: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _pair_runs(
    baseline_runs: Sequence[ExportRunMetrics],
    candidate_runs: Sequence[ExportRunMetrics],
) -> list[tuple[ExportRunMetrics, ExportRunMetrics]]:
    base_by_pair = {run.pair_index: run for run in baseline_runs}
    cand_by_pair = {run.pair_index: run for run in candidate_runs}
    shared_keys = sorted(set(base_by_pair) & set(cand_by_pair))
    return [(base_by_pair[idx], cand_by_pair[idx]) for idx in shared_keys]


def _collect_failed_gates(
    *,
    pair_count: int,
    median_reduction_pct: float,
    all_pairs_faster: bool,
    exceeds_noise: bool,
    peak_disk_ratio: float,
    thresholds: AdoptionGateThresholds,
) -> list[str]:
    failed: list[str] = []
    if pair_count < thresholds.min_paired_runs:
        failed.append("insufficient_paired_runs")
    if median_reduction_pct < thresholds.min_median_reduction_pct:
        failed.append("median_reduction_below_threshold")
    if not all_pairs_faster:
        failed.append("inconsistent_pair_direction")
    if not exceeds_noise:
        failed.append("improvement_within_baseline_noise")
    if peak_disk_ratio > thresholds.max_peak_disk_ratio:
        failed.append("peak_disk_exceeds_limit")
    return failed


def _timing_stats(
    baseline_runs: Sequence[ExportRunMetrics],
    candidate_runs: Sequence[ExportRunMetrics],
) -> tuple[float, float, float, float, float, float, float, float]:
    base_totals = [r.total_sec for r in baseline_runs]
    cand_totals = [r.total_sec for r in candidate_runs]
    base_med = float(median(base_totals))
    cand_med = float(median(cand_totals))
    reduction_sec = base_med - cand_med
    reduction_pct = (reduction_sec / base_med * 100.0) if base_med > 0 else 0.0
    base_spread = max(base_totals) - min(base_totals)
    cand_spread = max(cand_totals) - min(cand_totals)
    base_spread_pct = (base_spread / base_med * 100.0) if base_med > 0 else 0.0
    cand_spread_pct = (cand_spread / cand_med * 100.0) if cand_med > 0 else 0.0
    return (
        base_med,
        cand_med,
        reduction_sec,
        reduction_pct,
        base_spread,
        cand_spread,
        base_spread_pct,
        cand_spread_pct,
    )


def _disk_and_ffmpeg_stats(
    baseline_runs: Sequence[ExportRunMetrics],
    candidate_runs: Sequence[ExportRunMetrics],
) -> tuple[int, int, float, float, float]:
    base_peak = max(r.peak_frames_and_temp_bytes for r in baseline_runs)
    cand_peak = max(r.peak_frames_and_temp_bytes for r in candidate_runs)
    disk_ratio = (cand_peak / base_peak) if base_peak > 0 else float("inf")
    base_ff = float(median(r.ffmpeg_sec for r in baseline_runs))
    cand_ff = float(median(r.ffmpeg_sec for r in candidate_runs))
    return base_peak, cand_peak, disk_ratio, base_ff, cand_ff


def evaluate_adoption_gate(
    baseline_runs: Sequence[ExportRunMetrics],
    candidate_runs: Sequence[ExportRunMetrics],
    thresholds: AdoptionGateThresholds | None = None,
) -> AdoptionDecision:
    """Evaluate paired full-export runs against all Spec #34 / Issue #32 adoption gates."""
    if not baseline_runs or not candidate_runs:
        raise ValueError("Both baseline_runs and candidate_runs must be non-empty")
    cfg = thresholds or AdoptionGateThresholds()
    pairs = _pair_runs(baseline_runs, candidate_runs)
    t = _timing_stats(baseline_runs, candidate_runs)
    base_med, cand_med, red_sec, red_pct, b_spr, c_spr, b_spr_pct, c_spr_pct = t
    paired_deltas = [round(b.total_sec - c.total_sec, 4) for b, c in pairs]
    all_faster = bool(pairs) and all(delta > 0.0 for delta in paired_deltas)
    exceeds_noise = red_sec > b_spr and red_sec > 0.0
    non_overlapping = min(r.total_sec for r in baseline_runs) > max(
        r.total_sec for r in candidate_runs
    )
    b_peak, c_peak, disk_ratio, b_ff, c_ff = _disk_and_ffmpeg_stats(baseline_runs, candidate_runs)
    failed = _collect_failed_gates(
        pair_count=len(pairs),
        median_reduction_pct=red_pct,
        all_pairs_faster=all_faster,
        exceeds_noise=exceeds_noise,
        peak_disk_ratio=disk_ratio,
        thresholds=cfg,
    )
    return AdoptionDecision(
        passed=not failed,
        verdict="adopt" if not failed else "retain_baseline",
        failed_gates=failed,
        paired_run_count=len(pairs),
        baseline_median_total_sec=round(base_med, 4),
        candidate_median_total_sec=round(cand_med, 4),
        median_reduction_sec=round(red_sec, 4),
        median_reduction_pct=round(red_pct, 4),
        baseline_spread_sec=round(b_spr, 4),
        baseline_spread_pct=round(b_spr_pct, 4),
        candidate_spread_sec=round(c_spr, 4),
        candidate_spread_pct=round(c_spr_pct, 4),
        all_pairs_faster=all_faster,
        paired_deltas_sec=paired_deltas,
        exceeds_baseline_noise=exceeds_noise,
        non_overlapping_ranges=non_overlapping,
        baseline_noise_warning=b_spr_pct > 10.0,
        baseline_peak_disk_bytes=b_peak,
        candidate_peak_disk_bytes=c_peak,
        peak_disk_ratio=round(disk_ratio, 4),
        baseline_median_ffmpeg_sec=round(b_ff, 4),
        candidate_median_ffmpeg_sec=round(c_ff, 4),
        ffmpeg_delta_sec=round(c_ff - b_ff, 4),
    )


def check_exact_pixel_identity(
    baseline_dir: Path,
    candidate_dir: Path,
    frame_indices: Sequence[int],
) -> list[PixelParityResult]:
    """Verify exact 0-delta decoded RGB pixel equality across PNG compression levels."""
    results: list[PixelParityResult] = []
    for index in frame_indices:
        name = f"frame_{index:05d}.png"
        report = compare_frame_pngs(
            baseline_dir / name,
            candidate_dir / name,
            max_mean_channel_diff=0.0,
            outlier_channel_delta=0.0,
            max_outlier_pixel_ratio=0.0,
        )
        full = report.full_frame
        exact = report.passed and full.max_channel_diff == 0.0
        results.append(
            PixelParityResult(
                frame_index=index,
                exact_match=exact,
                mean_channel_diff_255=full.mean_channel_diff_255,
                max_channel_diff_255=full.max_channel_diff_255,
                outlier_pixel_ratio=full.outlier_pixel_ratio,
            )
        )
    return results
