"""Short-window PNG screening and batch-rendering diagnostic runners."""

from __future__ import annotations

import json
import os
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

_BENCH_DIR = str(Path(__file__).resolve().parent)
if _BENCH_DIR not in sys.path:
    sys.path.insert(0, _BENCH_DIR)

from adoption_gate import check_exact_pixel_identity  # noqa: E402
from experiment_probe import PeakDiskSampler  # noqa: E402
from summarize import frame_stats  # noqa: E402

from hzloom import renderer  # noqa: E402
from hzloom.ffmpeg_encoder import encode_frames_nvenc  # noqa: E402
from hzloom.models import AudioFeatures, PreviewRenderConfig  # noqa: E402
from hzloom.overlay import build_overlay_assets  # noqa: E402
from hzloom.project_store import FilesystemProjectStore  # noqa: E402
from hzloom.visual_diff import compare_frame_pngs  # noqa: E402

BENCH_ENV_KEYS = (
    "HZLOOM_BENCH_TRACE",
    "HZLOOM_BENCH_FRAMES",
    "HZLOOM_BENCH_NO_PNG",
    "HZLOOM_BENCH_VERIFY",
    "HZLOOM_BENCH_PNG_COMPRESSION",
    "HZLOOM_BENCH_BATCH_MODE",
)


def clear_bench_env() -> None:
    for key in BENCH_ENV_KEYS:
        os.environ.pop(key, None)


def ensure_condition_warmups(
    warmup_root: Path,
    conditions: Sequence[str],
    run_once: Callable[[Path, str], object],
    *,
    enabled: bool = True,
) -> dict[str, int]:
    """Run one discarded warmup per formal condition and return persisted counts."""
    counts: dict[str, int] = {}
    for condition in dict.fromkeys(conditions):
        run_dir = warmup_root / f"warmup_{condition}"
        if enabled and not run_dir.exists():
            run_once(run_dir, condition)
        counts[condition] = 1 if run_dir.exists() else 0
    return counts


def run_screen_condition_warmups(
    root: Path,
    screen_root: Path,
    *,
    levels: Sequence[int],
    warmup_frames: int,
    runner: Callable[..., Any] | None = None,
) -> dict[str, int]:
    """Warm every screening compression condition once before formal pairs."""

    def _run(run_dir: Path, condition: str) -> None:
        level = int(condition.removeprefix("png"))
        (runner or run_short_window_once)(
            root,
            run_dir,
            frames=warmup_frames,
            warmup=0,
            png_compression=level,
            batch_mode=False,
            pair_index=0,
            condition="warmup",
        )

    conditions = [f"png{level}" for level in dict.fromkeys(levels)]
    return ensure_condition_warmups(screen_root, conditions, _run)


def run_batch_condition_warmups(
    root: Path,
    batch_root: Path,
    *,
    png_compression: int,
    warmup_frames: int,
    runner: Callable[..., Any] | None = None,
) -> dict[str, int]:
    """Warm single-frame and batch rendering conditions once before formal pairs."""
    modes = {"single_frame": False, "batch_anim": True}

    def _run(run_dir: Path, condition: str) -> None:
        (runner or run_short_window_once)(
            root,
            run_dir,
            frames=warmup_frames,
            warmup=0,
            png_compression=png_compression,
            batch_mode=modes[condition],
            pair_index=0,
            condition="warmup",
        )

    return ensure_condition_warmups(batch_root, list(modes), _run)


def materialize_job_payload(root: Path) -> None:
    fixture = root / "fixture"
    project_id = (fixture / "project-id").read_text(encoding="utf-8").strip()
    store = FilesystemProjectStore(fixture / "projects")
    project = store.get(project_id)
    assert project.audio_features_relpath is not None
    features_path = store.resolve_asset_path(project_id, project.audio_features_relpath)
    features = AudioFeatures.model_validate_json(features_path.read_text(encoding="utf-8"))
    duration_sec = (
        project.audio_overview.duration_sec
        if project.audio_overview is not None
        else float(features.metadata.duration_sec)
    )
    cfg = PreviewRenderConfig(
        template_id=project.template_id,
        width=1920,
        height=1080,
        fps=60,
        start_sec=0.0,
        duration_sec=duration_sec,
    )
    pack = renderer.load_template_pack(project.template_id)
    hud = build_overlay_assets(
        output_dir=root / "job-assets" / "hud",
        metadata=features.metadata,
        bpm=features.bpm,
        config=cfg,
        components=project.visual_components,
        layout=pack.manifest.layout,
        custom_fonts=pack.resolved_fonts,
        custom_vectors=pack.resolved_vectors,
    )
    payload = renderer._build_base_job_payload(
        mode="clip",
        features=features,
        audio_features_json=features_path,
        hud_assets=hud,
        config=cfg,
        pack=pack,
        components=project.visual_components,
        save_scene_blend=None,
    )
    (root / "job.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _prepare_window_env(
    root: Path,
    run_dir: Path,
    png_dir: Path,
    *,
    frames: int,
    png_compression: int,
    batch_mode: bool,
) -> tuple[dict[str, Any], Path]:
    payload = json.loads((root / "job.json").read_text(encoding="utf-8"))
    payload["output_dir"] = str(png_dir.resolve())
    payload["resume"] = False
    payload["config"]["png_compression"] = png_compression
    clear_bench_env()
    trace_path = run_dir / "frames.json"
    os.environ["HZLOOM_BENCH_TRACE"] = str(trace_path)
    os.environ["HZLOOM_BENCH_FRAMES"] = str(frames)
    os.environ["HZLOOM_BENCH_PNG_COMPRESSION"] = str(png_compression)
    if batch_mode:
        os.environ["HZLOOM_BENCH_BATCH_MODE"] = "1"
    return payload, trace_path


