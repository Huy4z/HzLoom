"""Isolated PNG compression and batch-rendering benchmark CLI (Spec #34 / Issue #49)."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import wave
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

_BENCH_DIR = str(Path(__file__).resolve().parent)
if _BENCH_DIR not in sys.path:
    sys.path.insert(0, _BENCH_DIR)

from adoption_gate import (  # noqa: E402
    ExportRunMetrics,
    check_exact_pixel_identity,
)
from adoption_gate_report import evaluate_benchmark_data  # noqa: E402
from benchmark_preflight import check_hardware, check_protocol  # noqa: E402
from benchmark_versions import verify_versions, versions  # noqa: E402
from experiment_probe import (  # noqa: E402
    PeakDiskSampler,
    collect_environment_metadata,
    measure_directory_bytes,
    sha256_file,
    verify_mp4_and_audio,
)
from fixture import SOURCE  # noqa: E402
from instrument import install  # noqa: E402
from png_lifecycle import check_git_commit, run_lifecycle_verification  # noqa: E402
from png_window_runner import (  # noqa: E402
    clear_bench_env,
    ensure_condition_warmups,
    run_batch_diagnostic,
    run_screen_experiment,
)
from summarize import frame_stats  # noqa: E402

from hzloom import ffmpeg_encoder, renderer  # noqa: E402
from hzloom.project_models import RenderState  # noqa: E402
from hzloom.project_store import FilesystemProjectStore  # noqa: E402
from hzloom.render_models import FullRenderRequest  # noqa: E402
from hzloom.render_service import RenderService  # noqa: E402
from hzloom.render_speedup_policy import RenderSpeedupPolicy  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
BENCHMARK_SPEEDUP_POLICY = RenderSpeedupPolicy(allow_benchmark_overrides=True)


def _wav_duration(wav: Path) -> float:
    with wave.open(str(wav)) as fh:
        return fh.getnframes() / fh.getframerate()


def cmd_setup(root: Path, *, revision: str, duration: float, source: Path) -> None:
    root.mkdir(parents=True, exist_ok=False)
    tree = root / "tree"
    tree.mkdir()
    commit = check_git_commit(REPO, revision)
    archive = subprocess.check_output(["git", "archive", commit, "src", "templates"], cwd=REPO)
    subprocess.run(["tar", "-xf", "-", "-C", str(tree)], input=archive, check=True)
    install(tree / "src/hzloom/blender_driver.py")
    subprocess.run(
        [
            sys.executable,
            str(Path(__file__).with_name("fixture.py")),
            str(root / "fixture"),
            str(duration),
            str(source),
        ],
        env={**os.environ, "PYTHONPATH": str(tree / "src")},
        check=True,
    )
    env_info = collect_environment_metadata(REPO, root)
    binding = versions(REPO, tree, commit)
    env_info["versions"] = binding
    env_info["benchmarked_commit"] = commit
    (root / "environment.json").write_text(json.dumps(env_info, indent=2), encoding="utf-8")
    wav = root / "fixture" / "signal.wav"
    project_id = (root / "fixture" / "project-id").read_text(encoding="utf-8").strip()
    proj_dir = root / "fixture" / "projects" / project_id
    proj_data = json.loads((proj_dir / "project.json").read_text(encoding="utf-8"))
    features_rel = proj_data["audio_features_relpath"]
    source_meta = {
        "commit": commit,
        "versions": binding,
        "source_audio": str(source),
        "source_audio_sha256": sha256_file(source),
        "signal_wav_sha256": sha256_file(wav),
        "signal_wav_duration_sec": round(_wav_duration(wav), 6),
        "project_id": project_id,
        "project_json_sha256": sha256_file(proj_dir / "project.json"),
        "audio_features_relpath": features_rel,
        "audio_features_sha256": sha256_file(proj_dir / features_rel),
    }
    (root / "source.json").write_text(json.dumps(source_meta, indent=2), encoding="utf-8")
    print(f"Setup complete at {root} (commit {commit[:10]})", flush=True)


def _execute_timed_full_render(
    run_dir: Path, project_id: str, project_dir: Path, *, png_compression: int
) -> tuple[RenderState, int, int, list[tuple[int, int]], list[tuple[int, int]], int]:
    blender_spans: list[tuple[int, int]] = []
    ffmpeg_spans: list[tuple[int, int]] = []
    orig_blender = renderer._run_blender_job
    orig_ffmpeg_sub = ffmpeg_encoder.run_monitored_subprocess

    def _timed_blender(*args: Any, **kwargs: Any) -> Any:
        s = time.perf_counter_ns()
        res = orig_blender(*args, **kwargs)
        blender_spans.append((s, time.perf_counter_ns()))
        return res

    def _timed_ffmpeg(cmd: Any, *args: Any, **kwargs: Any) -> Any:
        s = time.perf_counter_ns()
        res = orig_ffmpeg_sub(cmd, *args, **kwargs)
        ffmpeg_spans.append((s, time.perf_counter_ns()))
        return res

    service = RenderService(
        store=FilesystemProjectStore(run_dir / "projects"),
        speedup_policy=BENCHMARK_SPEEDUP_POLICY,
    )
    req = FullRenderRequest(preset="1080p60", resume=False, png_compression=png_compression)
    with (
        PeakDiskSampler([project_dir / "render", project_dir / "output"], interval_sec=0.2) as disk,
        patch.object(renderer, "_run_blender_job", _timed_blender),
        patch.object(ffmpeg_encoder, "run_monitored_subprocess", _timed_ffmpeg),
    ):
        t0 = time.perf_counter_ns()
        service.start_render(project_id, req)
        while True:
            state = service.get_render_status(project_id).render_state
            if state.status in {"completed", "failed", "cancelled"}:
                t_end = time.perf_counter_ns()
                break
            time.sleep(0.05)
    return state, t0, t_end, blender_spans, ffmpeg_spans, disk.peak_bytes


def _save_full_export_record(
    run_dir: Path,
    project_dir: Path,
    frames_dir: Path,
    output_mp4: Path,
    trace_path: Path,
    *,
    state: RenderState,
    mp4_check: dict[str, Any],
    png_compression: int,
    pair_index: int,
    condition: str,
    t0: int,
    t_end: int,
    blender_spans: list[tuple[int, int]],
    ffmpeg_spans: list[tuple[int, int]],
    sampled_peak: int,
) -> tuple[ExportRunMetrics, dict[str, Any]]:
    png_bytes = sum(p.stat().st_size for p in frames_dir.glob("frame_*.png"))
    final_bytes = measure_directory_bytes(project_dir / "render") + measure_directory_bytes(
        project_dir / "output"
    )
    peak_bytes = max(sampled_peak, final_bytes, png_bytes)
    steady = frame_stats(trace_path, warmup=60)
    metrics = ExportRunMetrics(
        run_name=run_dir.name,
        condition=condition,
        png_compression=png_compression,
        pair_index=pair_index,
        total_sec=round((t_end - t0) / 1e9, 4),
        blender_sec=round(sum(e - s for s, e in blender_spans) / 1e9, 4),
        ffmpeg_sec=round(sum(e - s for s, e in ffmpeg_spans) / 1e9, 4),
        verify_sec=round((t_end - ffmpeg_spans[-1][1]) / 1e9, 4) if ffmpeg_spans else 0.0,
        png_bytes=png_bytes,
        peak_frames_and_temp_bytes=peak_bytes,
        frames_rendered=state.completed_frames,
        steady_fps=round(float(steady["frames_per_second"]), 4),
        frame_period_p50_ms=round(float(steady["frame_period_p50_ms"]), 3),
        frame_period_p95_ms=round(float(steady["frame_period_p95_ms"]), 3),
        audio_max_offset_ms=mp4_check["audio_max_offset_ms"],
        mp4_valid=bool(mp4_check.get("mp4_valid", True)),
    )
    detail = {
        "metrics": metrics.to_dict(),
        "frames_dir": str(frames_dir),
        "output_mp4": str(output_mp4),
        "all_frames": frame_stats(trace_path, warmup=0),
        "steady_frames": steady,
        "media_check": mp4_check,
        "render_state_png_compression": state.png_compression,
    }
    (run_dir / "run_record.json").write_text(json.dumps(detail, indent=2), encoding="utf-8")
    print(
        f"[full] {run_dir.name}: total={metrics.total_sec:.2f}s "
        f"blender={metrics.blender_sec:.2f}s ffmpeg={metrics.ffmpeg_sec:.2f}s "
        f"peak_gb={peak_bytes / 1e9:.3f} steady_fps={metrics.steady_fps:.3f}",
        flush=True,
    )
    return metrics, detail


def _run_full_export_once(
    root: Path,
    run_dir: Path,
    *,
    png_compression: int,
    pair_index: int,
    condition: str,
) -> tuple[ExportRunMetrics, dict[str, Any]]:
    verify_versions(REPO, root)
    run_dir.mkdir(parents=True, exist_ok=False)
    fixture = root / "fixture"
    project_id = (fixture / "project-id").read_text(encoding="utf-8").strip()
    shutil.copytree(fixture / "projects", run_dir / "projects")
    project_dir = run_dir / "projects" / project_id
    wav = fixture / "signal.wav"
    clear_bench_env()
    trace_path = run_dir / "frames.json"
    os.environ["HZLOOM_BENCH_TRACE"] = str(trace_path)
    state, t0, t_end, blender_spans, ffmpeg_spans, sampled_peak = _execute_timed_full_render(
        run_dir, project_id, project_dir, png_compression=png_compression
    )
    clear_bench_env()
    if state.status != "completed" or state.frames_dir_relpath is None:
        raise RuntimeError(f"Full export {run_dir.name} failed: {state.error or state.status}")
    frames_dir = project_dir / state.frames_dir_relpath
    output_mp4 = project_dir / "output" / "final_1080p60.mp4"
    mp4_check = verify_mp4_and_audio(
        output_mp4,
        wav,
        width=state.width,
        height=state.height,
        fps=state.fps,
        duration_sec=_wav_duration(wav),
        audio_positions=[2.0, 10.0, 18.0],
    )
    return _save_full_export_record(
        run_dir,
        project_dir,
        frames_dir,
        output_mp4,
        trace_path,
        state=state,
        mp4_check=mp4_check,
        png_compression=png_compression,
        pair_index=pair_index,
        condition=condition,
        t0=t0,
        t_end=t_end,
        blender_spans=blender_spans,
        ffmpeg_spans=ffmpeg_spans,
        sampled_peak=sampled_peak,
    )


def run_full_condition_warmups(
    root: Path,
    full_root: Path,
    *,
    candidate: int,
    enabled: bool,
    runner: Callable[..., Any] | None = None,
) -> dict[str, int]:
    """Run one discarded full-export warmup per compression condition."""

    def _run(run_dir: Path, condition: str) -> None:
        level = int(condition.removeprefix("png"))
        (runner or _run_full_export_once)(
            root,
            run_dir,
            png_compression=level,
            pair_index=0,
            condition="warmup",
        )

    conditions = [f"png{level}" for level in dict.fromkeys((15, candidate))]
    return ensure_condition_warmups(full_root, conditions, _run, enabled=enabled)


def _load_lifecycle_evidence(root: Path, candidate: int) -> dict[str, Any] | None:
    path = root / f"lifecycle_png{candidate}" / "lifecycle_results.json"
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else None


def cmd_full(root: Path, *, candidate: int, pairs: int, run_warmup: bool) -> None:
    check_protocol(candidate)
    full_root = root / f"full_png15_vs_png{candidate}"
    full_root.mkdir(exist_ok=True)
    out_json = full_root / "full_results.json"
    warmup_counts = run_full_condition_warmups(
        root, full_root, candidate=candidate, enabled=run_warmup
    )
    details: list[dict[str, Any]] = []
    for pair_idx in range(1, pairs + 1):
        order = (15, candidate) if pair_idx % 2 == 1 else (candidate, 15)
        for level in order:
            cond = f"png{level}"
            _, detail = _run_full_export_once(
                root,
                full_root / f"p{pair_idx}_{cond}",
                png_compression=level,
                pair_index=pair_idx,
                condition=cond,
            )
            details.append(detail)
            out_json.write_text(json.dumps({"runs": details}, indent=2), encoding="utf-8")
    base_frames = Path(
        next(d["frames_dir"] for d in details if d["metrics"]["png_compression"] == 15)
    )
    cand_frames = Path(
        next(d["frames_dir"] for d in details if d["metrics"]["png_compression"] == candidate)
    )
    total_f = details[0]["metrics"]["frames_rendered"]
    key_indices = sorted({1, 61, 300, 600, 900, total_f})
    parity = [
        item.to_dict() for item in check_exact_pixel_identity(base_frames, cand_frames, key_indices)
    ]
    summary = {
        "candidate_png_compression": candidate,
        "warmup_runs_by_condition": warmup_counts,
        "versions": verify_versions(REPO, root),
        "pixel_parity": parity,
        "runs": details,
    }
    decision = evaluate_benchmark_data(
        {
            "step_b_full_standard_export": summary,
            "step_c_lifecycle_verification": _load_lifecycle_evidence(root, candidate),
        }
    )
    summary["decision"] = decision.to_dict()
    out_json.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(
        f"Full benchmark verdict: {decision.verdict} (failed={decision.failed_gates})", flush=True
    )


def _require_bench_pythonpath(root: Path) -> None:
    if not Path(renderer.__file__).is_relative_to(root / "tree"):
        raise RuntimeError(f"Set PYTHONPATH={root / 'tree' / 'src'} before running this action")

    verify_versions(REPO, root)
    if (root / "tree/src/hzloom/async_png.py").exists():
        check_protocol(15, asynchronous=True)


def _preflight(root: Path, args: argparse.Namespace) -> None:
    if args.async_png:
        if not (root / "tree/src/hzloom/async_png.py").is_file():
            raise RuntimeError("Render revision lacks async_png")
        exports = 9  # four pairs including warmups, plus lifecycle headroom
        candidate = "async_png"
    else:
        if args.pairs < 1:
            raise ValueError("Expected at least one pair")
        check_protocol(args.candidate)
        exports = 2 * (args.pairs + int(not args.no_warmup))
        candidate = f"png{args.candidate}"
    hardware = check_hardware(root, exports, _wav_duration(root / "fixture/signal.wav"))
    print(
        json.dumps(
            dict(
                baseline="png15",
                candidate=candidate,
                versions=verify_versions(REPO, root),
                **hardware,
            ),
            indent=2,
        )
    )


def _dispatch_action(args: argparse.Namespace, root: Path) -> None:
    handlers: dict[str, Callable[[], None]] = {
        "screen": lambda: run_screen_experiment(
            root,
            levels=args.levels,
            pairs=args.pairs,
            warmup_frames=args.warmup_frames,
            window_frames=args.window_frames,
        ),
        "full": lambda: cmd_full(
            root, candidate=args.candidate, pairs=args.pairs, run_warmup=not args.no_warmup
        ),
        "verify-lifecycle": lambda: (
            run_lifecycle_verification(
                root / f"lifecycle_png{args.candidate}",
                png_compression=args.candidate,
                duration_sec=args.lifecycle_duration,
                cancel_at_frames=args.cancel_at_frames,
                source=args.source,
            )
            and None
        ),
        "batch-diagnostic": lambda: run_batch_diagnostic(
            root,
            png_compression=args.candidate,
            pairs=args.pairs,
            warmup_frames=args.warmup_frames,
            window_frames=args.window_frames,
        ),
    }
    handlers[args.action]()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument(
        "action", choices=("setup", "screen", "full", "verify-lifecycle", "batch-diagnostic")
    )
    parser.add_argument("--revision", default="HEAD")
    parser.add_argument("--duration", type=float, default=20.0)
    parser.add_argument("--source", type=Path, default=SOURCE)
    parser.add_argument("--levels", type=int, nargs="+", default=[15, 10, 5, 0])
    parser.add_argument("--candidate", type=int, default=5)
    parser.add_argument("--pairs", type=int, default=3)
    parser.add_argument("--warmup-frames", type=int, default=60)
    parser.add_argument("--window-frames", type=int, default=300)
    parser.add_argument("--no-warmup", action="store_true")
    parser.add_argument("--lifecycle-duration", type=float, default=4.0)
    parser.add_argument("--cancel-at-frames", type=int, default=40)
    parser.add_argument("--preflight", action="store_true", help="Probe full export and exit")
    parser.add_argument("--async-png", action="store_true", help="Probe async_png at level 15")
    args = parser.parse_args()
    if args.preflight and args.action != "full":
        parser.error("--preflight requires full")
    if args.async_png and not args.preflight:
        parser.error("--async-png requires --preflight")
    root = args.root.resolve()
    if args.action == "setup":
        cmd_setup(root, revision=args.revision, duration=args.duration, source=args.source)
        return
    _require_bench_pythonpath(root)
    if args.preflight:
        return _preflight(root, args)
    _dispatch_action(args, root)
    verify_versions(REPO, root)


if __name__ == "__main__":
    main()
