"""Per-path render-speedup policy and #32 / Spec #34 adoption guardrails.

Issue #49 benchmarked PNG compression levels (15/10/5/0) and Blender batch rendering
(`animation=True`) on the standard 1080p60 path and returned a NO-GO verdict:
- PNG 10/5/0 collapse to Blender zlib level 0 (uncompressed), pushing peak disk to 3.18x (> 1.50x).
- Batch `animation=True` saves only 1.88% (within noise) while breaking visual parity and
  atomic `.part.png` resume.

Therefore production defaults remain `png_compression = 15` and `single_frame_write_still`
across every path (`workbench_1080p60`, `workbench_4k`, `custom_scene`, `workbench_other`).
Any future change to a path default—including 4K or custom scenes—requires its own
warmup + 3-run paired benchmark evidence passing every #32 adoption gate.

Issue #20 adds the opt-in `async_png` execution mode. It may only be enabled through a
verified per-path rule whose evidence is bound to `async_png` and records non-overlapping
timings, cancellation, previous-MP4 preservation, and explicit rollback checks, or through
an isolated `allow_benchmark_overrides=True` policy with `benchmark_execution_mode`.
Unknown modes and enabling the rejected `batch_animation` mode are always rejected.

Public HTTP render requests without a verified rule always run with the legacy default; an
explicit non-default `png_compression` on an `unverified` or `rejected_no_go` path is
downgraded fail-closed (never reported as `speedup_enabled=True`). Only a policy explicitly
constructed with `allow_benchmark_overrides=True` for the isolated benchmark harness may opt
into non-default explicit compression on unverified paths; the public app never enables it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal

from hzloom.project_models import RenderPresetId
from hzloom.render_models import FullRenderRequest
from hzloom.scene_source import SceneSource
from hzloom.timeline_mapping import DEFAULT_PNG_COMPRESSION

RenderSpeedupPathId = Literal[
    "workbench_1080p60",
    "workbench_4k",
    "custom_scene",
    "workbench_other",
]
RenderExecutionMode = Literal["single_frame_write_still", "batch_animation", "async_png"]
PathPolicyStatus = Literal["verified_enabled", "rejected_no_go", "unverified"]
ResolutionSource = Literal[
    "explicit_request", "benchmark_override", "verified_policy", "legacy_default", "policy_blocked"
]

LEGACY_PNG_COMPRESSION: int = DEFAULT_PNG_COMPRESSION
LEGACY_EXECUTION_MODE: RenderExecutionMode = "single_frame_write_still"
BENCHMARK_REPORT_PATH = "docs/research/png-compression-benchmark.md"
BENCHMARK_DATA_PATH = "docs/research/measurements/png-compression-benchmark-data.json"

MIN_WARMUP_RUNS = 1
MIN_FORMAL_PAIRED_RUNS = 3
MIN_MEDIAN_REDUCTION_PCT = 10.0
MAX_PEAK_DISK_RATIO = 1.5

_FOUR_K_PRESETS = frozenset({"4k60", "4k30"})
_KNOWN_EXECUTION_MODES = frozenset({"single_frame_write_still", "batch_animation", "async_png"})


def _validate_execution_mode(value: object, *, label: str = "execution_mode") -> None:
    if not isinstance(value, str) or value not in _KNOWN_EXECUTION_MODES:
        raise ValueError(
            f"{label} has unknown value {value!r}; expected one of {sorted(_KNOWN_EXECUTION_MODES)}"
        )
    if value == "batch_animation":
        raise ValueError(
            f"{label}={value!r} is rejected: batch animation is NO-GO per Issue #49 and "
            f"must retain legacy execution_mode={LEGACY_EXECUTION_MODE!r}"
        )


@dataclass(frozen=True)
class PathQualificationEvidence:
    """Recorded #32 / Spec #34 benchmark evidence qualifying one render path for speedup."""

    path_id: RenderSpeedupPathId
    report_path: str
    warmup_runs: int
    paired_full_runs: int
    median_reduction_pct: float
    all_pairs_faster: bool
    exceeds_baseline_noise: bool
    peak_disk_ratio: float
    visual_parity_passed: bool
    av_sync_passed: bool
    resume_and_encode_only_passed: bool
    execution_mode: RenderExecutionMode = LEGACY_EXECUTION_MODE
    non_overlap_passed: bool | None = None
    cancel_passed: bool | None = None
    previous_mp4_preserved_passed: bool | None = None
    rollback_passed: bool | None = None


