"""Unified original-track-time to Blender-frame mapping shared by host and Blender driver.

Pure stdlib only so Blender's bundled Python runtime can import this module directly.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from pathlib import Path
from typing import Any

DEFAULT_PNG_COMPRESSION = 15
_SNAP_EPSILON = 1e-6
_PNG_SIG = b"\x89PNG\r\n\x1a\n"
_PNG_IEND = b"\x00\x00\x00\x00IEND\xaeB`\x82"


def frame_index_to_track_time(start_sec: float, frame_index: int, output_fps: float) -> float:
    """Map a 0-based rendered frame index and clip start_sec to original track timestamp."""
    if output_fps <= 0.0:
        return max(0.0, float(start_sec))
    return max(0.0, float(start_sec) + float(frame_index) / float(output_fps))


def track_time_to_blender_frame(
    track_time_sec: float,
    timeline_fps: float,
    *,
    fps_base: float = 1.0,
    frame_start: int = 1,
) -> tuple[int, float]:
    """Map an original track timestamp (seconds) to Blender (frame, subframe)."""
    base = float(fps_base) if fps_base > 0.0 else 1.0
    eff_fps = float(timeline_fps) / base
    if eff_fps <= 0.0:
        return int(frame_start), 0.0
    clamped = max(0.0, float(track_time_sec))
    exact_offset = clamped * eff_fps
    nearest = round(exact_offset)
    if abs(exact_offset - nearest) < _SNAP_EPSILON:
        return int(frame_start) + int(nearest), 0.0
    whole = int(math.floor(exact_offset))
    return int(frame_start) + whole, exact_offset - whole


def resolve_scene_timeline_params(scene: Any, fallback_fps: int) -> tuple[float, int]:
    """Read effective timeline FPS and frame_start from a Blender scene before output overrides."""
    render = getattr(scene, "render", None)
    raw_fps = float(getattr(render, "fps", 0) or 0)
    raw_base = float(getattr(render, "fps_base", 1.0) or 1.0)
    eff_fps = (raw_fps / raw_base) if (raw_fps > 0.0 and raw_base > 0.0) else float(fallback_fps)
    frame_start = int(getattr(scene, "frame_start", 1))
    return eff_fps, frame_start


def set_scene_track_time(
    scene: Any,
    track_time_sec: float,
    timeline_fps: float,
    *,
    frame_start: int = 1,
) -> tuple[int, float]:
    """Advance a Blender scene to the exact (frame, subframe) for original track_time_sec."""
    frame, subframe = track_time_to_blender_frame(
        track_time_sec,
        timeline_fps,
        frame_start=frame_start,
    )
    scene.frame_set(frame, subframe=subframe)
    return frame, subframe


def configure_scene_timeline_range(
    scene: Any,
    duration_sec: float,
    timeline_fps: float,
    *,
    frame_start: int = 1,
) -> int:
    """Configure scene.frame_start and scene.frame_end to span the full track duration."""
    total_frames = max(1, int(round(max(0.0, float(duration_sec)) * max(1.0, float(timeline_fps)))))
    scene.frame_start = int(frame_start)
    scene.frame_end = int(frame_start) + total_frames - 1
    return int(scene.frame_end)


def emit_frame_progress(completed: int, total: int, skipped: int) -> None:
    """Emit a single structured frame-progress marker line for host monitoring."""
    payload = {"completed": completed, "total": total, "skipped": skipped}
    print(f"__HZLOOM_FRAME_PROGRESS__={json.dumps(payload)}", flush=True)


def is_complete_png_bytes(path: Path) -> bool:
    """Fast PNG header + IEND trailer check used by Blender frame-sequence resume."""
    if not path.is_file() or path.stat().st_size < 64:
        return False
    with path.open("rb") as fh:
        sig = fh.read(8)
        fh.seek(-12, 2)
        trailer = fh.read(12)
    return sig == _PNG_SIG and trailer == _PNG_IEND


def resolve_png_compression(cfg: Mapping[str, Any]) -> int:
    """Resolve and validate PNG compression level (0..100), defaulting to 15."""
    raw = cfg.get("png_compression", DEFAULT_PNG_COMPRESSION)
    if raw is None:
        return DEFAULT_PNG_COMPRESSION
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ValueError(f"png_compression must be an integer in 0..100, got {raw!r}")
    if not 0 <= raw <= 100:
        raise ValueError(f"png_compression must be in 0..100, got {raw}")
    return raw


def default_components_from_legacy_job(job: dict[str, Any]) -> dict[str, Any]:
    """Synthesize a full VisualComponents dict if invoked with a legacy v1 render_job.json."""
    cfg = job["config"]
    layout = job["layout"]
    return {
        "background": {"mode": "blurred_cover", "blur_strength": 0.65, "bass_zoom_strength": 0.8},
        "cover": {
            "shape": "square",
            "rect": layout["cover_box"],
            "show_border": True,
            "glow_enabled": True,
        },
        "spectrum": {
            "style": "waveform",
            "rect": layout["spectrum_box"],
            "primary_color": cfg.get("accent_color", "#FF0A28"),
            "secondary_color": cfg.get("secondary_color", "#38E4FF"),
            "sensitivity": 1.0,
        },
        "text_overlay": {
            "style": "hud",
            "rect": layout["hud_panel"],
            "primary_color": "#F5F8FF",
            "show_progress": True,
        },
        "effects": {
            "bloom_intensity": cfg.get("bloom_intensity", 0.34),
            "floating_particles": True,
            "bass_shake": cfg.get("bass_shake", 0.45),
            "chromatic_aberration": cfg.get("chromatic_aberration", 0.012),
        },
    }
