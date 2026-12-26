"""TDD tests for per-path render-speedup policy, #32 guardrails, and rollback compatibility."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from hzloom.render_speedup_policy import (
    BENCHMARK_DATA_PATH,
    BENCHMARK_REPORT_PATH,
    DEFAULT_RENDER_SPEEDUP_POLICY,
    LEGACY_EXECUTION_MODE,
    LEGACY_PNG_COMPRESSION,
    LEGACY_RENDER_SPEEDUP_POLICY,
    PathQualificationEvidence,
    RenderSpeedupPathRule,
    RenderSpeedupPolicy,
    classify_render_path,
    validate_qualification_evidence,
)


def _passing_evidence(
    path_id: str = "workbench_1080p60",
) -> PathQualificationEvidence:
    return PathQualificationEvidence(
        path_id=path_id,  # type: ignore[arg-type]
        report_path=BENCHMARK_REPORT_PATH,
        warmup_runs=1,
        paired_full_runs=3,
        median_reduction_pct=12.5,
        all_pairs_faster=True,
        exceeds_baseline_noise=True,
        peak_disk_ratio=1.35,
        visual_parity_passed=True,
        av_sync_passed=True,
        resume_and_encode_only_passed=True,
    )


def test_default_policy_retains_legacy_defaults_across_all_paths_with_no_go_rationale() -> None:
    cases = [
        ("1080p60", 1920, 1080, 60, "workbench", "workbench_1080p60", "rejected_no_go"),
        ("4k60", 3840, 2160, 60, "workbench", "workbench_4k", "unverified"),
        ("4k30", 3840, 2160, 30, "workbench", "workbench_4k", "unverified"),
        ("1080p60", 1920, 1080, 60, "custom_scene", "custom_scene", "unverified"),
        ("4k60", 3840, 2160, 60, "custom_scene", "custom_scene", "unverified"),
        ("1080p30", 1920, 1080, 30, "workbench", "workbench_other", "unverified"),
        ("2k60", 2560, 1440, 60, "workbench", "workbench_other", "unverified"),
    ]
    for preset, width, height, fps, source, expected_path, expected_status in cases:
        resolved = DEFAULT_RENDER_SPEEDUP_POLICY.resolve(
            preset=preset,  # type: ignore[arg-type]
            width=width,
            height=height,
            fps=fps,
            scene_source=source,  # type: ignore[arg-type]
        )
        assert resolved.path_id == expected_path
        assert resolved.png_compression == LEGACY_PNG_COMPRESSION == 15
        assert resolved.execution_mode == LEGACY_EXECUTION_MODE == "single_frame_write_still"
        assert resolved.speedup_enabled is False
        assert resolved.source == "legacy_default"
        assert resolved.policy_status == expected_status
        assert resolved.report_path == BENCHMARK_REPORT_PATH
        assert resolved.rationale.strip() != ""


def test_classify_render_path_isolates_custom_scene_and_4k_dimensions() -> None:
    assert (
        classify_render_path(
            preset="1080p60", width=1920, height=1080, fps=60, scene_source="workbench"
        )
        == "workbench_1080p60"
    )
    # Explicit 4K dimensions on a non-4k preset still classify as workbench_4k.
    assert (
        classify_render_path(
            preset="1080p60", width=3840, height=2160, fps=60, scene_source="workbench"
        )
        == "workbench_4k"
    )
    # Any custom scene classifies as custom_scene regardless of preset.
    assert (
        classify_render_path(
            preset="1080p60", width=1920, height=1080, fps=60, scene_source="custom_scene"
        )
        == "custom_scene"
    )
    # Custom dimensions on 1080p60 preset do not inherit verified 1080p60 qualification.
    assert (
        classify_render_path(
            preset="1080p60", width=1280, height=720, fps=60, scene_source="workbench"
        )
        == "workbench_other"
    )


def test_qualification_guardrail_rejects_missing_or_failed_criteria() -> None:
    base = _passing_evidence("workbench_4k")
    assert validate_qualification_evidence(base) == ()

    failure_cases: list[tuple[dict[str, Any], str]] = [
        ({"report_path": ""}, "missing_report_path"),
        ({"warmup_runs": 0}, "insufficient_warmup_runs"),
        ({"paired_full_runs": 2}, "insufficient_paired_runs"),
        ({"median_reduction_pct": 9.99}, "median_reduction_below_threshold"),
        ({"all_pairs_faster": False}, "inconsistent_pair_direction"),
        ({"exceeds_baseline_noise": False}, "improvement_within_baseline_noise"),
        ({"peak_disk_ratio": 1.51}, "peak_disk_exceeds_limit"),
        ({"visual_parity_passed": False}, "visual_parity_failed"),
        ({"av_sync_passed": False}, "av_sync_failed"),
        ({"resume_and_encode_only_passed": False}, "resume_or_encode_only_failed"),
    ]
    for override, expected_code in failure_cases:
        ev = replace(base, **override)
        failures = validate_qualification_evidence(ev)
        assert expected_code in failures
        with pytest.raises(ValueError, match=expected_code):
            RenderSpeedupPathRule(
                path_id="workbench_4k",
                status="verified_enabled",
                png_compression=10,
                rationale="unqualified attempt",
                qualification=ev,
            )


def test_path_rule_rejects_cross_path_evidence_and_non_legacy_unverified_defaults() -> None:
    # Cannot reuse 1080p60 qualification evidence to flip 4K or custom_scene defaults.
    ev_1080 = _passing_evidence("workbench_1080p60")
    for other_path in ("workbench_4k", "custom_scene"):
        with pytest.raises(ValueError, match="path_id"):
            RenderSpeedupPathRule(
                path_id=other_path,
                status="verified_enabled",
                png_compression=10,
                rationale="invalid cross-path reuse",
                qualification=ev_1080,
            )

    # Unverified or NO-GO rules cannot silently change png_compression or execution_mode.
    with pytest.raises(ValueError, match="legacy"):
        RenderSpeedupPathRule(
            path_id="workbench_1080p60",
            status="rejected_no_go",
            png_compression=5,
            rationale="must stay legacy",
        )
    with pytest.raises(ValueError, match="legacy"):
        RenderSpeedupPathRule(
            path_id="custom_scene",
            status="unverified",
            execution_mode="batch_animation",
            rationale="must stay legacy",
        )


def test_verified_1080p60_policy_enables_only_verified_path_and_keeps_4k_custom_legacy() -> None:
    policy = RenderSpeedupPolicy(
        rules={
            "workbench_1080p60": RenderSpeedupPathRule(
                path_id="workbench_1080p60",
                status="verified_enabled",
                png_compression=10,
                rationale="Hypothetical verified 1080p60 speedup",
                qualification=_passing_evidence("workbench_1080p60"),
            ),
        }
    )

    enabled = policy.resolve(
        preset="1080p60", width=1920, height=1080, fps=60, scene_source="workbench"
    )
    assert enabled.png_compression == 10
    assert enabled.speedup_enabled is True
    assert enabled.source == "verified_policy"

    # Unverified 4K and custom_scene deterministically stay on legacy defaults.
    for preset, w, h, src in [
        ("4k60", 3840, 2160, "workbench"),
        ("1080p60", 1920, 1080, "custom_scene"),
        ("2k60", 2560, 1440, "workbench"),
    ]:
        kept = policy.resolve(
            preset=preset,  # type: ignore[arg-type]
            width=w,
            height=h,
            fps=60,
            scene_source=src,  # type: ignore[arg-type]
        )
        assert kept.png_compression == 15
        assert kept.execution_mode == "single_frame_write_still"
        assert kept.speedup_enabled is False
        assert kept.source == "legacy_default"

    # Explicit rollback to png_compression=15 overrides even a verified path.
    rolled_back = policy.resolve(
        preset="1080p60",
        width=1920,
        height=1080,
        fps=60,
        scene_source="workbench",
        explicit_png_compression=15,
    )
    assert rolled_back.png_compression == 15
    assert rolled_back.speedup_enabled is False
    assert rolled_back.source == "explicit_request"

    # Legacy rollback policy always yields 15 across every path.
    legacy = LEGACY_RENDER_SPEEDUP_POLICY.resolve(
        preset="1080p60", width=1920, height=1080, fps=60, scene_source="workbench"
    )
    assert legacy.png_compression == 15
    assert legacy.speedup_enabled is False


def test_issue_49_recorded_benchmark_measurements_are_rejected_by_guardrail() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    report_file = repo_root / BENCHMARK_REPORT_PATH
    data_file = repo_root / BENCHMARK_DATA_PATH
    assert report_file.is_file()
    assert data_file.is_file()

    payload = json.loads(data_file.read_text(encoding="utf-8"))
    rec = payload["recommendation_for_ticket_50"]
    assert rec["verdict"] == "retain_baseline"
    assert rec["production_default_png_compression"] == 15
    assert rec["production_render_loop"] == "single_frame_write_still"

    full_gate = payload["step_b_full_standard_export"]["decision"]
    png5_ev = PathQualificationEvidence(
        path_id="workbench_1080p60",
        report_path=BENCHMARK_REPORT_PATH,
        warmup_runs=1,
        paired_full_runs=full_gate["paired_run_count"],
        median_reduction_pct=full_gate["median_reduction_pct"],
        all_pairs_faster=full_gate["all_pairs_faster"],
        exceeds_baseline_noise=full_gate["exceeds_baseline_noise"],
        peak_disk_ratio=full_gate["peak_disk_ratio"],
        visual_parity_passed=True,
        av_sync_passed=True,
        resume_and_encode_only_passed=True,
    )
    assert validate_qualification_evidence(png5_ev) == ("peak_disk_exceeds_limit",)

    batch = payload["step_d_batch_rendering_diagnostic"]
    batch_parity_ok = all(item["passed_spec34"] for item in batch["visual_parity"])
    assert batch_parity_ok is False
    batch_ev = PathQualificationEvidence(
        path_id="workbench_1080p60",
        report_path=BENCHMARK_REPORT_PATH,
        warmup_runs=1,
        paired_full_runs=3,
        median_reduction_pct=1.88,
        all_pairs_faster=False,
        exceeds_baseline_noise=False,
        peak_disk_ratio=1.0,
        visual_parity_passed=batch_parity_ok,
        av_sync_passed=True,
        resume_and_encode_only_passed=False,
    )
    batch_failures = validate_qualification_evidence(batch_ev)
    assert "median_reduction_below_threshold" in batch_failures
    assert "inconsistent_pair_direction" in batch_failures
    assert "visual_parity_failed" in batch_failures
    assert "resume_or_encode_only_failed" in batch_failures
