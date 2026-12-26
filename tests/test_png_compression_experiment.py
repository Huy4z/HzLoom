"""Unit tests for configurable PNG compression plumbing and #32 adoption gate evaluation."""

from __future__ import annotations

import ast
import importlib.util
import io
import math
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType

import numpy as np
import pytest
import soundfile as sf
from PIL import Image
from pydantic import ValidationError

from hzloom.models import PreviewRenderConfig
from hzloom.project_models import CreateProjectRequest, RenderState
from hzloom.project_service import ProjectService, UploadedPayload
from hzloom.project_store import FilesystemProjectStore
from hzloom.render_manifest import (
    RenderEnvironmentSignature,
    RenderJobManifest,
    build_render_input_signature,
    compute_manifest_fingerprint,
    load_render_manifest,
)
from hzloom.render_models import FullRenderRequest
from hzloom.render_service import RenderService, is_valid_png_frame
from hzloom.render_speedup_policy import RenderSpeedupPolicy
from hzloom.timeline_mapping import DEFAULT_PNG_COMPRESSION, resolve_png_compression
from hzloom.visual_components import VisualComponents


def _synth_wav_bytes(duration_sec: float = 2.0, sr: int = 44100) -> bytes:
    n_samples = int(sr * duration_sec)
    t = np.arange(n_samples, dtype=np.float64) / sr
    sig = 0.25 * np.sin(2.0 * math.pi * 220.0 * t)
    stereo = np.stack([sig, sig], axis=-1).astype(np.float32)
    buf = io.BytesIO()
    sf.write(buf, stereo, sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


def _write_png(path: Path, size: tuple[int, int] = (320, 180), compress_level: int = 6) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, color=(40, 110, 200))
    img.save(path, format="PNG", compress_level=compress_level)


class _RecordingRenderRunner:
    """Deterministic FullRenderRunner double capturing execution_context png_compression."""

    def __init__(self, *, cancel_after_frame: int | None = None) -> None:
        self.seen_compressions: list[int] = []
        self.rendered_indices: list[int] = []
        self.encode_calls: int = 0
        self._active_compression = DEFAULT_PNG_COMPRESSION
        self._cancel_after_frame = cancel_after_frame

    @contextmanager
    def execution_context(
        self,
        *,
        stall_timeout_sec: float = 180.0,
        terminate_grace_sec: float = 10.0,
        on_process_started: Callable[[int], Callable[[], None] | None] | None = None,
        on_encode_progress: Callable[[int, float], None] | None = None,
        png_compression: int = DEFAULT_PNG_COMPRESSION,
    ) -> Iterator[None]:
        del stall_timeout_sec, terminate_grace_sec, on_process_started, on_encode_progress
        prev = self._active_compression
        self._active_compression = png_compression
        try:
            yield
        finally:
            self._active_compression = prev

    def render_frames(
        self,
        *,
        project_id: str,
        template_id: str,
        components: VisualComponents,
        audio_path: Path,
        audio_features_path: Path,
        cover_path: Path | None,
        background_path: Path | None,
        frames_dir: Path,
        width: int,
        height: int,
        fps: int,
        duration_sec: float,
        resume: bool,
        cancel_event: threading.Event,
        on_progress: Callable[[int, int, int], None],
        custom_scene_blend: Path | None = None,
    ) -> tuple[int, int]:
        del project_id, template_id, components, audio_path, audio_features_path
        del cover_path, background_path, custom_scene_blend
        self.seen_compressions.append(self._active_compression)
        total = max(1, int(round(duration_sec * fps)))
        skipped = 0
        completed = 0
        for idx in range(1, total + 1):
            if cancel_event.is_set():
                raise InterruptedError("cancelled")
            frame_path = frames_dir / f"frame_{idx:05d}.png"
            if resume and is_valid_png_frame(frame_path, expected_size=(width, height)):
                skipped += 1
                completed += 1
                on_progress(completed, total, skipped)
                continue
            _write_png(frame_path, size=(width, height))
            self.rendered_indices.append(idx)
            completed += 1
            on_progress(completed, total, skipped)
            if self._cancel_after_frame is not None and idx >= self._cancel_after_frame:
                cancel_event.set()
                raise InterruptedError("cancelled after target frame")
        return completed, skipped

    def encode_mp4(
        self,
        *,
        frames_dir: Path,
        audio_path: Path,
        output_mp4: Path,
        fps: int,
        duration_sec: float,
        cancel_event: threading.Event,
    ) -> None:
        del frames_dir, audio_path, fps, duration_sec, cancel_event
        self.encode_calls += 1
        output_mp4.parent.mkdir(parents=True, exist_ok=True)
        output_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 128)


