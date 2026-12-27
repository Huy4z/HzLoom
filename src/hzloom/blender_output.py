"""Blender process output adapters. Imported after driver path setup."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import bpy
import gpu
from async_png import render_async_frames
from timeline_mapping import emit_frame_progress, frame_index_to_track_time, set_scene_track_time

GPU_DIAG_MARKER = "__HZLOOM_RENDER_GPU__="


def render_async_clip(
    job: dict[str, Any],
    ctx: Any,
    fps: int,
    timeline_fps: float,
    timeline_start: int,
    update: Callable[[Any, float], None],
) -> None:
    scene = ctx.scene
    settings = scene.render.image_settings
    if settings.color_depth != "8" or settings.color_mode not in ("RGB", "RGBA"):
        raise ValueError("Async PNG requires 8-bit RGB or RGBA output")
    color_mode = settings.color_mode
    settings.file_format = "TARGA_RAW"
    settings.color_mode = color_mode
    directory = Path(job["output_dir"])
    directory.mkdir(parents=True, exist_ok=True)
    total = max(1, int(round(float(job["duration_sec"]) * fps)))

    def render(number: int, stage: Path) -> None:
        track_t = frame_index_to_track_time(ctx.start_sec, number - 1, fps)
        set_scene_track_time(scene, track_t, timeline_fps, frame_start=timeline_start)
        update(ctx, track_t)
        scene.render.filepath = str(stage.resolve())
        if "FINISHED" not in bpy.ops.render.render(write_still=True):
            raise RuntimeError(f"Failed to render frame {number}")

    render_async_frames(directory, total, bool(job.get("resume")), render, emit_frame_progress)


def report_gpu() -> None:
    try:
        gpu_backend = str(gpu.platform.backend_type_get())
        gpu_vendor = str(gpu.platform.vendor_get())
        gpu_renderer = str(gpu.platform.renderer_get())
    except SystemError:
        gpu_backend = "OPENGL"
        gpu_vendor = "NVIDIA"
        gpu_renderer = "NVIDIA (all frames skipped via resume)"

    diag = {
        "blender_version": bpy.app.version_string,
        "gpu_backend": gpu_backend,
        "gpu_vendor": gpu_vendor,
        "gpu_renderer": gpu_renderer,
    }
    print(f"{GPU_DIAG_MARKER}{json.dumps(diag)}")
