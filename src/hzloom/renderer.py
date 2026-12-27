"""Blender 5.x template loader, builder, and headless NVIDIA GPU render runner."""

from __future__ import annotations

import json
import subprocess
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
from PIL import Image

from hzloom.blender_env import (
    build_nvidia_gpu_env,
    find_blender_executable,
    parse_gpu_probe_stdout,
)
from hzloom.models import (
    AudioFeatures,
    GpuProbeResult,
    PreviewRenderConfig,
    TemplateManifest,
)
from hzloom.overlay import OverlayAssets, compute_cover_bounds, compute_progress_bar_rect
from hzloom.process_control import (
    DEFAULT_STALL_TIMEOUT_SEC,
    DEFAULT_TERMINATE_GRACE_SEC,
    run_monitored_subprocess,
)
from hzloom.render_artifacts import is_valid_png_frame
from hzloom.template_registry import (
    TemplatePack,
    discover_templates,
    get_default_templates_root,
    load_template_pack,
)
from hzloom.visual_components import VisualComponents, resolve_visual_components

if TYPE_CHECKING:
    from hzloom.render_speedup_policy import RenderExecutionMode

GPU_DIAG_MARKER = "__HZLOOM_RENDER_GPU__="
FRAME_PROGRESS_MARKER = "__HZLOOM_FRAME_PROGRESS__="

__all__ = [
    "GPU_DIAG_MARKER",
    "discover_templates",
    "ensure_master_template",
    "export_scene_blend",
    "get_templates_root",
    "load_template_manifest",
    "load_template_pack",
    "render_frame_sequence",
    "render_single_frame",
    "verify_frame_not_blank",
]


def get_templates_root() -> Path:
    """Resolve repository templates/ directory."""
    return get_default_templates_root()


def load_template_manifest(
    template_id: str = "cyber-hud",
    *,
    templates_root: str | Path | None = None,
) -> TemplateManifest:
    """Load and validate `templates/<template_id>/manifest.json` as legacy TemplateManifest."""
    pack = load_template_pack(template_id, templates_root=templates_root)
    return TemplateManifest.model_validate(pack.manifest.model_dump())


def ensure_master_template(
    template_id: str = "cyber-hud",
    *,
    rebuild: bool = False,
    blender_path: str | None = None,
    templates_root: str | Path | None = None,
) -> Path:
    """Ensure a TemplatePack's entry `.blend` exists, running its build_script if needed."""
    pack = load_template_pack(template_id, templates_root=templates_root)
    master_blend = pack.entry_blend_path

    if master_blend.is_file() and not rebuild:
        return master_blend

    build_script = pack.build_script_path
    if build_script is None or not build_script.is_file():
        raise FileNotFoundError(
            f"TemplatePack {template_id!r} cannot rebuild missing entry_blend "
            f"({master_blend}) without a valid build_script"
        )

    resolved_blender = find_blender_executable(blender_path)
    env = build_nvidia_gpu_env()
    cmd = [
        resolved_blender,
        "--background",
        "--factory-startup",
        "--python-exit-code",
        "1",
        "--python",
        str(build_script),
        "--",
        "--output",
        str(master_blend),
    ]
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, check=False)
    if proc.returncode != 0 or not master_blend.is_file():
        raise RuntimeError(
            f"Failed to build master template {template_id} (rc={proc.returncode}):\n"
            f"{proc.stderr or proc.stdout}"
        )
    return master_blend


def verify_frame_not_blank(
    image_path: str | Path, expected_size: tuple[int, int]
) -> dict[str, float]:
    """Verify rendered PNG exists, matches resolution, and is neither black nor flat."""
    path = Path(image_path)
    if not path.is_file() or path.stat().st_size < 1024:
        raise RuntimeError(f"Rendered frame missing or suspiciously small: {path}")
    with Image.open(path) as img:
        if img.size != expected_size:
            raise RuntimeError(f"Expected frame size {expected_size}, got {img.size} for {path}")
        rgb = np.asarray(img.convert("RGB"), dtype=np.float32)
    mean_luma = float(np.mean(0.299 * rgb[:, :, 0] + 0.587 * rgb[:, :, 1] + 0.114 * rgb[:, :, 2]))
    std_all = float(np.std(rgb))
    max_val = float(np.max(rgb))
    if mean_luma < 8.0 or std_all < 14.0 or max_val < 120.0:
        raise RuntimeError(
            f"Rendered frame looks blank/black/washed ({path}): "
            f"mean_luma={mean_luma:.2f}, std={std_all:.2f}, max={max_val:.1f}"
        )
    return {
        "mean_luma": round(mean_luma, 2),
        "std_rgb": round(std_all, 2),
        "max_rgb": round(max_val, 1),
    }