def _save_window_record(
    run_dir: Path,
    png_dir: Path,
    mp4_path: Path,
    trace_path: Path,
    *,
    frames: int,
    warmup: int,
    png_compression: int,
    batch_mode: bool,
    pair_index: int,
    condition: str,
    t0: float,
    t_blender: float,
    t_end: float,
    sampled_peak: int,
) -> dict[str, Any]:
    png_bytes = sum(p.stat().st_size for p in png_dir.glob("frame_*.png"))
    steady = frame_stats(trace_path, warmup=warmup) if frames > warmup else None
    record: dict[str, Any] = {
        "run_name": run_dir.name,
        "condition": condition,
        "png_compression": png_compression,
        "batch_mode": batch_mode,
        "pair_index": pair_index,
        "frames": frames,
        "warmup_frames": warmup,
        "total_sec": round(t_end - t0, 4),
        "blender_sec": round(t_blender - t0, 4),
        "ffmpeg_sec": round(t_end - t_blender, 4),
        "png_bytes": png_bytes,
        "peak_frames_and_temp_bytes": max(sampled_peak, png_bytes),
        "mp4_bytes": mp4_path.stat().st_size,
        "all_frames": frame_stats(trace_path, warmup=0),
        "steady_frames": steady,
        "png_dir": str(png_dir),
    }
    (run_dir / "window_record.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
    fps_val = float(steady["frames_per_second"]) if steady else 0.0
    print(
        f"[screen] {run_dir.name}: total={record['total_sec']:.2f}s "
        f"blender={record['blender_sec']:.2f}s ffmpeg={record['ffmpeg_sec']:.2f}s "
        f"steady_fps={fps_val:.2f} peak_mb={record['peak_frames_and_temp_bytes'] / 1e6:.1f}",
        flush=True,
    )
    return record


def run_short_window_once(
    root: Path,
    run_dir: Path,
    *,
    frames: int,
    warmup: int,
    png_compression: int,
    batch_mode: bool,
    pair_index: int,
    condition: str,
) -> dict[str, Any]:
    run_dir.mkdir(parents=True, exist_ok=False)
    png_dir, out_dir = run_dir / "png", run_dir / "out"
    png_dir.mkdir()
    out_dir.mkdir()
    payload, trace_path = _prepare_window_env(
        root,
        run_dir,
        png_dir,
        frames=frames,
        png_compression=png_compression,
        batch_mode=batch_mode,
    )
    wav, mp4_path = root / "fixture" / "signal.wav", out_dir / "window.mp4"
    pack = renderer.load_template_pack("cyber-hud")
    with PeakDiskSampler([png_dir, out_dir], interval_sec=0.15) as sampler:
        t0 = time.perf_counter()
        renderer._run_blender_job(
            pack=pack, job_payload=payload, job_json_path=run_dir / "job.json", timeout_sec=3600
        )
        t_blender = time.perf_counter()
        encode_frames_nvenc(
            frames_dir=png_dir,
            audio_path=wav,
            output_mp4=mp4_path,
            fps=60,
            start_sec=0.0,
            duration_sec=frames / 60.0,
        )
        t_end = time.perf_counter()
    clear_bench_env()
    return _save_window_record(
        run_dir,
        png_dir,
        mp4_path,
        trace_path,
        frames=frames,
        warmup=warmup,
        png_compression=png_compression,
        batch_mode=batch_mode,
        pair_index=pair_index,
        condition=condition,
        t0=t0,
        t_blender=t_blender,
        t_end=t_end,
        sampled_peak=sampler.peak_bytes,
    )


def run_screen_experiment(
    root: Path, *, levels: list[int], pairs: int, warmup_frames: int, window_frames: int
) -> None:
    if not (root / "job.json").is_file():
        materialize_job_payload(root)
    screen_root = root / "screening"
    screen_root.mkdir(exist_ok=True)
    total_frames = warmup_frames + window_frames
    warmup_counts = run_screen_condition_warmups(
        root, screen_root, levels=levels, warmup_frames=warmup_frames
    )
    records: list[dict[str, Any]] = []
    out_json = screen_root / "screening_results.json"
    for pair_idx in range(1, pairs + 1):
        order = levels if pair_idx % 2 == 1 else list(reversed(levels))
        for level in order:
            rec = run_short_window_once(
                root,
                screen_root / f"p{pair_idx}_png{level}",
                frames=total_frames,
                warmup=warmup_frames,
                png_compression=level,
                batch_mode=False,
                pair_index=pair_idx,
                condition=f"png{level}",
            )
            records.append(rec)
            out_json.write_text(json.dumps({"runs": records}, indent=2), encoding="utf-8")
    base_dir = Path(next(r["png_dir"] for r in records if r["png_compression"] == 15))
    key_indices = sorted({1, warmup_frames + 1, total_frames // 2, total_frames})
    parity: dict[str, list[dict[str, Any]]] = {}
    for level in levels:
        if level == 15:
            continue
        cand_dir = Path(next(r["png_dir"] for r in records if r["png_compression"] == level))
        parity[f"png{level}_vs_png15"] = [
            item.to_dict() for item in check_exact_pixel_identity(base_dir, cand_dir, key_indices)
        ]
    out_json.write_text(
        json.dumps(
            {
                "warmup_runs_by_condition": warmup_counts,
                "runs": records,
                "pixel_parity": parity,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"Screening saved to {out_json}", flush=True)


def run_batch_diagnostic(
    root: Path, *, png_compression: int, pairs: int, warmup_frames: int, window_frames: int
) -> None:
    if not (root / "job.json").is_file():
        materialize_job_payload(root)
    batch_root = root / f"batch_diag_png{png_compression}"
    batch_root.mkdir(exist_ok=True)
    total_frames = warmup_frames + window_frames
    warmup_counts = run_batch_condition_warmups(
        root,
        batch_root,
        png_compression=png_compression,
        warmup_frames=warmup_frames,
    )
    records: list[dict[str, Any]] = []
    out_json = batch_root / "batch_results.json"
    for pair_idx in range(1, pairs + 1):
        order = (False, True) if pair_idx % 2 == 1 else (True, False)
        for is_batch in order:
            label = "batch_anim" if is_batch else "single_frame"
            rec = run_short_window_once(
                root,
                batch_root / f"p{pair_idx}_{label}",
                frames=total_frames,
                warmup=warmup_frames,
                png_compression=png_compression,
                batch_mode=is_batch,
                pair_index=pair_idx,
                condition=label,
            )
            records.append(rec)
            out_json.write_text(json.dumps({"runs": records}, indent=2), encoding="utf-8")
    single_dir = Path(next(r["png_dir"] for r in records if not r["batch_mode"]))
    batch_dir = Path(next(r["png_dir"] for r in records if r["batch_mode"]))
    key_indices = sorted({1, warmup_frames + 1, total_frames // 2, total_frames})
    visual_checks = _compare_batch_keyframes(single_dir, batch_dir, key_indices)
    out_json.write_text(
        json.dumps(
            {
                "png_compression": png_compression,
                "warmup_runs_by_condition": warmup_counts,
                "runs": records,
                "visual_parity": visual_checks,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"Batch diagnostic saved to {out_json}", flush=True)


def _compare_batch_keyframes(
    single_dir: Path, batch_dir: Path, key_indices: list[int]
) -> list[dict[str, Any]]:
    visual_checks: list[dict[str, Any]] = []
    for idx in key_indices:
        rep = compare_frame_pngs(
            single_dir / f"frame_{idx:05d}.png", batch_dir / f"frame_{idx:05d}.png"
        )
        visual_checks.append(
            {
                "frame": idx,
                "passed_spec34": rep.passed,
                "mean_channel_diff_255": round(rep.full_frame.mean_channel_diff_255, 6),
                "max_channel_diff_255": round(rep.full_frame.max_channel_diff_255, 4),
                "outlier_pixel_ratio": round(rep.full_frame.outlier_pixel_ratio, 6),
            }
        )
    return visual_checks
