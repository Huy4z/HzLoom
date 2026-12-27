"""Check the installed benchmark protocol before committing GPU time."""

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

from adoption_gate import ExportRunMetrics
from adoption_gate_report import evaluate_benchmark_data

from hzloom.blender_env import probe_blender_gpu


def _lifecycle(level: int) -> dict[str, Any]:
    media = dict(
        mp4_valid=True,
        audio_max_offset_ms=0,
        media={"av_sync_delta_sec": 0},
        cancel_execution_mode="async_png",
        resume_execution_mode="async_png",
    )
    completed = dict(status="completed", completed_frames=120, skipped_frames=30)
    return dict(
        total_frames=120,
        png_compression=level,
        execution_mode="async_png",
        rollback_execution_mode="single_frame_write_still",
        previous_mp4_preserved_on_cancel=True,
        previous_mp4_preserved_on_failure=True,
        cancel_stage=dict(status="cancelled", completed_frames=30, png_compression=level),
        resume_stage=dict(**completed, png_compression=level, media_check=media),
        encode_only_stage=dict(status="completed", media_check=media),
        rollback_resume_to_15=dict(
            **completed,
            png_compression=15,
            media_check={**media, "resume_execution_mode": "single_frame_write_still"},
        ),
    )


def check_protocol(level: int, *, asynchronous: bool = False) -> None:
    if not 0 <= level <= 100 or (level == 15) != asynchronous:
        raise ValueError("Use a distinct PNG level (0..100), or level 15 for async_png")
    candidate = "async_png" if asynchronous else f"png{level}"
    runs = []
    for pair in range(1, 4):
        conditions = ["png15", candidate]
        for condition in conditions if pair % 2 else reversed(conditions):
            baseline = condition == "png15"
            total = 100 if baseline else 80
            metrics = ExportRunMetrics(
                run_name=f"p{pair}_{condition}",
                condition=condition,
                pair_index=pair,
                png_compression=15 if baseline else level,
                total_sec=total,
                blender_sec=total - 10,
                ffmpeg_sec=5,
                verify_sec=5,
                png_bytes=900,
                peak_frames_and_temp_bytes=1000,
                frames_rendered=120,
                mp4_valid=True,
                audio_max_offset_ms=0,
            )
            runs.append(
                dict(metrics=metrics.to_dict(), media_check={"media": {"av_sync_delta_sec": 0}})
            )
    step: dict[str, Any] = dict(
        candidate_png_compression=level,
        warmup_runs_by_condition={"png15": 1, candidate: 1},
        pixel_parity=[
            dict(
                exact_match=True,
                mean_channel_diff_255=0,
                max_channel_diff_255=0,
                outlier_pixel_ratio=0,
            )
        ],
        runs=runs,
    )
    if asynchronous:
        step["candidate_execution_mode"] = candidate
    data = dict(step_b_full_standard_export=step, step_c_lifecycle_verification=_lifecycle(level))
    decision = evaluate_benchmark_data(json.loads(json.dumps(data)))
    if decision.verdict != "adopt" or decision.paired_deltas_sec != [20] * 3:
        raise RuntimeError(
            f"Incompatible benchmark evaluator for {candidate}: {decision.to_dict()}"
        )
    runs[0]["metrics"]["mp4_valid"] = False
    if evaluate_benchmark_data(data).verdict != "retain_baseline":
        raise RuntimeError("Evaluator accepted invalid media")


def check_hardware(root: Path, exports: int, duration: float) -> dict[str, Any]:
    if exports <= 0 or duration <= 0:
        raise ValueError("Expected positive export count and duration")
    free = shutil.disk_usage(root).free
    required = int(exports * (duration / 20) * 3 * 1024**3)
    if free < required:
        raise RuntimeError(f"Insufficient disk space: need {required} bytes, have {free}")
    gpu = probe_blender_gpu()
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=size=64x64",
            "-frames:v",
            "1",
            "-c:v",
            "h264_nvenc",
            "-f",
            "null",
            "-",
        ],
        check=True,
        timeout=30,
    )
    return dict(
        gpu=gpu.gpu_renderer,
        blender=gpu.blender_version,
        nvenc="h264_nvenc",
        free_bytes=free,
        required_bytes=required,
    )