def _build_base_job_payload(
    *,
    mode: str,
    features: AudioFeatures,
    audio_features_json: Path,
    hud_assets: OverlayAssets,
    config: PreviewRenderConfig,
    pack: TemplatePack,
    components: VisualComponents,
    save_scene_blend: Path | None,
) -> dict[str, Any]:
    start_sec = config.start_sec if config.start_sec is not None else features.climax.start_sec
    cover_bounds = list(compute_cover_bounds(components.cover, config.width, config.height))
    progress_bar = compute_progress_bar_rect(components, pack.manifest.layout).model_dump()
    return {
        "mode": mode,
        "template_id": pack.manifest.template_id,
        "audio_features_json": str(audio_features_json.resolve()),
        "backplate_png": str(hud_assets.backplate_png.resolve()),
        "foreground_png": str(hud_assets.foreground_png.resolve()),
        "cover_png": str(hud_assets.cover_png.resolve()),
        "background_png": str(hud_assets.background_png.resolve()),
        "timecode_pngs": {str(k): str(v.resolve()) for k, v in hud_assets.timecode_pngs.items()},
        "config": config.model_dump(),
        "components": components.model_dump(),
        "cover_bounds": cover_bounds,
        "progress_bar": progress_bar,
        "layout": pack.manifest.layout.model_dump(),
        "scene_contract": pack.manifest.scene_contract.model_dump(),
        "has_foreground_overlay": bool(pack.resolved_vectors.get("foreground_overlay")),
        "start_sec": start_sec,
        "duration_sec": config.duration_sec,
        "save_scene_blend": str(save_scene_blend.resolve()) if save_scene_blend else None,
    }


def _make_blender_progress_parser(
    on_progress: Callable[[int, int, int], None] | None,
) -> Callable[[str], bool]:
    last_completed = [-1]
    saw_gpu_diag = [False]

    def _on_line(line: str) -> bool:
        if line.startswith("__HZLOOM_PNG_ERROR__="):
            raise RuntimeError(line.strip())
        if line.startswith(GPU_DIAG_MARKER) and not saw_gpu_diag[0]:
            saw_gpu_diag[0] = True
            return True
        if not line.startswith(FRAME_PROGRESS_MARKER):
            return False
        try:
            payload = json.loads(line[len(FRAME_PROGRESS_MARKER) :].strip())
            completed = int(payload["completed"])
            total = int(payload["total"])
            skipped = int(payload.get("skipped", 0))
        except (ValueError, KeyError):
            return False
        if on_progress is not None:
            on_progress(completed, total, skipped)
        if completed > last_completed[0]:
            last_completed[0] = completed
            return True
        return False

    return _on_line


def _run_blender_job(
    *,
    pack: TemplatePack,
    job_payload: dict[str, Any],
    job_json_path: Path,
    custom_scene_blend: Path | None = None,
    gpu_backend: str = "opengl",
    blender_path: str | None = None,
    rebuild_template: bool = False,
    timeout_sec: int = 600,
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[int, int, int], None] | None = None,
    stall_timeout_sec: float | None = DEFAULT_STALL_TIMEOUT_SEC,
    terminate_grace_sec: float = DEFAULT_TERMINATE_GRACE_SEC,
    on_process_started: Callable[[int], Callable[[], None] | None] | None = None,
) -> GpuProbeResult:
    if custom_scene_blend is not None:
        if not custom_scene_blend.is_file():
            raise FileNotFoundError(f"Custom scene.blend not found: {custom_scene_blend}")
        target_blend = custom_scene_blend.resolve()
        job_payload["custom_scene_mode"] = True
    else:
        target_blend = ensure_master_template(
            template_id=pack.manifest.template_id,
            rebuild=rebuild_template,
            blender_path=blender_path,
            templates_root=pack.root_dir.parent,
        )
    render_script = pack.render_script_path
    if not render_script.is_file():
        raise FileNotFoundError(f"Template render driver not found: {render_script}")

    job_json_path.parent.mkdir(parents=True, exist_ok=True)
    job_json_path.write_text(json.dumps(job_payload, indent=2), encoding="utf-8")

    resolved_blender = find_blender_executable(blender_path)
    env = build_nvidia_gpu_env()
    cmd = [
        resolved_blender,
        "--background",
        str(target_blend),
        "--python-exit-code",
        "1",
        "--gpu-backend",
        gpu_backend,
        "--python",
        str(render_script),
        "--",
        "--job",
        str(job_json_path),
    ]
    if cancel_event is None and on_progress is None and on_process_started is None:
        proc = subprocess.run(
            cmd, env=env, capture_output=True, text=True, timeout=timeout_sec, check=False
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"Blender render failed (rc={proc.returncode}):\n"
                f"STDERR:\n{proc.stderr[-2500:]}\nSTDOUT:\n{proc.stdout[-2500:]}"
            )
        return parse_gpu_probe_stdout(proc.stdout, resolved_blender, marker=GPU_DIAG_MARKER)

    monitored = run_monitored_subprocess(
        cmd,
        env=env,
        cancel_event=cancel_event,
        stall_timeout_sec=stall_timeout_sec,
        timeout_sec=timeout_sec,
        terminate_grace_sec=terminate_grace_sec,
        merge_stderr=True,
        on_output_line=_make_blender_progress_parser(on_progress),
        on_process_started=on_process_started,
    )
    if monitored.returncode != 0:
        raise RuntimeError(
            f"Blender render failed (rc={monitored.returncode}):\n{monitored.stdout[-2500:]}"
        )
    return parse_gpu_probe_stdout(monitored.stdout, resolved_blender, marker=GPU_DIAG_MARKER)


