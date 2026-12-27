"""#32 adoption gate evaluator and lossless PNG pixel parity checker."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from statistics import median
from typing import Any, Literal

from hzloom.visual_diff import compare_frame_pngs

DEFAULT_MIN_MEDIAN_REDUCTION_PCT = 10.0
DEFAULT_MAX_PEAK_DISK_RATIO = 1.5
DEFAULT_MIN_PAIRED_RUNS = 3
DEFAULT_MAX_NOISE_SPREAD_PCT = 10.0
DEFAULT_MAX_AUDIO_OFFSET_MS = 2.0
DEFAULT_MIN_WARMUP_RUNS = 1
DEFAULT_MAX_VISUAL_MEAN_DIFF_255 = 2.0
DEFAULT_MAX_VISUAL_OUTLIER_RATIO = 0.01

VisualChangeMode = Literal["lossless_png", "render_mode_change"]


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
    mp4_valid: bool | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class AdoptionGateThresholds:
    """Quantitative adoption thresholds defined by Spec #34 / Issue #32."""

    min_median_reduction_pct: float = DEFAULT_MIN_MEDIAN_REDUCTION_PCT
    max_peak_disk_ratio: float = DEFAULT_MAX_PEAK_DISK_RATIO
    min_paired_runs: int = DEFAULT_MIN_PAIRED_RUNS
    max_noise_spread_pct: float = DEFAULT_MAX_NOISE_SPREAD_PCT
    max_audio_offset_ms: float = DEFAULT_MAX_AUDIO_OFFSET_MS
    max_av_sync_delta_sec: float = 0.12
    min_warmup_runs: int = DEFAULT_MIN_WARMUP_RUNS
    max_visual_mean_diff_255: float = DEFAULT_MAX_VISUAL_MEAN_DIFF_255
    max_visual_outlier_ratio: float = DEFAULT_MAX_VISUAL_OUTLIER_RATIO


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


@dataclass(frozen=True)
class AdoptionEvidence:
    """Non-timing correctness and protocol evidence required for an adopt verdict."""

    warmup_runs_by_condition: Mapping[str, int] | None = None
    pixel_parity: Sequence[PixelParityResult | Mapping[str, Any]] | None = None
    visual_mode: VisualChangeMode = "lossless_png"
    lifecycle: Mapping[str, Any] | None = None
    protocol_failures: tuple[str, ...] = ()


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


def _pair_runs(
    baseline_runs: Sequence[ExportRunMetrics],
    candidate_runs: Sequence[ExportRunMetrics],
) -> list[tuple[ExportRunMetrics, ExportRunMetrics]]:
    base_by_pair = {run.pair_index: run for run in baseline_runs}
    cand_by_pair = {run.pair_index: run for run in candidate_runs}
    shared_keys = sorted(set(base_by_pair) & set(cand_by_pair))
    return [(base_by_pair[idx], cand_by_pair[idx]) for idx in shared_keys]


def _timing_failures(
    *,
    pair_count: int,
    median_reduction_pct: float,
    median_reduction_sec: float,
    baseline_spread_sec: float,
    candidate_spread_sec: float,
    baseline_spread_pct: float,
    candidate_spread_pct: float,
    all_pairs_faster: bool,
    non_overlapping: bool,
    peak_disk_ratio: float,
    thresholds: AdoptionGateThresholds,
) -> list[str]:
    checks = (
        (pair_count >= thresholds.min_paired_runs, "insufficient_paired_runs"),
        (
            median_reduction_pct >= thresholds.min_median_reduction_pct,
            "median_reduction_below_threshold",
        ),
        (all_pairs_faster, "inconsistent_pair_direction"),
        (
            median_reduction_sec > baseline_spread_sec and median_reduction_sec > 0.0,
            "improvement_within_baseline_noise",
        ),
        (
            median_reduction_sec > candidate_spread_sec,
            "improvement_within_candidate_spread",
        ),
        (non_overlapping, "timing_ranges_overlap"),
        (
            baseline_spread_pct <= thresholds.max_noise_spread_pct,
            "baseline_spread_exceeds_limit",
        ),
        (
            candidate_spread_pct <= thresholds.max_noise_spread_pct,
            "candidate_spread_exceeds_limit",
        ),
        (peak_disk_ratio <= thresholds.max_peak_disk_ratio, "peak_disk_exceeds_limit"),
    )
    return [code for ok, code in checks if not ok]


