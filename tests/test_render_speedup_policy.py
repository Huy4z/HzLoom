"""TDD tests for per-path render-speedup policy, #32 guardrails, and rollback compatibility."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from hzloom.project_models import RenderPresetId
from hzloom.render_speedup_policy import (
    BENCHMARK_DATA_PATH,
    BENCHMARK_REPORT_PATH,
    DEFAULT_RENDER_SPEEDUP_POLICY,
    LEGACY_EXECUTION_MODE,
    LEGACY_PNG_COMPRESSION,
    LEGACY_RENDER_SPEEDUP_POLICY,
    PathQualificationEvidence,
    RenderSpeedupPathId,
    RenderSpeedupPathRule,
    RenderSpeedupPolicy,
    classify_render_path,
    validate_qualification_evidence,
)
from hzloom.scene_source import SceneSource


def _passing_evidence(
    path_id: RenderSpeedupPathId = "workbench_1080p60",
) -> PathQualificationEvidence:
    return PathQualificationEvidence(
        path_id=path_id,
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
    cases: list[tuple[RenderPresetId, int, int, int, SceneSource, RenderSpeedupPathId, str]] = [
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
            preset=preset,
            width=width,
            height=height,
            fps=fps,
            scene_source=source,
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
    other_paths: tuple[RenderSpeedupPathId, ...] = ("workbench_4k", "custom_scene")
    for other_path in other_paths:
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
    kept_cases: list[tuple[RenderPresetId, int, int, SceneSource]] = [
        ("4k60", 3840, 2160, "workbench"),
        ("1080p60", 1920, 1080, "custom_scene"),
        ("2k60", 2560, 1440, "workbench"),
    ]
    for preset, w, h, src in kept_cases:
        kept = policy.resolve(
            preset=preset,
            width=w,
            height=h,
            fps=60,
            scene_source=src,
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


def test_policy_rejects_mismatched_rule_key_and_wrong_path_rules_never_spread() -> None:
    rule_1080 = RenderSpeedupPathRule(
        path_id="workbench_1080p60",
        status="verified_enabled",
        png_compression=10,
        rationale="verified 1080p60",
        qualification=_passing_evidence("workbench_1080p60"),
    )
    with pytest.raises(ValueError, match="key"):
        RenderSpeedupPolicy(rules={"workbench_4k": rule_1080})

    rules: dict[RenderSpeedupPathId, RenderSpeedupPathRule] = {"workbench_1080p60": rule_1080}
    policy = RenderSpeedupPolicy(rules=rules)
    assert policy.rule_for("workbench_4k").status == "unverified"
    # Even if the mapping is mutated after construction, a rule for another path cannot spread.
    rules["workbench_4k"] = rule_1080
    with pytest.raises(ValueError, match="mismatched path_id"):
        policy.resolve(preset="4k60", width=3840, height=2160, fps=60, scene_source="workbench")


def test_explicit_non_default_compression_is_blocked_on_unverified_and_rejected_paths() -> None:
    cases: list[tuple[RenderPresetId, int, int, int, SceneSource]] = [
        ("1080p60", 1920, 1080, 60, "workbench"),
        ("4k60", 3840, 2160, 60, "workbench"),
        ("1080p60", 1920, 1080, 60, "custom_scene"),
        ("1080p30", 1920, 1080, 30, "workbench"),
    ]
    for preset, width, height, fps, source in cases:
        resolved = DEFAULT_RENDER_SPEEDUP_POLICY.resolve(
            preset=preset,
            width=width,
            height=height,
            fps=fps,
            scene_source=source,
            explicit_png_compression=5,
        )
        assert resolved.png_compression == LEGACY_PNG_COMPRESSION == 15
        assert resolved.execution_mode == LEGACY_EXECUTION_MODE
        assert resolved.speedup_enabled is False
        assert resolved.source == "policy_blocked"


def test_explicit_rollback_to_legacy_is_allowed_and_verified_path_keeps_override() -> None:
    # Explicit rollback to 15 remains allowed on every path.
    rolled_back = DEFAULT_RENDER_SPEEDUP_POLICY.resolve(
        preset="4k60",
        width=3840,
        height=2160,
        fps=60,
        scene_source="workbench",
        explicit_png_compression=15,
    )
    assert (rolled_back.png_compression, rolled_back.speedup_enabled) == (15, False)
    assert rolled_back.source == "explicit_request"

    # A verified path may accept explicit non-default compression.
    verified_policy = RenderSpeedupPolicy(
        rules={
            "workbench_1080p60": RenderSpeedupPathRule(
                path_id="workbench_1080p60",
                status="verified_enabled",
                png_compression=10,
                rationale="verified",
                qualification=_passing_evidence("workbench_1080p60"),
            )
        }
    )
    explicit_verified = verified_policy.resolve(
        preset="1080p60",
        width=1920,
        height=1080,
        fps=60,
        scene_source="workbench",
        explicit_png_compression=5,
    )
    assert (explicit_verified.png_compression, explicit_verified.speedup_enabled) == (5, True)


def test_benchmark_only_policy_opt_in_allows_unverified_experiments() -> None:
    benchmark_policy = RenderSpeedupPolicy(allow_benchmark_overrides=True)
    benchmark = benchmark_policy.resolve(
        preset="4k60",
        width=3840,
        height=2160,
        fps=60,
        scene_source="workbench",
        explicit_png_compression=5,
    )
    assert (benchmark.png_compression, benchmark.speedup_enabled) == (5, True)
    assert benchmark.source == "explicit_request"


def _async_passing_evidence(
    path_id: RenderSpeedupPathId = "workbench_1080p60",
) -> PathQualificationEvidence:
    return replace(
        _passing_evidence(path_id),
        execution_mode="async_png",
        non_overlap_passed=True,
        cancel_passed=True,
        previous_mp4_preserved_passed=True,
        rollback_passed=True,
    )


def _async_verified_1080p60_policy(
    *, png_compression: int = LEGACY_PNG_COMPRESSION
) -> RenderSpeedupPolicy:
    return RenderSpeedupPolicy(
        rules={
            "workbench_1080p60": RenderSpeedupPathRule(
                path_id="workbench_1080p60",
                status="verified_enabled",
                png_compression=png_compression,
                execution_mode="async_png",
                rationale="Hypothetical verified async_png 1080p60 path",
                qualification=_async_passing_evidence("workbench_1080p60"),
            ),
        }
    )


def test_async_verified_rule_enables_async_png_only_on_qualified_path() -> None:
    policy = _async_verified_1080p60_policy()
    resolved = policy.resolve(
        preset="1080p60", width=1920, height=1080, fps=60, scene_source="workbench"
    )
    assert resolved.execution_mode == "async_png"
    assert resolved.png_compression == LEGACY_PNG_COMPRESSION
    assert resolved.speedup_enabled is True
    assert resolved.source == "verified_policy"

    paths: tuple[tuple[RenderPresetId, int, int, SceneSource], ...] = (
        ("4k60", 3840, 2160, "workbench"),
        ("1080p60", 1920, 1080, "custom_scene"),
        ("1080p30", 1920, 1080, "workbench"),
    )
    for preset, width, height, source in paths:
        kept = policy.resolve(
            preset=preset, width=width, height=height, fps=60, scene_source=source
        )
        assert kept.execution_mode == LEGACY_EXECUTION_MODE
        assert kept.png_compression == LEGACY_PNG_COMPRESSION
        assert kept.speedup_enabled is False
        assert kept.source == "legacy_default"


def test_async_evidence_is_bound_to_execution_mode_and_all_async_flags() -> None:
    async_ev = _async_passing_evidence("workbench_1080p60")
    assert validate_qualification_evidence(async_ev) == ()

    # Evidence recorded for the legacy loop cannot qualify an async_png rule.
    with pytest.raises(ValueError, match="execution_mode"):
        RenderSpeedupPathRule(
            path_id="workbench_1080p60",
            status="verified_enabled",
            execution_mode="async_png",
            rationale="legacy evidence must not enable async_png",
            qualification=_passing_evidence("workbench_1080p60"),
        )
    # Async evidence cannot qualify a legacy rule either.
    with pytest.raises(ValueError, match="execution_mode"):
        RenderSpeedupPathRule(
            path_id="workbench_1080p60",
            status="verified_enabled",
            png_compression=10,
            rationale="async evidence must not qualify legacy mode",
            qualification=async_ev,
        )

    async_failure_cases: list[tuple[dict[str, Any], str]] = [
        ({"non_overlap_passed": False}, "non_overlap_failed"),
        ({"non_overlap_passed": None}, "non_overlap_failed"),
        ({"cancel_passed": False}, "cancel_failed"),
        ({"previous_mp4_preserved_passed": False}, "previous_mp4_not_preserved"),
        ({"rollback_passed": False}, "rollback_failed"),
    ]
    for override, expected_code in async_failure_cases:
        ev = replace(async_ev, **override)
        failures = validate_qualification_evidence(ev)
        assert expected_code in failures
        with pytest.raises(ValueError, match=expected_code):
            RenderSpeedupPathRule(
                path_id="workbench_1080p60",
                status="verified_enabled",
                execution_mode="async_png",
                rationale="missing async evidence",
                qualification=ev,
            )


def test_unknown_and_batch_execution_modes_are_rejected_everywhere() -> None:
    with pytest.raises(ValueError, match="unknown"):
        RenderSpeedupPathRule(
            path_id="workbench_1080p60",
            status="verified_enabled",
            execution_mode="turbo_async",  # type: ignore[arg-type]
            rationale="unknown mode",
            qualification=_passing_evidence("workbench_1080p60"),
        )
    with pytest.raises(ValueError, match="batch"):
        RenderSpeedupPathRule(
            path_id="workbench_1080p60",
            status="verified_enabled",
            execution_mode="batch_animation",
            rationale="batch remains NO-GO",
            qualification=_passing_evidence("workbench_1080p60"),
        )
    with pytest.raises(ValueError, match="legacy"):
        RenderSpeedupPathRule(
            path_id="workbench_1080p60",
            status="unverified",
            execution_mode="async_png",
            rationale="unverified paths stay legacy",
        )
    with pytest.raises(ValueError, match="unknown"):
        RenderSpeedupPolicy(
            allow_benchmark_overrides=True,
            benchmark_execution_mode="turbo_async",  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError, match="batch"):
        RenderSpeedupPolicy(
            allow_benchmark_overrides=True, benchmark_execution_mode="batch_animation"
        )
    with pytest.raises(ValueError, match="allow_benchmark_overrides"):
        RenderSpeedupPolicy(benchmark_execution_mode="async_png")


def test_async_benchmark_only_and_explicit_rollback() -> None:
    policy = RenderSpeedupPolicy(
        allow_benchmark_overrides=True, benchmark_execution_mode="async_png"
    )
    assert (
        policy.resolve(
            preset="1080p60", width=1920, height=1080, fps=60, scene_source="workbench"
        ).execution_mode
        == "async_png"
    )
    for selected in (policy, _async_verified_1080p60_policy()):
        rollback = selected.resolve(
            preset="1080p60",
            width=1920,
            height=1080,
            fps=60,
            scene_source="workbench",
            explicit_png_compression=15,
        )
        assert rollback.execution_mode == LEGACY_EXECUTION_MODE
        assert not rollback.speedup_enabled


def test_async_qualification_does_not_unlock_rejected_compression_levels() -> None:
    resolved = _async_verified_1080p60_policy().resolve(
        preset="1080p60",
        width=1920,
        height=1080,
        fps=60,
        scene_source="workbench",
        explicit_png_compression=5,
    )
    assert (resolved.source, resolved.png_compression) == ("policy_blocked", 15)
    assert resolved.execution_mode == LEGACY_EXECUTION_MODE
