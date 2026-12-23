"""Build the Blender 5.x Anime Ambient Glow master template (`master.blend`).

Reference Style 02 (ref-02-anime-ambient.jpg):
- Crisp full-bleed illustration backdrop with subtle AgX color fidelity
- Ethereal center-horizon optical light orb, volumetric vertical light ray, and 3D orbital arcs
- Sleek translucent white/ice-blue bottom-left vertical spectrum bars with subtle floor reflection
- Full 4-style spectrum support (bars / waveform / radial / particles) + alpha-blended cover slot
- 3D floating stardust & DOF bokeh particles + Blender 5.x GPU Compositor (Bloom, Streaks, PostGlow)

Run via Blender 5.x headless:
    blender --background --factory-startup --python templates/anime-ambient/build_template.py -- \
        --output templates/anime-ambient/master.blend
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sys
from pathlib import Path
from typing import Any

import bpy
from mathutils import Euler, Vector

WORLD_W = 16.0
WORLD_H = 9.0
CAM_DIST = 200.0 / 9.0

BARS_STYLE_COUNT = 56
WAVE_SAMPLES = 192
ACCENT_BARS_COUNT = 36
RADIAL_STYLE_COUNT = 128
SPEC_PARTICLES_COUNT = 160
AMBIENT_PARTICLE_COUNT = 110


def _load_manifest_boxes() -> dict[str, tuple[float, float, float, float]]:
    manifest_path = Path(__file__).resolve().parent / "manifest.json"
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    layout = data["layout"]
    return {
        key: (rect["x"], rect["y"], rect["x"] + rect["w"], rect["y"] + rect["h"])
        for key, rect in layout.items()
    }


_BOXES = _load_manifest_boxes()
COVER_BOX = _BOXES["cover_box"]
SPECTRUM_BOX = _BOXES["spectrum_box"]
PROGRESS_RAIL = _BOXES["progress_bar"]


def uv_to_world(u: float, v: float, z: float = 0.0) -> tuple[float, float, float]:
    persp = (CAM_DIST - z) / CAM_DIST
    return ((u - 0.5) * WORLD_W * persp, (0.5 - v) * WORLD_H * persp, z)


def make_collection(name: str) -> Any:
    coll = bpy.data.collections.new(name)
    bpy.context.scene.collection.children.link(coll)
    return coll


def link_to_collection(obj: Any, coll: Any) -> None:
    for existing in list(obj.users_collection):
        existing.objects.unlink(obj)
    coll.objects.link(obj)


def create_plane(
    name: str,
    width: float,
    height: float,
    location: tuple[float, float, float],
    coll: Any,
) -> Any:
    mesh = bpy.data.meshes.new(f"{name}_Mesh")
    hw, hh = width * 0.5, height * 0.5
    verts = [(-hw, -hh, 0.0), (hw, -hh, 0.0), (hw, hh, 0.0), (-hw, hh, 0.0)]
    mesh.from_pydata(verts, [], [(0, 1, 2, 3)])
    uv_layer = mesh.uv_layers.new(name="UVMap")
    for idx, uv in enumerate(((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0))):
        uv_layer.data[idx].uv = uv
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    obj.location = Vector(location)
    link_to_collection(obj, coll)
    return obj


def create_orbital_arcs_mesh(name: str, coll: Any, mat: Any) -> Any:
    """Create delicate 3D sweeping luminous orbital ribbon trails around the center optical orb."""
    mesh = bpy.data.meshes.new(f"{name}_Mesh")
    verts: list[tuple[float, float, float]] = []
    faces: list[tuple[int, int, int, int]] = []
    uv_per_vert: list[tuple[float, float]] = []

    arc_specs = [
        # (rx, ry, z_tilt, tilt_x, tilt_y, start_deg, end_deg, ribbon_w, segs)
        (2.35, 2.05, 0.18, 0.25, -0.18, -35.0, 215.0, 0.022, 72),
        (3.10, 2.60, -0.12, -0.32, 0.22, 110.0, 340.0, 0.017, 72),
        (4.15, 3.10, 0.28, 0.42, 0.15, -10.0, 175.0, 0.014, 72),
        (5.40, 2.20, -0.25, 0.65, -0.22, 140.0, 325.0, 0.016, 72),
    ]

    v_offset = 0
    for rx, ry, z_amp, tx, ty, a0_deg, a1_deg, half_w, segs in arc_specs:
        rot = Euler((tx, ty, 0.0), "XYZ").to_matrix()
        for i in range(segs):
            t = i / float(segs - 1)
            ang = math.radians(a0_deg + (a1_deg - a0_deg) * t)
            # Smoothly taper ribbon thickness to 0 at both endpoints
            taper = math.sin(math.pi * t) ** 0.75
            w_local = half_w * taper

            cx, cy = rx * math.cos(ang), ry * math.sin(ang)
            cz = z_amp * math.sin(ang * 2.0)
            nx, ny = math.cos(ang), math.sin(ang)

            p_in = rot @ Vector((cx - nx * w_local, cy - ny * w_local, cz))
            p_out = rot @ Vector((cx + nx * w_local, cy + ny * w_local, cz))
            verts.append((p_in.x, p_in.y, p_in.z))
            verts.append((p_out.x, p_out.y, p_out.z))
            uv_per_vert.append((t, 0.0))
            uv_per_vert.append((t, 1.0))

        for i in range(segs - 1):
            b0 = v_offset + i * 2
            faces.append((b0, b0 + 2, b0 + 3, b0 + 1))
        v_offset += segs * 2

    mesh.from_pydata(verts, [], faces)
    uv_layer = mesh.uv_layers.new(name="UVMap")
    for poly in mesh.polygons:
        for li in poly.loop_indices:
            vi = mesh.loops[li].vertex_index
            uv_layer.data[li].uv = uv_per_vert[vi]
    mesh.update()

    obj = bpy.data.objects.new(name, mesh)
    obj.location = Vector((-0.08, -0.05, -0.58))
    obj.data.materials.append(mat)
    link_to_collection(obj, coll)
    return obj


def _make_attr_bar_material(
    name: str,
    ramp_name: str,
    c0: tuple[float, float, float, float],
    c1: tuple[float, float, float, float],
    min_str: float,
    max_str: float,
    alpha: float = 1.0,
) -> Any:
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    if alpha < 0.999 and hasattr(mat, "surface_render_method"):
        mat.surface_render_method = "BLENDED"
    nt = mat.node_tree
    nt.nodes.clear()
    attr = nt.nodes.new("ShaderNodeAttribute")
    attr.attribute_name = "bar_energy"
    ramp = nt.nodes.new("ShaderNodeValToRGB")
    ramp.name = ramp_name
    ramp.color_ramp.elements[0].position = 0.0
    ramp.color_ramp.elements[0].color = c0
    ramp.color_ramp.elements[1].position = 0.88
    ramp.color_ramp.elements[1].color = c1
    mr = nt.nodes.new("ShaderNodeMapRange")
    mr.inputs["From Min"].default_value = 0.0
    mr.inputs["From Max"].default_value = 1.0
    mr.inputs["To Min"].default_value = min_str
    mr.inputs["To Max"].default_value = max_str
    emit = nt.nodes.new("ShaderNodeEmission")
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    nt.links.new(attr.outputs["Fac"], ramp.inputs["Fac"])
    nt.links.new(attr.outputs["Fac"], mr.inputs["Value"])
    nt.links.new(ramp.outputs["Color"], emit.inputs["Color"])
    nt.links.new(mr.outputs["Result"], emit.inputs["Strength"])
    if alpha < 0.999:
        transp = nt.nodes.new("ShaderNodeBsdfTransparent")
        mix_s = nt.nodes.new("ShaderNodeMixShader")
        mix_s.inputs["Fac"].default_value = alpha
        nt.links.new(transp.outputs["BSDF"], mix_s.inputs[1])
        nt.links.new(emit.outputs["Emission"], mix_s.inputs[2])
        nt.links.new(mix_s.outputs["Shader"], out.inputs["Surface"])
    else:
        nt.links.new(emit.outputs["Emission"], out.inputs["Surface"])
    return mat


def build_materials() -> dict[str, Any]:
    mats: dict[str, Any] = {}

    # 1. Crisp Full-Bleed Illustration Backdrop Material (faithful AgX artwork luminance)
    m_bg = bpy.data.materials.new("HZ_Mat_Backdrop")
    m_bg.use_nodes = True
    nt = m_bg.node_tree
    nt.nodes.clear()
    tc = nt.nodes.new("ShaderNodeTexCoord")
    img_node = nt.nodes.new("ShaderNodeTexImage")
    img_node.name = "HZ_BackdropImage"
    img_node.extension = "EXTEND"

    mapping = nt.nodes.new("ShaderNodeMapping")
    mapping.name = "HZ_BackdropNoiseMap"
    noise = nt.nodes.new("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value = 2.6
    noise.inputs["Detail"].default_value = 3.0
    noise.inputs["Roughness"].default_value = 0.50

    ramp = nt.nodes.new("ShaderNodeValToRGB")
    ramp.name = "HZ_BackdropAccentRamp"
    ramp.color_ramp.elements[0].position = 0.48
    ramp.color_ramp.elements[0].color = (0.0, 0.0, 0.0, 1.0)
    ramp.color_ramp.elements[1].position = 0.85
    ramp.color_ramp.elements[1].color = (0.15, 0.56, 1.0, 1.0)

    mix_wash = nt.nodes.new("ShaderNodeMix")
    mix_wash.data_type = "RGBA"
    mix_wash.blend_type = "ADD"
    mix_wash.inputs["Factor"].default_value = 0.04
    mix_wash.name = "HZ_BackdropWashMix"

    emit = nt.nodes.new("ShaderNodeEmission")
    emit.name = "HZ_BackdropEmission"
    emit.inputs["Strength"].default_value = 0.96
    out = nt.nodes.new("ShaderNodeOutputMaterial")

    nt.links.new(tc.outputs["UV"], img_node.inputs["Vector"])
    nt.links.new(tc.outputs["UV"], mapping.inputs["Vector"])
    nt.links.new(mapping.outputs["Vector"], noise.inputs["Vector"])
    nt.links.new(noise.outputs["Fac"], ramp.inputs["Fac"])
    nt.links.new(img_node.outputs["Color"], mix_wash.inputs[6])
    nt.links.new(ramp.outputs["Color"], mix_wash.inputs[7])
    nt.links.new(mix_wash.outputs[2], emit.inputs["Color"])
    nt.links.new(emit.outputs["Emission"], out.inputs["Surface"])
    mats["backdrop"] = m_bg

    # 2. HUD Backplate (transparent unless user switches text_overlay to HUD)
    m_bp = bpy.data.materials.new("HZ_Mat_HudBackplate")
    m_bp.use_nodes = True
    if hasattr(m_bp, "surface_render_method"):
        m_bp.surface_render_method = "BLENDED"
    nt = m_bp.node_tree
    nt.nodes.clear()
    tex_bp = nt.nodes.new("ShaderNodeTexImage")
    tex_bp.name = "HZ_BackplateImage"
    transp = nt.nodes.new("ShaderNodeBsdfTransparent")
    emit_bp = nt.nodes.new("ShaderNodeEmission")
    emit_bp.inputs["Strength"].default_value = 1.0
    mix_s = nt.nodes.new("ShaderNodeMixShader")
    out_bp = nt.nodes.new("ShaderNodeOutputMaterial")
    nt.links.new(tex_bp.outputs["Color"], emit_bp.inputs["Color"])
    nt.links.new(tex_bp.outputs["Alpha"], mix_s.inputs["Fac"])
    nt.links.new(transp.outputs["BSDF"], mix_s.inputs[1])
    nt.links.new(emit_bp.outputs["Emission"], mix_s.inputs[2])
    nt.links.new(mix_s.outputs["Shader"], out_bp.inputs["Surface"])
    mats["backplate"] = m_bp

    # 3. Alpha-Blended Cover Art (supports square and circular alpha masks cleanly)
    m_cov = bpy.data.materials.new("HZ_Mat_CoverArt")
    m_cov.use_nodes = True
    if hasattr(m_cov, "surface_render_method"):
        m_cov.surface_render_method = "BLENDED"
    nt = m_cov.node_tree
    nt.nodes.clear()
    tex_cov = nt.nodes.new("ShaderNodeTexImage")
    tex_cov.name = "HZ_CoverImage"
    transp_cov = nt.nodes.new("ShaderNodeBsdfTransparent")
    emit_cov = nt.nodes.new("ShaderNodeEmission")
    emit_cov.name = "HZ_CoverEmission"
    emit_cov.inputs["Strength"].default_value = 1.05
    mix_cov = nt.nodes.new("ShaderNodeMixShader")
    mix_cov.name = "HZ_CoverAlphaMix"
    out_cov = nt.nodes.new("ShaderNodeOutputMaterial")
    nt.links.new(tex_cov.outputs["Color"], emit_cov.inputs["Color"])
    nt.links.new(tex_cov.outputs["Alpha"], mix_cov.inputs["Fac"])
    nt.links.new(transp_cov.outputs["BSDF"], mix_cov.inputs[1])
    nt.links.new(emit_cov.outputs["Emission"], mix_cov.inputs[2])
    nt.links.new(mix_cov.outputs["Shader"], out_cov.inputs["Surface"])
    mats["cover"] = m_cov

    # 4. Soft Radial Cover Halo
    m_cg = bpy.data.materials.new("HZ_Mat_CoverGlow")
    m_cg.use_nodes = True
    if hasattr(m_cg, "surface_render_method"):
        m_cg.surface_render_method = "BLENDED"
    nt = m_cg.node_tree
    nt.nodes.clear()
    tc = nt.nodes.new("ShaderNodeTexCoord")
    grad = nt.nodes.new("ShaderNodeTexGradient")
    grad.gradient_type = "QUADRATIC_SPHERE"
    map_g = nt.nodes.new("ShaderNodeMapping")
    map_g.inputs["Location"].default_value = (-1.0, -1.0, 0.0)
    map_g.inputs["Scale"].default_value = (2.0, 2.0, 1.0)
    emit_cg = nt.nodes.new("ShaderNodeEmission")
    emit_cg.name = "HZ_CoverGlowEmission"
    emit_cg.inputs["Color"].default_value = (0.35, 0.72, 1.0, 1.0)
    emit_cg.inputs["Strength"].default_value = 2.2
    transp_cg = nt.nodes.new("ShaderNodeBsdfTransparent")
    mix_cg = nt.nodes.new("ShaderNodeMixShader")
    math_mul = nt.nodes.new("ShaderNodeMath")
    math_mul.operation = "MULTIPLY"
    math_mul.inputs[1].default_value = 0.48
    out_cg = nt.nodes.new("ShaderNodeOutputMaterial")
    nt.links.new(tc.outputs["UV"], map_g.inputs["Vector"])
    nt.links.new(map_g.outputs["Vector"], grad.inputs["Vector"])
    nt.links.new(grad.outputs["Fac"], math_mul.inputs[0])
    nt.links.new(math_mul.outputs["Value"], mix_cg.inputs["Fac"])
    nt.links.new(transp_cg.outputs["BSDF"], mix_cg.inputs[1])
    nt.links.new(emit_cg.outputs["Emission"], mix_cg.inputs[2])
    nt.links.new(mix_cg.outputs["Shader"], out_cg.inputs["Surface"])
    mats["cover_glow"] = m_cg

    # 5. Ethereal Center Optical Orb (tight white-hot star core + rich sapphire-cyan halo)
    m_orb = bpy.data.materials.new("HZ_Mat_AmbientOrb")
    m_orb.use_nodes = True
    if hasattr(m_orb, "surface_render_method"):
        m_orb.surface_render_method = "BLENDED"
    nt = m_orb.node_tree
    nt.nodes.clear()
    tc = nt.nodes.new("ShaderNodeTexCoord")
    map_o = nt.nodes.new("ShaderNodeMapping")
    map_o.inputs["Location"].default_value = (-1.0, -1.0, 0.0)
    map_o.inputs["Scale"].default_value = (2.0, 2.0, 1.0)
    grad_o = nt.nodes.new("ShaderNodeTexGradient")
    grad_o.gradient_type = "QUADRATIC_SPHERE"
    pow_o = nt.nodes.new("ShaderNodeMath")
    pow_o.operation = "POWER"
    pow_o.inputs[1].default_value = 4.4
    mul_o = nt.nodes.new("ShaderNodeMath")
    mul_o.operation = "MULTIPLY"
    mul_o.inputs[1].default_value = 0.80
    ramp_o = nt.nodes.new("ShaderNodeValToRGB")
    ramp_o.name = "HZ_AmbientOrbRamp"
    ramp_o.color_ramp.elements[0].position = 0.0
    ramp_o.color_ramp.elements[0].color = (0.04, 0.22, 0.95, 1.0)
    e_omid = ramp_o.color_ramp.elements.new(0.42)
    e_omid.color = (0.20, 0.62, 1.0, 1.0)
    ramp_o.color_ramp.elements[2].position = 0.82
    ramp_o.color_ramp.elements[2].color = (0.96, 0.99, 1.0, 1.0)
    emit_o = nt.nodes.new("ShaderNodeEmission")
    emit_o.name = "HZ_AmbientOrbEmission"
    emit_o.inputs["Strength"].default_value = 3.4
    transp_o = nt.nodes.new("ShaderNodeBsdfTransparent")
    mix_o = nt.nodes.new("ShaderNodeMixShader")
    out_o = nt.nodes.new("ShaderNodeOutputMaterial")
    nt.links.new(tc.outputs["UV"], map_o.inputs["Vector"])
    nt.links.new(map_o.outputs["Vector"], grad_o.inputs["Vector"])
    nt.links.new(grad_o.outputs["Fac"], pow_o.inputs[0])
    nt.links.new(grad_o.outputs["Fac"], ramp_o.inputs["Fac"])
    nt.links.new(pow_o.outputs["Value"], mul_o.inputs[0])
    nt.links.new(mul_o.outputs["Value"], mix_o.inputs["Fac"])
    nt.links.new(ramp_o.outputs["Color"], emit_o.inputs["Color"])
    nt.links.new(transp_o.outputs["BSDF"], mix_o.inputs[1])
    nt.links.new(emit_o.outputs["Emission"], mix_o.inputs[2])
    nt.links.new(mix_o.outputs["Shader"], out_o.inputs["Surface"])
    mats["ambient_orb"] = m_orb

    # 6. Vertical Volumetric Light Shaft (ref-02 ascending horizon light beam)
    m_ray = bpy.data.materials.new("HZ_Mat_AmbientRay")
    m_ray.use_nodes = True
    if hasattr(m_ray, "surface_render_method"):
        m_ray.surface_render_method = "BLENDED"
    nt = m_ray.node_tree
    nt.nodes.clear()
    tc = nt.nodes.new("ShaderNodeTexCoord")
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    # Horizontal soft Gaussian-like falloff centered at U=0.5
    sub_x = nt.nodes.new("ShaderNodeMath")
    sub_x.operation = "SUBTRACT"
    sub_x.inputs[1].default_value = 0.5
    abs_x = nt.nodes.new("ShaderNodeMath")
    abs_x.operation = "ABSOLUTE"
    inv_x = nt.nodes.new("ShaderNodeMapRange")
    inv_x.inputs["From Min"].default_value = 0.0
    inv_x.inputs["From Max"].default_value = 0.5
    inv_x.inputs["To Min"].default_value = 1.0
    inv_x.inputs["To Max"].default_value = 0.0
    pow_x = nt.nodes.new("ShaderNodeMath")
    pow_x.operation = "POWER"
    pow_x.inputs[1].default_value = 3.8
    # Vertical soft fade from bottom to top
    fade_y = nt.nodes.new("ShaderNodeValToRGB")
    fade_y.color_ramp.elements[0].position = 0.0
    fade_y.color_ramp.elements[0].color = (0.0, 0.0, 0.0, 1.0)
    e_ymid = fade_y.color_ramp.elements.new(0.28)
    e_ymid.color = (1.0, 1.0, 1.0, 1.0)
    fade_y.color_ramp.elements[2].position = 1.0
    fade_y.color_ramp.elements[2].color = (0.0, 0.0, 0.0, 1.0)
    mul_xy = nt.nodes.new("ShaderNodeMath")
    mul_xy.operation = "MULTIPLY"
    mul_ray_a = nt.nodes.new("ShaderNodeMath")
    mul_ray_a.operation = "MULTIPLY"
    mul_ray_a.inputs[1].default_value = 0.28
    emit_ray = nt.nodes.new("ShaderNodeEmission")
    emit_ray.name = "HZ_AmbientRayEmission"
    emit_ray.inputs["Color"].default_value = (0.55, 0.82, 1.0, 1.0)
    emit_ray.inputs["Strength"].default_value = 1.7
    transp_r = nt.nodes.new("ShaderNodeBsdfTransparent")
    mix_r = nt.nodes.new("ShaderNodeMixShader")
    out_r = nt.nodes.new("ShaderNodeOutputMaterial")
    nt.links.new(tc.outputs["UV"], sep.inputs["Vector"])
    nt.links.new(sep.outputs["X"], sub_x.inputs[0])
    nt.links.new(sub_x.outputs["Value"], abs_x.inputs[0])
    nt.links.new(abs_x.outputs["Value"], inv_x.inputs["Value"])
    nt.links.new(inv_x.outputs["Result"], pow_x.inputs[0])
    nt.links.new(sep.outputs["Y"], fade_y.inputs["Fac"])
    nt.links.new(pow_x.outputs["Value"], mul_xy.inputs[0])
    nt.links.new(fade_y.outputs["Color"], mul_xy.inputs[1])
    nt.links.new(mul_xy.outputs["Value"], mul_ray_a.inputs[0])
    nt.links.new(mul_ray_a.outputs["Value"], mix_r.inputs["Fac"])
    nt.links.new(transp_r.outputs["BSDF"], mix_r.inputs[1])
    nt.links.new(emit_ray.outputs["Emission"], mix_r.inputs[2])
    nt.links.new(mix_r.outputs["Shader"], out_r.inputs["Surface"])
    mats["ambient_ray"] = m_ray

    # 7. Sweeping 3D Orbital Light Arcs Material (soft tapered ethereal trails)
    m_arc = bpy.data.materials.new("HZ_Mat_AmbientArcs")
    m_arc.use_nodes = True
    if hasattr(m_arc, "surface_render_method"):
        m_arc.surface_render_method = "BLENDED"
    nt = m_arc.node_tree
    nt.nodes.clear()
    tc = nt.nodes.new("ShaderNodeTexCoord")
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    arc_fade = nt.nodes.new("ShaderNodeValToRGB")
    arc_fade.color_ramp.elements[0].position = 0.0
    arc_fade.color_ramp.elements[0].color = (0.0, 0.0, 0.0, 1.0)
    e_mid = arc_fade.color_ramp.elements.new(0.5)
    e_mid.color = (0.48, 0.48, 0.48, 1.0)
    arc_fade.color_ramp.elements[2].position = 1.0
    arc_fade.color_ramp.elements[2].color = (0.0, 0.0, 0.0, 1.0)
    emit_a = nt.nodes.new("ShaderNodeEmission")
    emit_a.name = "HZ_AmbientArcsEmission"
    emit_a.inputs["Color"].default_value = (0.42, 0.78, 1.0, 1.0)
    emit_a.inputs["Strength"].default_value = 2.1
    transp_a = nt.nodes.new("ShaderNodeBsdfTransparent")
    mix_a = nt.nodes.new("ShaderNodeMixShader")
    out_a = nt.nodes.new("ShaderNodeOutputMaterial")
    nt.links.new(tc.outputs["UV"], sep.inputs["Vector"])
    nt.links.new(sep.outputs["X"], arc_fade.inputs["Fac"])
    nt.links.new(arc_fade.outputs["Color"], mix_a.inputs["Fac"])
    nt.links.new(transp_a.outputs["BSDF"], mix_a.inputs[1])
    nt.links.new(emit_a.outputs["Emission"], mix_a.inputs[2])
    nt.links.new(mix_a.outputs["Shader"], out_a.inputs["Surface"])
    mats["ambient_arcs"] = m_arc

    # 8. Spectrum Bars (sleek luminous snow-white -> ice-blue HDR bars + soft water mirror)
    mats["spec_bars"] = _make_attr_bar_material(
        "HZ_Mat_SpecBars",
        "HZ_SpecBarsRamp",
        (0.84, 0.92, 1.0, 1.0),
        (0.32, 0.72, 1.0, 1.0),
        min_str=1.45,
        max_str=3.1,
        alpha=0.86,
    )
    mats["spec_bar_caps"] = _make_attr_bar_material(
        "HZ_Mat_SpecBarCaps",
        "HZ_SpecBarCapsRamp",
        (0.45, 0.80, 1.0, 1.0),
        (1.0, 1.0, 1.0, 1.0),
        min_str=2.0,
        max_str=3.6,
        alpha=0.92,
    )
    mats["spec_bars_mirror"] = _make_attr_bar_material(
        "HZ_Mat_SpecBarsMirror",
        "HZ_SpecBarsMirrorRamp",
        (0.28, 0.65, 1.0, 1.0),
        (0.82, 0.92, 1.0, 1.0),
        min_str=0.8,
        max_str=1.6,
        alpha=0.26,
    )

    # 9. Floating Celestial Stardust & DOF Bokeh Particles
    m_part = bpy.data.materials.new("HZ_Mat_Particles")
    m_part.use_nodes = True
    nt = m_part.node_tree
    nt.nodes.clear()
    attr_col = nt.nodes.new("ShaderNodeAttribute")
    attr_col.attribute_name = "color_seed"
    ramp_p = nt.nodes.new("ShaderNodeValToRGB")
    ramp_p.name = "HZ_ParticlesRamp"
    ramp_p.color_ramp.elements[0].position = 0.0
    ramp_p.color_ramp.elements[0].color = (0.85, 0.94, 1.0, 1.0)
    e_p1 = ramp_p.color_ramp.elements.new(0.55)
    e_p1.color = (0.35, 0.74, 1.0, 1.0)
    e_p2 = ramp_p.color_ramp.elements.new(0.85)
    e_p2.color = (0.58, 0.52, 1.0, 1.0)
    ramp_p.color_ramp.elements[3].position = 1.0
    ramp_p.color_ramp.elements[3].color = (1.0, 1.0, 1.0, 1.0)
    emit_p = nt.nodes.new("ShaderNodeEmission")
    emit_p.name = "HZ_ParticlesEmission"
    emit_p.inputs["Strength"].default_value = 2.4
    out_p = nt.nodes.new("ShaderNodeOutputMaterial")
    nt.links.new(attr_col.outputs["Fac"], ramp_p.inputs["Fac"])
    nt.links.new(ramp_p.outputs["Color"], emit_p.inputs["Color"])
    nt.links.new(emit_p.outputs["Emission"], out_p.inputs["Surface"])
    mats["particles"] = m_part

    # 10. Progress bar fill & playhead (hidden unless user enables show_progress)
    m_pf = bpy.data.materials.new("HZ_Mat_ProgressFill")
    m_pf.use_nodes = True
    nt = m_pf.node_tree
    nt.nodes.clear()
    emit_pf = nt.nodes.new("ShaderNodeEmission")
    emit_pf.name = "HZ_ProgressFillEmission"
    emit_pf.inputs["Color"].default_value = (0.45, 0.80, 1.0, 1.0)
    emit_pf.inputs["Strength"].default_value = 2.0
    out_pf = nt.nodes.new("ShaderNodeOutputMaterial")
    nt.links.new(emit_pf.outputs["Emission"], out_pf.inputs["Surface"])
    mats["progress_fill"] = m_pf

    m_ph = bpy.data.materials.new("HZ_Mat_ProgressHead")
    m_ph.use_nodes = True
    nt = m_ph.node_tree
    nt.nodes.clear()
    emit_ph = nt.nodes.new("ShaderNodeEmission")
    emit_ph.inputs["Color"].default_value = (1.0, 1.0, 1.0, 1.0)
    emit_ph.inputs["Strength"].default_value = 3.4
    out_ph = nt.nodes.new("ShaderNodeOutputMaterial")
    nt.links.new(emit_ph.outputs["Emission"], out_ph.inputs["Surface"])
    mats["progress_head"] = m_ph

    return mats


def build_gn_bars(name: str, mat: Any, downward: bool = False) -> Any:
    ng = bpy.data.node_groups.new(name, "GeometryNodeTree")
    ng.interface.new_socket(name="Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
    ng.interface.new_socket(name="Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    n_in = ng.nodes.new("NodeGroupInput")
    n_out = ng.nodes.new("NodeGroupOutput")

    cube = ng.nodes.new("GeometryNodeMeshCube")
    cube.inputs["Size"].default_value = (1.0, 1.0, 0.02)
    shift = ng.nodes.new("GeometryNodeSetPosition")
    shift.inputs["Offset"].default_value = (0.0, -0.5 if downward else 0.5, 0.0)
    ng.links.new(cube.outputs["Mesh"], shift.inputs["Geometry"])

    attr_w = ng.nodes.new("GeometryNodeInputNamedAttribute")
    attr_w.data_type = "FLOAT"
    attr_w.inputs["Name"].default_value = "bar_width"

    attr_h = ng.nodes.new("GeometryNodeInputNamedAttribute")
    attr_h.data_type = "FLOAT"
    attr_h.inputs["Name"].default_value = "bar_height"

    comb = ng.nodes.new("ShaderNodeCombineXYZ")
    comb.inputs["Z"].default_value = 1.0
    ng.links.new(attr_w.outputs["Attribute"], comb.inputs["X"])
    ng.links.new(attr_h.outputs["Attribute"], comb.inputs["Y"])

    inst = ng.nodes.new("GeometryNodeInstanceOnPoints")
    ng.links.new(n_in.outputs["Geometry"], inst.inputs["Points"])
    ng.links.new(shift.outputs["Geometry"], inst.inputs["Instance"])
    ng.links.new(comb.outputs["Vector"], inst.inputs["Scale"])

    realize = ng.nodes.new("GeometryNodeRealizeInstances")
    ng.links.new(inst.outputs["Instances"], realize.inputs["Geometry"])
    set_mat = ng.nodes.new("GeometryNodeSetMaterial")
    set_mat.inputs["Material"].default_value = mat
    ng.links.new(realize.outputs["Geometry"], set_mat.inputs["Geometry"])
    ng.links.new(set_mat.outputs["Geometry"], n_out.inputs["Geometry"])
    return ng


def build_gn_particles(mat: Any) -> Any:
    ng = bpy.data.node_groups.new("HZ_GN_Particles", "GeometryNodeTree")
    ng.interface.new_socket(name="Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
    ng.interface.new_socket(name="Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    n_in = ng.nodes.new("NodeGroupInput")
    n_out = ng.nodes.new("NodeGroupOutput")

    sphere = ng.nodes.new("GeometryNodeMeshIcoSphere")
    sphere.inputs["Radius"].default_value = 1.0
    sphere.inputs["Subdivisions"].default_value = 2

    attr_rad = ng.nodes.new("GeometryNodeInputNamedAttribute")
    attr_rad.data_type = "FLOAT"
    attr_rad.inputs["Name"].default_value = "p_radius"

    comb = ng.nodes.new("ShaderNodeCombineXYZ")
    ng.links.new(attr_rad.outputs["Attribute"], comb.inputs["X"])
    ng.links.new(attr_rad.outputs["Attribute"], comb.inputs["Y"])
    ng.links.new(attr_rad.outputs["Attribute"], comb.inputs["Z"])

    inst = ng.nodes.new("GeometryNodeInstanceOnPoints")
    ng.links.new(n_in.outputs["Geometry"], inst.inputs["Points"])
    ng.links.new(sphere.outputs["Mesh"], inst.inputs["Instance"])
    ng.links.new(comb.outputs["Vector"], inst.inputs["Scale"])

    realize = ng.nodes.new("GeometryNodeRealizeInstances")
    ng.links.new(inst.outputs["Instances"], realize.inputs["Geometry"])
    set_mat = ng.nodes.new("GeometryNodeSetMaterial")
    set_mat.inputs["Material"].default_value = mat
    ng.links.new(realize.outputs["Geometry"], set_mat.inputs["Geometry"])
    ng.links.new(set_mat.outputs["Geometry"], n_out.inputs["Geometry"])
    return ng


def setup_compositor(scene: Any) -> None:
    """Build the dreamy Blender 5.x GPU Compositor stack for Anime Ambient Glow."""
    ng = bpy.data.node_groups.new("HZ_AnimeAmbient_Compositor", "CompositorNodeTree")
    ng.interface.new_socket(name="Image", in_out="OUTPUT", socket_type="NodeSocketColor")
    scene.compositing_node_group = ng
    nodes = ng.nodes
    links = ng.links

    rl = nodes.new("CompositorNodeRLayers")
    rl.location = (-800, 0)

    # 1. Dreamy Luminous Optical Bloom
    bloom = nodes.new("CompositorNodeGlare")
    bloom.name = "HZ_Comp_Bloom"
    bloom.location = (-520, 80)
    bloom.inputs["Type"].default_value = "Bloom"
    bloom.inputs["Quality"].default_value = "High"
    bloom.inputs["Threshold"].default_value = 1.35
    bloom.inputs["Smoothness"].default_value = 0.55
    bloom.inputs["Strength"].default_value = 0.36
    bloom.inputs["Saturation"].default_value = 1.18
    bloom.inputs["Size"].default_value = 0.68

    # 2. Delicate Anamorphic Light Streaks on brightest core/peaks
    streaks = nodes.new("CompositorNodeGlare")
    streaks.name = "HZ_Comp_Streaks"
    streaks.location = (-260, 80)
    streaks.inputs["Type"].default_value = "Streaks"
    streaks.inputs["Quality"].default_value = "High"
    streaks.inputs["Threshold"].default_value = 3.6
    streaks.inputs["Strength"].default_value = 0.06
    streaks.inputs["Streaks"].default_value = 2
    streaks.inputs["Streaks Angle"].default_value = 0.0
    streaks.inputs["Fade"].default_value = 0.88

    # 3. 2D Calligraphic Artistic Title / HUD Overlay Layer
    hud_img = nodes.new("CompositorNodeImage")
    hud_img.name = "HZ_Comp_HudForeground"
    hud_img.location = (-260, -260)

    hud_exp = nodes.new("CompositorNodeExposure")
    hud_exp.name = "HZ_Comp_HudLift"
    hud_exp.location = (-20, -260)
    hud_exp.inputs["Exposure"].default_value = 0.95

    ao_hud = nodes.new("CompositorNodeAlphaOver")
    ao_hud.name = "HZ_Comp_AlphaHud"
    ao_hud.location = (220, 40)
    ao_hud.inputs["Factor"].default_value = 1.0
    ao_hud.inputs["Type"].default_value = "Over"

    # 4. Dynamic Timecode Overlay (transparent when show_progress=False)
    tc_img = nodes.new("CompositorNodeImage")
    tc_img.name = "HZ_Comp_Timecode"
    tc_img.location = (-20, -480)

    tc_exp = nodes.new("CompositorNodeExposure")
    tc_exp.location = (220, -480)
    tc_exp.inputs["Exposure"].default_value = 0.90

    ao_tc = nodes.new("CompositorNodeAlphaOver")
    ao_tc.name = "HZ_Comp_AlphaTimecode"
    ao_tc.location = (460, 40)
    ao_tc.inputs["Factor"].default_value = 1.0
    ao_tc.inputs["Type"].default_value = "Over"

    # 5. Soft Post-Overlay Lens Glow (optically binds calligraphic typography into scene light)
    post_glow = nodes.new("CompositorNodeGlare")
    post_glow.name = "HZ_Comp_PostGlow"
    post_glow.location = (700, 40)
    post_glow.inputs["Type"].default_value = "Bloom"
    post_glow.inputs["Quality"].default_value = "Medium"
    post_glow.inputs["Threshold"].default_value = 1.25
    post_glow.inputs["Strength"].default_value = 0.10
    post_glow.inputs["Size"].default_value = 0.45

    # 6. Gentle Unified Breathing / Shake Transform
    shake_xform = nodes.new("CompositorNodeTransform")
    shake_xform.name = "HZ_Comp_CameraShake"
    shake_xform.location = (880, 40)
    shake_xform.inputs["Scale"].default_value = 1.008
    shake_xform.inputs["Interpolation"].default_value = "Bilinear"

    # 7. Subtle Peripheral RGB Chromatic Aberration
    lens = nodes.new("CompositorNodeLensdist")
    lens.name = "HZ_Comp_LensDist"
    lens.location = (1100, 40)
    lens.inputs["Type"].default_value = "Radial"
    lens.inputs["Distortion"].default_value = 0.0
    lens.inputs["Dispersion"].default_value = 0.004
    lens.inputs["Fit"].default_value = True

    out = nodes.new("NodeGroupOutput")
    out.location = (1320, 40)

    links.new(rl.outputs["Image"], bloom.inputs["Image"])
    links.new(bloom.outputs["Image"], streaks.inputs["Image"])
    links.new(streaks.outputs["Image"], ao_hud.inputs["Background"])
    links.new(hud_img.outputs["Image"], hud_exp.inputs["Image"])
    links.new(hud_exp.outputs["Image"], ao_hud.inputs["Foreground"])
    links.new(ao_hud.outputs["Image"], ao_tc.inputs["Background"])
    links.new(tc_img.outputs["Image"], tc_exp.inputs["Image"])
    links.new(tc_exp.outputs["Image"], ao_tc.inputs["Foreground"])
    links.new(ao_tc.outputs["Image"], post_glow.inputs["Image"])
    links.new(post_glow.outputs["Image"], shake_xform.inputs["Image"])
    links.new(shake_xform.outputs["Image"], lens.inputs["Image"])
    links.new(lens.outputs["Image"], out.inputs["Image"])


def build_master_template(output_path: Path) -> None:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene

    scene.render.engine = "BLENDER_EEVEE"
    if hasattr(scene.render, "compositor_device"):
        scene.render.compositor_device = "GPU"
    scene.render.resolution_x = 1920
    scene.render.resolution_y = 1080
    scene.render.resolution_percentage = 100
    scene.render.fps = 60
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    scene.render.image_settings.color_depth = "8"
    scene.render.image_settings.compression = 15
    scene.eevee.taa_render_samples = 16

    scene.view_settings.view_transform = "AgX"
    scene.view_settings.look = "AgX - Punchy"
    scene.view_settings.exposure = 0.0

    world = bpy.data.worlds.new("HZ_World")
    scene.world = world
    world.use_nodes = True
    bg_node = world.node_tree.nodes.get("Background")
    if bg_node is not None:
        bg_node.inputs["Color"].default_value = (0.006, 0.010, 0.022, 1.0)
        bg_node.inputs["Strength"].default_value = 1.0

    c_rig = make_collection("01_Camera_And_Backdrop")
    c_spec = make_collection("02_Audio_Spectrum")
    c_fx = make_collection("03_Ambient_Glow_And_Particles")
    c_hud = make_collection("04_HUD_And_Cover")

    mats = build_materials()

    # 1. Camera with cinematic DOF focused at Z=0
    cam_data = bpy.data.cameras.new("HZ_Camera")
    cam_data.lens = 50.0
    cam_data.sensor_fit = "HORIZONTAL"
    cam_data.sensor_width = 36.0
    cam_data.clip_start = 0.1
    cam_data.clip_end = 100.0
    cam_data.dof.use_dof = True
    cam_data.dof.focus_distance = CAM_DIST
    cam_data.dof.aperture_fstop = 1.8
    cam_data.dof.aperture_blades = 7
    cam_obj = bpy.data.objects.new("HZ_Camera", cam_data)
    cam_obj.location = Vector((0.0, 0.0, CAM_DIST))
    cam_obj.rotation_euler = Euler((0.0, 0.0, 0.0), "XYZ")
    link_to_collection(cam_obj, c_rig)
    scene.camera = cam_obj

    # 2. Full-bleed Backdrop Plane
    z_bg = -4.8
    persp_bg = (CAM_DIST - z_bg) / CAM_DIST
    bg_plane = create_plane(
        "HZ_Backdrop",
        width=WORLD_W * persp_bg * 1.14,
        height=WORLD_H * persp_bg * 1.14,
        location=(0.0, 0.0, z_bg),
        coll=c_rig,
    )
    bg_plane.data.materials.append(mats["backdrop"])

    # 3. HUD Backplate Plane (transparent by default for artistic typography)
    z_bp = -0.10
    persp_bp = (CAM_DIST - z_bp) / CAM_DIST
    bp_plane = create_plane(
        "HZ_HudBackplate",
        width=WORLD_W * persp_bp,
        height=WORLD_H * persp_bp,
        location=(0.0, 0.0, z_bp),
        coll=c_hud,
    )
    bp_plane.data.materials.append(mats["backplate"])

    # 4. Cover Art & Glow Planes (hidden by default; instantly revealed on circle/square switch)
    cu0, cv0, cu1, cv1 = COVER_BOX
    z_cov = -0.004
    cx0, cy0, _ = uv_to_world(cu0, cv0, z_cov)
    cx1, cy1, _ = uv_to_world(cu1, cv1, z_cov)
    cov_w, cov_h = abs(cx1 - cx0), abs(cy0 - cy1)
    cov_cx, cov_cy = 0.5 * (cx0 + cx1), 0.5 * (cy0 + cy1)

    cov_plane = create_plane("HZ_CoverArt", cov_w, cov_h, (cov_cx, cov_cy, z_cov), c_hud)
    cov_plane.data.materials.append(mats["cover"])
    cov_plane.hide_render = True
    cov_plane.hide_viewport = True

    cov_glow = create_plane(
        "HZ_CoverGlow", cov_w * 1.48, cov_h * 1.48, (cov_cx, cov_cy, -0.08), c_hud
    )
    cov_glow.data.materials.append(mats["cover_glow"])
    cov_glow.hide_render = True
    cov_glow.hide_viewport = True

    # 5. Ethereal Center Optical Orb + Volumetric Light Shaft + Sweeping 3D Orbital Arcs
    orb = create_plane("HZ_AmbientOrb", 4.6, 4.6, (-0.08, -0.05, -0.85), c_fx)
    orb.data.materials.append(mats["ambient_orb"])

    ray = create_plane("HZ_AmbientRay", 1.15, 7.2, (-0.08, 1.35, -0.95), c_fx)
    ray.data.materials.append(mats["ambient_ray"])

    create_orbital_arcs_mesh("HZ_AmbientArcs", c_fx, mats["ambient_arcs"])

    # 6. Default Bottom-Left Spectrum Bars + Peak Caps + Subtle Water-Floor Reflection Mirror
    su0, sv0, su1, sv1 = SPECTRUM_BOX
    sx0, _, _ = uv_to_world(su0, sv0, 0.02)
    sx1, sy_base, _ = uv_to_world(su1, sv1, 0.02)
    step = (sx1 - sx0) / float(BARS_STYLE_COUNT)

    for obj_name, ng_name, mat_key, z_pos, downward, init_h in (
        ("HZ_SpecStyle_Bars", "HZ_GN_SpecBars", "spec_bars", 0.02, False, 0.45),
        ("HZ_SpecStyle_BarCaps", "HZ_GN_SpecBarCaps", "spec_bar_caps", 0.025, False, 0.04),
        ("HZ_SpecStyle_BarsMirror", "HZ_GN_SpecBarsMirror", "spec_bars_mirror", 0.015, True, 0.16),
    ):
        mesh = bpy.data.meshes.new(f"{obj_name}_Mesh")
        verts = [(sx0 + step * (i + 0.5), sy_base, z_pos) for i in range(BARS_STYLE_COUNT)]
        mesh.from_pydata(verts, [], [])
        for aname, val in (("bar_height", init_h), ("bar_width", step * 0.44), ("bar_energy", 0.5)):
            attr = mesh.attributes.new(name=aname, type="FLOAT", domain="POINT")
            attr.data.foreach_set("value", [val] * BARS_STYLE_COUNT)
        obj = bpy.data.objects.new(obj_name, mesh)
        link_to_collection(obj, c_spec)
        mod = obj.modifiers.new(ng_name, type="NODES")
        mod.node_group = build_gn_bars(ng_name, mats[mat_key], downward=downward)

    # 7. Floating Celestial Stardust & DOF Bokeh Particles (kept behind cover/text Z plane)
    rng = random.Random(20261302)
    p_mesh = bpy.data.meshes.new("HZ_Particles_Mesh")
    p_verts: list[tuple[float, float, float]] = []
    p_radii: list[float] = []
    p_seeds: list[float] = []
    for i in range(AMBIENT_PARTICLE_COUNT):
        layer = i % 3
        if layer == 0:
            pz = rng.uniform(-4.2, -2.0)
            pr = rng.uniform(0.018, 0.044)
        elif layer == 1:
            pz = rng.uniform(-1.9, -0.7)
            pr = rng.uniform(0.010, 0.022)
        else:
            pz = rng.uniform(-0.65, -0.20)
            pr = rng.uniform(0.008, 0.018)
        persp_p = (CAM_DIST - pz) / CAM_DIST
        px = rng.uniform(-8.6, 8.6) * persp_p
        py = rng.uniform(-4.9, 4.9) * persp_p
        p_verts.append((px, py, pz))
        p_radii.append(pr)
        p_seeds.append(rng.random())

    p_mesh.from_pydata(p_verts, [], [])
    p_mesh.attributes.new(name="p_radius", type="FLOAT", domain="POINT").data.foreach_set(
        "value", p_radii
    )
    p_mesh.attributes.new(name="color_seed", type="FLOAT", domain="POINT").data.foreach_set(
        "value", p_seeds
    )
    p_obj = bpy.data.objects.new("HZ_Particles", p_mesh)
    link_to_collection(p_obj, c_fx)
    p_mod = p_obj.modifiers.new("HZ_GN_Particles", type="NODES")
    p_mod.node_group = build_gn_particles(mats["particles"])

    # 8. Optional Progress Fill & Playhead (hidden by default; shown when show_progress=True)
    pu0, pv, pu1, _ = PROGRESS_RAIL
    px0, py_rail, _ = uv_to_world(pu0, pv, 0.035)
    px1, _, _ = uv_to_world(pu1, pv, 0.035)
    pf_mesh = bpy.data.meshes.new("HZ_ProgressFill_Mesh")
    bh = 0.018
    pf_mesh.from_pydata(
        [(0.0, -bh, 0.0), (1.0, -bh, 0.0), (1.0, bh, 0.0), (0.0, bh, 0.0)],
        [],
        [(0, 1, 2, 3)],
    )
    pf_obj = bpy.data.objects.new("HZ_ProgressFill", pf_mesh)
    pf_obj.location = Vector((px0, py_rail, 0.035))
    pf_obj.scale = Vector((max(0.05, (px1 - px0) * 0.3), 1.0, 1.0))
    pf_obj.data.materials.append(mats["progress_fill"])
    pf_obj.hide_render = True
    pf_obj.hide_viewport = True
    link_to_collection(pf_obj, c_hud)

    ph_mesh = bpy.data.meshes.new("HZ_ProgressHead_Mesh")
    segs = 24
    ph_r = 0.048
    ph_verts = [(0.0, 0.0, 0.0)] + [
        (ph_r * math.cos(2.0 * math.pi * k / segs), ph_r * math.sin(2.0 * math.pi * k / segs), 0.0)
        for k in range(segs)
    ]
    ph_mesh.from_pydata(ph_verts, [], [(0, k + 1, (k + 1) % segs + 1) for k in range(segs)])
    ph_obj = bpy.data.objects.new("HZ_ProgressHead", ph_mesh)
    ph_obj.location = Vector((px0 + (px1 - px0) * 0.3, py_rail, 0.042))
    ph_obj.data.materials.append(mats["progress_head"])
    ph_obj.hide_render = True
    ph_obj.hide_viewport = True
    link_to_collection(ph_obj, c_hud)

    setup_compositor(scene)

    bpy.context.preferences.filepaths.save_version = 0
    output_path.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.wm.save_as_mainfile(filepath=str(output_path.resolve()))
    print(f"Saved Anime Ambient master template: {output_path.resolve()}")


def main() -> None:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    parser = argparse.ArgumentParser(description="Build Anime Ambient Blender 5.x master template.")
    parser.add_argument("--output", required=True, help="Output .blend path")
    args = parser.parse_args(argv)
    build_master_template(Path(args.output))


if __name__ == "__main__":
    main()