def export_scene_blend(
    *,
    features: AudioFeatures,
    audio_features_json: Path,
    hud_assets: OverlayAssets,
    output_blend: Path,
    config: PreviewRenderConfig,
    components: VisualComponents | Mapping[str, Any] | None = None,
    preview_time_sec: float | None = None,
    rebuild_template: bool = False,
    blender_path: str | None = None,
    templates_root: str | Path | None = None,
    cancel_event: threading.Event | None = None,
    stall_timeout_sec: float | None = DEFAULT_STALL_TIMEOUT_SEC,
    terminate_grace_sec: float = DEFAULT_TERMINATE_GRACE_SEC,
    on_process_started: Callable[[int], Callable[[], None] | None] | None = None,
) -> tuple[Path, GpuProbeResult]:
    """Assemble and save a standalone scene.blend for manual BlenderEscapeHatch editing."""
    pack = load_template_pack(config.template_id, templates_root=templates_root)
    resolved_components = resolve_visual_components(
        pack.manifest, overrides=components, preview_config=config
    )
    job_payload = _build_base_job_payload(
        mode="export_scene",
        features=features,
        audio_features_json=audio_features_json,
        hud_assets=hud_assets,
        config=config,
        pack=pack,
        components=resolved_components,
        save_scene_blend=output_blend,
    )
    start_sec = float(job_payload["start_sec"])
    job_payload["frame_time_sec"] = (
        preview_time_sec if preview_time_sec is not None else start_sec + config.duration_sec * 0.45
    )

    job_path = output_blend.parent / "escape_hatch" / "export_scene_job.json"
    gpu_result = _run_blender_job(
        pack=pack,
        job_payload=job_payload,
        job_json_path=job_path,
        blender_path=blender_path,
        rebuild_template=rebuild_template,
        timeout_sec=120,
        cancel_event=cancel_event,
        stall_timeout_sec=stall_timeout_sec,
        terminate_grace_sec=terminate_grace_sec,
        on_process_started=on_process_started,
    )
    if not output_blend.is_file():
        raise RuntimeError(f"Failed to export standalone scene.blend: {output_blend}")
    return output_blend, gpu_result