def _identity_failures(
    baseline_runs: Sequence[ExportRunMetrics],
    candidate_runs: Sequence[ExportRunMetrics],
) -> list[str]:
    base_conditions = {run.condition for run in baseline_runs}
    cand_conditions = {run.condition for run in candidate_runs}
    cand_compressions = {run.png_compression for run in candidate_runs}
    frame_counts = {run.frames_rendered for run in (*baseline_runs, *candidate_runs)}
    baseline_compression_ok = all(run.png_compression == 15 for run in baseline_runs)
    condition_ok = (
        len(base_conditions) == 1
        and len(cand_conditions) == 1
        and base_conditions != cand_conditions
    )
    frames_ok = len(frame_counts) == 1 and next(iter(frame_counts)) > 0
    checks = (
        (baseline_compression_ok, "baseline_compression_not_15"),
        (len(cand_compressions) == 1, "candidate_compression_inconsistent"),
        (condition_ok, "condition_mismatch"),
        (frames_ok, "frame_count_mismatch"),
    )
    return [code for ok, code in checks if not ok]


def _media_failures(
    runs: Sequence[ExportRunMetrics], thresholds: AdoptionGateThresholds
) -> list[str]:
    missing_mp4 = any(run.mp4_valid is None for run in runs)
    invalid_mp4 = any(run.mp4_valid is False for run in runs)
    missing_audio = any(run.audio_max_offset_ms is None for run in runs)
    bad_audio = any(
        run.audio_max_offset_ms is not None
        and abs(run.audio_max_offset_ms) > thresholds.max_audio_offset_ms
        for run in runs
    )
    checks = (
        (not missing_mp4, "missing_mp4_evidence"),
        (not invalid_mp4, "invalid_mp4_output"),
        (not missing_audio, "missing_audio_sync_evidence"),
        (not bad_audio, "audio_sync_exceeds_tolerance"),
    )
    return [code for ok, code in checks if not ok]


def _warmup_failures(
    evidence: AdoptionEvidence,
    runs: Sequence[ExportRunMetrics],
    thresholds: AdoptionGateThresholds,
) -> list[str]:
    counts = evidence.warmup_runs_by_condition
    if counts is None:
        return ["missing_warmup_evidence"]
    conditions = {run.condition for run in runs}
    insufficient = any(
        counts.get(condition, 0) < thresholds.min_warmup_runs for condition in conditions
    )
    return ["insufficient_warmup_runs"] if insufficient else []


def _parity_field(entry: PixelParityResult | Mapping[str, Any], name: str) -> Any:
    if isinstance(entry, PixelParityResult):
        return getattr(entry, name)
    return entry.get(name)


def _pixel_entry_failed(
    entry: PixelParityResult | Mapping[str, Any],
    evidence: AdoptionEvidence,
    thresholds: AdoptionGateThresholds,
) -> bool:
    mean_diff = _parity_field(entry, "mean_channel_diff_255")
    max_diff = _parity_field(entry, "max_channel_diff_255")
    outlier = _parity_field(entry, "outlier_pixel_ratio")
    exact = _parity_field(entry, "exact_match") is True
    if evidence.visual_mode == "lossless_png":
        return not (exact and mean_diff == 0.0 and max_diff == 0.0 and outlier == 0.0)
    if mean_diff is None or outlier is None:
        return True
    return not (
        mean_diff <= thresholds.max_visual_mean_diff_255
        and outlier <= thresholds.max_visual_outlier_ratio
    )


def _pixel_failures(evidence: AdoptionEvidence, thresholds: AdoptionGateThresholds) -> list[str]:
    entries = list(evidence.pixel_parity or ())
    if not entries:
        return ["missing_pixel_parity_evidence"]
    failed = any(_pixel_entry_failed(entry, evidence, thresholds) for entry in entries)
    return ["pixel_parity_failed"] if failed else []


def _stage_mapping(record: Mapping[str, Any], key: str) -> Mapping[str, Any] | None:
    value = record.get(key)
    return value if isinstance(value, Mapping) else None


def _lifecycle_preservation_failures(lifecycle: Mapping[str, Any]) -> list[str]:
    cancel = lifecycle.get("previous_mp4_preserved_on_cancel")
    failure = lifecycle.get("previous_mp4_preserved_on_failure")
    if cancel is None or failure is None:
        return ["missing_lifecycle_preservation_evidence"]
    if cancel is not True or failure is not True:
        return ["previous_mp4_not_preserved"]
    return []


