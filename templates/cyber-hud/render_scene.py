"""Drive the Cyber HUD Blender 5.1 master template with real AudioFeatures & render PNGs.

Run via Blender 5.x headless:
    blender --background templates/cyber-hud/master.blend --gpu-backend opengl \
        --python templates/cyber-hud/render_scene.py -- --job /path/to/render_job.json
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any

import bpy  # type: ignore[import-not-found]
import gpu  # type: ignore[import-not-found]
import numpy as np
from mathutils import Euler, Vector  # type: ignore[import-not-found]

WORLD_W = 16.0
WORLD_H = 9.0
CAM_DIST = 200.0 / 9.0

MINI_EQ_BOX = (0.296, 0.505, 0.374, 0.845)
SPECTRUM_BOX = (0.415, 0.435, 0.945, 0.778)
PROGRESS_RAIL = (0.415, 0.806, 0.945, 0.806)

WAVE_SAMPLES = 192
ACCENT_BARS_COUNT = 36
MINI_EQ_COUNT = 22
RADIAL_BARS_COUNT = 144

GPU_DIAG_MARKER = "__HZLOOM_RENDER_GPU__="


def uv_to_world(u: float, v: float, z: float = 0.0) -> tuple[float, float, float]:
    persp = (CAM_DIST - z) / CAM_DIST
    return ((u - 0.5) * WORLD_W * persp, (0.5 - v) * WORLD_H * persp, z)


def hex_to_linear_rgba(color_hex: str) -> tuple[float, float, float, float]:
    cleaned = color_hex.strip().lstrip("#")
    if len(cleaned) != 6:
        return (1.0, 0.08, 0.22, 1.0)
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


def apply_static_assets_and_theme(
    scene: bpy.types.Scene, job: dict[str, Any]
) -> dict[int, bpy.types.Image]:
    """Bind images, accent theme colors, resolution, and compositor defaults."""
    cfg = job["config"]
    scene.render.resolution_x = int(cfg["width"])
    scene.render.resolution_y = int(cfg["height"])
    scene.render.fps = int(cfg["fps"])
    scene.eevee.taa_render_samples = int(cfg.get("eevee_samples", 16))
    scene.render.image_settings.compression = 15

    accent_lin = hex_to_linear_rgba(cfg.get("accent_color", "#FF2244"))
    secondary_lin = hex_to_linear_rgba(cfg.get("secondary_color", "#38E4FF"))

    # Bind 3D image textures
    bg_img = load_image_srgb(job["background_png"])
    bp_img = load_image_srgb(job["backplate_png"])
    cov_img = load_image_srgb(job["cover_png"])
    fg_img = load_image_srgb(job["foreground_png"])

    bpy.data.materials["HZ_Mat_Backdrop"].node_tree.nodes["HZ_BackdropImage"].image = bg_img
    bpy.data.materials["HZ_Mat_HudBackplate"].node_tree.nodes["HZ_BackplateImage"].image = bp_img
    bpy.data.materials["HZ_Mat_CoverArt"].node_tree.nodes["HZ_CoverImage"].image = cov_img

    # Apply rich saturated accent colors (keep crimson deep & vivid under AgX Punchy!)
    pure_accent = (accent_lin[0], accent_lin[1] * 0.35, accent_lin[2] * 0.45, 1.0)
    deep_accent = (pure_accent[0] * 0.40, pure_accent[1] * 0.20, pure_accent[2] * 0.25, 1.0)
    wb_ramp = bpy.data.materials["HZ_Mat_WaveBack"].node_tree.nodes["HZ_WaveBackRamp"].color_ramp
    wb_ramp.elements[0].color = deep_accent
    wb_ramp.elements[1].color = pure_accent

    el_ramp = (
        bpy.data.materials["HZ_Mat_ElectricLine"].node_tree.nodes["HZ_ElectricLineRamp"].color_ramp
    )
    el_ramp.elements[0].color = pure_accent

    rad_ramp = (
        bpy.data.materials["HZ_Mat_RadialHalo"].node_tree.nodes["HZ_RadialHaloRamp"].color_ramp
    )
    rad_ramp.elements[0].color = pure_accent
    rad_ramp.elements[1].color = (
        min(1.0, pure_accent[0] * 0.95 + 0.12),
        min(1.0, pure_accent[1] * 0.95 + 0.14),
        min(1.0, pure_accent[2] * 0.95 + 0.14),
        1.0,
    )

    bg_ramp = (
        bpy.data.materials["HZ_Mat_Backdrop"].node_tree.nodes["HZ_BackdropAccentRamp"].color_ramp
    )
    bg_ramp.elements[1].color = pure_accent

    bpy.data.materials["HZ_Mat_CoverGlow"].node_tree.nodes["HZ_CoverGlowEmission"].inputs[
        "Color"
    ].default_value = pure_accent
    bpy.data.materials["HZ_Mat_MiniEQCaps"].node_tree.nodes["HZ_MiniEQCapEmission"].inputs[
        "Color"
    ].default_value = pure_accent
    bpy.data.materials["HZ_Mat_ProgressFill"].node_tree.nodes["HZ_ProgressFillEmission"].inputs[
        "Color"
    ].default_value = pure_accent

    p_ramp = bpy.data.materials["HZ_Mat_Particles"].node_tree.nodes["HZ_ParticlesRamp"].color_ramp
    p_ramp.elements[0].color = pure_accent
    p_ramp.elements[2].color = secondary_lin

    # Bind compositor foreground & load per-second timecode overlays
    comp_ng = scene.compositing_node_group
    comp_ng.nodes["HZ_Comp_HudForeground"].image = fg_img
    comp_ng.nodes["HZ_Comp_Bloom"].inputs["Strength"].default_value = float(
        cfg.get("bloom_intensity", 0.55)
    )

    tc_images: dict[int, bpy.types.Image] = {}
    for sec_str, tc_path in job["timecode_pngs"].items():
        tc_images[int(sec_str)] = load_image_srgb(tc_path)
    return tc_images


def update_scene_for_frame(
    scene: bpy.types.Scene,
    audio_idx: int,
    rel_time: float,
    track_time: float,
    duration_sec: float,
    features: dict[str, Any],
    cfg: dict[str, Any],
    tc_images: dict[int, bpy.types.Image],
    particle_base_xyz: np.ndarray,
) -> None:
    """Update Geometry Nodes attributes, spectrum ribbons, particles, camera, and compositor."""
    num_frames = int(features["num_frames"])
    idx = max(0, min(num_frames - 1, audio_idx))

    bands = np.asarray(features["fft_bands"][idx], dtype=np.float32)
    peaks = np.asarray(features["fft_peaks"][idx], dtype=np.float32)
    sub_bass = float(features["sub_bass"][idx])
    bass = float(features["bass"][idx])
    mids = float(features["mids"][idx])
    highs = float(features["highs"][idx])
    onset = float(features["onset_strength"][idx])
    loudness = float(features["loudness"][idx])

    # ------------------------------------------------------------------
    # 1. Camera Locked 0px to HUD Plane (Kick Shake Applied Post-HUD in Compositor!)
    # ------------------------------------------------------------------
    cam = bpy.data.objects["HZ_Camera"]
    cam.location = Vector((0.0, 0.0, CAM_DIST))
    cam.rotation_euler = Euler((0.0, 0.0, 0.0), "XYZ")

    # ------------------------------------------------------------------
    # 2. Backdrop Bass Zoom, Luminance Pulse & Procedural Light Drift
    # ------------------------------------------------------------------
    bg_obj = bpy.data.objects["HZ_Backdrop"]
    bg_scale = 1.0 + 0.032 * sub_bass + 0.015 * onset
    bg_obj.scale = Vector((bg_scale, bg_scale, 1.0))
    bg_nt = bpy.data.materials["HZ_Mat_Backdrop"].node_tree
    bg_nt.nodes["HZ_BackdropEmission"].inputs["Strength"].default_value = (
        0.58 + 0.20 * bass + 0.12 * mids + 0.10 * onset
    )
    bg_nt.nodes["HZ_BackdropNoiseMap"].inputs["Location"].default_value = (
        rel_time * 0.08,
        rel_time * 0.045,
        0.0,
    )
    bg_nt.nodes["HZ_BackdropWashMix"].inputs["Factor"].default_value = 0.12 + 0.18 * loudness

    # Cover stays flush inside its white border while glowing subtly on kicks
    cov_obj = bpy.data.objects["HZ_CoverArt"]
    cov_obj.scale = Vector((1.0, 1.0, 1.0))
    bpy.data.materials["HZ_Mat_CoverArt"].node_tree.nodes["HZ_CoverEmission"].inputs[
        "Strength"
    ].default_value = 1.00 + 0.12 * onset
    bpy.data.materials["HZ_Mat_CoverGlow"].node_tree.nodes["HZ_CoverGlowEmission"].inputs[
        "Strength"
    ].default_value = 1.1 + 1.8 * sub_bass + 1.0 * onset

    # ------------------------------------------------------------------
    # 3. Main Right-HUD Multi-Layer Spectrum Ribbons (sculpted like ref-01!)
    # ------------------------------------------------------------------
    su0, sv0, su1, sv1 = SPECTRUM_BOX
    sx0, sy_top, _ = uv_to_world(su0, sv0, 0.0)
    sx1, sy_base, _ = uv_to_world(su1, sv1, 0.0)
    max_h = sy_top - sy_base

    x_norm = np.linspace(0.0, 1.0, WAVE_SAMPLES, dtype=np.float32)

    # Sculpted Avee-Player-inspired crimson peak silhouette: strong dramatic bass & treble swoops
    # dipping cleanly through lower-mids so crimson and white waves weave expressively!
    back_shape = (
        0.55
        + 0.60 * np.exp(-((x_norm - 0.06) ** 2) / 0.025)
        + 0.45 * np.exp(-((x_norm - 0.96) ** 2) / 0.018)
    )
    peak_curve = smooth_resample(peaks, WAVE_SAMPLES, passes=10)
    back_norm = np.tanh(0.06 + peak_curve * back_shape * 0.85) * 0.78
    back_heights = np.clip(back_norm, 0.04, 0.82) * max_h

    wb_mesh = bpy.data.objects["HZ_SpecWave_Back"].data
    wb_coords = np.empty(WAVE_SAMPLES * 2 * 3, dtype=np.float32)
    wb_mesh.vertices.foreach_get("co", wb_coords)
    wb_xyz = wb_coords.reshape((-1, 3))
    wb_xyz[1::2, 1] = sy_base + back_heights
    wb_mesh.vertices.foreach_set("co", wb_xyz.ravel())
    wb_mesh.update()

    # Foreground silky pure-white smooth wave: lower valley in bass-mid, lush rolling crest in mids!
    front_shape = (
        0.38
        + 0.48 * np.exp(-((x_norm - 0.02) ** 2) / 0.014)
        + 0.34 * np.exp(-((x_norm - 0.56) ** 2) / 0.045)
        + 0.30 * np.exp(-((x_norm - 0.95) ** 2) / 0.015)
    )
    band_curve = smooth_resample(bands, WAVE_SAMPLES, passes=12)
    front_norm = np.tanh(0.04 + band_curve * front_shape * 0.72) * 0.54
    front_heights = np.clip(front_norm, 0.03, 0.58) * max_h

    wf_mesh = bpy.data.objects["HZ_SpecWave_Front"].data
    wf_coords = np.empty(WAVE_SAMPLES * 2 * 3, dtype=np.float32)
    wf_mesh.vertices.foreach_get("co", wf_coords)
    wf_xyz = wf_coords.reshape((-1, 3))
    wf_xyz[1::2, 1] = sy_base + front_heights
    wf_mesh.vertices.foreach_set("co", wf_xyz.ravel())
    wf_mesh.update()

    # High-frequency electric seismic trace floating above waves (soft-capped, no flat clip).
    raw_hi = np.interp(x_norm, np.linspace(0.0, 1.0, bands.shape[0]), bands).astype(np.float32)
    jagged = (
        np.sin(x_norm * 145.0 + rel_time * 16.0) * 0.52
        + np.cos(x_norm * 265.0 - rel_time * 24.0) * 0.33
        + np.sin(x_norm * 410.0 + rel_time * 11.0) * 0.15
    ).astype(np.float32)
    base_floor = np.maximum(back_heights * 0.85, front_heights * 1.15)
    shimmer_span = (0.06 + 0.24 * highs + 0.16 * mids) * (0.25 + 0.75 * raw_hi) * max_h
    raw_trace = base_floor + (0.18 + 0.82 * np.abs(jagged)) * shimmer_span
    # Smooth soft compression below ceiling so trace NEVER flat-tops!
    line_y = sy_base + max_h * 0.94 * np.tanh(raw_trace / (max_h * 0.88))
    thickness = 0.014 + 0.008 * highs

    el_mesh = bpy.data.objects["HZ_SpecLine_Electric"].data
    el_coords = np.empty(WAVE_SAMPLES * 2 * 3, dtype=np.float32)
    el_mesh.vertices.foreach_get("co", el_coords)
    el_xyz = el_coords.reshape((-1, 3))
    el_xyz[0::2, 1] = line_y - thickness * 0.5
    el_xyz[1::2, 1] = line_y + thickness * 0.5
    el_mesh.vertices.foreach_set("co", el_xyz.ravel())
    el_mesh.update()

    # ------------------------------------------------------------------
    # 4. Sparse Sculpted Bass/Transient Vertical Accent Bars (varied hero needles, no flat roof!)
    # ------------------------------------------------------------------
    ab_x = np.linspace(0.0, 1.0, ACCENT_BARS_COUNT, dtype=np.float32)
    ab_vals = np.interp(
        ab_x,
        np.linspace(0.0, 1.0, bands.shape[0], dtype=np.float32),
        bands,
    ).astype(np.float32)
    # Local peak emphasis + organic taper so 1-2 hero spikes soar while neighbors step down.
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

    # ------------------------------------------------------------------
    # 5. Left Compact Vertical Mini-EQ + Floating Crimson Peak Caps
    # ------------------------------------------------------------------
    _, mv0, _, mv1 = MINI_EQ_BOX
    _, my_top, _ = uv_to_world(MINI_EQ_BOX[0], mv0, 0.02)
    _, my_base, _ = uv_to_world(MINI_EQ_BOX[0], mv1, 0.02)
    m_max_h = my_top - my_base

    # Sculpted profile peaking toward right side of mini-EQ (matching ref-01 visual wedge!).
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

    # ------------------------------------------------------------------
    # 6. Giant Outer 3D Radial Spectrum Halo (Geometry Nodes)
    # ------------------------------------------------------------------
    # Mirrored symmetry around full circle so left and right screen arcs both stay kinetic!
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

    # ------------------------------------------------------------------
    # 7. 3D Floating Bokeh & Ember Particles Drift
    # ------------------------------------------------------------------
    p_mesh = bpy.data.objects["HZ_Particles"].data
    drift_y = rel_time * (0.28 + 0.14 * mids)
    drift_x = rel_time * 0.11
    new_xyz = particle_base_xyz.copy()
    # Wrap smoothly inside depth frustum with subtle horizontal swirl.
    new_xyz[:, 0] = (
        (new_xyz[:, 0] + drift_x + 0.22 * np.sin(rel_time * 1.2 + new_xyz[:, 1]) + 9.5) % 19.0
    ) - 9.5
    new_xyz[:, 1] = ((new_xyz[:, 1] + drift_y + 5.5) % 11.0) - 5.5
    p_mesh.vertices.foreach_set("co", new_xyz.ravel())
    p_mesh.update()

    bpy.data.materials["HZ_Mat_Particles"].node_tree.nodes["HZ_ParticlesEmission"].inputs[
        "Strength"
    ].default_value = 2.0 + 1.8 * highs + 1.2 * onset

    # ------------------------------------------------------------------
    # 8. Live 60fps Progress Bar & Per-Second Timecode Swap
    # ------------------------------------------------------------------
    pu0, pv, pu1, _ = PROGRESS_RAIL
    px0, py_rail, _ = uv_to_world(pu0, pv, 0.035)
    px1, _, _ = uv_to_world(pu1, pv, 0.035)
    prog = max(0.005, min(1.0, track_time / max(duration_sec, 0.001)))
    fill_w = (px1 - px0) * prog

    bpy.data.objects["HZ_ProgressFill"].scale = Vector((fill_w, 1.0, 1.0))
    bpy.data.objects["HZ_ProgressHead"].location = Vector((px0 + fill_w, py_rail, 0.042))

    # ------------------------------------------------------------------
    # 9. Compositor Optical Reactivity + Unified Camera Micro-Shake & Breathing Zoom
    # ------------------------------------------------------------------
    comp_ng = scene.compositing_node_group
    base_bloom = float(cfg.get("bloom_intensity", 0.34))
    comp_ng.nodes["HZ_Comp_Bloom"].inputs["Strength"].default_value = (
        base_bloom * 0.58 + 0.14 * onset + 0.07 * sub_bass
    )
    comp_ng.nodes["HZ_Comp_Streaks"].inputs["Strength"].default_value = 0.06 + 0.10 * onset

    shake_scale = float(cfg.get("bass_shake", 0.45))
    punch = max(0.0, onset - 0.20) * shake_scale
    px_scale = float(cfg["width"]) / 1920.0
    xform = comp_ng.nodes["HZ_Comp_CameraShake"]
    xform.inputs["X"].default_value = punch * 6.5 * px_scale * math.sin(rel_time * 47.0 + 0.4)
    xform.inputs["Y"].default_value = punch * 4.5 * px_scale * math.cos(rel_time * 39.0 + 1.1)
    xform.inputs["Angle"].default_value = punch * 0.0028 * math.sin(rel_time * 31.0)
    xform.inputs["Scale"].default_value = 1.010 + 0.009 * sub_bass + 0.004 * onset

    base_ca = float(cfg.get("chromatic_aberration", 0.012))
    comp_ng.nodes["HZ_Comp_LensDist"].inputs["Dispersion"].default_value = (
        base_ca * 0.25 + base_ca * 0.72 * onset + base_ca * 0.18 * sub_bass
    )

    sec_key = int(math.floor(track_time))
    if sec_key in tc_images:
        comp_ng.nodes["HZ_Comp_Timecode"].image = tc_images[sec_key]
    elif tc_images:
        nearest = min(tc_images.keys(), key=lambda k: abs(k - sec_key))
        comp_ng.nodes["HZ_Comp_Timecode"].image = tc_images[nearest]


def run_render_job(job_path: Path) -> None:
    job = json.loads(job_path.read_text(encoding="utf-8"))
    features = json.loads(Path(job["audio_features_json"]).read_text(encoding="utf-8"))
    cfg = job["config"]
    mode = job["mode"]  # "single_frame" or "clip"

    scene = bpy.context.scene
    tc_images = apply_static_assets_and_theme(scene, job)

    # Snapshot initial 3D particle positions for deterministic drift across frames.
    p_mesh = bpy.data.objects["HZ_Particles"].data
    p_buf = np.empty(len(p_mesh.vertices) * 3, dtype=np.float32)
    p_mesh.vertices.foreach_get("co", p_buf)
    particle_base_xyz = p_buf.reshape((-1, 3)).copy()

    fps = int(cfg["fps"])
    feat_fps = int(features["fps"])
    duration_sec = float(features["metadata"]["duration_sec"])
    start_sec = float(job["start_sec"])
    clip_duration = float(job["duration_sec"])

    save_scene_path = job.get("save_scene_blend")

    if mode == "single_frame":
        target_time = float(job.get("frame_time_sec", start_sec + clip_duration * 0.5))
        audio_idx = int(round(target_time * feat_fps))
        update_scene_for_frame(
            scene=scene,
            audio_idx=audio_idx,
            rel_time=max(0.0, target_time - start_sec),
            track_time=target_time,
            duration_sec=duration_sec,
            features=features,
            cfg=cfg,
            tc_images=tc_images,
            particle_base_xyz=particle_base_xyz,
        )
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
        skip_existing = bool(job.get("skip_existing", False))

        # Save an inspectable mid-climax scene.blend once for Blender Escape Hatch verification.
        if save_scene_path:
            mid_t = start_sec + clip_duration * 0.5
            update_scene_for_frame(
                scene=scene,
                audio_idx=int(round(mid_t * feat_fps)),
                rel_time=clip_duration * 0.5,
                track_time=mid_t,
                duration_sec=duration_sec,
                features=features,
                cfg=cfg,
                tc_images=tc_images,
                particle_base_xyz=particle_base_xyz,
            )
            Path(save_scene_path).parent.mkdir(parents=True, exist_ok=True)
            bpy.ops.wm.save_as_mainfile(filepath=str(Path(save_scene_path).resolve()))

        for frame_i in range(total_frames):
            frame_png = frames_dir / f"frame_{frame_i + 1:05d}.png"
            if skip_existing and frame_png.is_file() and frame_png.stat().st_size > 1024:
                continue
            rel_t = frame_i / float(fps)
            track_t = start_sec + rel_t
            audio_idx = int(round(track_t * feat_fps))
            update_scene_for_frame(
                scene=scene,
                audio_idx=audio_idx,
                rel_time=rel_t,
                track_time=track_t,
                duration_sec=duration_sec,
                features=features,
                cfg=cfg,
                tc_images=tc_images,
                particle_base_xyz=particle_base_xyz,
            )
            scene.frame_set(frame_i + 1)
            scene.render.filepath = str(frame_png.resolve())
            bpy.ops.render.render(write_still=True)
    else:
        raise ValueError(f"Unsupported render mode: {mode!r}")

    # Emit runtime GPU confirmation after actual EEVEE render completes.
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
