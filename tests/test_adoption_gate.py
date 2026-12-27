"""Comprehensive admission-gate tests for Spec #34 / Issue #32 benchmark verdicts."""

from __future__ import annotations

import copy
import importlib.util
import json
import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_tool_module(name: str, filename: str) -> ModuleType:
    tool_path = REPO_ROOT / "tools" / "export_benchmark" / filename
    spec = importlib.util.spec_from_file_location(name, tool_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _run(
    gate: ModuleType,
    *,
    condition: str,
    pair_index: int,
    total_sec: float,
    png_compression: int,
    peak_bytes: int = 1_000,
    mp4_valid: bool | None = True,
    audio_max_offset_ms: float | None = 0.0,
    frames_rendered: int = 120,
) -> Any:
    return gate.ExportRunMetrics(
        run_name=f"{condition}-p{pair_index}",
        condition=condition,
        png_compression=png_compression,
        pair_index=pair_index,
        total_sec=total_sec,
        blender_sec=total_sec - 10.0,
        ffmpeg_sec=5.0,
        verify_sec=5.0,
        png_bytes=max(0, peak_bytes - 1_000),
        peak_frames_and_temp_bytes=peak_bytes,
        frames_rendered=frames_rendered,
        audio_max_offset_ms=audio_max_offset_ms,
        mp4_valid=mp4_valid,
    )


def _runs(
    gate: ModuleType,
    condition: str,
    totals: tuple[float, ...],
    *,
    png_compression: int,
    peak_bytes: int = 1_000,
) -> list[Any]:
    return [
        _run(
            gate,
            condition=condition,
            pair_index=index,
            total_sec=total,
            png_compression=png_compression,
            peak_bytes=peak_bytes,
        )
        for index, total in enumerate(totals, start=1)
    ]


def _valid_lifecycle(candidate_compression: int = 5) -> dict[str, Any]:
    media = {"audio_max_offset_ms": 0.0, "mp4_valid": True}
    return {
        "png_compression": candidate_compression,
        "total_frames": 180,
        "previous_mp4_preserved_on_cancel": True,
        "previous_mp4_preserved_on_failure": True,
        "cancel_stage": {
            "status": "cancelled",
            "completed_frames": 41,
            "png_compression": candidate_compression,
        },
        "resume_stage": {
            "status": "completed",
            "completed_frames": 180,
            "skipped_frames": 41,
            "png_compression": candidate_compression,
            "media_check": media,
        },
        "encode_only_stage": {"status": "completed", "media_check": media},
        "rollback_resume_to_15": {
            "status": "completed",
            "skipped_frames": 41,
            "png_compression": 15,
        },
    }


def _exact_parity() -> list[dict[str, Any]]:
    return [
        {
            "frame_index": index,
            "exact_match": True,
            "mean_channel_diff_255": 0.0,
            "max_channel_diff_255": 0.0,
            "outlier_pixel_ratio": 0.0,
        }
        for index in (1, 61, 300)
    ]


def _passing_evidence(gate: ModuleType, candidate_compression: int = 5) -> Any:
    return gate.AdoptionEvidence(
        warmup_runs_by_condition={"png15": 1, f"png{candidate_compression}": 1},
        pixel_parity=_exact_parity(),
        visual_mode="lossless_png",
        lifecycle=_valid_lifecycle(candidate_compression),
    )


def _passing_pair(
    gate: ModuleType, candidate_compression: int = 5
) -> tuple[list[Any], list[Any], Any]:
    base = _runs(gate, "png15", (100.0, 100.5, 101.0), png_compression=15, peak_bytes=1_000)
    cand = _runs(
        gate,
        f"png{candidate_compression}",
        (80.0, 80.5, 81.0),
        png_compression=candidate_compression,
        peak_bytes=1_200,
    )
    return base, cand, _passing_evidence(gate, candidate_compression)


def _failed(
    gate: ModuleType,
    base: list[Any],
    cand: list[Any],
    evidence: Any,
) -> list[str]:
    return gate.evaluate_adoption_gate(base, cand, evidence=evidence).failed_gates


def _failed_with_lifecycle(
    gate: ModuleType,
    base: list[Any],
    cand: list[Any],
    evidence: Any,
    mutate: Callable[[dict[str, Any]], None],
) -> list[str]:
    lifecycle = copy.deepcopy(evidence.lifecycle)
    assert isinstance(lifecycle, dict)
    mutate(lifecycle)
    return _failed(gate, base, cand, replace(evidence, lifecycle=lifecycle))


def test_committed_benchmark_data_never_adopts() -> None:
    report = _load_tool_module("hzloom_test_adoption_gate_report", "adoption_gate_report.py")
    data_path = REPO_ROOT / "docs/research/measurements/png-compression-benchmark-data.json"
    decision = report.evaluate_benchmark_data(json.loads(data_path.read_text(encoding="utf-8")))
    assert decision.passed is False
    assert decision.verdict == "retain_baseline"
    assert decision.baseline_noise_warning is True
    assert decision.non_overlapping_ranges is False
    expected = {
        "improvement_within_candidate_spread",
        "timing_ranges_overlap",
        "baseline_spread_exceeds_limit",
        "candidate_spread_exceeds_limit",
        "peak_disk_exceeds_limit",
        "insufficient_warmup_runs",
        "missing_lifecycle_preservation_evidence",
    }
    assert expected <= set(decision.failed_gates)


def test_adoption_gate_requires_complete_evidence_for_adopt() -> None:
    gate = _load_tool_module("hzloom_test_adoption_gate_full", "adoption_gate.py")
    base, cand, evidence = _passing_pair(gate)
    passed = gate.evaluate_adoption_gate(base, cand, evidence=evidence)
    assert passed.passed is True
    assert passed.verdict == "adopt"
    assert passed.failed_gates == []
    missing = gate.evaluate_adoption_gate(base, cand)
    assert missing.passed is False
    assert missing.verdict == "retain_baseline"
    for code in (
        "missing_warmup_evidence",
        "missing_pixel_parity_evidence",
        "missing_lifecycle_evidence",
    ):
        assert code in missing.failed_gates


def test_adoption_gate_rejects_baseline_spread_above_ten_percent() -> None:
    gate = _load_tool_module("hzloom_test_adoption_gate_full", "adoption_gate.py")
    base = _runs(gate, "png15", (100.0, 106.0, 111.0), png_compression=15)
    cand = _runs(gate, "png5", (80.0, 81.0, 82.0), png_compression=5, peak_bytes=1_200)
    decision = gate.evaluate_adoption_gate(base, cand, evidence=_passing_evidence(gate))
    assert decision.failed_gates == ["baseline_spread_exceeds_limit"]
    assert decision.baseline_noise_warning is True


def test_adoption_gate_rejects_candidate_spread_and_small_gain() -> None:
    gate = _load_tool_module("hzloom_test_adoption_gate_full", "adoption_gate.py")
    base = _runs(gate, "png15", (100.0, 100.5, 101.0), png_compression=15)
    cand = _runs(gate, "png5", (84.0, 90.0, 96.0), png_compression=5, peak_bytes=1_200)
    decision = gate.evaluate_adoption_gate(base, cand, evidence=_passing_evidence(gate))
    assert "improvement_within_candidate_spread" in decision.failed_gates
    assert "candidate_spread_exceeds_limit" in decision.failed_gates


def test_adoption_gate_rejects_overlapping_timing_ranges() -> None:
    gate = _load_tool_module("hzloom_test_adoption_gate_full", "adoption_gate.py")
    base = _runs(gate, "png15", (100.0, 101.0, 102.0), png_compression=15)
    cand = _runs(gate, "png5", (97.0, 98.0, 101.0), png_compression=5, peak_bytes=1_200)
    decision = gate.evaluate_adoption_gate(base, cand, evidence=_passing_evidence(gate))
    assert decision.non_overlapping_ranges is False
    assert "timing_ranges_overlap" in decision.failed_gates


def test_adoption_gate_validates_mp4_and_audio_sync_fields() -> None:
    gate = _load_tool_module("hzloom_test_adoption_gate_full", "adoption_gate.py")
    base, cand, evidence = _passing_pair(gate)
    assert "invalid_mp4_output" in _failed(
        gate, base, [replace(cand[0], mp4_valid=False), *cand[1:]], evidence
    )
    assert "missing_mp4_evidence" in _failed(
        gate, base, [replace(cand[0], mp4_valid=None), *cand[1:]], evidence
    )
    assert "missing_audio_sync_evidence" in _failed(
        gate, base, [replace(cand[0], audio_max_offset_ms=None), *cand[1:]], evidence
    )
    assert "audio_sync_exceeds_tolerance" in _failed(
        gate, base, [replace(cand[0], audio_max_offset_ms=2.5), *cand[1:]], evidence
    )
    at_limit = _failed(
        gate, base, [replace(cand[0], audio_max_offset_ms=-2.0), *cand[1:]], evidence
    )
    assert at_limit == []


def test_adoption_gate_validates_pixel_parity_modes() -> None:
    gate = _load_tool_module("hzloom_test_adoption_gate_full", "adoption_gate.py")
    base, cand, evidence = _passing_pair(gate)
    missing_cases: list[Any] = [None, []]
    for parity in missing_cases:
        failed = _failed(gate, base, cand, replace(evidence, pixel_parity=parity))
        assert "missing_pixel_parity_evidence" in failed
    bad_lossless = [{"frame_index": 1, "exact_match": True, "mean_channel_diff_255": 0.5}]
    assert "pixel_parity_failed" in _failed(
        gate, base, cand, replace(evidence, pixel_parity=bad_lossless)
    )
    render_ok = [
        {
            "frame_index": 1,
            "exact_match": False,
            "mean_channel_diff_255": 2.0,
            "outlier_pixel_ratio": 0.01,
        }
    ]
    render_evidence = replace(evidence, visual_mode="render_mode_change", pixel_parity=render_ok)
    assert gate.evaluate_adoption_gate(base, cand, evidence=render_evidence).failed_gates == []
    too_mean = [{**render_ok[0], "mean_channel_diff_255": 2.01}]
    assert "pixel_parity_failed" in _failed(
        gate, base, cand, replace(render_evidence, pixel_parity=too_mean)
    )
    too_outlier = [{**render_ok[0], "outlier_pixel_ratio": 0.011}]
    assert "pixel_parity_failed" in _failed(
        gate, base, cand, replace(render_evidence, pixel_parity=too_outlier)
    )


def test_adoption_gate_requires_lifecycle_preservation_and_encode_only() -> None:
    gate = _load_tool_module("hzloom_test_adoption_gate_full", "adoption_gate.py")
    base, cand, evidence = _passing_pair(gate)
    missing = _failed(gate, base, cand, replace(evidence, lifecycle=None))
    assert "missing_lifecycle_evidence" in missing
    no_failure = _failed_with_lifecycle(
        gate, base, cand, evidence, lambda lc: lc.pop("previous_mp4_preserved_on_failure")
    )
    assert "missing_lifecycle_preservation_evidence" in no_failure
    unpreserved = _failed_with_lifecycle(
        gate,
        base,
        cand,
        evidence,
        lambda lc: lc.__setitem__("previous_mp4_preserved_on_cancel", False),
    )
    assert "previous_mp4_not_preserved" in unpreserved
    encode_failed = _failed_with_lifecycle(
        gate,
        base,
        cand,
        evidence,
        lambda lc: lc["encode_only_stage"].__setitem__("status", "failed"),
    )
    assert "lifecycle_encode_only_failed" in encode_failed
    cancel_failed = _failed_with_lifecycle(
        gate,
        base,
        cand,
        evidence,
        lambda lc: lc["cancel_stage"].__setitem__("status", "failed"),
    )
    assert "lifecycle_cancel_failed" in cancel_failed
    rollback_bad = _failed_with_lifecycle(
        gate,
        base,
        cand,
        evidence,
        lambda lc: lc["rollback_resume_to_15"].__setitem__("png_compression", 5),
    )
    assert "lifecycle_rollback_compression_mismatch" in rollback_bad


def test_adoption_gate_rejects_lifecycle_frame_and_media_mismatches() -> None:
    gate = _load_tool_module("hzloom_test_adoption_gate_full", "adoption_gate.py")
    base, cand, evidence = _passing_pair(gate)
    skipped = _failed_with_lifecycle(
        gate,
        base,
        cand,
        evidence,
        lambda lc: lc["resume_stage"].__setitem__("skipped_frames", 40),
    )
    assert "lifecycle_resume_skipped_mismatch" in skipped
    frames = _failed_with_lifecycle(
        gate,
        base,
        cand,
        evidence,
        lambda lc: lc["resume_stage"].__setitem__("completed_frames", 179),
    )
    assert "lifecycle_frame_count_mismatch" in frames
    compression = _failed_with_lifecycle(
        gate,
        base,
        cand,
        evidence,
        lambda lc: lc["resume_stage"].__setitem__("png_compression", 15),
    )
    assert "lifecycle_compression_mismatch" in compression
    cancel_compression = _failed_with_lifecycle(
        gate,
        base,
        cand,
        evidence,
        lambda lc: lc["cancel_stage"].__setitem__("png_compression", 15),
    )
    assert "lifecycle_compression_mismatch" in cancel_compression
    media = _failed_with_lifecycle(
        gate,
        base,
        cand,
        evidence,
        lambda lc: lc["resume_stage"]["media_check"].__setitem__("audio_max_offset_ms", 2.5),
    )
    assert "lifecycle_media_out_of_tolerance" in media
    missing_media = _failed_with_lifecycle(
        gate,
        base,
        cand,
        evidence,
        lambda lc: lc["encode_only_stage"].pop("media_check"),
    )
    assert "missing_lifecycle_media_evidence" in missing_media


def test_adoption_gate_validates_conditions_frames_and_warmups() -> None:
    gate = _load_tool_module("hzloom_test_adoption_gate_full", "adoption_gate.py")
    base, cand, evidence = _passing_pair(gate)
    base_comp = _failed(gate, [replace(base[0], png_compression=5), *base[1:]], cand, evidence)
    assert "baseline_compression_not_15" in base_comp
    cand_comp = _failed(gate, base, [replace(cand[0], png_compression=10), *cand[1:]], evidence)
    assert "candidate_compression_inconsistent" in cand_comp
    condition = _failed(gate, base, [replace(cand[0], condition="png10"), *cand[1:]], evidence)
    assert "condition_mismatch" in condition
    frames = _failed(gate, base, [replace(cand[0], frames_rendered=119), *cand[1:]], evidence)
    assert "frame_count_mismatch" in frames
    no_warmup = _failed(gate, base, cand, replace(evidence, warmup_runs_by_condition=None))
    assert "missing_warmup_evidence" in no_warmup
    missing_condition = _failed(
        gate,
        base,
        cand,
        replace(evidence, warmup_runs_by_condition={"png15": 1}),
    )
    assert "insufficient_warmup_runs" in missing_condition


def test_adoption_gate_honors_audio_and_noise_threshold_overrides() -> None:
    gate = _load_tool_module("hzloom_test_adoption_gate_full", "adoption_gate.py")
    base, cand, evidence = _passing_pair(gate)
    thresholds = gate.AdoptionGateThresholds(max_audio_offset_ms=0.5, max_noise_spread_pct=0.5)
    cand_bad = [replace(cand[0], audio_max_offset_ms=1.0), *cand[1:]]
    decision = gate.evaluate_adoption_gate(base, cand_bad, thresholds=thresholds, evidence=evidence)
    assert "audio_sync_exceeds_tolerance" in decision.failed_gates
    assert "baseline_spread_exceeds_limit" in decision.failed_gates
    assert "candidate_spread_exceeds_limit" in decision.failed_gates


@pytest.mark.parametrize(
    "candidate_compression",
    [10, 5, 0],
)
def test_adoption_gate_adopts_each_lossless_candidate_with_valid_evidence(
    candidate_compression: int,
) -> None:
    gate = _load_tool_module("hzloom_test_adoption_gate_full", "adoption_gate.py")
    base, cand, evidence = _passing_pair(gate, candidate_compression)
    decision = gate.evaluate_adoption_gate(base, cand, evidence=evidence)
    assert decision.passed is True
    assert decision.verdict == "adopt"


def test_async_requires_exact_pixels_and_synchronized_media() -> None:
    gate = _load_tool_module("hzloom_test_async_gate", "adoption_gate.py")
    report = _load_tool_module("hzloom_test_async_report", "adoption_gate_report.py")
    base, cand, _ = _passing_pair(gate, 15)
    lifecycle = _valid_lifecycle(15)
    lifecycle.update(execution_mode="async_png", rollback_execution_mode="single_frame_write_still")
    media = {"media": {"av_sync_delta_sec": 0.12}}
    for stage in ("resume_stage", "encode_only_stage", "rollback_resume_to_15"):
        lifecycle[stage]["media_check"] = dict(
            media,
            audio_max_offset_ms=0.0,
            cancel_execution_mode="async_png",
            resume_execution_mode="single_frame_write_still"
            if stage == "rollback_resume_to_15"
            else "async_png",
        )

    runs = []
    for i, (a, b) in enumerate(zip(base, cand, strict=True)):
        b = replace(b, condition="async_png")
        for run in (b, a) if i % 2 else (a, b):
            runs.append({"metrics": run.to_dict(), "media_check": copy.deepcopy(media)})
    step: dict[str, Any] = {
        "candidate_execution_mode": "async_png",
        "candidate_png_compression": 15,
        "warmup_runs_by_condition": {"png15": 1, "async_png": 1},
        "runs": runs,
        "pixel_parity": _exact_parity(),
    }
    data = {"step_b_full_standard_export": step, "step_c_lifecycle_verification": lifecycle}
    assert report.evaluate_benchmark_data(data).passed
    runs[1]["media_check"]["media"]["av_sync_delta_sec"] = 0.121
    assert "av_sync_failed" in report.evaluate_benchmark_data(data).failed_gates
    step["pixel_parity"][0].update(exact_match=False, max_channel_diff_255=1)
    assert "pixel_parity_failed" in report.evaluate_benchmark_data(data).failed_gates


def test_async_recorded_qualification_and_raw_traces() -> None:
    import gzip

    report = _load_tool_module("hzloom_async_evidence", "adoption_gate_report.py")
    root = REPO_ROOT / "docs/research/measurements/async-png"
    data = json.loads((root / "results.json").read_text())
    decision = report.evaluate_benchmark_data(data)
    assert decision.to_dict() == data["decision"]
    assert decision.verdict == "retain_baseline"
    assert decision.failed_gates == [
        "baseline_spread_exceeds_limit",
        "candidate_spread_exceeds_limit",
    ]
    step = data["step_b_full_standard_export"]
    assert len(step["pixel_parity"]) == 18
    for record in [*step["warmups"].values(), *step["runs"]]:
        trace = json.loads(gzip.decompress((root / record["trace"]).read_bytes()))
        assert [row[0] for row in trace["frames_ns"]] == list(range(1, 1199))
        assert all(row[1:] == sorted(row[1:]) for row in trace["frames_ns"])
        assert trace["gpu_sec_pct"]
        assert record["resources"]["peak_rss_bytes"] > 0
        if record["execution_mode"] == "async_png":
            assert record["resources"]["peak_staging_bytes"] > 0
            assert any(
                a[5] > b[1]
                for a, b in zip(trace["frames_ns"], trace["frames_ns"][1:], strict=False)
            )


def test_monitor_counts_partial_png_separately_from_raw_staging(tmp_path: Path) -> None:
    monitor = _load_tool_module("hzloom_test_resources", "resources.py")
    (tmp_path / "frame_00001.part.png").write_bytes(b"abc")
    (tmp_path / "frame_00001.part.tga").write_bytes(b"012345")
    (tmp_path / "frame_00002.png").write_bytes(b"done")
    assert monitor.staging_bytes(tmp_path) == (6, 9)
    stats = monitor.gpu_statistics([[0, 0], [0.2, 3], [0.4, 5], [0.6, 80]])
    assert stats["gpu_max_idle_gap_seconds"] == 0.4