def _lifecycle_frame_failures(
    lifecycle: Mapping[str, Any],
    cancel: Mapping[str, Any],
    resume: Mapping[str, Any],
) -> list[str]:
    total = lifecycle.get("total_frames")
    cancelled = cancel.get("completed_frames")
    skipped = resume.get("skipped_frames")
    completed = resume.get("completed_frames")
    if not isinstance(total, int) or total <= 0 or completed != total:
        return ["lifecycle_frame_count_mismatch"]
    if not isinstance(cancelled, int) or cancelled <= 0:
        return ["lifecycle_cancel_failed"]
    if not isinstance(skipped, int) or skipped != cancelled or not 0 < skipped < total:
        return ["lifecycle_resume_skipped_mismatch"]
    return []


def _lifecycle_media_failures(
    resume: Mapping[str, Any],
    encode: Mapping[str, Any],
    max_audio_offset_ms: float,
) -> list[str]:
    failed: list[str] = []
    for check in (resume.get("media_check"), encode.get("media_check")):
        if not isinstance(check, Mapping):
            failed.append("missing_lifecycle_media_evidence")
            continue
        offset = check.get("audio_max_offset_ms")
        if offset is None:
            failed.append("missing_lifecycle_media_evidence")
        elif not isinstance(offset, (int, float)) or abs(float(offset)) > max_audio_offset_ms:
            failed.append("lifecycle_media_out_of_tolerance")
    return failed


def _lifecycle_stage_failures(
    lifecycle: Mapping[str, Any],
    candidate_compression: int,
    max_audio_offset_ms: float,
) -> list[str]:
    cancel = _stage_mapping(lifecycle, "cancel_stage")
    resume = _stage_mapping(lifecycle, "resume_stage")
    encode = _stage_mapping(lifecycle, "encode_only_stage")
    rollback = _stage_mapping(lifecycle, "rollback_resume_to_15")
    if cancel is None or resume is None or encode is None or rollback is None:
        return ["missing_lifecycle_evidence"]
    failed: list[str] = []
    if cancel.get("status") != "cancelled":
        failed.append("lifecycle_cancel_failed")
    failed.extend(_lifecycle_frame_failures(lifecycle, cancel, resume))
    checks = (
        (resume.get("status") == "completed", "lifecycle_resume_failed"),
        (
            cancel.get("png_compression") == candidate_compression,
            "lifecycle_compression_mismatch",
        ),
        (
            resume.get("png_compression") == candidate_compression,
            "lifecycle_compression_mismatch",
        ),
        (encode.get("status") == "completed", "lifecycle_encode_only_failed"),
        (rollback.get("status") == "completed", "lifecycle_rollback_failed"),
        (
            rollback.get("png_compression") == 15,
            "lifecycle_rollback_compression_mismatch",
        ),
        (
            isinstance(rollback.get("skipped_frames"), int)
            and rollback.get("skipped_frames", 0) > 0,
            "lifecycle_rollback_skipped_missing",
        ),
    )
    failed.extend(code for ok, code in checks if not ok)
    failed.extend(_lifecycle_media_failures(resume, encode, max_audio_offset_ms))
    return failed


def _lifecycle_failures(
    evidence: AdoptionEvidence,
    candidate_compression: int,
    thresholds: AdoptionGateThresholds,
) -> list[str]:
    lifecycle = evidence.lifecycle
    if lifecycle is None:
        return ["missing_lifecycle_evidence"]
    failed = _lifecycle_preservation_failures(lifecycle)
    failed.extend(
        _lifecycle_stage_failures(lifecycle, candidate_compression, thresholds.max_audio_offset_ms)
    )
    return failed