def _wait_terminal(
    service: RenderService, project_id: str, timeout_sec: float = 5.0
) -> RenderState:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        state = service.get_render_status(project_id).render_state
        if state.status in {"completed", "cancelled", "failed"}:
            return state
        time.sleep(0.01)
    raise AssertionError("Render did not reach terminal state in time")


def _create_analyzed_project(tmp_path: Path) -> tuple[FilesystemProjectStore, str]:
    store = FilesystemProjectStore(tmp_path / "projects")
    proj_svc = ProjectService(store=store)
    project = proj_svc.create_project(
        CreateProjectRequest(name="PNG Test", template_id="cyber-hud")
    )
    proj_svc.upload_assets(
        project.project_id,
        audio=UploadedPayload(filename="tone.wav", data=_synth_wav_bytes()),
        auto_analyze=True,
    )
    return store, project.project_id


def test_png_compression_defaults_and_validation() -> None:
    assert DEFAULT_PNG_COMPRESSION == 15
    assert resolve_png_compression({}) == 15
    assert resolve_png_compression({"png_compression": 5}) == 5
    assert resolve_png_compression({"png_compression": 0}) == 0
    assert resolve_png_compression({"png_compression": 100}) == 100
    for bad in (-1, 101, True, "bad"):
        with pytest.raises(ValueError):
            resolve_png_compression({"png_compression": bad})

    assert PreviewRenderConfig().png_compression == 15
    assert PreviewRenderConfig(png_compression=5).png_compression == 5
    assert FullRenderRequest().png_compression == 15
    assert FullRenderRequest(png_compression=10).png_compression == 10
    assert RenderState().png_compression == 15
    with pytest.raises(ValidationError):
        FullRenderRequest(png_compression=101)
    with pytest.raises(ValidationError):
        PreviewRenderConfig(png_compression=-1)


def test_render_service_records_png_compression_and_preserves_resume_across_levels(
    tmp_path: Path,
) -> None:
    store, project_id = _create_analyzed_project(tmp_path)
    runner = _RecordingRenderRunner(cancel_after_frame=4)
    service = RenderService(
        store=store,
        runner=runner,
        speedup_policy=RenderSpeedupPolicy(allow_benchmark_overrides=True),
    )

    service.start_render(
        project_id,
        FullRenderRequest(
            preset="1080p30", width=320, height=180, fps=15, resume=False, png_compression=5
        ),
    )
    cancelled = _wait_terminal(service, project_id)
    assert cancelled.status == "cancelled"
    assert cancelled.png_compression == 5
    assert runner.seen_compressions == [5]
    assert cancelled.frames_dir_relpath is not None
    frames_dir = store.resolve_asset_path(project_id, cancelled.frames_dir_relpath)
    manifest = load_render_manifest(frames_dir)
    assert manifest is not None
    assert manifest.png_compression == 5
    assert manifest.png_compression_levels == [5]

    # Resume with default compression (15): fingerprint matches so only missing frames render.
    runner._cancel_after_frame = None
    runner.rendered_indices.clear()
    service.start_render(
        project_id,
        FullRenderRequest(preset="1080p30", width=320, height=180, fps=15, resume=True),
    )
    completed = _wait_terminal(service, project_id)
    assert completed.status == "completed"
    assert completed.png_compression == 15
    assert runner.seen_compressions == [5, 15]
    assert completed.skipped_frames == 4
    assert all(idx > 4 for idx in runner.rendered_indices)
    resumed_manifest = load_render_manifest(frames_dir)
    assert resumed_manifest is not None
    assert resumed_manifest.png_compression is None
    assert resumed_manifest.png_compression_levels == [5, 15]

    # Strict encode-only succeeds on the complete frame sequence.
    service.start_render(
        project_id,
        FullRenderRequest(
            preset="1080p30", width=320, height=180, fps=15, encode_only=True, png_compression=5
        ),
    )
    encoded = _wait_terminal(service, project_id)
    assert encoded.status == "completed"
    assert runner.encode_calls == 2
    encode_manifest = load_render_manifest(frames_dir)
    assert encode_manifest is not None
    assert encode_manifest.png_compression_levels == [5, 15]


