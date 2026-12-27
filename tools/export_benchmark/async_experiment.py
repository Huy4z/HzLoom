"""Run an unscored warmup per mode and alternating full-export pairs for #20."""

import gzip
import json
import sys
from pathlib import Path
from statistics import median, quantiles
from typing import Any

from adoption_gate import check_exact_pixel_identity
from adoption_gate_report import evaluate_benchmark_data
from png_experiment import _require_bench_pythonpath, _run_full_export_once
from png_lifecycle import run_lifecycle_verification


def _verify_run(detail: dict[str, Any], pair: int, condition: str) -> None:
    metrics = detail["metrics"]
    directory = Path(detail["frames_dir"])
    job = json.loads((directory.parent / "render_job_clip.json").read_text())
    mode = job.get("execution_mode", "single_frame_write_still")
    expected = "async_png" if condition == "async_png" else "single_frame_write_still"
    if (metrics["condition"], metrics["pair_index"], mode) != (condition, pair, expected):
        raise ValueError("Benchmark record does not match requested pair or execution mode")
    detail["execution_mode"] = mode
    # Current Blender sets track time first, then updates the audio-driven scene.
    for stats in (detail["all_frames"], detail["steady_frames"]):
        for suffix in ("seconds", "median_ms"):
            a, b = f"update_{suffix}", f"frame_set_{suffix}"
            stats[a], stats[b] = stats[b], stats[a]
            stats[f"render_return_to_commit_{suffix}"] = stats.pop(f"rename_{suffix}")


def _archive_trace(root: Path, detail: dict[str, Any]) -> None:
    """Align frame and device samples on perf_counter, keeping raw data separate."""
    name = detail["metrics"]["run_name"]
    frames = json.loads((root / name / "frames.json").read_text())
    samples = detail["resources"].pop("gpu_samples")
    trace = {"frames_ns": frames, "gpu_sec_pct": samples}
    path = root / "traces" / f"{name}.json.gz"
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(gzip.compress(json.dumps(trace).encode(), mtime=0))
    detail["trace"] = str(path.relative_to(root))
    steady = frames[60:]
    start, end = steady[0][1] / 1e9, steady[-1][-1] / 1e9
    window = [(t, pct) for t, pct in samples if start <= t <= end]
    durations = [(row[-1] - row[1]) / 1e6 for row in steady]
    gaps = []
    idle_since = None
    for t, pct in window:
        if pct > 5:
            idle_since = None
        elif idle_since is None:
            idle_since = t
            gaps.append(0.0)
        else:
            gaps[-1] = t - idle_since
    detail["steady_frames"].update(
        latency_p50_ms=round(median(durations), 3),
        latency_p95_ms=round(quantiles(durations, n=100)[94], 3),
        gpu_samples=len(window),
        gpu_mean_pct=round(sum(pct for _, pct in window) / len(window), 3) if window else None,
        gpu_idle_seconds=round(sum(gaps), 3) if window else None,
        gpu_max_idle_gap_seconds=round(max(gaps, default=0), 3) if window else None,
    )


def run(root: Path) -> None:
    _require_bench_pythonpath(root)
    runs = []
    warmups = {}
    parity = []
    for pair in range(4):
        order = ["png15", "async_png"]
        if pair % 2 == 0:
            order.reverse()
        frames = {}
        for condition in order:
            directory = root / f"p{pair}_{condition}"
            record = directory / "run_record.json"
            if record.exists():
                detail = json.loads(record.read_text())
            else:
                _, detail = _run_full_export_once(
                    root, directory, png_compression=15, pair_index=pair, condition=condition
                )
            _verify_run(detail, pair, condition)
            _archive_trace(root, detail)
            if not pair:
                warmups[condition] = detail
            else:
                runs.append(detail)
            frames[condition] = Path(detail["frames_dir"])
        if pair:
            indices = [1, 61, 300, 600, 900, detail["metrics"]["frames_rendered"]]
            for item in check_exact_pixel_identity(frames["png15"], frames["async_png"], indices):
                parity.append({"pair": pair, **item.to_dict()})
    lifecycle = root / "lifecycle" / "lifecycle_results.json"
    if not lifecycle.exists():
        run_lifecycle_verification(lifecycle.parent, png_compression=None)
    data = {
        "environment": json.loads((root / "environment.json").read_text()),
        "source": json.loads((root / "source.json").read_text()),
        "step_b_full_standard_export": {
            "candidate_execution_mode": "async_png",
            "candidate_png_compression": 15,
            "warmup_runs_by_condition": dict.fromkeys(warmups, 1),
            "warmups": warmups,
            "runs": runs,
            "pixel_parity": parity,
        },
        "step_c_lifecycle_verification": json.loads(lifecycle.read_text()),
    }
    data["decision"] = evaluate_benchmark_data(data).to_dict()
    (root / "results.json").write_text(json.dumps(data, indent=2))
    print(data["decision"])


if __name__ == "__main__":
    run(Path(sys.argv[1]).resolve())