def _collect_failed_gates(
    *,
    baseline_runs: Sequence[ExportRunMetrics],
    candidate_runs: Sequence[ExportRunMetrics],
    pair_count: int,
    median_reduction_pct: float,
    median_reduction_sec: float,
    baseline_spread_sec: float,
    candidate_spread_sec: float,
    baseline_spread_pct: float,
    candidate_spread_pct: float,
    all_pairs_faster: bool,
    non_overlapping: bool,
    peak_disk_ratio: float,
    evidence: AdoptionEvidence,
    thresholds: AdoptionGateThresholds,
) -> list[str]:
    runs = (*baseline_runs, *candidate_runs)
    failed = _timing_failures(
        pair_count=pair_count,
        median_reduction_pct=median_reduction_pct,
        median_reduction_sec=median_reduction_sec,
        baseline_spread_sec=baseline_spread_sec,
        candidate_spread_sec=candidate_spread_sec,
        baseline_spread_pct=baseline_spread_pct,
        candidate_spread_pct=candidate_spread_pct,
        all_pairs_faster=all_pairs_faster,
        non_overlapping=non_overlapping,
        peak_disk_ratio=peak_disk_ratio,
        thresholds=thresholds,
    )
    failed.extend(evidence.protocol_failures)
    failed.extend(_identity_failures(baseline_runs, candidate_runs))
    failed.extend(_media_failures(runs, thresholds))
    failed.extend(_warmup_failures(evidence, runs, thresholds))
    failed.extend(_pixel_failures(evidence, thresholds))
    failed.extend(_lifecycle_failures(evidence, candidate_runs[0].png_compression, thresholds))
    return list(dict.fromkeys(failed))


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


def _build_decision(
    *,
    failed: list[str],
    paired_run_count: int,
    timing: tuple[float, float, float, float, float, float, float, float],
    paired_deltas: list[float],
    all_faster: bool,
    exceeds_noise: bool,
    non_overlapping: bool,
    disk: tuple[int, int, float, float, float],
    noise_limit_pct: float,
) -> AdoptionDecision:
    base_med, cand_med, red_sec, red_pct, b_spr, c_spr, b_spr_pct, c_spr_pct = timing
    b_peak, c_peak, disk_ratio, b_ff, c_ff = disk
    return AdoptionDecision(
        passed=not failed,
        verdict="adopt" if not failed else "retain_baseline",
        failed_gates=failed,
        paired_run_count=paired_run_count,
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
        baseline_noise_warning=b_spr_pct > noise_limit_pct,
        baseline_peak_disk_bytes=b_peak,
        candidate_peak_disk_bytes=c_peak,
        peak_disk_ratio=round(disk_ratio, 4),
        baseline_median_ffmpeg_sec=round(b_ff, 4),
        candidate_median_ffmpeg_sec=round(c_ff, 4),
        ffmpeg_delta_sec=round(c_ff - b_ff, 4),
    )


def evaluate_adoption_gate(
    baseline_runs: Sequence[ExportRunMetrics],
    candidate_runs: Sequence[ExportRunMetrics],
    thresholds: AdoptionGateThresholds | None = None,
    evidence: AdoptionEvidence | None = None,
) -> AdoptionDecision:
    """Evaluate paired full-export runs against all Spec #34 / Issue #32 adoption gates."""
    if not baseline_runs or not candidate_runs:
        raise ValueError("Both baseline_runs and candidate_runs must be non-empty")
    cfg = thresholds or AdoptionGateThresholds()
    resolved_evidence = evidence or AdoptionEvidence()
    pairs = _pair_runs(baseline_runs, candidate_runs)
    timing = _timing_stats(baseline_runs, candidate_runs)
    _, _, red_sec, red_pct, b_spr, c_spr, b_spr_pct, c_spr_pct = timing
    paired_deltas = [round(b.total_sec - c.total_sec, 4) for b, c in pairs]
    all_faster = bool(pairs) and all(delta > 0.0 for delta in paired_deltas)
    exceeds_noise = red_sec > b_spr and red_sec > 0.0
    non_overlapping = min(r.total_sec for r in baseline_runs) > max(
        r.total_sec for r in candidate_runs
    )
    disk = _disk_and_ffmpeg_stats(baseline_runs, candidate_runs)
    failed = _collect_failed_gates(
        baseline_runs=baseline_runs,
        candidate_runs=candidate_runs,
        pair_count=len(pairs),
        median_reduction_pct=red_pct,
        median_reduction_sec=red_sec,
        baseline_spread_sec=b_spr,
        candidate_spread_sec=c_spr,
        baseline_spread_pct=b_spr_pct,
        candidate_spread_pct=c_spr_pct,
        all_pairs_faster=all_faster,
        non_overlapping=non_overlapping,
        peak_disk_ratio=disk[2],
        evidence=resolved_evidence,
        thresholds=cfg,
    )
    return _build_decision(
        failed=failed,
        paired_run_count=len(pairs),
        timing=timing,
        paired_deltas=paired_deltas,
        all_faster=all_faster,
        exceeds_noise=exceeds_noise,
        non_overlapping=non_overlapping,
        disk=disk,
        noise_limit_pct=cfg.max_noise_spread_pct,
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