def validate_qualification_evidence(evidence: PathQualificationEvidence) -> tuple[str, ...]:
    """Return failed #32 / Spec #34 adoption gate codes (empty tuple means qualified)."""
    checks: list[tuple[bool, str]] = [
        (bool(evidence.report_path.strip()), "missing_report_path"),
        (evidence.warmup_runs >= MIN_WARMUP_RUNS, "insufficient_warmup_runs"),
        (evidence.paired_full_runs >= MIN_FORMAL_PAIRED_RUNS, "insufficient_paired_runs"),
        (
            evidence.median_reduction_pct >= MIN_MEDIAN_REDUCTION_PCT,
            "median_reduction_below_threshold",
        ),
        (evidence.all_pairs_faster, "inconsistent_pair_direction"),
        (evidence.exceeds_baseline_noise, "improvement_within_baseline_noise"),
        (0.0 < evidence.peak_disk_ratio <= MAX_PEAK_DISK_RATIO, "peak_disk_exceeds_limit"),
        (evidence.visual_parity_passed, "visual_parity_failed"),
        (evidence.av_sync_passed, "av_sync_failed"),
        (evidence.resume_and_encode_only_passed, "resume_or_encode_only_failed"),
    ]
    if evidence.execution_mode == "async_png":
        checks.extend(
            [
                (evidence.non_overlap_passed is True, "non_overlap_failed"),
                (evidence.cancel_passed is True, "cancel_failed"),
                (evidence.previous_mp4_preserved_passed is True, "previous_mp4_not_preserved"),
                (evidence.rollback_passed is True, "rollback_failed"),
            ]
        )
    return tuple(code for ok, code in checks if not ok)