def render_single_frame(
    *,
    features: AudioFeatures,
    audio_features_json: Path,
    hud_assets: OverlayAssets,
    output_png: Path,
    config: PreviewRenderConfig,
    components: VisualComponents | Mapping[str, Any] | None = None,
    frame_time_sec: float | None = None,
    save_scene_blend: Path | None = None,
    custom_scene_blend: Path | None = None,
    rebuild_template: bool = False,
    blender_path: str | None = None,
    templates_root: str | Path | None = None,
    cancel_event: threading.Event | None = None,
    stall_timeout_sec: float | None = DEFAULT_STALL_TIMEOUT_SEC,
    terminate_grace_sec: float = DEFAULT_TERMINATE_GRACE_SEC,
    on_process_started: Callable[[int], Callable[[], None] | None] | None = None,
) -> tuple[Path, GpuProbeResult]:
    """Render a single preview PNG via Blender 5.x RTX 4060 EEVEE."""
    pack = load_template_pack(config.template_id, templates_root=templates_root)
    resolved_components = resolve_visual_components(
        pack.manifest, overrides=components, preview_config=config
    )
    job_payload = _build_base_job_payload(
        mode="single_frame",
        features=features,
        audio_features_json=audio_features_json,
        hud_assets=hud_assets,
        config=config,
        pack=pack,
        components=resolved_components,
        save_scene_blend=save_scene_blend,
    )
    start_sec = float(job_payload["start_sec"])
    job_payload["frame_time_sec"] = (
        frame_time_sec if frame_time_sec is not None else start_sec + config.duration_sec * 0.45
    )
    job_payload["output_path"] = str(output_png.resolve())

    job_path = output_png.parent / "render_job_single.json"
    gpu_result = _run_blender_job(
        pack=pack,
        job_payload=job_payload,
        job_json_path=job_path,
        custom_scene_blend=custom_scene_blend,
        blender_path=blender_path,
        rebuild_template=rebuild_template,
        timeout_sec=120,
        cancel_event=cancel_event,
        stall_timeout_sec=stall_timeout_sec,
        terminate_grace_sec=terminate_grace_sec,
        on_process_started=on_process_started,
    )
    verify_frame_not_blank(output_png, (config.width, config.height))
    return output_png, gpu_result


def _verify_rendered_sequence(frames_dir: Path, config: PreviewRenderConfig) -> list[Path]:
    total_frames = max(1, int(round(config.duration_sec * config.fps)))
    expected_size = (config.width, config.height)
    frames = [frames_dir / f"frame_{i + 1:05d}.png" for i in range(total_frames)]
    missing = [str(f) for f in frames if not is_valid_png_frame(f, expected_size=expected_size)]
    if missing:
        raise RuntimeError(
            f"Missing or invalid {len(missing)} rendered frames, first: {missing[0]}"
        )
    for sample_frame in (frames[0], frames[len(frames) // 2], frames[-1]):
        verify_frame_not_blank(sample_frame, expected_size)
    return frames


def render_frame_sequence(
    *,
    features: AudioFeatures,
    audio_features_json: Path,
    hud_assets: OverlayAssets,
    frames_dir: Path,
    config: PreviewRenderConfig,
    components: VisualComponents | Mapping[str, Any] | None = None,
    save_scene_blend: Path | None = None,
    custom_scene_blend: Path | None = None,
    rebuild_template: bool = False,
    blender_path: str | None = None,
    templates_root: str | Path | None = None,
    resume: bool = False,
    execution_mode: RenderExecutionMode = "single_frame_write_still",
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[int, int, int], None] | None = None,
    stall_timeout_sec: float | None = DEFAULT_STALL_TIMEOUT_SEC,
    terminate_grace_sec: float = DEFAULT_TERMINATE_GRACE_SEC,
    on_process_started: Callable[[int], Callable[[], None] | None] | None = None,
) -> tuple[list[Path], GpuProbeResult]:
    """Render a multi-frame PNG sequence via Blender 5.x RTX 4060 EEVEE."""
    pack = load_template_pack(config.template_id, templates_root=templates_root)
    resolved_components = resolve_visual_components(
        pack.manifest, overrides=components, preview_config=config
    )
    job_payload = _build_base_job_payload(
        mode="clip",
        features=features,
        audio_features_json=audio_features_json,
        hud_assets=hud_assets,
        config=config,
        pack=pack,
        components=resolved_components,
        save_scene_blend=save_scene_blend,
    )
    job_payload["output_dir"] = str(frames_dir.resolve())
    job_payload["resume"] = resume
    if execution_mode != "single_frame_write_still":
        job_payload["execution_mode"] = execution_mode
    gpu_result = _run_blender_job(
        pack=pack,
        job_payload=job_payload,
        job_json_path=frames_dir.parent / "render_job_clip.json",
        custom_scene_blend=custom_scene_blend,
        blender_path=blender_path,
        rebuild_template=rebuild_template,
        timeout_sec=3600,
        cancel_event=cancel_event,
        on_progress=on_progress,
        stall_timeout_sec=stall_timeout_sec,
        terminate_grace_sec=terminate_grace_sec,
        on_process_started=on_process_started,
    )
    return _verify_rendered_sequence(frames_dir, config), gpu_result