def test_manifest_fingerprint_is_invariant_to_lossless_png_compression(tmp_path: Path) -> None:
    store, project_id = _create_analyzed_project(tmp_path)
    project = store.get(project_id)
    assert project.assets.audio_relpath is not None
    assert project.audio_features_relpath is not None
    audio_path = store.resolve_asset_path(project_id, project.assets.audio_relpath)
    features_path = store.resolve_asset_path(project_id, project.audio_features_relpath)
    sig = build_render_input_signature(
        preset="1080p60",
        width=1920,
        height=1080,
        fps=60,
        duration_sec=0.5,
        total_frames=30,
        project=project,
        audio_path=audio_path,
        features_path=features_path,
        cover_path=None,
        background_path=None,
        custom_scene_blend=None,
        render_env=RenderEnvironmentSignature(),
    )
    m15 = RenderJobManifest(
        job_id="job-15",
        project_id=project_id,
        frames_dir_relpath="render/frames_1080p60__job-15",
        render_fingerprint=compute_manifest_fingerprint(sig),
        inputs=sig,
        png_compression=15,
    )
    m5 = RenderJobManifest(
        job_id="job-5",
        project_id=project_id,
        frames_dir_relpath="render/frames_1080p60__job-5",
        render_fingerprint=compute_manifest_fingerprint(sig),
        inputs=sig,
        png_compression=5,
    )
    assert m15.render_fingerprint == m5.render_fingerprint
    assert (m15.png_compression, m5.png_compression) == (15, 5)


