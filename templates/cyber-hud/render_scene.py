"""Drive the Cyber HUD Blender 5.1 master template with real AudioFeatures & render PNGs.

Run via Blender 5.x headless:
    blender --background templates/cyber-hud/master.blend --python-exit-code 1 \
        --gpu-backend opengl --python templates/cyber-hud/render_scene.py -- \
        --job /path/to/render_job.json
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import bpy  # type: ignore[import-not-found]
import gpu  # type: ignore[import-not-found]
import numpy as np
from mathutils import Euler, Vector  # type: ignore[import-not-found]

WORLD_W = 16.0
WORLD_H = 9.0
CAM_DIST = 200.0 / 9.0

WAVE_SAMPLES = 192
ACCENT_BARS_COUNT = 36
MINI_EQ_COUNT = 22
RADIAL_BARS_COUNT = 144

GPU_DIAG_MARKER = "__HZLOOM_RENDER_GPU__="


@dataclass
class RenderSceneContext:
    """Job-invariant state precomputed once per Blender render invocation."""

    scene: bpy.types.Scene
    features: dict[str, Any]
    cfg: dict[str, Any]
    mini_eq_box: tuple[float, float, float, float]
    spectrum_box: tuple[float, float, float, float]
    progress_rail: tuple[float, float, float, float]
    tc_images: dict[int, bpy.types.Image]
    particle_base_xyz: np.ndarray
    particle_is_foreground: np.ndarray
    cumulative_mids: np.ndarray
    start_sec: float
    duration_sec: float
    feat_fps: int


def uv_to_world(u: float, v: float, z: float = 0.0) -> tuple[float, float, float]:
    persp = (CAM_DIST - z) / CAM_DIST
    return ((u - 0.5) * WORLD_W * persp, (0.5 - v) * WORLD_H * persp, z)


def _rect_to_bounds(rect: dict[str, float]) -> tuple[float, float, float, float]:
    return (
        float(rect["x"]),
        float(rect["y"]),
        float(rect["x"]) + float(rect["w"]),
        float(rect["y"]) + float(rect["h"]),
    )


def _load_layout_boxes(job: dict[str, Any]) -> dict[str, tuple[float, float, float, float]]:
    if "layout" in job and isinstance(job["layout"], dict):
        return {k: _rect_to_bounds(v) for k, v in job["layout"].items()}
    manifest_path = Path(__file__).resolve().parent / "manifest.json"
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    return {k: _rect_to_bounds(v) for k, v in data["layout"].items()}


def hex_to_linear_rgba(color_hex: str) -> tuple[float, float, float, float]:
    cleaned = color_hex.strip().lstrip("#")
    if len(cleaned) != 6:
        raise ValueError(f"Invalid hex color: {color_hex!r}")
    rgb = [int(cleaned[i : i + 2], 16) / 255.0 for i in (0, 2, 4)]

    def srgb_to_lin(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    return (srgb_to_lin(rgb[0]), srgb_to_lin(rgb[1]), srgb_to_lin(rgb[2]), 1.0)


def load_image_srgb(filepath: str) -> bpy.types.Image:
    img = bpy.data.images.load(filepath, check_existing=True)
    img.colorspace_settings.name = "sRGB"
    return img


def smooth_resample(values: np.ndarray, target_len: int, passes: int = 2) -> np.ndarray:
    """Resample 1D band array smoothly to `target_len` with gentle multi-pass smoothing."""
    src_x = np.linspace(0.0, 1.0, values.shape[0], dtype=np.float32)
    dst_x = np.linspace(0.0, 1.0, target_len, dtype=np.float32)
    out = np.interp(dst_x, src_x, values).astype(np.float32)
    kernel = np.array([0.18, 0.64, 0.18], dtype=np.float32)
    for _ in range(passes):
        padded = np.pad(out, (1, 1), mode="edge")
        out = np.convolve(padded, kernel, mode="valid").astype(np.float32)
    return out


def _set_mat_input(mat_name: str, node_name: str, socket_name: str, value: Any) -> None:
    bpy.data.materials[mat_name].node_tree.nodes[node_name].inputs[
        socket_name
    ].default_value = value


def _set_ramp_color(
    mat_name: str, node_name: str, element_index: int, color: tuple[float, float, float, float]
) -> None:
    bpy.data.materials[mat_name].node_tree.nodes[node_name].color_ramp.elements[
        element_index
    ].color = color


def _update_ribbon_y(
    obj_name: str,
    *,
    top_y: np.ndarray,
    bottom_y: np.ndarray | None = None,
) -> None:
    mesh = bpy.data.objects[obj_name].data
    coords = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
    mesh.vertices.foreach_get("co", coords)
    xyz = coords.reshape((-1, 3))
    if bottom_y is not None:
        xyz[0::2, 1] = bottom_y
    xyz[1::2, 1] = top_y
    mesh.vertices.foreach_set("co", xyz.ravel())
    mesh.update()


def apply_static_assets_and_theme(
    scene: bpy.types.Scene, job: dict[str, Any]
) -> dict[int, bpy.types.Image]:
    """Bind images, hue-preserving accent theme colors, resolution, and compositor defaults."""
    cfg = job["config"]
    scene.render.resolution_x = int(cfg["width"])
    scene.render.resolution_y = int(cfg["height"])
    scene.render.fps = int(cfg["fps"])
    scene.eevee.taa_render_samples = int(cfg.get("eevee_samples", 16))
    scene.render.image_settings.compression = 15

    accent_lin = hex_to_linear_rgba(cfg.get("accent_color", "#FF0A28"))
    secondary_lin = hex_to_linear_rgba(cfg.get("secondary_color", "#38E4FF"))

    # Bind 3D image textures
    bg_img = load_image_srgb(job["background_png"])
    bp_img = load_image_srgb(job["backplate_png"])
    cov_img = load_image_srgb(job["cover_png"])
    fg_img = load_image_srgb(job["foreground_png"])

    bpy.data.materials["HZ_Mat_Backdrop"].node_tree.nodes["HZ_BackdropImage"].image = bg_img
    bpy.data.materials["HZ_Mat_HudBackplate"].node_tree.nodes["HZ_BackplateImage"].image = bp_img
    bpy.data.materials["HZ_Mat_CoverArt"].node_tree.nodes["HZ_CoverImage"].image = cov_img

    # Hue-preserving accent theme colors (uniform luminance scaling preserves any custom hue).
    deep_accent = (accent_lin[0] * 0.38, accent_lin[1] * 0.38, accent_lin[2] * 0.38, 1.0)
    mid_accent = (
        min(1.0, accent_lin[0] * 0.90 + 0.14),
        min(1.0, accent_lin[1] * 0.90 + 0.14),
        min(1.0, accent_lin[2] * 0.90 + 0.14),
        1.0,
    )
    _set_ramp_color("HZ_Mat_WaveBack", "HZ_WaveBackRamp", 0, deep_accent)
    _set_ramp_color("HZ_Mat_WaveBack", "HZ_WaveBackRamp", 1, accent_lin)
    _set_ramp_color("HZ_Mat_ElectricLine", "HZ_ElectricLineRamp", 0, accent_lin)
    _set_ramp_color("HZ_Mat_RadialHalo", "HZ_RadialHaloRamp", 0, accent_lin)
    _set_ramp_color("HZ_Mat_RadialHalo", "HZ_RadialHaloRamp", 1, mid_accent)
    _set_ramp_color("HZ_Mat_Backdrop", "HZ_BackdropAccentRamp", 1, accent_lin)
    _set_ramp_color("HZ_Mat_Particles", "HZ_ParticlesRamp", 0, accent_lin)
    _set_ramp_color("HZ_Mat_Particles", "HZ_ParticlesRamp", 2, secondary_lin)

    _set_mat_input("HZ_Mat_CoverGlow", "HZ_CoverGlowEmission", "Color", accent_lin)
    _set_mat_input("HZ_Mat_MiniEQCaps", "HZ_MiniEQCapEmission", "Color", accent_lin)
    _set_mat_input("HZ_Mat_ProgressFill", "HZ_ProgressFillEmission", "Color", accent_lin)

    comp_ng = scene.compositing_node_group
    comp_ng.nodes["HZ_Comp_HudForeground"].image = fg_img

    tc_images: dict[int, bpy.types.Image] = {}
    for sec_str, tc_path in job["timecode_pngs"].items():
        tc_images[int(sec_str)] = load_image_srgb(tc_path)
    return tc_images


def _update_spectrum_ribbons(
    ctx: RenderSceneContext,
    bands: np.ndarray,
    peaks: np.ndarray,
    mids: float,
    highs: float,
    onset: float,
    rel_time: float,
) -> None:
    su0, sv0, su1, sv1 = ctx.spectrum_box
    _, sy_top, _ = uv_to_world(su0, sv0, 0.0)
    _, sy_base, _ = uv_to_world(su1, sv1, 0.0)
    max_h = sy_top - sy_base
    x_norm = np.linspace(0.0, 1.0, WAVE_SAMPLES, dtype=np.float32)

    # 1. Delayed Accent Peak Wave
    back_shape = (
        0.55
        + 0.60 * np.exp(-((x_norm - 0.06) ** 2) / 0.025)
        + 0.45 * np.exp(-((x_norm - 0.96) ** 2) / 0.018)
    )
    peak_curve = smooth_resample(peaks, WAVE_SAMPLES, passes=10)
    back_heights = (
        np.clip(np.tanh(0.06 + peak_curve * back_shape * 0.85) * 0.78, 0.04, 0.82) * max_h
    )
    _update_ribbon_y("HZ_SpecWave_Back", top_y=sy_base + back_heights)

    # 2. Foreground Pearlescent White Wave
    front_shape = (
        0.38
        + 0.48 * np.exp(-((x_norm - 0.02) ** 2) / 0.014)
        + 0.34 * np.exp(-((x_norm - 0.56) ** 2) / 0.045)
        + 0.30 * np.exp(-((x_norm - 0.95) ** 2) / 0.015)
    )
    band_curve = smooth_resample(bands, WAVE_SAMPLES, passes=12)
    front_heights = (
        np.clip(np.tanh(0.04 + band_curve * front_shape * 0.72) * 0.54, 0.03, 0.58) * max_h
    )
    _update_ribbon_y("HZ_SpecWave_Front", top_y=sy_base + front_heights)

    # 3. High-frequency electric seismic trace floating above waves (soft-capped, no flat clip).
    raw_hi = np.interp(x_norm, np.linspace(0.0, 1.0, bands.shape[0]), bands).astype(np.float32)
    jagged = (
        np.sin(x_norm * 145.0 + rel_time * 16.0) * 0.52
        + np.cos(x_norm * 265.0 - rel_time * 24.0) * 0.33
        + np.sin(x_norm * 410.0 + rel_time * 11.0) * 0.15
    ).astype(np.float32)
    base_floor = np.maximum(back_heights * 0.85, front_heights * 1.15)
    shimmer_span = (0.06 + 0.24 * highs + 0.16 * mids) * (0.25 + 0.75 * raw_hi) * max_h
    raw_trace = base_floor + (0.18 + 0.82 * np.abs(jagged)) * shimmer_span
    line_y = sy_base + max_h * 0.94 * np.tanh(raw_trace / (max_h * 0.88))
    thickness = 0.014 + 0.008 * highs
    _update_ribbon_y(
        "HZ_SpecLine_Electric",
        bottom_y=line_y - thickness * 0.5,
        top_y=line_y + thickness * 0.5,
    )

    # 4. Sparse sculpted transient accent bars (varied hero spikes, soft ceiling).
    ab_x = np.linspace(0.0, 1.0, ACCENT_BARS_COUNT, dtype=np.float32)
    ab_vals = np.interp(
        ab_x, np.linspace(0.0, 1.0, bands.shape[0], dtype=np.float32), bands
    ).astype(np.float32)
    ab_local_avg = smooth_resample(ab_vals, ACCENT_BARS_COUNT, passes=3)
    ab_contrast = np.clip(ab_vals + 0.65 * np.maximum(0.0, ab_vals - ab_local_avg), 0.0, 1.2)
    left_taper = 0.16 + 0.92 * np.exp(-((ab_x - 0.05) ** 2) / 0.016) * (
        0.55 + 0.45 * np.cos(ab_x * 38.0 + rel_time * 4.5) ** 2
    )
    raw_spikes = np.power(ab_contrast, 2.35) * left_taper * (0.70 + 0.55 * onset)
    ab_heights = (0.015 + 0.88 * np.tanh(raw_spikes * 1.15)) * max_h

    ab_mesh = bpy.data.objects["HZ_SpecBars_Accent"].data
    ab_mesh.attributes["bar_height"].data.foreach_set("value", ab_heights.tolist())
    ab_mesh.attributes["bar_energy"].data.foreach_set(
        "value", np.clip(raw_spikes, 0.0, 1.0).tolist()
    )
    ab_mesh.update()


def _update_mini_eq_and_halo(
    ctx: RenderSceneContext,
    bands: np.ndarray,
    peaks: np.ndarray,
    sub_bass: float,
    onset: float,
    rel_time: float,
) -> None:
    mu0, mv0, _, mv1 = ctx.mini_eq_box
    _, my_top, _ = uv_to_world(mu0, mv0, 0.02)
    _, my_base, _ = uv_to_world(mu0, mv1, 0.02)
    m_max_h = my_top - my_base

    m_x = np.linspace(0.0, 1.0, MINI_EQ_COUNT, dtype=np.float32)
    m_profile = 0.48 + 0.65 * np.power(m_x, 1.15)
    meq_src = np.interp(m_x, np.linspace(0.0, 1.0, bands.shape[0]), bands).astype(np.float32)
    mpeak_src = np.interp(m_x, np.linspace(0.0, 1.0, peaks.shape[0]), peaks).astype(np.float32)

    meq_heights = np.clip(0.04 + meq_src * m_profile * 0.84, 0.03, 0.94) * m_max_h
    mcap_y = my_base + np.clip(0.08 + mpeak_src * m_profile * 0.92, 0.06, 0.99) * m_max_h

    meq_mesh = bpy.data.objects["HZ_MiniEQ"].data
    meq_mesh.attributes["bar_height"].data.foreach_set("value", meq_heights.tolist())
    meq_mesh.update()

    mcap_mesh = bpy.data.objects["HZ_MiniEQ_Caps"].data
    mcap_coords = np.empty(MINI_EQ_COUNT * 3, dtype=np.float32)
    mcap_mesh.vertices.foreach_get("co", mcap_coords)
    mcap_xyz = mcap_coords.reshape((-1, 3))
    mcap_xyz[:, 1] = mcap_y
    mcap_mesh.vertices.foreach_set("co", mcap_xyz.ravel())
    mcap_mesh.update()

    # Giant outer 3D radial spectrum halo
    half_rad = RADIAL_BARS_COUNT // 2
    rad_half = np.interp(
        np.linspace(0.0, 1.0, half_rad, dtype=np.float32),
        np.linspace(0.0, 1.0, bands.shape[0], dtype=np.float32),
        bands,
    ).astype(np.float32)
    rad_full = np.concatenate([rad_half, rad_half[::-1]])
    rad_boosted = np.clip(rad_full * (0.78 + 0.42 * sub_bass + 0.25 * onset), 0.0, 1.0)

    rad_obj = bpy.data.objects["HZ_RadialHalo"]
    rad_obj.rotation_euler = Euler((0.0, 0.0, rel_time * 0.075), "XYZ")
    rad_scale = 1.0 + 0.035 * sub_bass + 0.015 * onset
    rad_obj.scale = Vector((rad_scale, rad_scale, 1.0))
    rad_obj.data.attributes["band_energy"].data.foreach_set("value", rad_boosted.tolist())
    rad_obj.data.update()


def _update_particles(
    ctx: RenderSceneContext,
    audio_idx: int,
    rel_time: float,
    highs: float,
    onset: float,
) -> None:
    """Apply smooth monotonic cumulative drift so particles never snap backward or cover HUD."""
    start_idx = max(0, min(len(ctx.cumulative_mids) - 1, int(round(ctx.start_sec * ctx.feat_fps))))
    cur_idx = max(0, min(len(ctx.cumulative_mids) - 1, audio_idx))
    mids_integral = float(ctx.cumulative_mids[cur_idx] - ctx.cumulative_mids[start_idx]) / float(
        ctx.feat_fps
    )

    drift_y = rel_time * 0.28 + max(0.0, mids_integral) * 0.22
    drift_x = rel_time * 0.11

    new_xyz = ctx.particle_base_xyz.copy()
    bg_mask = ~ctx.particle_is_foreground
    fg_mask = ctx.particle_is_foreground

    # Background & midground particles float freely upward behind the HUD glass.
    new_xyz[bg_mask, 0] = (
        (new_xyz[bg_mask, 0] + drift_x + 0.20 * np.sin(rel_time * 1.1 + new_xyz[bg_mask, 1]) + 9.5)
        % 19.0
    ) - 9.5
    new_xyz[bg_mask, 1] = ((new_xyz[bg_mask, 1] + drift_y + 5.5) % 11.0) - 5.5

    # Foreground perimeter bokeh drifts gently horizontally along edges, never obscuring HUD text.
    new_xyz[fg_mask, 0] = ((new_xyz[fg_mask, 0] + drift_x * 1.2 + 9.0) % 18.0) - 9.0
    new_xyz[fg_mask, 1] = new_xyz[fg_mask, 1] + 0.12 * np.sin(
        rel_time * 0.9 + new_xyz[fg_mask, 0] * 0.4
    )

    p_mesh = bpy.data.objects["HZ_Particles"].data
    p_mesh.vertices.foreach_set("co", new_xyz.ravel())
    p_mesh.update()

    _set_mat_input(
        "HZ_Mat_Particles", "HZ_ParticlesEmission", "Strength", 2.0 + 1.8 * highs + 1.2 * onset
    )


def update_scene_for_time(ctx: RenderSceneContext, track_time: float) -> None:
    """Update all scene layers, Geometry Nodes attributes, progress bar, and compositor."""
    num_frames = int(ctx.features["num_frames"])
    audio_idx = max(0, min(num_frames - 1, int(round(track_time * ctx.feat_fps))))
    rel_time = max(0.0, track_time - ctx.start_sec)

    bands = np.asarray(ctx.features["fft_bands"][audio_idx], dtype=np.float32)
    peaks = np.asarray(ctx.features["fft_peaks"][audio_idx], dtype=np.float32)
    sub_bass = float(ctx.features["sub_bass"][audio_idx])
    bass = float(ctx.features["bass"][audio_idx])
    mids = float(ctx.features["mids"][audio_idx])
    highs = float(ctx.features["highs"][audio_idx])
    onset = float(ctx.features["onset_strength"][audio_idx])
    loudness = float(ctx.features["loudness"][audio_idx])

    # Camera stays 0px locked to Z=0 HUD plane; unified micro-shake runs post-HUD in Compositor.
    cam = bpy.data.objects["HZ_Camera"]
    cam.location = Vector((0.0, 0.0, CAM_DIST))
    cam.rotation_euler = Euler((0.0, 0.0, 0.0), "XYZ")

    # Backdrop zoom & luminance pulse + cover backlight pulse
    bg_scale = 1.0 + 0.032 * sub_bass + 0.015 * onset
    bpy.data.objects["HZ_Backdrop"].scale = Vector((bg_scale, bg_scale, 1.0))
    _set_mat_input(
        "HZ_Mat_Backdrop",
        "HZ_BackdropEmission",
        "Strength",
        0.58 + 0.20 * bass + 0.12 * mids + 0.10 * onset,
    )
    _set_mat_input(
        "HZ_Mat_Backdrop",
        "HZ_BackdropNoiseMap",
        "Location",
        (rel_time * 0.08, rel_time * 0.045, 0.0),
    )
    _set_mat_input("HZ_Mat_Backdrop", "HZ_BackdropWashMix", "Factor", 0.12 + 0.18 * loudness)

    bpy.data.objects["HZ_CoverArt"].scale = Vector((1.0, 1.0, 1.0))
    _set_mat_input("HZ_Mat_CoverArt", "HZ_CoverEmission", "Strength", 1.00 + 0.12 * onset)
    _set_mat_input(
        "HZ_Mat_CoverGlow", "HZ_CoverGlowEmission", "Strength", 1.1 + 1.8 * sub_bass + 1.0 * onset
    )

    _update_spectrum_ribbons(ctx, bands, peaks, mids, highs, onset, rel_time)
    _update_mini_eq_and_halo(ctx, bands, peaks, sub_bass, onset, rel_time)
    _update_particles(ctx, audio_idx, rel_time, highs, onset)

    # Live 60fps progress bar & per-second timecode overlay
    pu0, pv, pu1, _ = ctx.progress_rail
    px0, py_rail, _ = uv_to_world(pu0, pv, 0.035)
    px1, _, _ = uv_to_world(pu1, pv, 0.035)
    prog = max(0.005, min(1.0, track_time / max(ctx.duration_sec, 0.001)))
    fill_w = (px1 - px0) * prog
    bpy.data.objects["HZ_ProgressFill"].scale = Vector((fill_w, 1.0, 1.0))
    bpy.data.objects["HZ_ProgressHead"].location = Vector((px0 + fill_w, py_rail, 0.042))

    # Compositor optical reactivity (bloom_intensity=0 cleanly disables bloom & streaks)
    comp_ng = ctx.scene.compositing_node_group
    bloom_base = float(ctx.cfg.get("bloom_intensity", 0.34))
    bloom_scale = bloom_base / 0.34 if bloom_base > 0.0 else 0.0
    comp_ng.nodes["HZ_Comp_Bloom"].inputs["Strength"].default_value = bloom_scale * (
        0.20 + 0.14 * onset + 0.07 * sub_bass
    )
    comp_ng.nodes["HZ_Comp_Streaks"].inputs["Strength"].default_value = bloom_scale * (
        0.06 + 0.10 * onset
    )
    comp_ng.nodes["HZ_Comp_PostGlow"].inputs["Strength"].default_value = (
        0.05 * min(1.0, bloom_scale) if bloom_base > 0.0 else 0.0
    )

    shake_scale = float(ctx.cfg.get("bass_shake", 0.45))
    punch = max(0.0, onset - 0.20) * shake_scale
    px_scale = float(ctx.cfg["width"]) / 1920.0
    xform = comp_ng.nodes["HZ_Comp_CameraShake"]
    xform.inputs["X"].default_value = punch * 6.5 * px_scale * math.sin(rel_time * 47.0 + 0.4)
    xform.inputs["Y"].default_value = punch * 4.5 * px_scale * math.cos(rel_time * 39.0 + 1.1)
    xform.inputs["Angle"].default_value = punch * 0.0028 * math.sin(rel_time * 31.0)
    xform.inputs["Scale"].default_value = 1.010 + 0.009 * sub_bass + 0.004 * onset

    base_ca = float(ctx.cfg.get("chromatic_aberration", 0.012))
    comp_ng.nodes["HZ_Comp_LensDist"].inputs["Dispersion"].default_value = (
        base_ca * 0.25 + base_ca * 0.72 * onset + base_ca * 0.18 * sub_bass
    )

    sec_key = int(math.floor(track_time))
    if sec_key in ctx.tc_images:
        comp_ng.nodes["HZ_Comp_Timecode"].image = ctx.tc_images[sec_key]
    elif ctx.tc_images:
        nearest = min(ctx.tc_images.keys(), key=lambda k: abs(k - sec_key))
        comp_ng.nodes["HZ_Comp_Timecode"].image = ctx.tc_images[nearest]


def run_render_job(job_path: Path) -> None:
    bpy.context.preferences.filepaths.save_version = 0
    job = json.loads(job_path.read_text(encoding="utf-8"))
    features = json.loads(Path(job["audio_features_json"]).read_text(encoding="utf-8"))
    cfg = job["config"]
    mode = job["mode"]

    scene = bpy.context.scene
    tc_images = apply_static_assets_and_theme(scene, job)
    boxes = _load_layout_boxes(job)

    p_mesh = bpy.data.objects["HZ_Particles"].data
    p_buf = np.empty(len(p_mesh.vertices) * 3, dtype=np.float32)
    p_mesh.vertices.foreach_get("co", p_buf)
    particle_base_xyz = p_buf.reshape((-1, 3)).copy()
    particle_is_fg = particle_base_xyz[:, 2] > 0.5

    mids_arr = np.asarray(features["mids"], dtype=np.float64)
    cumulative_mids = np.cumsum(mids_arr)

    ctx = RenderSceneContext(
        scene=scene,
        features=features,
        cfg=cfg,
        mini_eq_box=boxes["mini_eq_box"],
        spectrum_box=boxes["spectrum_box"],
        progress_rail=boxes["progress_bar"],
        tc_images=tc_images,
        particle_base_xyz=particle_base_xyz,
        particle_is_foreground=particle_is_fg,
        cumulative_mids=cumulative_mids,
        start_sec=float(job["start_sec"]),
        duration_sec=float(features["metadata"]["duration_sec"]),
        feat_fps=int(features["fps"]),
    )

    fps = int(cfg["fps"])
    clip_duration = float(job["duration_sec"])
    save_scene_path = job.get("save_scene_blend")

    if mode == "single_frame":
        target_time = float(job.get("frame_time_sec", ctx.start_sec + clip_duration * 0.5))
        update_scene_for_time(ctx, target_time)
        if save_scene_path:
            Path(save_scene_path).parent.mkdir(parents=True, exist_ok=True)
            bpy.ops.wm.save_as_mainfile(filepath=str(Path(save_scene_path).resolve()))
        out_png = Path(job["output_path"])
        out_png.parent.mkdir(parents=True, exist_ok=True)
        scene.render.filepath = str(out_png.resolve())
        bpy.ops.render.render(write_still=True)
    elif mode == "clip":
        frames_dir = Path(job["output_dir"])
        frames_dir.mkdir(parents=True, exist_ok=True)
        total_frames = max(1, int(round(clip_duration * fps)))
        if save_scene_path:
            update_scene_for_time(ctx, ctx.start_sec + clip_duration * 0.5)
            Path(save_scene_path).parent.mkdir(parents=True, exist_ok=True)
            bpy.ops.wm.save_as_mainfile(filepath=str(Path(save_scene_path).resolve()))
        for frame_i in range(total_frames):
            frame_png = frames_dir / f"frame_{frame_i + 1:05d}.png"
            update_scene_for_time(ctx, ctx.start_sec + frame_i / float(fps))
            scene.frame_set(frame_i + 1)
            scene.render.filepath = str(frame_png.resolve())
            bpy.ops.render.render(write_still=True)
    else:
        raise ValueError(f"Unsupported render mode: {mode!r}")

    diag = {
        "blender_version": bpy.app.version_string,
        "gpu_backend": str(gpu.platform.backend_type_get()),
        "gpu_vendor": str(gpu.platform.vendor_get()),
        "gpu_renderer": str(gpu.platform.renderer_get()),
    }
    print(f"{GPU_DIAG_MARKER}{json.dumps(diag)}")


def main() -> None:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    parser = argparse.ArgumentParser(description="Render HzLoom Cyber HUD scene.")
    parser.add_argument("--job", required=True, help="Path to render_job.json")
    args = parser.parse_args(argv)
    run_render_job(Path(args.job))


if __name__ == "__main__":
    main()
