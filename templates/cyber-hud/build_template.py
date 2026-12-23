"""Build the reusable Blender 5.1 Cyber HUD master template (`master.blend`).

Run via Blender 5.x headless:
    blender --background --factory-startup --python templates/cyber-hud/build_template.py -- \
        --output templates/cyber-hud/master.blend
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sys
from pathlib import Path

import bpy  # type: ignore[import-not-found]
from mathutils import Euler, Vector  # type: ignore[import-not-found]

# Shared normalized [0..1] layout loaded from sibling manifest.json (single source of truth).
WORLD_W = 16.0
WORLD_H = 9.0
CAM_DIST = 200.0 / 9.0  # Exact horizontal fit: 2 * D * (36/2) / 50 == 16.0 at Z = 0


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
MINI_EQ_BOX = _BOXES["mini_eq_box"]
SPECTRUM_BOX = _BOXES["spectrum_box"]
PROGRESS_RAIL = _BOXES["progress_bar"]

WAVE_SAMPLES = 192
ACCENT_BARS_COUNT = 36
MINI_EQ_COUNT = 22
RADIAL_BARS_COUNT = 144
PARTICLE_COUNT = 95


def uv_to_world(u: float, v: float, z: float = 0.0) -> tuple[float, float, float]:
    """Convert normalized top-left [0..1] screen coords to perspective-compensated world XYZ."""
    persp = (CAM_DIST - z) / CAM_DIST
    x = (u - 0.5) * WORLD_W * persp
    y = (0.5 - v) * WORLD_H * persp
    return (x, y, z)


def clear_scene() -> None:
    bpy.ops.wm.read_factory_settings(use_empty=True)


def make_collection(name: str, parent: bpy.types.Collection | None = None) -> bpy.types.Collection:
    coll = bpy.data.collections.new(name)
    target_parent = parent if parent is not None else bpy.context.scene.collection
    target_parent.children.link(coll)
    return coll


def link_to_collection(obj: bpy.types.Object, coll: bpy.types.Collection) -> None:
    for existing in list(obj.users_collection):
        existing.objects.unlink(obj)
    coll.objects.link(obj)


def create_plane(
    name: str,
    width: float,
    height: float,
    location: tuple[float, float, float],
    coll: bpy.types.Collection,
) -> bpy.types.Object:
    mesh = bpy.data.meshes.new(f"{name}_Mesh")
    hw, hh = width * 0.5, height * 0.5
    verts = [(-hw, -hh, 0.0), (hw, -hh, 0.0), (hw, hh, 0.0), (-hw, hh, 0.0)]
    faces = [(0, 1, 2, 3)]
    mesh.from_pydata(verts, [], faces)
    uv_layer = mesh.uv_layers.new(name="UVMap")
    uvs = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
    for loop_idx, uv in enumerate(uvs):
        uv_layer.data[loop_idx].uv = uv
    mesh.update()

    obj = bpy.data.objects.new(name, mesh)
    obj.location = Vector(location)
    link_to_collection(obj, coll)
    return obj


def create_ribbon_mesh(
    name: str,
    n_cols: int,
    x0: float,
    x1: float,
    y_base: float,
    z: float,
    coll: bpy.types.Collection,
    initial_height: float = 0.05,
) -> bpy.types.Object:
    """Create a 2-row quad-strip ribbon mesh whose top edge is driven per frame."""
    mesh = bpy.data.meshes.new(f"{name}_Mesh")
    verts: list[tuple[float, float, float]] = []
    faces: list[tuple[int, int, int, int]] = []

    for i in range(n_cols):
        t = i / float(max(n_cols - 1, 1))
        x = x0 + (x1 - x0) * t
        verts.append((x, y_base, z))
        verts.append((x, y_base + initial_height, z))

    for i in range(n_cols - 1):
        b0 = i * 2
        t0 = b0 + 1
        b1 = (i + 1) * 2
        t1 = b1 + 1
        faces.append((b0, b1, t1, t0))

    mesh.from_pydata(verts, [], faces)
    uv_layer = mesh.uv_layers.new(name="UVMap")
    for poly in mesh.polygons:
        for loop_idx in poly.loop_indices:
            v_idx = mesh.loops[loop_idx].vertex_index
            col = v_idx // 2
            is_top = v_idx % 2
            u = col / float(max(n_cols - 1, 1))
            uv_layer.data[loop_idx].uv = (u, float(is_top))
    mesh.update()

    obj = bpy.data.objects.new(name, mesh)
    link_to_collection(obj, coll)
    return obj


def build_materials() -> dict[str, bpy.types.Material]:
    mats: dict[str, bpy.types.Material] = {}

    # 1. Backdrop Material (Image texture + procedural animated volumetric glow tint)
    m_bg = bpy.data.materials.new("HZ_Mat_Backdrop")
    m_bg.use_nodes = True
    nt = m_bg.node_tree
    nt.nodes.clear()
    tex_coord = nt.nodes.new("ShaderNodeTexCoord")
    img_node = nt.nodes.new("ShaderNodeTexImage")
    img_node.name = "HZ_BackdropImage"
    img_node.extension = "EXTEND"

    # Subtle animated plasma/bokeh shimmer layered over the blurred backdrop.
    mapping = nt.nodes.new("ShaderNodeMapping")
    mapping.name = "HZ_BackdropNoiseMap"
    noise = nt.nodes.new("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value = 3.2
    noise.inputs["Detail"].default_value = 4.0
    noise.inputs["Roughness"].default_value = 0.55

    ramp = nt.nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].position = 0.42
    ramp.color_ramp.elements[0].color = (0.0, 0.0, 0.0, 1.0)
    ramp.color_ramp.elements[1].position = 0.78
    ramp.color_ramp.elements[1].color = (1.0, 0.08, 0.22, 1.0)
    ramp.name = "HZ_BackdropAccentRamp"

    mix_wash = nt.nodes.new("ShaderNodeMix")
    mix_wash.data_type = "RGBA"
    mix_wash.blend_type = "ADD"
    mix_wash.inputs["Factor"].default_value = 0.16
    mix_wash.name = "HZ_BackdropWashMix"

    emit = nt.nodes.new("ShaderNodeEmission")
    emit.name = "HZ_BackdropEmission"
    emit.inputs["Strength"].default_value = 0.65
    out = nt.nodes.new("ShaderNodeOutputMaterial")

    nt.links.new(tex_coord.outputs["UV"], img_node.inputs["Vector"])
    nt.links.new(tex_coord.outputs["UV"], mapping.inputs["Vector"])
    nt.links.new(mapping.outputs["Vector"], noise.inputs["Vector"])
    nt.links.new(noise.outputs["Fac"], ramp.inputs["Fac"])
    nt.links.new(img_node.outputs["Color"], mix_wash.inputs[6])
    nt.links.new(ramp.outputs["Color"], mix_wash.inputs[7])
    nt.links.new(mix_wash.outputs[2], emit.inputs["Color"])
    nt.links.new(emit.outputs["Emission"], out.inputs["Surface"])
    mats["backdrop"] = m_bg

    # 2. HUD Backplate Material (alpha-blended frosted glass panel behind 3D spectrum)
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

    # 3. Cover Art Material (alpha-blended so both square and circular cover masks render cleanly)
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

    # 4. Cover Backlight Rim Glow Material (soft radial emission behind cover square)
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
    emit_cg.inputs["Color"].default_value = (1.0, 0.09, 0.22, 1.0)
    emit_cg.inputs["Strength"].default_value = 2.4
    transp_cg = nt.nodes.new("ShaderNodeBsdfTransparent")
    mix_cg = nt.nodes.new("ShaderNodeMixShader")
    math_mul = nt.nodes.new("ShaderNodeMath")
    math_mul.operation = "MULTIPLY"
    math_mul.name = "HZ_CoverGlowAlpha"
    math_mul.inputs[1].default_value = 0.55
    out_cg = nt.nodes.new("ShaderNodeOutputMaterial")
    nt.links.new(tc.outputs["UV"], map_g.inputs["Vector"])
    nt.links.new(map_g.outputs["Vector"], grad.inputs["Vector"])
    nt.links.new(grad.outputs["Fac"], math_mul.inputs[0])
    nt.links.new(math_mul.outputs["Value"], mix_cg.inputs["Fac"])
    nt.links.new(transp_cg.outputs["BSDF"], mix_cg.inputs[1])
    nt.links.new(emit_cg.outputs["Emission"], mix_cg.inputs[2])
    nt.links.new(mix_cg.outputs["Shader"], out_cg.inputs["Surface"])
    mats["cover_glow"] = m_cg

    # 5. Electric Saturated Crimson Peak Wave Material (tuned for AgX Punchy rich red!)
    m_wb = bpy.data.materials.new("HZ_Mat_WaveBack")
    m_wb.use_nodes = True
    nt = m_wb.node_tree
    nt.nodes.clear()
    tc_wb = nt.nodes.new("ShaderNodeTexCoord")
    sep_wb = nt.nodes.new("ShaderNodeSeparateXYZ")
    ramp_wb = nt.nodes.new("ShaderNodeValToRGB")
    ramp_wb.name = "HZ_WaveBackRamp"
    ramp_wb.color_ramp.elements[0].position = 0.0
    ramp_wb.color_ramp.elements[0].color = (0.48, 0.002, 0.015, 1.0)
    ramp_wb.color_ramp.elements[1].position = 0.85
    ramp_wb.color_ramp.elements[1].color = (1.0, 0.006, 0.035, 1.0)
    emit_wb = nt.nodes.new("ShaderNodeEmission")
    emit_wb.name = "HZ_WaveBackEmission"
    emit_wb.inputs["Strength"].default_value = 1.65
    out_wb = nt.nodes.new("ShaderNodeOutputMaterial")
    nt.links.new(tc_wb.outputs["UV"], sep_wb.inputs["Vector"])
    nt.links.new(sep_wb.outputs["Y"], ramp_wb.inputs["Fac"])
    nt.links.new(ramp_wb.outputs["Color"], emit_wb.inputs["Color"])
    nt.links.new(emit_wb.outputs["Emission"], out_wb.inputs["Surface"])
    mats["wave_back"] = m_wb

    # 6. Foreground Pure Crisp White Wave Material
    m_wf = bpy.data.materials.new("HZ_Mat_WaveFront")
    m_wf.use_nodes = True
    nt = m_wf.node_tree
    nt.nodes.clear()
    tc_wf = nt.nodes.new("ShaderNodeTexCoord")
    sep_wf = nt.nodes.new("ShaderNodeSeparateXYZ")
    ramp_wf = nt.nodes.new("ShaderNodeValToRGB")
    ramp_wf.color_ramp.elements[0].position = 0.0
    ramp_wf.color_ramp.elements[0].color = (0.88, 0.91, 0.97, 1.0)
    ramp_wf.color_ramp.elements[1].position = 0.80
    ramp_wf.color_ramp.elements[1].color = (1.0, 1.0, 1.0, 1.0)
    emit_wf = nt.nodes.new("ShaderNodeEmission")
    emit_wf.name = "HZ_WaveFrontEmission"
    emit_wf.inputs["Strength"].default_value = 1.95
    out_wf = nt.nodes.new("ShaderNodeOutputMaterial")
    nt.links.new(tc_wf.outputs["UV"], sep_wf.inputs["Vector"])
    nt.links.new(sep_wf.outputs["Y"], ramp_wf.inputs["Fac"])
    nt.links.new(ramp_wf.outputs["Color"], emit_wf.inputs["Color"])
    nt.links.new(emit_wf.outputs["Emission"], out_wf.inputs["Surface"])
    mats["wave_front"] = m_wf

    # 7. High-Frequency Shimmering Jagged Energy Line Material (delicate crimson-silver spark)
    m_el = bpy.data.materials.new("HZ_Mat_ElectricLine")
    m_el.use_nodes = True
    nt = m_el.node_tree
    nt.nodes.clear()
    tc_el = nt.nodes.new("ShaderNodeTexCoord")
    sep_el = nt.nodes.new("ShaderNodeSeparateXYZ")
    ramp_el = nt.nodes.new("ShaderNodeValToRGB")
    ramp_el.name = "HZ_ElectricLineRamp"
    ramp_el.color_ramp.elements[0].position = 0.0
    ramp_el.color_ramp.elements[0].color = (1.0, 0.015, 0.06, 1.0)
    ramp_el.color_ramp.elements[1].position = 1.0
    ramp_el.color_ramp.elements[1].color = (0.95, 0.88, 0.92, 1.0)
    emit_el = nt.nodes.new("ShaderNodeEmission")
    emit_el.name = "HZ_ElectricLineEmission"
    emit_el.inputs["Strength"].default_value = 2.6
    out_el = nt.nodes.new("ShaderNodeOutputMaterial")
    nt.links.new(tc_el.outputs["UV"], sep_el.inputs["Vector"])
    nt.links.new(sep_el.outputs["Y"], ramp_el.inputs["Fac"])
    nt.links.new(ramp_el.outputs["Color"], emit_el.inputs["Color"])
    nt.links.new(emit_el.outputs["Emission"], out_el.inputs["Surface"])
    mats["electric_line"] = m_el

    # 8. Accent Transient Bars Material (crisp punchy white HDR spikes)
    m_ab = bpy.data.materials.new("HZ_Mat_AccentBars")
    m_ab.use_nodes = True
    nt = m_ab.node_tree
    nt.nodes.clear()
    attr_ab = nt.nodes.new("ShaderNodeAttribute")
    attr_ab.attribute_name = "bar_energy"
    ramp_ab = nt.nodes.new("ShaderNodeValToRGB")
    ramp_ab.name = "HZ_AccentBarsRamp"
    ramp_ab.color_ramp.elements[0].position = 0.0
    ramp_ab.color_ramp.elements[0].color = (0.96, 0.98, 1.0, 1.0)
    ramp_ab.color_ramp.elements[1].position = 0.85
    ramp_ab.color_ramp.elements[1].color = (1.0, 1.0, 1.0, 1.0)
    map_str = nt.nodes.new("ShaderNodeMapRange")
    map_str.inputs["From Min"].default_value = 0.0
    map_str.inputs["From Max"].default_value = 1.0
    map_str.inputs["To Min"].default_value = 1.4
    map_str.inputs["To Max"].default_value = 3.4
    emit_ab = nt.nodes.new("ShaderNodeEmission")
    out_ab = nt.nodes.new("ShaderNodeOutputMaterial")
    nt.links.new(attr_ab.outputs["Fac"], ramp_ab.inputs["Fac"])
    nt.links.new(attr_ab.outputs["Fac"], map_str.inputs["Value"])
    nt.links.new(ramp_ab.outputs["Color"], emit_ab.inputs["Color"])
    nt.links.new(map_str.outputs["Result"], emit_ab.inputs["Strength"])
    nt.links.new(emit_ab.outputs["Emission"], out_ab.inputs["Surface"])
    mats["accent_bars"] = m_ab

    # 9. Mini-EQ White Bars & Electric Crimson Peak Caps
    m_meq = bpy.data.materials.new("HZ_Mat_MiniEQ")
    m_meq.use_nodes = True
    nt = m_meq.node_tree
    nt.nodes.clear()
    emit_meq = nt.nodes.new("ShaderNodeEmission")
    emit_meq.inputs["Color"].default_value = (0.96, 0.98, 1.0, 1.0)
    emit_meq.inputs["Strength"].default_value = 1.65
    out_meq = nt.nodes.new("ShaderNodeOutputMaterial")
    nt.links.new(emit_meq.outputs["Emission"], out_meq.inputs["Surface"])
    mats["mini_eq"] = m_meq

    m_mcap = bpy.data.materials.new("HZ_Mat_MiniEQCaps")
    m_mcap.use_nodes = True
    nt = m_mcap.node_tree
    nt.nodes.clear()
    emit_mcap = nt.nodes.new("ShaderNodeEmission")
    emit_mcap.name = "HZ_MiniEQCapEmission"
    emit_mcap.inputs["Color"].default_value = (1.0, 0.01, 0.05, 1.0)
    emit_mcap.inputs["Strength"].default_value = 2.8
    out_mcap = nt.nodes.new("ShaderNodeOutputMaterial")
    nt.links.new(emit_mcap.outputs["Emission"], out_mcap.inputs["Surface"])
    mats["mini_eq_caps"] = m_mcap

    # 10. Giant Outer 3D Radial Halo Material (saturated crimson glow -> crisp luminous tips)
    m_rad = bpy.data.materials.new("HZ_Mat_RadialHalo")
    m_rad.use_nodes = True
    nt = m_rad.node_tree
    nt.nodes.clear()
    attr_rad = nt.nodes.new("ShaderNodeAttribute")
    attr_rad.attribute_name = "band_energy"
    ramp_rad = nt.nodes.new("ShaderNodeValToRGB")
    ramp_rad.name = "HZ_RadialHaloRamp"
    ramp_rad.color_ramp.elements[0].position = 0.05
    ramp_rad.color_ramp.elements[0].color = (1.0, 0.008, 0.035, 1.0)
    e_mid = ramp_rad.color_ramp.elements.new(0.62)
    e_mid.color = (1.0, 0.16, 0.18, 1.0)
    ramp_rad.color_ramp.elements[2].position = 0.92
    ramp_rad.color_ramp.elements[2].color = (1.0, 0.85, 0.82, 1.0)

    map_rstr = nt.nodes.new("ShaderNodeMapRange")
    map_rstr.inputs["From Min"].default_value = 0.0
    map_rstr.inputs["From Max"].default_value = 1.0
    map_rstr.inputs["To Min"].default_value = 1.4
    map_rstr.inputs["To Max"].default_value = 4.2

    emit_rad = nt.nodes.new("ShaderNodeEmission")
    out_rad = nt.nodes.new("ShaderNodeOutputMaterial")
    nt.links.new(attr_rad.outputs["Fac"], ramp_rad.inputs["Fac"])
    nt.links.new(attr_rad.outputs["Fac"], map_rstr.inputs["Value"])
    nt.links.new(ramp_rad.outputs["Color"], emit_rad.inputs["Color"])
    nt.links.new(map_rstr.outputs["Result"], emit_rad.inputs["Strength"])
    nt.links.new(emit_rad.outputs["Emission"], out_rad.inputs["Surface"])
    mats["radial_halo"] = m_rad

    # 11. 3D Floating Bokeh & Ember Particles Material (subtler, richly colored depth embers)
    m_part = bpy.data.materials.new("HZ_Mat_Particles")
    m_part.use_nodes = True
    nt = m_part.node_tree
    nt.nodes.clear()
    attr_col = nt.nodes.new("ShaderNodeAttribute")
    attr_col.attribute_name = "color_seed"
    ramp_p = nt.nodes.new("ShaderNodeValToRGB")
    ramp_p.name = "HZ_ParticlesRamp"
    ramp_p.color_ramp.elements[0].position = 0.0
    ramp_p.color_ramp.elements[0].color = (1.0, 0.02, 0.08, 1.0)
    e_p1 = ramp_p.color_ramp.elements.new(0.50)
    e_p1.color = (1.0, 0.45, 0.25, 1.0)
    e_p2 = ramp_p.color_ramp.elements.new(0.80)
    e_p2.color = (0.18, 0.78, 1.0, 1.0)
    ramp_p.color_ramp.elements[3].position = 1.0
    ramp_p.color_ramp.elements[3].color = (1.0, 0.85, 0.88, 1.0)

    emit_p = nt.nodes.new("ShaderNodeEmission")
    emit_p.name = "HZ_ParticlesEmission"
    emit_p.inputs["Strength"].default_value = 2.6
    out_p = nt.nodes.new("ShaderNodeOutputMaterial")
    nt.links.new(attr_col.outputs["Fac"], ramp_p.inputs["Fac"])
    nt.links.new(ramp_p.outputs["Color"], emit_p.inputs["Color"])
    nt.links.new(emit_p.outputs["Emission"], out_p.inputs["Surface"])
    mats["particles"] = m_part

    # 12. Progress Bar Fill & Playhead Dot
    m_pf = bpy.data.materials.new("HZ_Mat_ProgressFill")
    m_pf.use_nodes = True
    nt = m_pf.node_tree
    nt.nodes.clear()
    emit_pf = nt.nodes.new("ShaderNodeEmission")
    emit_pf.name = "HZ_ProgressFillEmission"
    emit_pf.inputs["Color"].default_value = (1.0, 0.01, 0.05, 1.0)
    emit_pf.inputs["Strength"].default_value = 2.0
    out_pf = nt.nodes.new("ShaderNodeOutputMaterial")
    nt.links.new(emit_pf.outputs["Emission"], out_pf.inputs["Surface"])
    mats["progress_fill"] = m_pf

    m_ph = bpy.data.materials.new("HZ_Mat_ProgressHead")
    m_ph.use_nodes = True
    nt = m_ph.node_tree
    nt.nodes.clear()
    emit_ph = nt.nodes.new("ShaderNodeEmission")
    emit_ph.inputs["Color"].default_value = (1.0, 0.98, 1.0, 1.0)
    emit_ph.inputs["Strength"].default_value = 3.6
    out_ph = nt.nodes.new("ShaderNodeOutputMaterial")
    nt.links.new(emit_ph.outputs["Emission"], out_ph.inputs["Surface"])
    mats["progress_head"] = m_ph

    return mats


def build_gn_radial_halo(mat: bpy.types.Material) -> bpy.types.NodeTree:
    """Geometry Nodes modifier instancing audio-reactive radial glowing bars around a giant ring."""
    ng = bpy.data.node_groups.new("HZ_GN_RadialHalo", "GeometryNodeTree")
    ng.interface.new_socket(name="Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
    ng.interface.new_socket(name="Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")

    n_in = ng.nodes.new("NodeGroupInput")
    n_out = ng.nodes.new("NodeGroupOutput")

    # Unit cube shifted so X goes from 0 -> +1 (extends radially outward along local X).
    cube = ng.nodes.new("GeometryNodeMeshCube")
    cube.inputs["Size"].default_value = (1.0, 0.048, 0.03)
    shift = ng.nodes.new("GeometryNodeSetPosition")
    shift.inputs["Offset"].default_value = (0.5, 0.0, 0.0)
    ng.links.new(cube.outputs["Mesh"], shift.inputs["Geometry"])

    # Read per-point `band_energy` attribute and orient bars radially using Position vector.
    pos = ng.nodes.new("GeometryNodeInputPosition")
    align = ng.nodes.new("FunctionNodeAlignRotationToVector")
    align.axis = "X"
    ng.links.new(pos.outputs["Position"], align.inputs["Vector"])

    attr_e = ng.nodes.new("GeometryNodeInputNamedAttribute")
    attr_e.data_type = "FLOAT"
    attr_e.inputs["Name"].default_value = "band_energy"

    map_len = ng.nodes.new("ShaderNodeMapRange")
    map_len.inputs["From Min"].default_value = 0.0
    map_len.inputs["From Max"].default_value = 1.0
    map_len.inputs["To Min"].default_value = 0.16
    map_len.inputs["To Max"].default_value = 1.35
    ng.links.new(attr_e.outputs["Attribute"], map_len.inputs["Value"])

    comb_scale = ng.nodes.new("ShaderNodeCombineXYZ")
    comb_scale.inputs["Y"].default_value = 1.0
    comb_scale.inputs["Z"].default_value = 1.0
    ng.links.new(map_len.outputs["Result"], comb_scale.inputs["X"])

    inst = ng.nodes.new("GeometryNodeInstanceOnPoints")
    ng.links.new(n_in.outputs["Geometry"], inst.inputs["Points"])
    ng.links.new(shift.outputs["Geometry"], inst.inputs["Instance"])
    ng.links.new(align.outputs["Rotation"], inst.inputs["Rotation"])
    ng.links.new(comb_scale.outputs["Vector"], inst.inputs["Scale"])

    realize = ng.nodes.new("GeometryNodeRealizeInstances")
    ng.links.new(inst.outputs["Instances"], realize.inputs["Geometry"])

    set_mat = ng.nodes.new("GeometryNodeSetMaterial")
    set_mat.inputs["Material"].default_value = mat
    ng.links.new(realize.outputs["Geometry"], set_mat.inputs["Geometry"])
    ng.links.new(set_mat.outputs["Geometry"], n_out.inputs["Geometry"])
    return ng


def build_gn_vertical_bars(
    name: str,
    bar_width: float,
    attr_name: str,
    mat: bpy.types.Material,
) -> bpy.types.NodeTree:
    """Geometry Nodes modifier instancing vertical audio bars anchored cleanly to baseline Y."""
    ng = bpy.data.node_groups.new(name, "GeometryNodeTree")
    ng.interface.new_socket(name="Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
    ng.interface.new_socket(name="Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")

    n_in = ng.nodes.new("NodeGroupInput")
    n_out = ng.nodes.new("NodeGroupOutput")

    cube = ng.nodes.new("GeometryNodeMeshCube")
    cube.inputs["Size"].default_value = (bar_width, 1.0, 0.02)
    shift = ng.nodes.new("GeometryNodeSetPosition")
    shift.inputs["Offset"].default_value = (0.0, 0.5, 0.0)
    ng.links.new(cube.outputs["Mesh"], shift.inputs["Geometry"])

    attr_h = ng.nodes.new("GeometryNodeInputNamedAttribute")
    attr_h.data_type = "FLOAT"
    attr_h.inputs["Name"].default_value = attr_name

    comb = ng.nodes.new("ShaderNodeCombineXYZ")
    comb.inputs["X"].default_value = 1.0
    comb.inputs["Z"].default_value = 1.0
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


def build_gn_particles(mat: bpy.types.Material) -> bpy.types.NodeTree:
    """Geometry Nodes modifier instancing luminous 3D bokeh spheres & sparks."""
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


def setup_compositor(scene: bpy.types.Scene) -> None:
    """Build the Blender 5.1 GPU Compositor stack (Bloom, Streaks, HUD, Timecode, Dispersion)."""
    ng = bpy.data.node_groups.new("HZ_CyberHUD_Compositor", "CompositorNodeTree")
    ng.interface.new_socket(name="Image", in_out="OUTPUT", socket_type="NodeSocketColor")
    scene.compositing_node_group = ng
    nodes = ng.nodes
    links = ng.links

    rl = nodes.new("CompositorNodeRLayers")
    rl.location = (-800, 0)

    # 1. Tight Saturated Optical Bloom on true HDR 3D emissive elements (no milky fog wash!).
    bloom = nodes.new("CompositorNodeGlare")
    bloom.name = "HZ_Comp_Bloom"
    bloom.location = (-520, 80)
    bloom.inputs["Type"].default_value = "Bloom"
    bloom.inputs["Quality"].default_value = "High"
    bloom.inputs["Threshold"].default_value = 1.55
    bloom.inputs["Smoothness"].default_value = 0.30
    bloom.inputs["Strength"].default_value = 0.32
    bloom.inputs["Saturation"].default_value = 1.35
    bloom.inputs["Size"].default_value = 0.52

    # 2. Subtle Horizontal Anamorphic Streaks on blazing transient peaks only.
    streaks = nodes.new("CompositorNodeGlare")
    streaks.name = "HZ_Comp_Streaks"
    streaks.location = (-260, 80)
    streaks.inputs["Type"].default_value = "Streaks"
    streaks.inputs["Quality"].default_value = "High"
    streaks.inputs["Threshold"].default_value = 4.2
    streaks.inputs["Strength"].default_value = 0.08
    streaks.inputs["Streaks"].default_value = 2
    streaks.inputs["Streaks Angle"].default_value = 0.0
    streaks.inputs["Fade"].default_value = 0.85

    # 3. 2D Cyber HUD Foreground Layer (gentle lift for crisp AgX white typography).
    hud_img = nodes.new("CompositorNodeImage")
    hud_img.name = "HZ_Comp_HudForeground"
    hud_img.location = (-260, -260)

    hud_exp = nodes.new("CompositorNodeExposure")
    hud_exp.name = "HZ_Comp_HudLift"
    hud_exp.location = (-20, -260)
    hud_exp.inputs["Exposure"].default_value = 0.55

    ao_hud = nodes.new("CompositorNodeAlphaOver")
    ao_hud.name = "HZ_Comp_AlphaHud"
    ao_hud.location = (220, 40)
    ao_hud.inputs["Factor"].default_value = 1.0
    ao_hud.inputs["Type"].default_value = "Over"

    # 4. Per-Second Dynamic Timecode Overlay Layer.
    tc_img = nodes.new("CompositorNodeImage")
    tc_img.name = "HZ_Comp_Timecode"
    tc_img.location = (-20, -480)

    tc_exp = nodes.new("CompositorNodeExposure")
    tc_exp.location = (220, -480)
    tc_exp.inputs["Exposure"].default_value = 0.55

    ao_tc = nodes.new("CompositorNodeAlphaOver")
    ao_tc.name = "HZ_Comp_AlphaTimecode"
    ao_tc.location = (460, 40)
    ao_tc.inputs["Factor"].default_value = 1.0
    ao_tc.inputs["Type"].default_value = "Over"

    # 5. Whisper Post-HUD Glare to optically bind crisp HUD into the lens space without fogging.
    post_glow = nodes.new("CompositorNodeGlare")
    post_glow.name = "HZ_Comp_PostGlow"
    post_glow.location = (700, 40)
    post_glow.inputs["Type"].default_value = "Bloom"
    post_glow.inputs["Quality"].default_value = "Medium"
    post_glow.inputs["Threshold"].default_value = 1.65
    post_glow.inputs["Strength"].default_value = 0.05
    post_glow.inputs["Size"].default_value = 0.35

    # 6. Unified Camera Micro-Shake (keeps 2D HUD & 3D spectrum 0px locked during bass hits!)
    shake_xform = nodes.new("CompositorNodeTransform")
    shake_xform.name = "HZ_Comp_CameraShake"
    shake_xform.location = (840, 40)
    shake_xform.inputs["Scale"].default_value = 1.012
    shake_xform.inputs["Interpolation"].default_value = "Bilinear"

    # 7. Kick-Reactive Peripheral RGB Chromatic Aberration (Lens Distortion).
    lens = nodes.new("CompositorNodeLensdist")
    lens.name = "HZ_Comp_LensDist"
    lens.location = (1080, 40)
    lens.inputs["Type"].default_value = "Radial"
    lens.inputs["Distortion"].default_value = 0.0
    lens.inputs["Dispersion"].default_value = 0.006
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
    clear_scene()
    scene = bpy.context.scene

    # Render Engine, GPU Compositor, AgX Color Management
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

    # Deep Obsidian World Background
    world = bpy.data.worlds.new("HZ_World")
    scene.world = world
    world.use_nodes = True
    bg_node = world.node_tree.nodes.get("Background")
    if bg_node is not None:
        bg_node.inputs["Color"].default_value = (0.008, 0.010, 0.018, 1.0)
        bg_node.inputs["Strength"].default_value = 1.0

    # Collections for tidy Blender GUI navigation (Escape Hatch friendly!)
    c_rig = make_collection("01_Camera_And_Backdrop")
    c_spec = make_collection("02_Audio_Spectrum")
    c_fx = make_collection("03_Optical_Particles_And_Halo")
    c_hud = make_collection("04_HUD_And_Cover")

    mats = build_materials()

    # 1. Perspective Camera with Depth of Field focused precisely at Z = 0
    cam_data = bpy.data.cameras.new("HZ_Camera")
    cam_data.lens = 50.0
    cam_data.sensor_fit = "HORIZONTAL"
    cam_data.sensor_width = 36.0
    cam_data.clip_start = 0.1
    cam_data.clip_end = 100.0
    cam_data.dof.use_dof = True
    cam_data.dof.focus_distance = CAM_DIST
    cam_data.dof.aperture_fstop = 1.6
    cam_data.dof.aperture_blades = 7
    cam_obj = bpy.data.objects.new("HZ_Camera", cam_data)
    cam_obj.location = Vector((0.0, 0.0, CAM_DIST))
    cam_obj.rotation_euler = Euler((0.0, 0.0, 0.0), "XYZ")
    link_to_collection(cam_obj, c_rig)
    scene.camera = cam_obj

    # 2. Backdrop Plane (Z = -4.8, oversized to prevent black borders during bass zoom/shake)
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

    # 3. HUD Backplate Plane (Z = -0.10, perspective-exact behind 3D spectrum)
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

    # 4. Cover Art Plane (Z = -0.004, flush-locked inside white HUD border) + Backlight Glow
    cu0, cv0, cu1, cv1 = COVER_BOX
    z_cov = -0.004
    cx0, cy0, _ = uv_to_world(cu0, cv0, z_cov)
    cx1, cy1, _ = uv_to_world(cu1, cv1, z_cov)
    cov_w = abs(cx1 - cx0)
    cov_h = abs(cy0 - cy1)
    cov_cx = 0.5 * (cx0 + cx1)
    cov_cy = 0.5 * (cy0 + cy1)

    cov_plane = create_plane(
        "HZ_CoverArt", cov_w * 1.005, cov_h * 1.005, (cov_cx, cov_cy, z_cov), c_hud
    )
    cov_plane.data.materials.append(mats["cover"])

    cov_glow = create_plane(
        "HZ_CoverGlow",
        cov_w * 1.48,
        cov_h * 1.48,
        (cov_cx, cov_cy, -0.08),
        c_hud,
    )
    cov_glow.data.materials.append(mats["cover_glow"])

    # 5. Multi-Layer 3D Spectrum Ribbons inside Right HUD Stage
    su0, sv0, su1, sv1 = SPECTRUM_BOX
    sx0, sy_top, _ = uv_to_world(su0, sv0, 0.0)
    sx1, sy_base, _ = uv_to_world(su1, sv1, 0.0)

    wave_back = create_ribbon_mesh(
        "HZ_SpecWave_Back", WAVE_SAMPLES, sx0, sx1, sy_base, z=-0.025, coll=c_spec
    )
    wave_back.data.materials.append(mats["wave_back"])

    wave_front = create_ribbon_mesh(
        "HZ_SpecWave_Front", WAVE_SAMPLES, sx0, sx1, sy_base, z=0.01, coll=c_spec
    )
    wave_front.data.materials.append(mats["wave_front"])

    elec_line = create_ribbon_mesh(
        "HZ_SpecLine_Electric", WAVE_SAMPLES, sx0, sx1, sy_base, z=-0.008, coll=c_spec
    )
    elec_line.data.materials.append(mats["electric_line"])

    # 6. Punchy Vertical Transient Accent Bars (Geometry Nodes)
    ab_mesh = bpy.data.meshes.new("HZ_SpecBars_Accent_Mesh")
    ab_verts = [
        (sx0 + (sx1 - sx0) * ((i + 0.5) / float(ACCENT_BARS_COUNT)), sy_base, 0.028)
        for i in range(ACCENT_BARS_COUNT)
    ]
    ab_mesh.from_pydata(ab_verts, [], [])
    ab_h = ab_mesh.attributes.new(name="bar_height", type="FLOAT", domain="POINT")
    ab_e = ab_mesh.attributes.new(name="bar_energy", type="FLOAT", domain="POINT")
    ab_h.data.foreach_set("value", [0.1] * ACCENT_BARS_COUNT)
    ab_e.data.foreach_set("value", [0.2] * ACCENT_BARS_COUNT)
    ab_obj = bpy.data.objects.new("HZ_SpecBars_Accent", ab_mesh)
    link_to_collection(ab_obj, c_spec)
    ab_mod = ab_obj.modifiers.new("HZ_GN_AccentBars", type="NODES")
    ab_mod.node_group = build_gn_vertical_bars(
        "HZ_GN_AccentBars",
        bar_width=((sx1 - sx0) / float(ACCENT_BARS_COUNT)) * 0.24,
        attr_name="bar_height",
        mat=mats["accent_bars"],
    )

    # 7. Left-Side Compact Vertical Mini-EQ + Floating Crimson Peak Caps (Geometry Nodes)
    mu0, mv0, mu1, mv1 = MINI_EQ_BOX
    mx0, _, _ = uv_to_world(mu0, mv0, 0.02)
    mx1, my_base, _ = uv_to_world(mu1, mv1, 0.02)
    m_step = (mx1 - mx0) / float(MINI_EQ_COUNT)

    meq_mesh = bpy.data.meshes.new("HZ_MiniEQ_Mesh")
    meq_verts = [(mx0 + m_step * (i + 0.5), my_base, 0.02) for i in range(MINI_EQ_COUNT)]
    meq_mesh.from_pydata(meq_verts, [], [])
    meq_attr = meq_mesh.attributes.new(name="bar_height", type="FLOAT", domain="POINT")
    meq_attr.data.foreach_set("value", [0.15] * MINI_EQ_COUNT)
    meq_obj = bpy.data.objects.new("HZ_MiniEQ", meq_mesh)
    link_to_collection(meq_obj, c_spec)
    meq_mod = meq_obj.modifiers.new("HZ_GN_MiniEQ", type="NODES")
    meq_mod.node_group = build_gn_vertical_bars(
        "HZ_GN_MiniEQ",
        bar_width=m_step * 0.52,
        attr_name="bar_height",
        mat=mats["mini_eq"],
    )

    # Mini-EQ Peak Caps (tiny bright crimson caps floating above each bar)
    mcap_mesh = bpy.data.meshes.new("HZ_MiniEQ_Caps_Mesh")
    mcap_verts = [(mx0 + m_step * (i + 0.5), my_base + 0.2, 0.025) for i in range(MINI_EQ_COUNT)]
    mcap_mesh.from_pydata(mcap_verts, [], [])
    mcap_attr = mcap_mesh.attributes.new(name="cap_height", type="FLOAT", domain="POINT")
    mcap_attr.data.foreach_set("value", [0.055] * MINI_EQ_COUNT)
    mcap_obj = bpy.data.objects.new("HZ_MiniEQ_Caps", mcap_mesh)
    link_to_collection(mcap_obj, c_spec)
    mcap_mod = mcap_obj.modifiers.new("HZ_GN_MiniEQCaps", type="NODES")
    mcap_mod.node_group = build_gn_vertical_bars(
        "HZ_GN_MiniEQCaps",
        bar_width=m_step * 0.56,
        attr_name="cap_height",
        mat=mats["mini_eq_caps"],
    )

    # 8. Giant Outer 3D Radial Spectrum Halo (Z = -1.5, wide perimeter framing like ref-01)
    rad_mesh = bpy.data.meshes.new("HZ_RadialHalo_Mesh")
    ring_radius = 8.48
    rad_verts = [
        (
            ring_radius * math.cos(2.0 * math.pi * i / float(RADIAL_BARS_COUNT)),
            ring_radius * math.sin(2.0 * math.pi * i / float(RADIAL_BARS_COUNT)),
            0.0,
        )
        for i in range(RADIAL_BARS_COUNT)
    ]
    rad_mesh.from_pydata(rad_verts, [], [])
    rad_attr = rad_mesh.attributes.new(name="band_energy", type="FLOAT", domain="POINT")
    rad_attr.data.foreach_set("value", [0.25] * RADIAL_BARS_COUNT)
    rad_obj = bpy.data.objects.new("HZ_RadialHalo", rad_mesh)
    rad_obj.location = Vector((0.0, 0.0, -1.5))
    link_to_collection(rad_obj, c_fx)
    rad_mod = rad_obj.modifiers.new("HZ_GN_RadialHalo", type="NODES")
    rad_mod.node_group = build_gn_radial_halo(mats["radial_halo"])

    # 9. Floating 3D Optical Bokeh & Ember Particles (kept behind HUD plane so text stays spotless!)
    rng = random.Random(202612)
    p_mesh = bpy.data.meshes.new("HZ_Particles_Mesh")
    p_verts: list[tuple[float, float, float]] = []
    p_radii: list[float] = []
    p_seeds: list[float] = []
    for i in range(PARTICLE_COUNT):
        layer = i % 3
        if layer == 0:
            # Deep background soft atmospheric orbs (DOF bokeh behind glass)
            pz = rng.uniform(-4.2, -2.0)
            pr = rng.uniform(0.025, 0.055)
        elif layer == 1:
            # Midground crisp tiny glowing embers behind HUD glass
            pz = rng.uniform(-1.8, -0.35)
            pr = rng.uniform(0.012, 0.024)
        else:
            # Subtle perimeter foreground bokeh strictly near outer frame edges
            pz = rng.uniform(1.2, 2.8)
            pr = rng.uniform(0.022, 0.042)
        persp_p = (CAM_DIST - pz) / CAM_DIST
        px = rng.uniform(-8.6, 8.6) * persp_p
        py = rng.uniform(-5.0, 5.0) * persp_p
        if layer == 2 and abs(px) < 5.6 and abs(py) < 3.4:
            # Push foreground bokeh to the outer perimeter so HUD text is never obscured.
            py = math.copysign(rng.uniform(3.6, 4.9), py if py != 0 else 1.0) * persp_p
        p_verts.append((px, py, pz))
        p_radii.append(pr)
        p_seeds.append(rng.random())

    p_mesh.from_pydata(p_verts, [], [])
    p_rad_attr = p_mesh.attributes.new(name="p_radius", type="FLOAT", domain="POINT")
    p_col_attr = p_mesh.attributes.new(name="color_seed", type="FLOAT", domain="POINT")
    p_rad_attr.data.foreach_set("value", p_radii)
    p_col_attr.data.foreach_set("value", p_seeds)
    p_obj = bpy.data.objects.new("HZ_Particles", p_mesh)
    link_to_collection(p_obj, c_fx)
    p_mod = p_obj.modifiers.new("HZ_GN_Particles", type="NODES")
    p_mod.node_group = build_gn_particles(mats["particles"])

    # 10. Live 60fps Glowing Progress Bar Fill & Playhead Dot (Z = +0.035)
    pu0, pv, pu1, _ = PROGRESS_RAIL
    px0, py_rail, _ = uv_to_world(pu0, pv, 0.035)
    px1, _, _ = uv_to_world(pu1, pv, 0.035)

    # Progress Fill (unit box anchored at left X=0 so scale.x sets exact progress width)
    pf_mesh = bpy.data.meshes.new("HZ_ProgressFill_Mesh")
    bh = 0.026
    pf_mesh.from_pydata(
        [(0.0, -bh, 0.0), (1.0, -bh, 0.0), (1.0, bh, 0.0), (0.0, bh, 0.0)],
        [],
        [(0, 1, 2, 3)],
    )
    pf_obj = bpy.data.objects.new("HZ_ProgressFill", pf_mesh)
    pf_obj.location = Vector((px0, py_rail, 0.035))
    pf_obj.scale = Vector((max(0.05, (px1 - px0) * 0.3), 1.0, 1.0))
    pf_obj.data.materials.append(mats["progress_fill"])
    link_to_collection(pf_obj, c_hud)

    # Playhead Glowing Disc
    ph_mesh = bpy.data.meshes.new("HZ_ProgressHead_Mesh")
    segs = 24
    ph_r = 0.068
    ph_verts = [(0.0, 0.0, 0.0)] + [
        (ph_r * math.cos(2.0 * math.pi * k / segs), ph_r * math.sin(2.0 * math.pi * k / segs), 0.0)
        for k in range(segs)
    ]
    ph_faces = [(0, k + 1, (k + 1) % segs + 1) for k in range(segs)]
    ph_mesh.from_pydata(ph_verts, [], ph_faces)
    ph_obj = bpy.data.objects.new("HZ_ProgressHead", ph_mesh)
    ph_obj.location = Vector((px0 + (px1 - px0) * 0.3, py_rail, 0.042))
    ph_obj.data.materials.append(mats["progress_head"])
    link_to_collection(ph_obj, c_hud)

    # 11. Blender 5.1 GPU Compositor Stack
    setup_compositor(scene)

    # Disable Blender auto-backup (.blend1) files when writing master.blend.
    bpy.context.preferences.filepaths.save_version = 0
    output_path.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.wm.save_as_mainfile(filepath=str(output_path.resolve()))
    print(f"Saved master template: {output_path.resolve()}")


def main() -> None:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    parser = argparse.ArgumentParser(description="Build Cyber HUD Blender 5.1 master template.")
    parser.add_argument("--output", required=True, help="Output .blend path")
    args = parser.parse_args(argv)
    build_master_template(Path(args.output))


if __name__ == "__main__":
    main()