def _load_tool_module(name: str, filename: str) -> ModuleType:
    tool_path = Path(__file__).resolve().parents[1] / "tools" / "export_benchmark" / filename
    spec = importlib.util.spec_from_file_location(name, tool_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _make_run_metrics(
    mod: ModuleType,
    *,
    condition: str,
    pair_index: int,
    total_sec: float,
    peak_bytes: int,
    ffmpeg_sec: float = 5.5,
    png_compression: int = 15,
    mp4_valid: bool | None = True,
    audio_max_offset_ms: float | None = 0.0,
) -> object:
    return mod.ExportRunMetrics(
        run_name=f"{condition}-p{pair_index}",
        condition=condition,
        png_compression=png_compression,
        pair_index=pair_index,
        total_sec=total_sec,
        blender_sec=total_sec - ffmpeg_sec - 8.0,
        ffmpeg_sec=ffmpeg_sec,
        verify_sec=6.0,
        png_bytes=peak_bytes - 10_000_000,
        peak_frames_and_temp_bytes=peak_bytes,
        frames_rendered=1198,
        audio_max_offset_ms=audio_max_offset_ms,
        mp4_valid=mp4_valid,
    )


def _make_run_set(
    mod: ModuleType,
    *,
    condition: str,
    totals: tuple[float, ...],
    png_compression: int,
    peak_bytes: int = 1_000,
) -> list[object]:
    return [
        _make_run_metrics(
            mod,
            condition=condition,
            pair_index=index,
            total_sec=total,
            peak_bytes=peak_bytes,
            png_compression=png_compression,
        )
        for index, total in enumerate(totals, start=1)
    ]


def _valid_lifecycle_evidence(candidate_compression: int = 5) -> dict[str, object]:
    media = {"audio_max_offset_ms": 0.0}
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


def _passing_evidence(mod: ModuleType, candidate_compression: int = 5) -> object:
    parity = [
        mod.PixelParityResult(
            frame_index=index,
            exact_match=True,
            mean_channel_diff_255=0.0,
            max_channel_diff_255=0.0,
            outlier_pixel_ratio=0.0,
        )
        for index in (1, 61, 300)
    ]
    return mod.AdoptionEvidence(
        warmup_runs_by_condition={"png15": 1, f"png{candidate_compression}": 1},
        pixel_parity=parity,
        visual_mode="lossless_png",
        lifecycle=_valid_lifecycle_evidence(candidate_compression),
    )


def test_adoption_gate_passes_when_all_criteria_met() -> None:
    gate = _load_tool_module("hzloom_test_adoption_gate", "adoption_gate.py")
    base = [
        _make_run_metrics(
            gate, condition="png15", pair_index=i, total_sec=t, peak_bytes=2_300_000_000
        )
        for i, t in enumerate((538.0, 540.0, 542.0), start=1)
    ]
    cand = [
        _make_run_metrics(
            gate,
            condition="png5",
            pair_index=i,
            total_sec=t,
            peak_bytes=2_900_000_000,
            png_compression=5,
        )
        for i, t in enumerate((474.0, 476.0, 478.0), start=1)
    ]
    decision = gate.evaluate_adoption_gate(base, cand, evidence=_passing_evidence(gate))
    assert decision.passed is True
    assert decision.verdict == "adopt"
    assert decision.failed_gates == []
    assert decision.median_reduction_pct == pytest.approx((540.0 - 476.0) / 540.0 * 100.0, abs=1e-3)
    assert decision.peak_disk_ratio == pytest.approx(2_900_000_000 / 2_300_000_000, abs=1e-3)


def test_adoption_gate_rejects_slow_and_bloated_candidates() -> None:
    gate = _load_tool_module("hzloom_test_adoption_gate", "adoption_gate.py")
    base = _make_run_set(gate, condition="png15", totals=(100.0, 100.5, 101.0), png_compression=15)

    # 1) <10% median reduction
    slow_cand = _make_run_set(
        gate,
        condition="png10",
        totals=(91.0, 91.2, 91.5),
        png_compression=10,
        peak_bytes=1_100,
    )
    slow_result = gate.evaluate_adoption_gate(
        base, slow_cand, evidence=_passing_evidence(gate, candidate_compression=10)
    )
    assert "median_reduction_below_threshold" in slow_result.failed_gates

    # 2) Peak disk > 1.5x (like png=0 at 3.15x)
    bloated_cand = _make_run_set(
        gate,
        condition="png0",
        totals=(82.0, 82.5, 83.0),
        png_compression=0,
        peak_bytes=3_150,
    )
    bloated_result = gate.evaluate_adoption_gate(
        base, bloated_cand, evidence=_passing_evidence(gate, candidate_compression=0)
    )
    assert "peak_disk_exceeds_limit" in bloated_result.failed_gates


def test_adoption_gate_rejects_direction_noise_and_short_runs() -> None:
    gate = _load_tool_module("hzloom_test_adoption_gate", "adoption_gate.py")
    base = _make_run_set(gate, condition="png15", totals=(100.0, 100.5, 101.0), png_compression=15)
    bloated_cand = _make_run_set(
        gate,
        condition="png0",
        totals=(82.0, 82.5, 83.0),
        png_compression=0,
        peak_bytes=3_150,
    )

    # 3) Inconsistent direction across pairs
    mixed_cand = _make_run_set(
        gate,
        condition="png5",
        totals=(80.0, 85.0, 105.0),
        png_compression=5,
        peak_bytes=1_200,
    )
    mixed_result = gate.evaluate_adoption_gate(base, mixed_cand, evidence=_passing_evidence(gate))
    assert "inconsistent_pair_direction" in mixed_result.failed_gates

    # 4) Improvement within baseline natural spread/noise
    noisy_base = _make_run_set(
        gate, condition="png15", totals=(90.0, 100.0, 120.0), png_compression=15
    )
    noisy_cand = _make_run_set(
        gate,
        condition="png5",
        totals=(85.0, 88.0, 100.0),
        png_compression=5,
        peak_bytes=1_100,
    )
    res_noisy = gate.evaluate_adoption_gate(
        noisy_base, noisy_cand, evidence=_passing_evidence(gate)
    )
    assert "improvement_within_baseline_noise" in res_noisy.failed_gates

    # 5) Fewer than 3 pairs
    res_short = gate.evaluate_adoption_gate(
        base[:2], bloated_cand[:2], evidence=_passing_evidence(gate, candidate_compression=0)
    )
    assert "insufficient_paired_runs" in res_short.failed_gates


def test_exact_pixel_identity_passes_lossless_and_catches_1lsb_diff(tmp_path: Path) -> None:
    gate = _load_tool_module("hzloom_test_adoption_gate", "adoption_gate.py")
    left = tmp_path / "left"
    right = tmp_path / "right"
    left.mkdir()
    right.mkdir()

    arr = np.zeros((64, 64, 3), dtype=np.uint8)
    arr[:, :, 0] = np.arange(64, dtype=np.uint8)[:, None] * 4
    arr[:, :, 1] = np.arange(64, dtype=np.uint8)[None, :] * 4
    arr[:, :, 2] = 123
    Image.fromarray(arr).save(left / "frame_00001.png", format="PNG", compress_level=9)
    Image.fromarray(arr).save(right / "frame_00001.png", format="PNG", compress_level=1)

    same = gate.check_exact_pixel_identity(left, right, [1])
    assert len(same) == 1
    assert same[0].exact_match is True
    assert same[0].max_channel_diff_255 == 0.0

    perturbed = arr.copy()
    perturbed[10, 10, 0] = (int(perturbed[10, 10, 0]) + 1) % 256
    Image.fromarray(perturbed).save(right / "frame_00002.png", format="PNG", compress_level=1)
    Image.fromarray(arr).save(left / "frame_00002.png", format="PNG", compress_level=9)

    diff = gate.check_exact_pixel_identity(left, right, [1, 2])
    assert diff[0].exact_match is True
    assert diff[1].exact_match is False
    assert diff[1].max_channel_diff_255 == pytest.approx(1.0)


def test_benchmark_instrument_patches_current_blender_driver(tmp_path: Path) -> None:
    inst = _load_tool_module("hzloom_test_instrument", "instrument.py")
    src_driver = Path(__file__).resolve().parents[1] / "src" / "hzloom" / "blender_driver.py"
    copied = tmp_path / "blender_driver.py"
    copied.write_text(src_driver.read_text(encoding="utf-8"), encoding="utf-8")

    inst.install(copied)
    patched = copied.read_text(encoding="utf-8")
    ast.parse(patched)
    assert "HZLOOM_BENCH_TRACE" in patched
    assert "HZLOOM_BENCH_FRAMES" in patched
    assert "HZLOOM_BENCH_BATCH_MODE" in patched


def test_peak_disk_sampler_captures_transient_temp_spike(tmp_path: Path) -> None:
    probe = _load_tool_module("hzloom_test_experiment_probe", "experiment_probe.py")
    watch_dir = tmp_path / "render"
    watch_dir.mkdir()
    sampler = probe.PeakDiskSampler([watch_dir], interval_sec=0.01)
    with sampler:
        (watch_dir / "frame_00001.png").write_bytes(b"a" * 4096)
        temp_file = watch_dir / "transient.tmp"
        temp_file.write_bytes(b"b" * 16384)
        time.sleep(0.05)
        temp_file.unlink()
        time.sleep(0.02)
    assert sampler.peak_bytes >= 4096 + 16384
    assert probe.measure_directory_bytes(watch_dir) == 4096
