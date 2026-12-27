"""Evaluate committed benchmark JSON data with the Spec #34 adoption gate."""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

_BENCH_DIR = str(Path(__file__).resolve().parent)
if _BENCH_DIR not in sys.path:
    sys.path.insert(0, _BENCH_DIR)

from adoption_gate import (  # noqa: E402
    AdoptionDecision,
    AdoptionEvidence,
    AdoptionGateThresholds,
    ExportRunMetrics,
    VisualChangeMode,
    evaluate_adoption_gate,
)


def _metric_from_mapping(raw: Mapping[str, Any]) -> ExportRunMetrics:
    metrics = raw.get("metrics", raw)
    if not isinstance(metrics, Mapping):
        raise ValueError("Benchmark run is missing a metrics mapping")
    return ExportRunMetrics(**metrics)


def _warmup_counts_from_step(step: Mapping[str, Any]) -> dict[str, int]:
    counts = step.get("warmup_runs_by_condition")
    if isinstance(counts, Mapping):
        return {str(key): int(value) for key, value in counts.items()}
    warmup = step.get("warmup")
    if not isinstance(warmup, Mapping):
        return {}
    mapping = warmup.get("metrics", warmup)
    if not isinstance(mapping, Mapping):
        return {}
    condition = mapping.get("condition")
    compression = mapping.get("png_compression")
    if condition == "warmup" and isinstance(compression, int):
        condition = f"png{compression}"
    return {str(condition): 1} if isinstance(condition, str) else {}


def _verified_modes(lifecycle: Mapping[str, Any]) -> bool:
    for key, field, expected in (
        ("resume_stage", "execution_mode", "async_png"),
        ("rollback_resume_to_15", "rollback_execution_mode", "single_frame_write_still"),
    ):
        stage = lifecycle.get(key)
        observed = stage.get("media_check") if isinstance(stage, Mapping) else None
        if (
            not isinstance(observed, Mapping)
            or lifecycle.get(field) != expected
            or observed.get("cancel_execution_mode") != "async_png"
            or observed.get("resume_execution_mode") != expected
        ):
            return False
    return True


def _async_protocol(
    runs: list[Mapping[str, Any]],
    metrics: list[ExportRunMetrics],
    lifecycle: Any,
) -> tuple[str, ...]:
    failures = []
    expected = []
    for pair in range(1, len(runs) // 2 + 1):
        modes = ["png15", "async_png"]
        if pair % 2 == 0:
            modes.reverse()
        expected.extend((pair, mode) for mode in modes)
    if [(m.pair_index, m.condition) for m in metrics] != expected:
        failures.append("invalid_pair_order")
    if any(m.png_compression != 15 or m.peak_frames_and_temp_bytes <= 0 for m in metrics):
        failures.append("invalid_async_metrics")
    checks = [run.get("media_check") for run in runs]
    if isinstance(lifecycle, Mapping):
        if not _verified_modes(lifecycle):
            failures.append("lifecycle_mode_mismatch")
        for key in ("resume_stage", "encode_only_stage", "rollback_resume_to_15"):
            stage = lifecycle.get(key)
            checks.append(stage.get("media_check") if isinstance(stage, Mapping) else None)
    for check in checks:
        media = check.get("media") if isinstance(check, Mapping) else None
        delta = media.get("av_sync_delta_sec") if isinstance(media, Mapping) else None
        if (
            not isinstance(delta, (float, int))
            or not 0 <= delta <= AdoptionGateThresholds().max_av_sync_delta_sec
        ):
            failures.append("av_sync_failed")
            break
    return tuple(failures)


def evaluate_benchmark_data(data: Mapping[str, Any]) -> AdoptionDecision:
    """Evaluate the committed benchmark JSON structure against the adoption gate."""
    step = data.get("step_b_full_standard_export")
    if not isinstance(step, Mapping):
        raise ValueError("Missing step_b_full_standard_export")
    runs = step.get("runs")
    if not isinstance(runs, list) or not runs:
        raise ValueError("Missing step_b_full_standard_export.runs")
    candidate = int(step.get("candidate_png_compression", 5))
    metrics = [_metric_from_mapping(item) for item in runs if isinstance(item, Mapping)]
    base = [item for item in metrics if item.condition == "png15"]
    async_output = step.get("candidate_execution_mode") == "async_png"
    condition = "async_png" if async_output else f"png{candidate}"
    cand = [item for item in metrics if item.condition == condition]
    if not base or not cand:
        raise ValueError("step_b runs must include png15 baseline and candidate condition")
    raw_parity = step.get("pixel_parity")
    lifecycle = data.get("step_c_lifecycle_verification")
    mode: VisualChangeMode = (
        "lossless_png" if async_output or candidate != 15 else "render_mode_change"
    )
    evidence = AdoptionEvidence(
        warmup_runs_by_condition=_warmup_counts_from_step(step),
        pixel_parity=raw_parity if isinstance(raw_parity, list) else None,
        visual_mode=mode,
        protocol_failures=_async_protocol(runs, metrics, lifecycle) if async_output else (),
        lifecycle=lifecycle if isinstance(lifecycle, Mapping) else None,
    )
    return evaluate_adoption_gate(base, cand, evidence=evidence)


def main(argv: Sequence[str]) -> int:
    if len(argv) != 1:
        print("usage: adoption_gate_report.py BENCHMARK_DATA_JSON", file=sys.stderr)
        return 2
    data = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    decision = evaluate_benchmark_data(data)
    print(json.dumps(decision.to_dict(), indent=2, ensure_ascii=False))
    return 0 if decision.passed else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
