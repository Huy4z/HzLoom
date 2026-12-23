"""Blender 5.x template loader, builder, and headless NVIDIA GPU render runner."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from hzloom.blender_env import (
    build_nvidia_gpu_env,
    find_blender_executable,
    parse_gpu_probe_stdout,
)
from hzloom.hud import CyberHudAssets
from hzloom.models import (
    AudioFeatures,
    GpuProbeResult,
    PreviewRenderConfig,
    TemplateManifest,
)

GPU_DIAG_MARKER = "__HZLOOM_RENDER_GPU__="


def get_templates_root() -> Path:
    """Resolve repository templates/ directory."""
    repo_root = Path(__file__).resolve().parents[2]
    templates_dir = repo_root / "templates"
    if templates_dir.is_dir():
        return templates_dir
    cwd_templates = Path.cwd() / "templates"
    if cwd_templates.is_dir():
        return cwd_templates
    raise FileNotFoundError("Could not locate HzLoom templates/ directory")


def load_template_manifest(template_id: str = "cyber-hud") -> TemplateManifest:
    """Load and validate `templates/<template_id>/manifest.json`."""
    manifest_path = get_templates_root() / template_id / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Template manifest not found: {manifest_path}")
    return TemplateManifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))


def ensure_master_template(
    template_id: str = "cyber-hud",
    *,
    rebuild: bool = False,
    blender_path: str | None = None,
) -> Path:
    """Ensure `templates/<template_id>/master.blend` exists, building it if missing."""
    template_dir = get_templates_root() / template_id
    build_script = template_dir / "build_template.py"
    master_blend = template_dir / "master.blend"
    if not build_script.is_file():
        raise FileNotFoundError(f"Template builder not found: {build_script}")

    if master_blend.is_file() and not rebuild:
        return master_blend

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
    hud_assets: CyberHudAssets,
    config: PreviewRenderConfig,
    manifest: TemplateManifest,
    save_scene_blend: Path | None,
) -> dict[str, Any]:
    start_sec = config.start_sec if config.start_sec is not None else features.climax.start_sec
    return {
        "mode": mode,
        "audio_features_json": str(audio_features_json.resolve()),
        "backplate_png": str(hud_assets.backplate_png.resolve()),
        "foreground_png": str(hud_assets.foreground_png.resolve()),
        "cover_png": str(hud_assets.cover_png.resolve()),
        "background_png": str(hud_assets.background_png.resolve()),
        "timecode_pngs": {str(k): str(v.resolve()) for k, v in hud_assets.timecode_pngs.items()},
        "config": config.model_dump(),
        "layout": manifest.layout.model_dump(),
        "start_sec": start_sec,
        "duration_sec": config.duration_sec,
        "save_scene_blend": str(save_scene_blend.resolve()) if save_scene_blend else None,
    }


def _run_blender_job(
    *,
    template_id: str,
    job_payload: dict[str, Any],
    job_json_path: Path,
    gpu_backend: str = "opengl",
    blender_path: str | None = None,
    rebuild_template: bool = False,
    timeout_sec: int = 600,
) -> GpuProbeResult:
    master_blend = ensure_master_template(
        template_id=template_id, rebuild=rebuild_template, blender_path=blender_path
    )
    render_script = master_blend.parent / "render_scene.py"
    if not render_script.is_file():
        raise FileNotFoundError(f"Template render driver not found: {render_script}")

    job_json_path.parent.mkdir(parents=True, exist_ok=True)
    job_json_path.write_text(json.dumps(job_payload, indent=2), encoding="utf-8")

    resolved_blender = find_blender_executable(blender_path)
    env = build_nvidia_gpu_env()
    cmd = [
        resolved_blender,
        "--background",
        str(master_blend),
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
    proc = subprocess.run(
        cmd, env=env, capture_output=True, text=True, timeout=timeout_sec, check=False
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"Blender render failed (rc={proc.returncode}):\n"
            f"STDERR:\n{proc.stderr[-2500:]}\nSTDOUT:\n{proc.stdout[-2500:]}"
        )
    return parse_gpu_probe_stdout(proc.stdout, resolved_blender, marker=GPU_DIAG_MARKER)


def render_single_frame(
    *,
    features: AudioFeatures,
    audio_features_json: Path,
    hud_assets: CyberHudAssets,
    output_png: Path,
    config: PreviewRenderConfig,
    frame_time_sec: float | None = None,
    save_scene_blend: Path | None = None,
    rebuild_template: bool = False,
    blender_path: str | None = None,
) -> tuple[Path, GpuProbeResult]:
    """Render a single preview PNG via Blender 5.x RTX 4060 EEVEE."""
    manifest = load_template_manifest(config.template_id)
    job_payload = _build_base_job_payload(
        mode="single_frame",
        features=features,
        audio_features_json=audio_features_json,
        hud_assets=hud_assets,
        config=config,
        manifest=manifest,
        save_scene_blend=save_scene_blend,
    )
    start_sec = float(job_payload["start_sec"])
    job_payload["frame_time_sec"] = (
        frame_time_sec if frame_time_sec is not None else start_sec + config.duration_sec * 0.45
    )
    job_payload["output_path"] = str(output_png.resolve())

    job_path = output_png.parent / "render_job_single.json"
    gpu_result = _run_blender_job(
        template_id=config.template_id,
        job_payload=job_payload,
        job_json_path=job_path,
        blender_path=blender_path,
        rebuild_template=rebuild_template,
        timeout_sec=120,
    )
    verify_frame_not_blank(output_png, (config.width, config.height))
    return output_png, gpu_result


def render_frame_sequence(
    *,
    features: AudioFeatures,
    audio_features_json: Path,
    hud_assets: CyberHudAssets,
    frames_dir: Path,
    config: PreviewRenderConfig,
    save_scene_blend: Path | None = None,
    rebuild_template: bool = False,
    blender_path: str | None = None,
) -> tuple[list[Path], GpuProbeResult]:
    """Render a multi-frame PNG sequence via Blender 5.x RTX 4060 EEVEE."""
    manifest = load_template_manifest(config.template_id)
    job_payload = _build_base_job_payload(
        mode="clip",
        features=features,
        audio_features_json=audio_features_json,
        hud_assets=hud_assets,
        config=config,
        manifest=manifest,
        save_scene_blend=save_scene_blend,
    )
    job_payload["output_dir"] = str(frames_dir.resolve())

    job_path = frames_dir.parent / "render_job_clip.json"
    gpu_result = _run_blender_job(
        template_id=config.template_id,
        job_payload=job_payload,
        job_json_path=job_path,
        blender_path=blender_path,
        rebuild_template=rebuild_template,
        timeout_sec=600,
    )

    total_frames = max(1, int(round(config.duration_sec * config.fps)))
    frames = [frames_dir / f"frame_{i + 1:05d}.png" for i in range(total_frames)]
    missing = [str(f) for f in frames if not f.is_file()]
    if missing:
        raise RuntimeError(f"Missing {len(missing)} rendered frames, first missing: {missing[0]}")

    for sample_frame in (frames[0], frames[len(frames) // 2], frames[-1]):
        verify_frame_not_blank(sample_frame, (config.width, config.height))
    return frames, gpu_result