def _validate_png_compression(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not (0 <= value <= 100):
        raise ValueError(f"png_compression must be an integer in 0..100, got {value!r}")
    return value


@dataclass(frozen=True)
class RenderSpeedupPathRule:
    """Fail-closed speedup rule for a single render path."""

    path_id: RenderSpeedupPathId
    status: PathPolicyStatus
    png_compression: int = LEGACY_PNG_COMPRESSION
    execution_mode: RenderExecutionMode = LEGACY_EXECUTION_MODE
    rationale: str = ""
    report_path: str = BENCHMARK_REPORT_PATH
    qualification: PathQualificationEvidence | None = None

    def __post_init__(self) -> None:
        _validate_execution_mode(self.execution_mode)
        _validate_png_compression(self.png_compression)
        is_non_legacy = (
            self.png_compression != LEGACY_PNG_COMPRESSION
            or self.execution_mode != LEGACY_EXECUTION_MODE
        )
        if self.execution_mode == "async_png" and self.png_compression != LEGACY_PNG_COMPRESSION:
            raise ValueError("async_png requires png_compression=15")
        if self.status == "verified_enabled":
            if self.qualification is None:
                raise ValueError(
                    f"Path {self.path_id!r} requires qualification evidence before enabling speedup"
                )
            if self.qualification.path_id != self.path_id:
                raise ValueError(
                    f"Qualification path_id {self.qualification.path_id!r} "
                    f"does not match rule path_id {self.path_id!r}"
                )
            if self.qualification.execution_mode != self.execution_mode:
                raise ValueError(
                    f"Qualification execution_mode {self.qualification.execution_mode!r} "
                    f"does not match rule execution_mode {self.execution_mode!r} for path "
                    f"{self.path_id!r}"
                )
            failures = validate_qualification_evidence(self.qualification)
            if failures:
                joined = ", ".join(failures)
                raise ValueError(f"Path {self.path_id!r} failed #32 qualification gates: {joined}")
            return
        if is_non_legacy:
            raise ValueError(
                f"Path {self.path_id!r} with status={self.status!r} must retain legacy defaults "
                f"(png_compression={LEGACY_PNG_COMPRESSION}, "
                f"execution_mode={LEGACY_EXECUTION_MODE!r})"
            )


@dataclass(frozen=True)
class ResolvedRenderSpeedup:
    """Resolved execution parameters and audit trail for a render request."""

    path_id: RenderSpeedupPathId
    png_compression: int
    execution_mode: RenderExecutionMode
    speedup_enabled: bool
    source: ResolutionSource
    policy_status: PathPolicyStatus
    rationale: str
    report_path: str


def classify_render_path(
    *,
    preset: RenderPresetId,
    width: int,
    height: int,
    fps: int,
    scene_source: SceneSource,
) -> RenderSpeedupPathId:
    """Classify a render job into an independently gated speedup path."""
    if scene_source == "custom_scene":
        return "custom_scene"
    if preset in _FOUR_K_PRESETS or width >= 3840 or height >= 2160:
        return "workbench_4k"
    if preset == "1080p60" and (width, height, fps) == (1920, 1080, 60):
        return "workbench_1080p60"
    return "workbench_other"


def _unverified_fallback_rule(path_id: RenderSpeedupPathId) -> RenderSpeedupPathRule:
    return RenderSpeedupPathRule(
        path_id=path_id,
        status="unverified",
        png_compression=LEGACY_PNG_COMPRESSION,
        execution_mode=LEGACY_EXECUTION_MODE,
        rationale=(
            f"路径 {path_id} 尚未通过 #32 预跑 + 3 组完整对照验收，继续保持旧默认值 "
            f"(png_compression={LEGACY_PNG_COMPRESSION}, {LEGACY_EXECUTION_MODE})"
        ),
        report_path=BENCHMARK_REPORT_PATH,
    )


@dataclass(frozen=True)
class RenderSpeedupPolicy:
    """Per-path render-speedup policy ensuring unverified paths always retain legacy defaults."""

    rules: Mapping[RenderSpeedupPathId, RenderSpeedupPathRule] = field(default_factory=dict)
    allow_benchmark_overrides: bool = False
    benchmark_execution_mode: RenderExecutionMode = LEGACY_EXECUTION_MODE

    def __post_init__(self) -> None:
        _validate_execution_mode(self.benchmark_execution_mode, label="benchmark_execution_mode")
        if (
            self.benchmark_execution_mode != LEGACY_EXECUTION_MODE
            and not self.allow_benchmark_overrides
        ):
            raise ValueError(
                "benchmark_execution_mode != "
                f"{LEGACY_EXECUTION_MODE!r} requires allow_benchmark_overrides=True"
            )
        for key, rule in self.rules.items():
            if key != rule.path_id:
                raise ValueError(
                    f"RenderSpeedupPolicy rule key {key!r} does not match rule path_id "
                    f"{rule.path_id!r}"
                )

    def rule_for(self, path_id: RenderSpeedupPathId) -> RenderSpeedupPathRule:
        rule = self.rules.get(path_id)
        if rule is None:
            return _unverified_fallback_rule(path_id)
        if rule.path_id != path_id:
            raise ValueError(
                f"RenderSpeedupPolicy rule for {path_id!r} has mismatched path_id {rule.path_id!r}"
            )
        return rule

    def _resolve_explicit(
        self, path_id: RenderSpeedupPathId, rule: RenderSpeedupPathRule, level: int
    ) -> ResolvedRenderSpeedup:
        compression_verified = (
            rule.status == "verified_enabled" and rule.execution_mode == LEGACY_EXECUTION_MODE
        )
        if level != LEGACY_PNG_COMPRESSION and not (
            compression_verified or self.allow_benchmark_overrides
        ):
            return ResolvedRenderSpeedup(
                path_id=path_id,
                png_compression=LEGACY_PNG_COMPRESSION,
                execution_mode=LEGACY_EXECUTION_MODE,
                speedup_enabled=False,
                source="policy_blocked",
                policy_status=rule.status,
                rationale=(
                    f"显式请求 png_compression={level} 被路径策略拒绝："
                    f"路径 {path_id} 状态为 {rule.status}，已回退旧默认值 "
                    f"png_compression={LEGACY_PNG_COMPRESSION}"
                ),
                report_path=rule.report_path,
            )
        override_note = "（基准测试显式覆盖）" if rule.status != "verified_enabled" else ""
        return ResolvedRenderSpeedup(
            path_id=path_id,
            png_compression=level,
            execution_mode=LEGACY_EXECUTION_MODE,
            speedup_enabled=level != LEGACY_PNG_COMPRESSION,
            source="explicit_request",
            policy_status=rule.status,
            rationale=f"调用方显式指定 png_compression={level}{override_note}",
            report_path=rule.report_path,
        )

    def resolve(
        self,
        *,
        preset: RenderPresetId,
        width: int,
        height: int,
        fps: int,
        scene_source: SceneSource,
        explicit_png_compression: int | None = None,
    ) -> ResolvedRenderSpeedup:
        """Resolve effective PNG compression and render loop mode for one render path."""
        path_id = classify_render_path(
            preset=preset,
            width=width,
            height=height,
            fps=fps,
            scene_source=scene_source,
        )
        rule = self.rule_for(path_id)
        if explicit_png_compression is not None:
            level = _validate_png_compression(explicit_png_compression)
            return self._resolve_explicit(path_id, rule, level)
        if self.benchmark_execution_mode == "async_png":
            return ResolvedRenderSpeedup(
                path_id=path_id,
                png_compression=LEGACY_PNG_COMPRESSION,
                execution_mode="async_png",
                speedup_enabled=True,
                source="benchmark_override",
                policy_status=rule.status,
                rationale="基准测试显式覆盖 async_png",
                report_path=rule.report_path,
            )
        if rule.status == "verified_enabled":
            return ResolvedRenderSpeedup(
                path_id=path_id,
                png_compression=rule.png_compression,
                execution_mode=rule.execution_mode,
                speedup_enabled=(
                    rule.png_compression != LEGACY_PNG_COMPRESSION
                    or rule.execution_mode != LEGACY_EXECUTION_MODE
                ),
                source="verified_policy",
                policy_status=rule.status,
                rationale=rule.rationale,
                report_path=rule.report_path,
            )
        return ResolvedRenderSpeedup(
            path_id=path_id,
            png_compression=LEGACY_PNG_COMPRESSION,
            execution_mode=LEGACY_EXECUTION_MODE,
            speedup_enabled=False,
            source="legacy_default",
            policy_status=rule.status,
            rationale=rule.rationale,
            report_path=rule.report_path,
        )

    def resolve_for_request(
        self,
        request: FullRenderRequest,
        *,
        width: int,
        height: int,
        fps: int,
        scene_source: SceneSource,
    ) -> ResolvedRenderSpeedup:
        """Resolve effective render speedup settings for a FullRenderRequest."""
        explicit = (
            request.png_compression if "png_compression" in request.model_fields_set else None
        )
        return self.resolve(
            preset=request.preset,
            width=width,
            height=height,
            fps=fps,
            scene_source=scene_source,
            explicit_png_compression=explicit,
        )


DEFAULT_RENDER_SPEEDUP_POLICY = RenderSpeedupPolicy(
    rules={
        "workbench_1080p60": RenderSpeedupPathRule(
            path_id="workbench_1080p60",
            status="rejected_no_go",
            png_compression=LEGACY_PNG_COMPRESSION,
            execution_mode=LEGACY_EXECUTION_MODE,
            rationale=(
                "Issue #49 RTX 4060 实测结论为 NO-GO：Blender 5.1.2 中 PNG 10/5/0 均坍缩为 "
                "zlib level 0（无压缩），峰值磁盘增至 3.18x（超出 <=1.50x 门槛）；"
                "批次 animation=True 仅快 1.88%（低于噪声）且破坏画面一致性与原子续渲。"
                "Issue #20 异步 PNG 中位耗时降低 24.95%，但两组极差占中位数的比例"
                "（19.40% 与 15.02%）均超过 10% 上限，详见 docs/research/async-png.md。"
                "继续维持 png_compression=15 与逐帧 write_still=True。"
            ),
            report_path=BENCHMARK_REPORT_PATH,
        ),
        "workbench_4k": RenderSpeedupPathRule(
            path_id="workbench_4k",
            status="unverified",
            png_compression=LEGACY_PNG_COMPRESSION,
            execution_mode=LEGACY_EXECUTION_MODE,
            rationale=(
                "4K 路径尚未满足变更默认值的准入要求：须独立完成至少 1 次预跑与 3 组正式对照，"
                "并逐条通过时间（>=10% 且方向一致超出波动）、峰值磁盘（<=1.5x）、画质、"
                "音画同步及取消续渲/只编码校验后方可切换。"
            ),
            report_path=BENCHMARK_REPORT_PATH,
        ),
        "custom_scene": RenderSpeedupPathRule(
            path_id="custom_scene",
            status="unverified",
            png_compression=LEGACY_PNG_COMPRESSION,
            execution_mode=LEGACY_EXECUTION_MODE,
            rationale=(
                "手改 Blender 场景路径尚未满足变更默认值的准入要求：须独立完成至少 1 次预跑与 "
                "3 组正式对照，并逐条通过时间、峰值磁盘（<=1.5x）、画质、音画同步及恢复校验"
                "后方可切换。"
            ),
            report_path=BENCHMARK_REPORT_PATH,
        ),
        "workbench_other": RenderSpeedupPathRule(
            path_id="workbench_other",
            status="unverified",
            png_compression=LEGACY_PNG_COMPRESSION,
            execution_mode=LEGACY_EXECUTION_MODE,
            rationale=(
                "未单独完成 #32 对照验收的档位或自定义分辨率路径维持旧默认值 "
                "(png_compression=15, single_frame_write_still)。"
            ),
            report_path=BENCHMARK_REPORT_PATH,
        ),
    }
)

LEGACY_RENDER_SPEEDUP_POLICY = RenderSpeedupPolicy(rules={})
