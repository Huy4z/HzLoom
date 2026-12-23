"""Universal Blender 5.x scene driver for any compliant HzLoom TemplatePack (`master.blend`).

Executes inside Blender's bundled Python runtime (stdlib + bpy + gpu + mathutils + numpy only):
    blender --background templates/<id>/master.blend --python-exit-code 1 \
        --gpu-backend opengl --python src/hzloom/blender_driver.py -- \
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

import bpy
import gpu
import numpy as np
from mathutils import Euler, Vector

WORLD_W = 16.0
WORLD_H = 9.0
CAM_DIST = 200.0 / 9.0

WAVE_SAMPLES = 192
BARS_STYLE_COUNT = 56
RADIAL_STYLE_COUNT = 128
SPEC_PARTICLES_COUNT = 160

GPU_DIAG_MARKER = "__HZLOOM_RENDER_GPU__="


@dataclass
class DriverContext:
    """Job-invariant state precomputed once per Blender render invocation."""

    scene: Any
    features: dict[str, Any]
    cfg: dict[str, Any]
    components: dict[str, Any]
    contract: dict[str, str]
    mini_eq_box: tuple[float, float, float, float] | None
    spectrum_box: tuple[float, float, float, float]
    progress_rail: tuple[float, float, float, float]
    tc_images: dict[int, Any]
    particle_base_xyz: np.ndarray | None
    particle_is_foreground: np.ndarray | None
    spec_particle_seeds: np.ndarray
    cumulative_mids: np.ndarray
    backdrop_base_scale: tuple[float, float, float]
    backdrop_base_strength: float
    backdrop_base_wash: float
    bloom_base_strength: float
    streaks_base_strength: float
    post_glow_base_strength: float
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


def hex_to_linear_rgba(color_hex: str) -> tuple[float, float, float, float]:
    cleaned = color_hex.strip().lstrip("#")
    if len(cleaned) != 6:
        raise ValueError(f"Invalid hex color: {color_hex!r}")
    rgb = [int(cleaned[i : i + 2], 16) / 255.0 for i in (0, 2, 4)]

    def srgb_to_lin(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    return (srgb_to_lin(rgb[0]), srgb_to_lin(rgb[1]), srgb_to_lin(rgb[2]), 1.0)


def load_image_srgb(filepath: str) -> Any:
    img = bpy.data.images.load(filepath, check_existing=True)
    img.colorspace_settings.name = "sRGB"
    return img


def smooth_resample(values: np.ndarray, target_len: int, passes: int = 2) -> np.ndarray:
    src_x = np.linspace(0.0, 1.0, values.shape[0], dtype=np.float32)
    dst_x = np.linspace(0.0, 1.0, target_len, dtype=np.float32)
    out = np.interp(dst_x, src_x, values).astype(np.float32)
    kernel = np.array([0.18, 0.64, 0.18], dtype=np.float32)
    for _ in range(passes):
        padded = np.pad(out, (1, 1), mode="edge")
        out = np.convolve(padded, kernel, mode="valid").astype(np.float32)
    return out


def _get_obj(name: str) -> Any:
    return bpy.data.objects.get(name)


def _set_visible(name: str, visible: bool) -> None:
    obj = _get_obj(name)
    if obj is not None:
        obj.hide_render = not visible
        obj.hide_viewport = not visible


def _set_mat_input(mat_name: str, node_name: str, socket_name: str, value: Any) -> None:
    mat = bpy.data.materials.get(mat_name)
    if mat is None or not mat.use_nodes or mat.node_tree is None:
        return
    node = mat.node_tree.nodes.get(node_name)
    if node is None or socket_name not in node.inputs:
        return
    node.inputs[socket_name].default_value = value


def _get_mat_input(mat_name: str, node_name: str, socket_name: str, fallback: float) -> float:
    mat = bpy.data.materials.get(mat_name)
    if mat is None or not mat.use_nodes or mat.node_tree is None:
        return fallback
    node = mat.node_tree.nodes.get(node_name)
    if node is None or socket_name not in node.inputs:
        return fallback
    return float(node.inputs[socket_name].default_value)


def _set_ramp_color(
    mat_name: str,
    node_name: str,
    element_index: int,
    color: tuple[float, float, float, float],
) -> None:
    mat = bpy.data.materials.get(mat_name)
    if mat is None or not mat.use_nodes or mat.node_tree is None:
        return
    node = mat.node_tree.nodes.get(node_name)
    if node is None:
        return
    elements = node.color_ramp.elements
    if 0 <= element_index < len(elements):
        elements[element_index].color = color


def _set_comp_input(comp_ng: Any, node_name: str, socket_name: str, value: Any) -> None:
    if comp_ng is None:
        return
    node = comp_ng.nodes.get(node_name)
    if node is None or socket_name not in node.inputs:
        return
    node.inputs[socket_name].default_value = value


def _get_comp_input(comp_ng: Any, node_name: str, socket_name: str, fallback: float) -> float:
    if comp_ng is None:
        return fallback
    node = comp_ng.nodes.get(node_name)
    if node is None or socket_name not in node.inputs:
        return fallback
    return float(node.inputs[socket_name].default_value)


def _resolve_material(obj_name: str | None, fallback_mat_name: str) -> Any:
    """Resolve active material from contracted object first, then global fallback name."""
    if obj_name:
        obj = _get_obj(obj_name)
        if obj is not None and getattr(obj, "data", None) is not None:
            mats = getattr(obj.data, "materials", None)
            if mats and len(mats) > 0 and mats[0] is not None:
                return mats[0]
    return bpy.data.materials.get(fallback_mat_name)


def _bind_material_image(mat: Any, preferred_node_name: str, img: Any) -> None:
    if mat is None or not mat.use_nodes or mat.node_tree is None:
        return
    node = mat.node_tree.nodes.get(preferred_node_name)
    if node is None:
        node = next((n for n in mat.node_tree.nodes if n.type == "TEX_IMAGE"), None)
    if node is not None:
        node.image = img


def _set_mat_input_obj(
    obj_name: str | None,
    fallback_mat_name: str,
    node_name: str,
    socket_name: str,
    value: Any,
) -> None:
    mat = _resolve_material(obj_name, fallback_mat_name)
    if mat is None or not mat.use_nodes or mat.node_tree is None:
        return
    node = mat.node_tree.nodes.get(node_name)
    if node is None or socket_name not in node.inputs:
        return
    node.inputs[socket_name].default_value = value


def _get_mat_input_obj(
    obj_name: str | None,
    fallback_mat_name: str,
    node_name: str,
    socket_name: str,
    fallback: float,
) -> float:
    mat = _resolve_material(obj_name, fallback_mat_name)
    if mat is None or not mat.use_nodes or mat.node_tree is None:
        return fallback
    node = mat.node_tree.nodes.get(node_name)
    if node is None or socket_name not in node.inputs:
        return fallback
    return float(node.inputs[socket_name].default_value)


def _set_plane_world_rect(
    obj: Any,
    bounds: tuple[float, float, float, float],
    z: float,
    scale_margin: float = 1.0,
) -> None:
    """Position and scale an XY plane/mesh cleanly to normalized bounds without reordering verts."""
    u0, v0, u1, v1 = bounds
    x0, y0, _ = uv_to_world(u0, v0, z)
    x1, y1, _ = uv_to_world(u1, v1, z)
    target_w = max(1e-4, abs(x1 - x0) * scale_margin)
    target_h = max(1e-4, abs(y0 - y1) * scale_margin)
    cx = 0.5 * (x0 + x1)
    cy = 0.5 * (y0 + y1)

    mesh = obj.data
    n_verts = len(mesh.vertices)
    if n_verts > 0:
        buf = np.empty(n_verts * 3, dtype=np.float32)
        mesh.vertices.foreach_get("co", buf)
        xyz = buf.reshape((-1, 3))
        min_x, max_x = float(np.min(xyz[:, 0])), float(np.max(xyz[:, 0]))
        min_y, max_y = float(np.min(xyz[:, 1])), float(np.max(xyz[:, 1]))
        local_w = max(1e-4, max_x - min_x)
        local_h = max(1e-4, max_y - min_y)
        local_cx = 0.5 * (min_x + max_x)
        local_cy = 0.5 * (min_y + max_y)
        sx = target_w / local_w
        sy = target_h / local_h
        obj.scale = Vector((sx, sy, 1.0))
        obj.location = Vector((cx - local_cx * sx, cy - local_cy * sy, z))
    else:
        obj.location = Vector((cx, cy, z))
        obj.scale = Vector((1.0, 1.0, 1.0))


def _ensure_collection(name: str) -> Any:
    coll = bpy.data.collections.get(name)
    if coll is None:
        coll = bpy.data.collections.new(name)
        bpy.context.scene.collection.children.link(coll)
    return coll


def _ensure_attr_emission_material(
    mat_name: str,
    attr_name: str,
    ramp_name: str,
    c0: tuple[float, float, float, float],
    c1: tuple[float, float, float, float],
    min_str: float = 1.3,
    max_str: float = 3.4,
    alpha: float = 1.0,
) -> Any:
    existing = bpy.data.materials.get(mat_name)
    if existing is not None:
        return existing
    mat = bpy.data.materials.new(mat_name)
    mat.use_nodes = True
    if alpha < 0.999 and hasattr(mat, "surface_render_method"):
        mat.surface_render_method = "BLENDED"
    nt = mat.node_tree
    nt.nodes.clear()
    attr = nt.nodes.new("ShaderNodeAttribute")
    attr.attribute_name = attr_name
    ramp = nt.nodes.new("ShaderNodeValToRGB")
    ramp.name = ramp_name
    ramp.color_ramp.elements[0].position = 0.0
    ramp.color_ramp.elements[0].color = c0
    ramp.color_ramp.elements[1].position = 0.9
    ramp.color_ramp.elements[1].color = c1
    mr = nt.nodes.new("ShaderNodeMapRange")
    mr.inputs["From Min"].default_value = 0.0
    mr.inputs["From Max"].default_value = 1.0
    mr.inputs["To Min"].default_value = min_str
    mr.inputs["To Max"].default_value = max_str
    emit = nt.nodes.new("ShaderNodeEmission")
    emit.name = f"{mat_name}_Emission"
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


def _ensure_gn_bars(ng_name: str, mat: Any, downward: bool = False) -> Any:
    existing = bpy.data.node_groups.get(ng_name)
    if existing is not None:
        return existing
    ng = bpy.data.node_groups.new(ng_name, "GeometryNodeTree")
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


def _ensure_gn_radial_spec(ng_name: str, mat: Any) -> Any:
    existing = bpy.data.node_groups.get(ng_name)
    if existing is not None:
        return existing
    ng = bpy.data.node_groups.new(ng_name, "GeometryNodeTree")
    ng.interface.new_socket(name="Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
    ng.interface.new_socket(name="Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    n_in = ng.nodes.new("NodeGroupInput")
    n_out = ng.nodes.new("NodeGroupOutput")

    cube = ng.nodes.new("GeometryNodeMeshCube")
    cube.inputs["Size"].default_value = (1.0, 1.0, 0.025)
    shift = ng.nodes.new("GeometryNodeSetPosition")
    shift.inputs["Offset"].default_value = (0.5, 0.0, 0.0)
    ng.links.new(cube.outputs["Mesh"], shift.inputs["Geometry"])

    pos = ng.nodes.new("GeometryNodeInputPosition")
    align = ng.nodes.new("FunctionNodeAlignRotationToVector")
    align.axis = "X"
    ng.links.new(pos.outputs["Position"], align.inputs["Vector"])

    attr_len = ng.nodes.new("GeometryNodeInputNamedAttribute")
    attr_len.data_type = "FLOAT"
    attr_len.inputs["Name"].default_value = "bar_length"

    attr_thick = ng.nodes.new("GeometryNodeInputNamedAttribute")
    attr_thick.data_type = "FLOAT"
    attr_thick.inputs["Name"].default_value = "bar_thickness"

    comb = ng.nodes.new("ShaderNodeCombineXYZ")
    comb.inputs["Z"].default_value = 1.0
    ng.links.new(attr_len.outputs["Attribute"], comb.inputs["X"])
    ng.links.new(attr_thick.outputs["Attribute"], comb.inputs["Y"])

    inst = ng.nodes.new("GeometryNodeInstanceOnPoints")
    ng.links.new(n_in.outputs["Geometry"], inst.inputs["Points"])
    ng.links.new(shift.outputs["Geometry"], inst.inputs["Instance"])
    ng.links.new(align.outputs["Rotation"], inst.inputs["Rotation"])
    ng.links.new(comb.outputs["Vector"], inst.inputs["Scale"])

    realize = ng.nodes.new("GeometryNodeRealizeInstances")
    ng.links.new(inst.outputs["Instances"], realize.inputs["Geometry"])

    set_mat = ng.nodes.new("GeometryNodeSetMaterial")
    set_mat.inputs["Material"].default_value = mat
    ng.links.new(realize.outputs["Geometry"], set_mat.inputs["Geometry"])
    ng.links.new(set_mat.outputs["Geometry"], n_out.inputs["Geometry"])
    return ng


def _ensure_gn_spec_particles(ng_name: str, mat: Any) -> Any:
    existing = bpy.data.node_groups.get(ng_name)
    if existing is not None:
        return existing
    ng = bpy.data.node_groups.new(ng_name, "GeometryNodeTree")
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


def _ensure_standard_spectrum_objects(
    primary_lin: tuple[float, float, float, float],
    secondary_lin: tuple[float, float, float, float],
) -> None:
    """Ensure all 4 standardized spectrum styles exist so any community .blend supports them."""
    coll = _ensure_collection("02_Audio_Spectrum")

    # 1. Bars style (HZ_SpecStyle_Bars + HZ_SpecStyle_BarCaps)
    m_bars = _ensure_attr_emission_material(
        "HZ_Mat_SpecBars",
        "bar_energy",
        "HZ_SpecBarsRamp",
        primary_lin,
        secondary_lin,
        min_str=1.35,
        max_str=3.2,
    )
    if _get_obj("HZ_SpecStyle_Bars") is None:
        mesh = bpy.data.meshes.new("HZ_SpecStyle_Bars_Mesh")
        mesh.from_pydata([(0.0, 0.0, 0.02)] * BARS_STYLE_COUNT, [], [])
        for aname, val in (("bar_height", 0.1), ("bar_width", 0.05), ("bar_energy", 0.2)):
            attr = mesh.attributes.new(name=aname, type="FLOAT", domain="POINT")
            attr.data.foreach_set("value", [val] * BARS_STYLE_COUNT)
        obj = bpy.data.objects.new("HZ_SpecStyle_Bars", mesh)
        coll.objects.link(obj)
        mod = obj.modifiers.new("HZ_GN_SpecBars", type="NODES")
        mod.node_group = _ensure_gn_bars("HZ_GN_SpecBars", m_bars, downward=False)

    m_caps = _ensure_attr_emission_material(
        "HZ_Mat_SpecBarCaps",
        "bar_energy",
        "HZ_SpecBarCapsRamp",
        secondary_lin,
        (1.0, 1.0, 1.0, 1.0),
        min_str=2.0,
        max_str=3.6,
    )
    if _get_obj("HZ_SpecStyle_BarCaps") is None:
        mesh = bpy.data.meshes.new("HZ_SpecStyle_BarCaps_Mesh")
        mesh.from_pydata([(0.0, 0.2, 0.024)] * BARS_STYLE_COUNT, [], [])
        for aname, val in (("bar_height", 0.04), ("bar_width", 0.055), ("bar_energy", 0.8)):
            attr = mesh.attributes.new(name=aname, type="FLOAT", domain="POINT")
            attr.data.foreach_set("value", [val] * BARS_STYLE_COUNT)
        obj = bpy.data.objects.new("HZ_SpecStyle_BarCaps", mesh)
        coll.objects.link(obj)
        mod = obj.modifiers.new("HZ_GN_SpecBarCaps", type="NODES")
        mod.node_group = _ensure_gn_bars("HZ_GN_SpecBarCaps", m_caps, downward=False)

    # 2. Radial style (HZ_SpecStyle_Radial)
    m_rad = _ensure_attr_emission_material(
        "HZ_Mat_SpecRadial",
        "bar_energy",
        "HZ_SpecRadialRamp",
        primary_lin,
        secondary_lin,
        min_str=1.5,
        max_str=3.8,
    )
    if _get_obj("HZ_SpecStyle_Radial") is None:
        mesh = bpy.data.meshes.new("HZ_SpecStyle_Radial_Mesh")
        verts = [
            (
                math.cos(2.0 * math.pi * i / float(RADIAL_STYLE_COUNT)),
                math.sin(2.0 * math.pi * i / float(RADIAL_STYLE_COUNT)),
                0.0,
            )
            for i in range(RADIAL_STYLE_COUNT)
        ]
        mesh.from_pydata(verts, [], [])
        for aname, val in (("bar_length", 0.2), ("bar_thickness", 0.03), ("bar_energy", 0.3)):
            attr = mesh.attributes.new(name=aname, type="FLOAT", domain="POINT")
            attr.data.foreach_set("value", [val] * RADIAL_STYLE_COUNT)
        obj = bpy.data.objects.new("HZ_SpecStyle_Radial", mesh)
        coll.objects.link(obj)
        mod = obj.modifiers.new("HZ_GN_SpecRadial", type="NODES")
        mod.node_group = _ensure_gn_radial_spec("HZ_GN_SpecRadial", m_rad)

    # 3. Audio-reactive Particles style (HZ_SpecStyle_Particles)
    m_sp = _ensure_attr_emission_material(
        "HZ_Mat_SpecParticles",
        "p_energy",
        "HZ_SpecParticlesRamp",
        secondary_lin,
        primary_lin,
        min_str=0.85,
        max_str=3.8,
    )
    if _get_obj("HZ_SpecStyle_Particles") is None:
        mesh = bpy.data.meshes.new("HZ_SpecStyle_Particles_Mesh")
        mesh.from_pydata([(0.0, 0.0, 0.02)] * SPEC_PARTICLES_COUNT, [], [])
        for aname, val in (("p_radius", 0.03), ("p_energy", 0.4)):
            attr = mesh.attributes.new(name=aname, type="FLOAT", domain="POINT")
            attr.data.foreach_set("value", [val] * SPEC_PARTICLES_COUNT)
        obj = bpy.data.objects.new("HZ_SpecStyle_Particles", mesh)
        coll.objects.link(obj)
        mod = obj.modifiers.new("HZ_GN_SpecParticles", type="NODES")
        mod.node_group = _ensure_gn_spec_particles("HZ_GN_SpecParticles", m_sp)

    # 4. Waveform ribbons (check each ribbon independently for partially pre-built community packs)
    for rib_name, mat_name, z_pos, c_lo, c_hi, strength in (
        (
            "HZ_SpecWave_Back",
            "HZ_Mat_WaveBack",
            -0.025,
            (primary_lin[0] * 0.4, primary_lin[1] * 0.4, primary_lin[2] * 0.4, 1.0),
            primary_lin,
            1.7,
        ),
        (
            "HZ_SpecWave_Front",
            "HZ_Mat_WaveFront",
            0.01,
            (0.88, 0.91, 0.97, 1.0),
            (1.0, 1.0, 1.0, 1.0),
            1.95,
        ),
        (
            "HZ_SpecLine_Electric",
            "HZ_Mat_ElectricLine",
            -0.008,
            primary_lin,
            secondary_lin,
            2.6,
        ),
    ):
        if _get_obj(rib_name) is not None:
            continue
        mesh = bpy.data.meshes.new(f"{rib_name}_Mesh")
        verts_rib: list[tuple[float, float, float]] = []
        faces: list[tuple[int, int, int, int]] = []
        for i in range(WAVE_SAMPLES):
            t = i / float(WAVE_SAMPLES - 1)
            verts_rib.append((t, 0.0, z_pos))
            verts_rib.append((t, 0.05, z_pos))
        for i in range(WAVE_SAMPLES - 1):
            b0 = i * 2
            faces.append((b0, b0 + 2, b0 + 3, b0 + 1))
        mesh.from_pydata(verts_rib, [], faces)
        uv_layer = mesh.uv_layers.new(name="UVMap")
        for poly in mesh.polygons:
            for li in poly.loop_indices:
                vi = mesh.loops[li].vertex_index
                uv_layer.data[li].uv = ((vi // 2) / float(WAVE_SAMPLES - 1), float(vi % 2))
        mesh.update()
        obj = bpy.data.objects.new(rib_name, mesh)
        coll.objects.link(obj)
        mat = bpy.data.materials.get(mat_name)
        if mat is None:
            mat = bpy.data.materials.new(mat_name)
            mat.use_nodes = True
            nt = mat.node_tree
            nt.nodes.clear()
            tc = nt.nodes.new("ShaderNodeTexCoord")
            sep = nt.nodes.new("ShaderNodeSeparateXYZ")
            ramp = nt.nodes.new("ShaderNodeValToRGB")
            ramp.name = f"{mat_name.replace('HZ_Mat_', 'HZ_')}Ramp"
            ramp.color_ramp.elements[0].color = c_lo
            ramp.color_ramp.elements[1].color = c_hi
            emit = nt.nodes.new("ShaderNodeEmission")
            emit.inputs["Strength"].default_value = strength
            out = nt.nodes.new("ShaderNodeOutputMaterial")
            nt.links.new(tc.outputs["UV"], sep.inputs["Vector"])
            nt.links.new(sep.outputs["Y"], ramp.inputs["Fac"])
            nt.links.new(ramp.outputs["Color"], emit.inputs["Color"])
            nt.links.new(emit.outputs["Emission"], out.inputs["Surface"])
        obj.data.materials.append(mat)


def _ribbon_sample_count(obj_name: str, fallback: int = WAVE_SAMPLES) -> int:
    obj = _get_obj(obj_name)
    if obj is None or len(obj.data.vertices) < 4:
        return fallback
    return len(obj.data.vertices) // 2


def _update_ribbon_xy(
    obj_name: str,
    *,
    x_coords: np.ndarray,
    top_y: np.ndarray,
    bottom_y: np.ndarray,
) -> None:
    obj = _get_obj(obj_name)
    if obj is None:
        return
    mesh = obj.data
    n_cols = len(mesh.vertices) // 2
    if n_cols < 2:
        return
    if x_coords.shape[0] != n_cols:
        src = np.linspace(0.0, 1.0, x_coords.shape[0], dtype=np.float32)
        dst = np.linspace(0.0, 1.0, n_cols, dtype=np.float32)
        x_coords = np.interp(dst, src, x_coords).astype(np.float32)
        top_y = np.interp(dst, src, top_y).astype(np.float32)
        bottom_y = np.interp(dst, src, bottom_y).astype(np.float32)
    coords = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
    mesh.vertices.foreach_get("co", coords)
    xyz = coords.reshape((-1, 3))
    xyz[0 : n_cols * 2 : 2, 0] = x_coords
    xyz[1 : n_cols * 2 : 2, 0] = x_coords
    xyz[0 : n_cols * 2 : 2, 1] = bottom_y
    xyz[1 : n_cols * 2 : 2, 1] = top_y
    mesh.vertices.foreach_set("co", xyz.ravel())
    mesh.update()


def _ensure_cover_alpha_blended(cover_obj_name: str | None = None) -> None:
    """Ensure CoverArt material honors RGBA alpha channel so circular covers have clean edges."""
    mat = _resolve_material(cover_obj_name, "HZ_Mat_CoverArt")
    if mat is None or not mat.use_nodes or mat.node_tree is None:
        return
    if hasattr(mat, "surface_render_method"):
        mat.surface_render_method = "BLENDED"
    nt = mat.node_tree
    tex = nt.nodes.get("HZ_CoverImage") or next(
        (n for n in nt.nodes if n.type == "TEX_IMAGE"), None
    )
    emit = nt.nodes.get("HZ_CoverEmission") or next(
        (n for n in nt.nodes if n.type == "EMISSION"), None
    )
    out = next((n for n in nt.nodes if n.type == "OUTPUT_MATERIAL"), None)
    if tex is None or emit is None or out is None:
        return
    if nt.nodes.get("HZ_CoverAlphaMix") is None:
        transp = nt.nodes.new("ShaderNodeBsdfTransparent")
        mix_s = nt.nodes.new("ShaderNodeMixShader")
        mix_s.name = "HZ_CoverAlphaMix"
        nt.links.new(tex.outputs["Alpha"], mix_s.inputs["Fac"])
        nt.links.new(transp.outputs["BSDF"], mix_s.inputs[1])
        nt.links.new(emit.outputs["Emission"], mix_s.inputs[2])
        nt.links.new(mix_s.outputs["Shader"], out.inputs["Surface"])


def apply_static_assets_and_theme(
    scene: Any, job: dict[str, Any]
) -> tuple[dict[int, Any], float, float]:
    """Bind images, VisualComponents colors, cover placement, and compositor overlays."""
    cfg = job["config"]
    comp = job["components"]
    contract = job.get("scene_contract", {})

    scene.render.resolution_x = int(cfg["width"])
    scene.render.resolution_y = int(cfg["height"])
    scene.render.fps = int(cfg["fps"])
    scene.eevee.taa_render_samples = int(cfg.get("eevee_samples", 16))
    scene.render.image_settings.compression = 15

    spec_cfg = comp["spectrum"]
    primary_lin = hex_to_linear_rgba(spec_cfg["primary_color"])
    secondary_lin = hex_to_linear_rgba(spec_cfg["secondary_color"])

    cam_obj = _get_obj(contract.get("camera", "HZ_Camera"))
    if cam_obj is not None and cam_obj.type == "CAMERA":
        scene.camera = cam_obj

    backdrop_name = contract.get("backdrop", "HZ_Backdrop")
    hud_backplate_name = contract.get("hud_backplate", "HZ_HudBackplate")
    cover_art_name = contract.get("cover_art", "HZ_CoverArt")
    cover_glow_name = contract.get("cover_glow", "HZ_CoverGlow")
    progress_fill_name = contract.get("progress_fill", "HZ_ProgressFill")

    _ensure_standard_spectrum_objects(primary_lin, secondary_lin)
    _ensure_cover_alpha_blended(cover_art_name)

    # Capture .blend artistic baseline before applying per-frame animation
    bg_base_strength = _get_mat_input_obj(
        backdrop_name, "HZ_Mat_Backdrop", "HZ_BackdropEmission", "Strength", 0.65
    )
    bg_base_wash = _get_mat_input_obj(
        backdrop_name, "HZ_Mat_Backdrop", "HZ_BackdropWashMix", "Factor", 0.14
    )

    # Bind 3D image textures via contracted objects (falling back to standard material names)
    bg_img = load_image_srgb(job["background_png"])
    bp_img = load_image_srgb(job["backplate_png"])
    cov_img = load_image_srgb(job["cover_png"])
    fg_img = load_image_srgb(job["foreground_png"])

    _bind_material_image(
        _resolve_material(backdrop_name, "HZ_Mat_Backdrop"), "HZ_BackdropImage", bg_img
    )
    _bind_material_image(
        _resolve_material(hud_backplate_name, "HZ_Mat_HudBackplate"), "HZ_BackplateImage", bp_img
    )
    _bind_material_image(
        _resolve_material(cover_art_name, "HZ_Mat_CoverArt"), "HZ_CoverImage", cov_img
    )

    # Apply hue-preserving theme colors across materials
    deep_primary = (primary_lin[0] * 0.38, primary_lin[1] * 0.38, primary_lin[2] * 0.38, 1.0)
    mid_primary = (
        min(1.0, primary_lin[0] * 0.85 + secondary_lin[0] * 0.20),
        min(1.0, primary_lin[1] * 0.85 + secondary_lin[1] * 0.20),
        min(1.0, primary_lin[2] * 0.85 + secondary_lin[2] * 0.20),
        1.0,
    )
    _set_ramp_color("HZ_Mat_WaveBack", "HZ_WaveBackRamp", 0, deep_primary)
    _set_ramp_color("HZ_Mat_WaveBack", "HZ_WaveBackRamp", 1, primary_lin)
    _set_ramp_color("HZ_Mat_ElectricLine", "HZ_ElectricLineRamp", 0, primary_lin)
    _set_ramp_color("HZ_Mat_ElectricLine", "HZ_ElectricLineRamp", 1, secondary_lin)
    _set_ramp_color("HZ_Mat_SpecBars", "HZ_SpecBarsRamp", 0, primary_lin)
    _set_ramp_color("HZ_Mat_SpecBars", "HZ_SpecBarsRamp", 1, secondary_lin)
    _set_ramp_color("HZ_Mat_SpecBarsMirror", "HZ_SpecBarsMirrorRamp", 0, secondary_lin)
    _set_ramp_color("HZ_Mat_SpecBarsMirror", "HZ_SpecBarsMirrorRamp", 1, primary_lin)
    _set_ramp_color("HZ_Mat_SpecBarCaps", "HZ_SpecBarCapsRamp", 0, secondary_lin)
    _set_ramp_color("HZ_Mat_SpecRadial", "HZ_SpecRadialRamp", 0, primary_lin)
    _set_ramp_color("HZ_Mat_SpecRadial", "HZ_SpecRadialRamp", 1, secondary_lin)
    _set_ramp_color("HZ_Mat_SpecParticles", "HZ_SpecParticlesRamp", 0, secondary_lin)
    _set_ramp_color("HZ_Mat_SpecParticles", "HZ_SpecParticlesRamp", 1, primary_lin)
    _set_ramp_color("HZ_Mat_RadialHalo", "HZ_RadialHaloRamp", 0, primary_lin)
    _set_ramp_color("HZ_Mat_RadialHalo", "HZ_RadialHaloRamp", 1, mid_primary)
    _set_ramp_color("HZ_Mat_Backdrop", "HZ_BackdropAccentRamp", 1, primary_lin)
    _set_ramp_color("HZ_Mat_Particles", "HZ_ParticlesRamp", 0, primary_lin)
    _set_ramp_color("HZ_Mat_Particles", "HZ_ParticlesRamp", 2, secondary_lin)

    _set_mat_input_obj(
        cover_glow_name, "HZ_Mat_CoverGlow", "HZ_CoverGlowEmission", "Color", primary_lin
    )
    _set_mat_input("HZ_Mat_MiniEQCaps", "HZ_MiniEQCapEmission", "Color", primary_lin)
    _set_mat_input_obj(
        progress_fill_name, "HZ_Mat_ProgressFill", "HZ_ProgressFillEmission", "Color", primary_lin
    )
    _set_ramp_color("HZ_Mat_AmbientOrb", "HZ_AmbientOrbRamp", 1, secondary_lin)
    _set_mat_input("HZ_Mat_AmbientArcs", "HZ_AmbientArcsEmission", "Color", secondary_lin)

    # Dynamic Cover placement & visibility (square / circle / hidden)
    cover_cfg = comp["cover"]
    cover_bounds_raw = job.get("cover_bounds")
    if cover_bounds_raw and len(cover_bounds_raw) == 4:
        cover_bounds = (
            float(cover_bounds_raw[0]),
            float(cover_bounds_raw[1]),
            float(cover_bounds_raw[2]),
            float(cover_bounds_raw[3]),
        )
    else:
        cover_bounds = _rect_to_bounds(cover_cfg["rect"])

    cov_visible = cover_cfg["shape"] != "hidden"
    _set_visible(cover_art_name, cov_visible)
    _set_visible(cover_glow_name, cov_visible and bool(cover_cfg.get("glow_enabled", True)))
    if cov_visible:
        cov_obj = _get_obj(cover_art_name)
        if cov_obj is not None:
            _set_plane_world_rect(cov_obj, cover_bounds, z=-0.004, scale_margin=1.005)
        glow_obj = _get_obj(cover_glow_name)
        if glow_obj is not None:
            _set_plane_world_rect(glow_obj, cover_bounds, z=-0.08, scale_margin=1.48)

    # Spectrum style visibility switching (strictly activates chosen style)
    active_style = spec_cfg["style"]
    _set_visible("HZ_SpecStyle_Bars", active_style == "bars")
    _set_visible("HZ_SpecStyle_BarCaps", active_style == "bars")
    _set_visible("HZ_SpecStyle_BarsMirror", active_style == "bars")
    _set_visible("HZ_SpecWave_Back", active_style == "waveform")
    _set_visible("HZ_SpecWave_Front", active_style == "waveform")
    _set_visible("HZ_SpecLine_Electric", active_style == "waveform")
    _set_visible("HZ_SpecBars_Accent", active_style == "waveform")
    _set_visible("HZ_SpecStyle_Radial", active_style == "radial")
    _set_visible("HZ_SpecStyle_Particles", active_style == "particles")

    # Cyber HUD mini-EQ only shown when Cyber HUD lower-left cover + right-HUD layout is active
    hud_active = comp["text_overlay"]["style"] == "hud"
    show_mini_eq = (
        hud_active
        and cov_visible
        and float(cover_cfg["rect"]["x"]) < 0.12
        and float(cover_cfg["rect"]["y"]) >= 0.32
        and float(comp["text_overlay"]["rect"]["x"]) >= 0.35
    )
    _set_visible("HZ_MiniEQ", show_mini_eq)
    _set_visible("HZ_MiniEQ_Caps", show_mini_eq)

    # Floating ambient particles toggle
    particles_name = contract.get("particles", "HZ_Particles")
    _set_visible(particles_name, bool(comp["effects"]["floating_particles"]))

    # Progress bar visibility
    show_progress = comp["text_overlay"]["style"] != "hidden" and bool(
        comp["text_overlay"]["show_progress"]
    )
    _set_visible(contract.get("progress_fill", "HZ_ProgressFill"), show_progress)
    _set_visible(contract.get("progress_head", "HZ_ProgressHead"), show_progress)

    # Compositor HUD & timecode image binding
    comp_ng = scene.compositing_node_group
    if comp_ng is not None:
        hud_node = comp_ng.nodes.get(contract.get("compositor_hud_node", "HZ_Comp_HudForeground"))
        if hud_node is not None:
            hud_node.image = fg_img

    tc_images: dict[int, Any] = {}
    for sec_str, tc_path in job["timecode_pngs"].items():
        tc_images[int(sec_str)] = load_image_srgb(tc_path)
    return tc_images, bg_base_strength, bg_base_wash


def _update_spectrum_bars(
    ctx: DriverContext,
    bands: np.ndarray,
    peaks: np.ndarray,
    onset: float,
) -> None:
    su0, sv0, su1, sv1 = ctx.spectrum_box
    sx0, sy_top, _ = uv_to_world(su0, sv0, 0.02)
    sx1, sy_bottom, _ = uv_to_world(su1, sv1, 0.02)
    total_h = max(0.25, sy_top - sy_bottom)
    box_w = max(0.2, sx1 - sx0)

    mirror_obj = _get_obj("HZ_SpecStyle_BarsMirror")
    has_mirror = mirror_obj is not None and not mirror_obj.hide_render
    mirror_h = total_h * 0.24 if has_mirror else 0.0
    sy_base = sy_bottom + mirror_h
    max_h = max(0.18, total_h - mirror_h)

    bar_obj = _get_obj("HZ_SpecStyle_Bars")
    if bar_obj is None:
        return
    n_bars = len(bar_obj.data.vertices)
    step = box_w / float(max(n_bars, 1))
    xs = sx0 + step * (np.arange(n_bars, dtype=np.float32) + 0.5)

    bar_vals = smooth_resample(bands, n_bars, passes=1)
    peak_vals = smooth_resample(peaks, n_bars, passes=1)
    bar_energy = np.clip(np.tanh(bar_vals * (1.15 + 0.25 * onset)), 0.0, 1.0)
    peak_energy = np.clip(np.tanh(peak_vals * 1.15), 0.0, 1.0)
    heights = (0.04 + 0.90 * bar_energy) * max_h
    widths = np.full(n_bars, step * 0.44, dtype=np.float32)

    pts = np.zeros((n_bars, 3), dtype=np.float32)
    pts[:, 0] = xs
    pts[:, 1] = sy_base
    pts[:, 2] = 0.02
    bar_obj.data.vertices.foreach_set("co", pts.ravel())
    bar_obj.data.attributes["bar_height"].data.foreach_set("value", heights.tolist())
    if "bar_width" in bar_obj.data.attributes:
        bar_obj.data.attributes["bar_width"].data.foreach_set("value", widths.tolist())
    if "bar_energy" in bar_obj.data.attributes:
        bar_obj.data.attributes["bar_energy"].data.foreach_set("value", bar_energy.tolist())
    bar_obj.data.update()

    cap_obj = _get_obj("HZ_SpecStyle_BarCaps")
    if cap_obj is not None and len(cap_obj.data.vertices) == n_bars:
        cap_pts = pts.copy()
        cap_pts[:, 1] = sy_base + np.maximum(heights, (0.06 + 0.93 * peak_energy) * max_h) + 0.025
        cap_pts[:, 2] = 0.025
        cap_obj.data.vertices.foreach_set("co", cap_pts.ravel())
        cap_obj.data.attributes["bar_height"].data.foreach_set(
            "value", [max(0.02, max_h * 0.024)] * n_bars
        )
        if "bar_width" in cap_obj.data.attributes:
            cap_obj.data.attributes["bar_width"].data.foreach_set("value", (widths * 1.08).tolist())
        if "bar_energy" in cap_obj.data.attributes:
            cap_obj.data.attributes["bar_energy"].data.foreach_set("value", peak_energy.tolist())
        cap_obj.data.update()

    if has_mirror and mirror_obj is not None and len(mirror_obj.data.vertices) == n_bars:
        m_pts = pts.copy()
        m_pts[:, 1] = sy_base - 0.018
        m_pts[:, 2] = 0.015
        mirror_obj.data.vertices.foreach_set("co", m_pts.ravel())
        mirror_obj.data.attributes["bar_height"].data.foreach_set(
            "value", np.minimum(heights * 0.34, mirror_h * 0.96).tolist()
        )
        if "bar_width" in mirror_obj.data.attributes:
            mirror_obj.data.attributes["bar_width"].data.foreach_set("value", widths.tolist())
        if "bar_energy" in mirror_obj.data.attributes:
            mirror_obj.data.attributes["bar_energy"].data.foreach_set(
                "value", (bar_energy * 0.55).tolist()
            )
        mirror_obj.data.update()


def _update_spectrum_waveform(
    ctx: DriverContext,
    bands: np.ndarray,
    peaks: np.ndarray,
    mids: float,
    highs: float,
    onset: float,
    rel_time: float,
) -> None:
    su0, sv0, su1, sv1 = ctx.spectrum_box
    sx0, sy_top, _ = uv_to_world(su0, sv0, 0.0)
    sx1, sy_base, _ = uv_to_world(su1, sv1, 0.0)
    max_h = max(0.2, sy_top - sy_base)
    x_norm = np.linspace(0.0, 1.0, WAVE_SAMPLES, dtype=np.float32)
    x_world = sx0 + (sx1 - sx0) * x_norm
    base_y = np.full(WAVE_SAMPLES, sy_base, dtype=np.float32)

    back_shape = (
        0.55
        + 0.60 * np.exp(-((x_norm - 0.06) ** 2) / 0.025)
        + 0.45 * np.exp(-((x_norm - 0.96) ** 2) / 0.018)
    )
    peak_curve = smooth_resample(peaks, WAVE_SAMPLES, passes=10)
    back_heights = (
        np.clip(np.tanh(0.06 + peak_curve * back_shape * 0.85) * 0.78, 0.04, 0.82) * max_h
    )
    _update_ribbon_xy(
        "HZ_SpecWave_Back", x_coords=x_world, bottom_y=base_y, top_y=sy_base + back_heights
    )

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
    _update_ribbon_xy(
        "HZ_SpecWave_Front", x_coords=x_world, bottom_y=base_y, top_y=sy_base + front_heights
    )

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
    _update_ribbon_xy(
        "HZ_SpecLine_Electric",
        x_coords=x_world,
        bottom_y=line_y - thickness * 0.5,
        top_y=line_y + thickness * 0.5,
    )

    ab_obj = _get_obj("HZ_SpecBars_Accent")
    if ab_obj is not None:
        ab_mesh = ab_obj.data
        n_ab = len(ab_mesh.vertices)
        ab_x = np.linspace(0.0, 1.0, n_ab, dtype=np.float32)
        ab_vals = np.interp(
            ab_x, np.linspace(0.0, 1.0, bands.shape[0], dtype=np.float32), bands
        ).astype(np.float32)
        ab_local_avg = smooth_resample(ab_vals, n_ab, passes=3)
        ab_contrast = np.clip(ab_vals + 0.65 * np.maximum(0.0, ab_vals - ab_local_avg), 0.0, 1.2)
        left_taper = 0.16 + 0.92 * np.exp(-((ab_x - 0.05) ** 2) / 0.016) * (
            0.55 + 0.45 * np.cos(ab_x * 38.0 + rel_time * 4.5) ** 2
        )
        raw_spikes = np.power(ab_contrast, 2.35) * left_taper * (0.70 + 0.55 * onset)
        ab_heights = (0.015 + 0.88 * np.tanh(raw_spikes * 1.15)) * max_h

        ab_pts = np.zeros((n_ab, 3), dtype=np.float32)
        ab_pts[:, 0] = sx0 + (sx1 - sx0) * ((np.arange(n_ab, dtype=np.float32) + 0.5) / float(n_ab))
        ab_pts[:, 1] = sy_base
        ab_pts[:, 2] = 0.028
        ab_mesh.vertices.foreach_set("co", ab_pts.ravel())
        ab_mesh.attributes["bar_height"].data.foreach_set("value", ab_heights.tolist())
        ab_mesh.attributes["bar_energy"].data.foreach_set(
            "value", np.clip(raw_spikes, 0.0, 1.0).tolist()
        )
        ab_mesh.update()


def _update_spectrum_radial(
    ctx: DriverContext,
    bands: np.ndarray,
    sub_bass: float,
    onset: float,
    rel_time: float,
) -> None:
    rad_obj = _get_obj("HZ_SpecStyle_Radial")
    if rad_obj is None:
        return
    su0, sv0, su1, sv1 = ctx.spectrum_box
    sx0, sy_top, _ = uv_to_world(su0, sv0, 0.02)
    sx1, sy_base, _ = uv_to_world(su1, sv1, 0.02)
    box_w = max(0.3, sx1 - sx0)
    box_h = max(0.3, sy_top - sy_base)
    span = min(box_w, box_h)
    ring_r = span * 0.28
    max_bar_len = span * 0.21

    n_rad = len(rad_obj.data.vertices)
    angles = np.linspace(0.0, 2.0 * math.pi, n_rad, endpoint=False, dtype=np.float32)
    pts = np.zeros((n_rad, 3), dtype=np.float32)
    pts[:, 0] = ring_r * np.cos(angles)
    pts[:, 1] = ring_r * np.sin(angles)
    rad_obj.data.vertices.foreach_set("co", pts.ravel())

    half = max(1, n_rad // 2)
    rad_half = smooth_resample(bands, half, passes=1)
    rad_full = np.concatenate([rad_half, rad_half[::-1]])
    if rad_full.shape[0] < n_rad:
        rad_full = np.pad(rad_full, (0, n_rad - rad_full.shape[0]), mode="edge")
    rad_full = rad_full[:n_rad]

    energy = np.clip(np.tanh(rad_full * (1.05 + 0.35 * sub_bass + 0.25 * onset)), 0.0, 1.0)
    bar_lengths = (0.12 + 0.88 * energy) * max_bar_len
    bar_thick = max(0.012, (2.0 * math.pi * ring_r / float(n_rad)) * 0.45)

    rad_obj.location = Vector((0.5 * (sx0 + sx1), 0.5 * (sy_base + sy_top), 0.02))
    rad_obj.rotation_euler = Euler((0.0, 0.0, rel_time * 0.18), "XYZ")
    pulse = 1.0 + 0.05 * sub_bass + 0.025 * onset
    rad_obj.scale = Vector((pulse, pulse, 1.0))
    rad_obj.data.attributes["bar_length"].data.foreach_set("value", bar_lengths.tolist())
    rad_obj.data.attributes["bar_thickness"].data.foreach_set("value", [bar_thick] * n_rad)
    rad_obj.data.attributes["bar_energy"].data.foreach_set("value", energy.tolist())
    rad_obj.data.update()


def _update_spectrum_particles(
    ctx: DriverContext,
    bands: np.ndarray,
    highs: float,
    onset: float,
    rel_time: float,
) -> None:
    sp_obj = _get_obj("HZ_SpecStyle_Particles")
    if sp_obj is None:
        return
    su0, sv0, su1, sv1 = ctx.spectrum_box
    sx0, sy_top, _ = uv_to_world(su0, sv0, 0.02)
    sx1, sy_base, _ = uv_to_world(su1, sv1, 0.02)
    box_w = max(0.3, sx1 - sx0)
    box_h = max(0.3, sy_top - sy_base)

    n_p = len(sp_obj.data.vertices)
    if n_p <= ctx.spec_particle_seeds.shape[0]:
        seeds = ctx.spec_particle_seeds[:n_p]
    else:
        seeds = np.random.default_rng(seed=202613).random((n_p, 4), dtype=np.float32)
    u_base = seeds[:, 0]
    v_bias = seeds[:, 1]
    phase = seeds[:, 2] * 2.0 * math.pi
    z_off = (seeds[:, 3] - 0.5) * 0.35

    band_idx = np.clip((u_base * float(bands.shape[0] - 1)).astype(np.int32), 0, bands.shape[0] - 1)
    p_band = np.clip(np.tanh(bands[band_idx] * 1.25), 0.0, 1.0)

    x_pad = box_w * 0.025
    x_w = (sx0 + x_pad) + ((u_base + 0.022 * np.sin(rel_time * 1.8 + phase)) % 1.0) * (
        box_w - 2.0 * x_pad
    )
    lift = (0.08 + 0.84 * p_band) * (0.35 + 0.65 * v_bias)
    wave_bob = 0.05 * np.sin(rel_time * 3.4 + phase + u_base * 9.0) * (0.4 + highs)
    y_w = sy_base + np.clip(lift + wave_bob, 0.05, 0.95) * box_h

    pts = np.stack([x_w, y_w, 0.02 + z_off], axis=-1).astype(np.float32)
    radii = (0.011 + 0.040 * np.power(p_band, 1.35) + 0.018 * onset * v_bias) * min(
        1.25, max(0.6, box_h / 2.6)
    )

    sp_obj.data.vertices.foreach_set("co", pts.ravel())
    sp_obj.data.attributes["p_radius"].data.foreach_set("value", radii.tolist())
    sp_obj.data.attributes["p_energy"].data.foreach_set("value", p_band.tolist())
    sp_obj.data.update()


def _update_optional_accents(
    ctx: DriverContext,
    bands: np.ndarray,
    peaks: np.ndarray,
    sub_bass: float,
    bass: float,
    mids: float,
    highs: float,
    onset: float,
    rel_time: float,
) -> None:
    """Animate optional template-specific 3D accents (Cyber mini-EQ/halo, Ambient orb/arcs)."""
    meq_obj = _get_obj("HZ_MiniEQ")
    mcap_obj = _get_obj("HZ_MiniEQ_Caps")
    if meq_obj is not None and not meq_obj.hide_render and ctx.mini_eq_box is not None:
        mu0, mv0, _, mv1 = ctx.mini_eq_box
        _, my_top, _ = uv_to_world(mu0, mv0, 0.02)
        _, my_base, _ = uv_to_world(mu0, mv1, 0.02)
        m_max_h = max(0.1, my_top - my_base)
        n_m = len(meq_obj.data.vertices)
        m_x = np.linspace(0.0, 1.0, n_m, dtype=np.float32)
        m_profile = 0.48 + 0.65 * np.power(m_x, 1.15)
        meq_src = np.interp(m_x, np.linspace(0.0, 1.0, bands.shape[0]), bands).astype(np.float32)
        mpeak_src = np.interp(m_x, np.linspace(0.0, 1.0, peaks.shape[0]), peaks).astype(np.float32)
        meq_heights = np.clip(0.04 + meq_src * m_profile * 0.84, 0.03, 0.94) * m_max_h
        meq_obj.data.attributes["bar_height"].data.foreach_set("value", meq_heights.tolist())
        meq_obj.data.update()
        if mcap_obj is not None and len(mcap_obj.data.vertices) == n_m:
            mcap_y = my_base + np.clip(0.08 + mpeak_src * m_profile * 0.92, 0.06, 0.99) * m_max_h
            mcap_coords = np.empty(n_m * 3, dtype=np.float32)
            mcap_obj.data.vertices.foreach_get("co", mcap_coords)
            mcap_xyz = mcap_coords.reshape((-1, 3))
            mcap_xyz[:, 1] = mcap_y
            mcap_obj.data.vertices.foreach_set("co", mcap_xyz.ravel())
            mcap_obj.data.update()

    # Cyber HUD outer perimeter 3D radial halo
    halo_obj = _get_obj("HZ_RadialHalo")
    if halo_obj is not None and not halo_obj.hide_render:
        n_h = len(halo_obj.data.vertices)
        half_h = max(1, n_h // 2)
        rad_half = np.interp(
            np.linspace(0.0, 1.0, half_h, dtype=np.float32),
            np.linspace(0.0, 1.0, bands.shape[0], dtype=np.float32),
            bands,
        ).astype(np.float32)
        rad_full = np.concatenate([rad_half, rad_half[::-1]])[:n_h]
        rad_boosted = np.clip(rad_full * (0.78 + 0.42 * sub_bass + 0.25 * onset), 0.0, 1.0)
        halo_obj.rotation_euler = Euler((0.0, 0.0, rel_time * 0.075), "XYZ")
        rad_scale = 1.0 + 0.035 * sub_bass + 0.015 * onset
        halo_obj.scale = Vector((rad_scale, rad_scale, 1.0))
        halo_obj.data.attributes["band_energy"].data.foreach_set("value", rad_boosted.tolist())
        halo_obj.data.update()

    # Anime Ambient ethereal optical light core, vertical shaft, and sweeping orbital arcs
    orb_obj = _get_obj("HZ_AmbientOrb")
    if orb_obj is not None and not orb_obj.hide_render:
        orb_s = 1.0 + 0.14 * sub_bass + 0.08 * onset
        orb_obj.scale = Vector((orb_s, orb_s, 1.0))
        _set_mat_input(
            "HZ_Mat_AmbientOrb",
            "HZ_AmbientOrbEmission",
            "Strength",
            2.4 + 1.8 * bass + 1.2 * onset,
        )

    ray_obj = _get_obj("HZ_AmbientRay")
    if ray_obj is not None and not ray_obj.hide_render:
        ray_obj.scale = Vector((1.0 + 0.12 * mids, 1.0 + 0.08 * bass, 1.0))
        _set_mat_input(
            "HZ_Mat_AmbientRay",
            "HZ_AmbientRayEmission",
            "Strength",
            1.4 + 1.1 * highs + 0.8 * onset,
        )

    arcs_obj = _get_obj("HZ_AmbientArcs")
    if arcs_obj is not None and not arcs_obj.hide_render:
        arcs_obj.rotation_euler = Euler(
            (
                0.22 * math.sin(rel_time * 0.35),
                0.18 * math.cos(rel_time * 0.28),
                rel_time * 0.16,
            ),
            "XYZ",
        )
        arc_s = 1.0 + 0.05 * bass + 0.03 * mids
        arcs_obj.scale = Vector((arc_s, arc_s, arc_s))
        _set_mat_input(
            "HZ_Mat_AmbientArcs",
            "HZ_AmbientArcsEmission",
            "Strength",
            1.8 + 1.4 * mids + 0.9 * onset,
        )


def _update_ambient_particles(
    ctx: DriverContext,
    audio_idx: int,
    rel_time: float,
    highs: float,
    onset: float,
) -> None:
    p_name = ctx.contract.get("particles", "HZ_Particles")
    p_obj = _get_obj(p_name)
    if p_obj is None or p_obj.hide_render or ctx.particle_base_xyz is None:
        return

    start_idx = max(0, min(len(ctx.cumulative_mids) - 1, int(round(ctx.start_sec * ctx.feat_fps))))
    cur_idx = max(0, min(len(ctx.cumulative_mids) - 1, audio_idx))
    mids_integral = float(ctx.cumulative_mids[cur_idx] - ctx.cumulative_mids[start_idx]) / float(
        ctx.feat_fps
    )
    drift_y = rel_time * 0.28 + max(0.0, mids_integral) * 0.22
    drift_x = rel_time * 0.11

    new_xyz = ctx.particle_base_xyz.copy()
    fg_mask = (
        ctx.particle_is_foreground
        if ctx.particle_is_foreground is not None
        else np.zeros(new_xyz.shape[0], dtype=bool)
    )
    bg_mask = ~fg_mask

    new_xyz[bg_mask, 0] = (
        (new_xyz[bg_mask, 0] + drift_x + 0.20 * np.sin(rel_time * 1.1 + new_xyz[bg_mask, 1]) + 9.5)
        % 19.0
    ) - 9.5
    new_xyz[bg_mask, 1] = ((new_xyz[bg_mask, 1] + drift_y + 5.5) % 11.0) - 5.5

    if np.any(fg_mask):
        new_xyz[fg_mask, 0] = ((new_xyz[fg_mask, 0] + drift_x * 1.2 + 9.0) % 18.0) - 9.0
        new_xyz[fg_mask, 1] = new_xyz[fg_mask, 1] + 0.12 * np.sin(
            rel_time * 0.9 + new_xyz[fg_mask, 0] * 0.4
        )

    p_obj.data.vertices.foreach_set("co", new_xyz.ravel())
    p_obj.data.update()
    _set_mat_input_obj(
        p_name,
        "HZ_Mat_Particles",
        "HZ_ParticlesEmission",
        "Strength",
        2.0 + 1.8 * highs + 1.2 * onset,
    )


def update_scene_for_time(ctx: DriverContext, track_time: float) -> None:
    """Update all 5 VisualComponents layers, Geometry Nodes, progress bar, and Compositor."""
    num_frames = int(ctx.features["num_frames"])
    audio_idx = max(0, min(num_frames - 1, int(round(track_time * ctx.feat_fps))))
    rel_time = max(0.0, track_time - ctx.start_sec)

    sensitivity = float(ctx.components["spectrum"]["sensitivity"])
    bands_raw = np.asarray(ctx.features["fft_bands"][audio_idx], dtype=np.float32)
    peaks_raw = np.asarray(ctx.features["fft_peaks"][audio_idx], dtype=np.float32)
    bands = np.clip(bands_raw * sensitivity, 0.0, 1.5)
    peaks = np.clip(peaks_raw * sensitivity, 0.0, 1.5)

    sub_bass = float(ctx.features["sub_bass"][audio_idx])
    bass = float(ctx.features["bass"][audio_idx])
    mids = float(ctx.features["mids"][audio_idx])
    highs = float(ctx.features["highs"][audio_idx])
    onset = float(ctx.features["onset_strength"][audio_idx])
    loudness = float(ctx.features["loudness"][audio_idx])

    # 1. Background breathing & luminance pulse (relative to .blend baseline — Escape Hatch safe!)
    backdrop_name = ctx.contract.get("backdrop", "HZ_Backdrop")
    bg_obj = _get_obj(backdrop_name)
    zoom_strength = float(ctx.components["background"]["bass_zoom_strength"])
    if bg_obj is not None:
        bg_factor = 1.0 + (0.04 * zoom_strength) * sub_bass + (0.018 * zoom_strength) * onset
        bx, by, bz = ctx.backdrop_base_scale
        bg_obj.scale = Vector((bx * bg_factor, by * bg_factor, bz))

    bg_mode = ctx.components["background"]["mode"]
    if bg_mode == "artwork":
        bg_emit = ctx.backdrop_base_strength * (1.0 + 0.08 * bass + 0.05 * onset)
        bg_wash = ctx.backdrop_base_wash + 0.04 * loudness
    else:
        bg_emit = ctx.backdrop_base_strength * (1.0 + 0.25 * bass + 0.14 * mids + 0.12 * onset)
        bg_wash = ctx.backdrop_base_wash + 0.16 * loudness
    _set_mat_input_obj(backdrop_name, "HZ_Mat_Backdrop", "HZ_BackdropEmission", "Strength", bg_emit)
    _set_mat_input_obj(
        backdrop_name,
        "HZ_Mat_Backdrop",
        "HZ_BackdropNoiseMap",
        "Location",
        (rel_time * 0.08, rel_time * 0.045, 0.0),
    )
    _set_mat_input_obj(backdrop_name, "HZ_Mat_Backdrop", "HZ_BackdropWashMix", "Factor", bg_wash)

    # 2. Cover pulse
    cover_art_name = ctx.contract.get("cover_art", "HZ_CoverArt")
    cover_glow_name = ctx.contract.get("cover_glow", "HZ_CoverGlow")
    _set_mat_input_obj(
        cover_art_name, "HZ_Mat_CoverArt", "HZ_CoverEmission", "Strength", 1.00 + 0.10 * onset
    )
    _set_mat_input_obj(
        cover_glow_name,
        "HZ_Mat_CoverGlow",
        "HZ_CoverGlowEmission",
        "Strength",
        1.1 + 1.8 * sub_bass + 1.0 * onset,
    )

    # 3. Active Spectrum style
    style = ctx.components["spectrum"]["style"]
    if style == "bars":
        _update_spectrum_bars(ctx, bands, peaks, onset)
    elif style == "waveform":
        _update_spectrum_waveform(ctx, bands, peaks, mids, highs, onset, rel_time)
    elif style == "radial":
        _update_spectrum_radial(ctx, bands, sub_bass, onset, rel_time)
    elif style == "particles":
        _update_spectrum_particles(ctx, bands, highs, onset, rel_time)

    # Template-specific optional accents & ambient 3D particles
    _update_optional_accents(ctx, bands, peaks, sub_bass, bass, mids, highs, onset, rel_time)
    _update_ambient_particles(ctx, audio_idx, rel_time, highs, onset)

    # 4. Progress bar fill & playhead
    pf_obj = _get_obj(ctx.contract.get("progress_fill", "HZ_ProgressFill"))
    ph_obj = _get_obj(ctx.contract.get("progress_head", "HZ_ProgressHead"))
    if pf_obj is not None and not pf_obj.hide_render:
        pu0, pv, pu1, _ = ctx.progress_rail
        px0, py_rail, _ = uv_to_world(pu0, pv, 0.035)
        px1, _, _ = uv_to_world(pu1, pv, 0.035)
        prog = max(0.005, min(1.0, track_time / max(ctx.duration_sec, 0.001)))
        fill_w = max(0.02, (px1 - px0) * prog)
        pf_obj.location = Vector((px0, py_rail, 0.035))
        pf_obj.scale = Vector((fill_w, 1.0, 1.0))
        if ph_obj is not None and not ph_obj.hide_render:
            ph_obj.location = Vector((px0 + fill_w, py_rail, 0.042))

    # 5. Compositor Optical Effects (modulated relative to .blend baseline so GUI edits survive)
    comp_ng = ctx.scene.compositing_node_group
    fx = ctx.components["effects"]
    bloom_base = float(fx["bloom_intensity"])
    bloom_scale = bloom_base / 0.34 if bloom_base > 0.0 else 0.0
    _set_comp_input(
        comp_ng,
        ctx.contract.get("compositor_bloom_node", "HZ_Comp_Bloom"),
        "Strength",
        ctx.bloom_base_strength * bloom_scale * (0.65 + 0.45 * onset + 0.22 * sub_bass),
    )
    _set_comp_input(
        comp_ng,
        ctx.contract.get("compositor_streaks_node", "HZ_Comp_Streaks"),
        "Strength",
        ctx.streaks_base_strength * bloom_scale * (0.75 + 1.25 * onset),
    )
    _set_comp_input(
        comp_ng,
        ctx.contract.get("compositor_post_glow_node", "HZ_Comp_PostGlow"),
        "Strength",
        ctx.post_glow_base_strength * min(1.4, bloom_scale) if bloom_base > 0.0 else 0.0,
    )

    shake_scale = float(fx["bass_shake"])
    shake_node = ctx.contract.get("compositor_shake_node", "HZ_Comp_CameraShake")
    if shake_scale <= 0.0:
        _set_comp_input(comp_ng, shake_node, "X", 0.0)
        _set_comp_input(comp_ng, shake_node, "Y", 0.0)
        _set_comp_input(comp_ng, shake_node, "Angle", 0.0)
        _set_comp_input(comp_ng, shake_node, "Scale", 1.0)
    else:
        punch = max(0.0, onset - 0.20) * shake_scale
        px_scale = float(ctx.cfg["width"]) / 1920.0
        _set_comp_input(
            comp_ng, shake_node, "X", punch * 6.5 * px_scale * math.sin(rel_time * 47.0 + 0.4)
        )
        _set_comp_input(
            comp_ng, shake_node, "Y", punch * 4.5 * px_scale * math.cos(rel_time * 39.0 + 1.1)
        )
        _set_comp_input(comp_ng, shake_node, "Angle", punch * 0.0028 * math.sin(rel_time * 31.0))
        _set_comp_input(
            comp_ng,
            shake_node,
            "Scale",
            1.008 + min(0.02, 0.008 * shake_scale * (sub_bass + 0.5 * onset)),
        )

    base_ca = float(fx["chromatic_aberration"])
    ca_val = (
        base_ca * 0.25 + base_ca * 0.72 * onset + base_ca * 0.18 * sub_bass
        if base_ca > 0.0
        else 0.0
    )
    _set_comp_input(
        comp_ng, ctx.contract.get("compositor_lens_node", "HZ_Comp_LensDist"), "Dispersion", ca_val
    )

    if comp_ng is not None and ctx.tc_images:
        tc_node_name = ctx.contract.get("compositor_timecode_node", "HZ_Comp_Timecode")
        tc_node = comp_ng.nodes.get(tc_node_name)
        if tc_node is not None:
            sec_key = int(math.floor(track_time))
            if sec_key in ctx.tc_images:
                tc_node.image = ctx.tc_images[sec_key]
            else:
                nearest = min(ctx.tc_images.keys(), key=lambda k: abs(k - sec_key))
                tc_node.image = ctx.tc_images[nearest]


def _default_components_from_legacy_job(job: dict[str, Any]) -> dict[str, Any]:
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


def run_render_job(job_path: Path) -> None:
    bpy.context.preferences.filepaths.save_version = 0
    job = json.loads(job_path.read_text(encoding="utf-8"))
    features = json.loads(Path(job["audio_features_json"]).read_text(encoding="utf-8"))
    cfg = job["config"]
    mode = job["mode"]

    if "components" not in job or job["components"] is None:
        job["components"] = _default_components_from_legacy_job(job)

    scene = bpy.context.scene
    custom_scene_mode = bool(job.get("custom_scene_mode", False))
    contract = job.get("scene_contract", {})
    if custom_scene_mode:
        scene.render.resolution_x = int(cfg["width"])
        scene.render.resolution_y = int(cfg["height"])
        scene.render.fps = int(cfg["fps"])
        scene.eevee.taa_render_samples = int(cfg.get("eevee_samples", 16))
        scene.render.image_settings.compression = 15
        backdrop_name = contract.get("backdrop", "HZ_Backdrop")
        bg_base_strength = _get_mat_input_obj(
            backdrop_name, "HZ_Mat_Backdrop", "HZ_BackdropEmission", "Strength", 0.65
        )
        bg_base_wash = _get_mat_input_obj(
            backdrop_name, "HZ_Mat_Backdrop", "HZ_BackdropWashMix", "Factor", 0.14
        )
        tc_images = {int(k): load_image_srgb(v) for k, v in job.get("timecode_pngs", {}).items()}
    else:
        tc_images, bg_base_strength, bg_base_wash = apply_static_assets_and_theme(scene, job)
    layout = job["layout"]
    components = job["components"]

    p_obj = _get_obj(contract.get("particles", "HZ_Particles"))
    particle_base_xyz: np.ndarray | None = None
    particle_is_fg: np.ndarray | None = None
    if p_obj is not None and len(p_obj.data.vertices) > 0:
        p_buf = np.empty(len(p_obj.data.vertices) * 3, dtype=np.float32)
        p_obj.data.vertices.foreach_get("co", p_buf)
        particle_base_xyz = p_buf.reshape((-1, 3)).copy()
        particle_is_fg = particle_base_xyz[:, 2] > 0.5

    rng = np.random.default_rng(seed=202613)
    spec_particle_seeds = rng.random((SPEC_PARTICLES_COUNT, 4), dtype=np.float32)

    mids_arr = np.asarray(features["mids"], dtype=np.float64)
    cumulative_mids = np.cumsum(mids_arr)

    prog_raw = job.get("progress_bar")
    if prog_raw and isinstance(prog_raw, dict):
        progress_rail = _rect_to_bounds(prog_raw)
    else:
        progress_rail = _rect_to_bounds(layout["progress_bar"])

    backdrop_obj = _get_obj(contract.get("backdrop", "HZ_Backdrop"))
    bg_base_scale = (
        (float(backdrop_obj.scale.x), float(backdrop_obj.scale.y), float(backdrop_obj.scale.z))
        if backdrop_obj is not None
        else (1.0, 1.0, 1.0)
    )
    bloom_base = _get_comp_input(
        scene.compositing_node_group,
        contract.get("compositor_bloom_node", "HZ_Comp_Bloom"),
        "Strength",
        0.32,
    )
    streaks_base = _get_comp_input(
        scene.compositing_node_group,
        contract.get("compositor_streaks_node", "HZ_Comp_Streaks"),
        "Strength",
        0.08,
    )
    post_glow_base = _get_comp_input(
        scene.compositing_node_group,
        contract.get("compositor_post_glow_node", "HZ_Comp_PostGlow"),
        "Strength",
        0.05,
    )

    mini_eq_raw = layout.get("mini_eq_box") if isinstance(layout, dict) else None
    mini_eq_box = _rect_to_bounds(mini_eq_raw) if isinstance(mini_eq_raw, dict) else None

    ctx = DriverContext(
        scene=scene,
        features=features,
        cfg=cfg,
        components=components,
        contract=contract,
        mini_eq_box=mini_eq_box,
        spectrum_box=_rect_to_bounds(components["spectrum"]["rect"]),
        progress_rail=progress_rail,
        tc_images=tc_images,
        particle_base_xyz=particle_base_xyz,
        particle_is_foreground=particle_is_fg,
        spec_particle_seeds=spec_particle_seeds,
        cumulative_mids=cumulative_mids,
        backdrop_base_scale=bg_base_scale,
        backdrop_base_strength=bg_base_strength,
        backdrop_base_wash=bg_base_wash,
        bloom_base_strength=bloom_base,
        streaks_base_strength=streaks_base,
        post_glow_base_strength=post_glow_base,
        start_sec=float(job["start_sec"]),
        duration_sec=float(features["metadata"]["duration_sec"]),
        feat_fps=int(features["fps"]),
    )

    def _save_scene_preserving_baselines(path_str: str, preview_time: float) -> None:
        """Save scene.blend at preview_time geometry without baking animated baseline drifts."""
        update_scene_for_time(ctx, preview_time)
        bg_name = ctx.contract.get("backdrop", "HZ_Backdrop")
        bg_o = _get_obj(bg_name)
        if bg_o is not None:
            bg_o.scale = Vector(ctx.backdrop_base_scale)
        _set_mat_input_obj(
            bg_name,
            "HZ_Mat_Backdrop",
            "HZ_BackdropEmission",
            "Strength",
            ctx.backdrop_base_strength,
        )
        _set_mat_input_obj(
            bg_name, "HZ_Mat_Backdrop", "HZ_BackdropWashMix", "Factor", ctx.backdrop_base_wash
        )
        c_ng = ctx.scene.compositing_node_group
        _set_comp_input(
            c_ng,
            ctx.contract.get("compositor_bloom_node", "HZ_Comp_Bloom"),
            "Strength",
            ctx.bloom_base_strength,
        )
        _set_comp_input(
            c_ng,
            ctx.contract.get("compositor_streaks_node", "HZ_Comp_Streaks"),
            "Strength",
            ctx.streaks_base_strength,
        )
        _set_comp_input(
            c_ng,
            ctx.contract.get("compositor_post_glow_node", "HZ_Comp_PostGlow"),
            "Strength",
            ctx.post_glow_base_strength,
        )
        p_o = _get_obj(ctx.contract.get("particles", "HZ_Particles"))
        if p_o is not None and ctx.particle_base_xyz is not None:
            p_o.data.vertices.foreach_set("co", ctx.particle_base_xyz.ravel())
            p_o.data.update()
        Path(path_str).parent.mkdir(parents=True, exist_ok=True)
        bpy.ops.wm.save_as_mainfile(filepath=str(Path(path_str).resolve()))

    fps = int(cfg["fps"])
    clip_duration = float(job["duration_sec"])
    save_scene_path = job.get("save_scene_blend")

    if mode == "export_scene":
        target_time = float(job.get("frame_time_sec", ctx.start_sec + clip_duration * 0.5))
        if not save_scene_path:
            raise ValueError("export_scene mode requires save_scene_blend path")
        _save_scene_preserving_baselines(save_scene_path, target_time)
    elif mode == "single_frame":
        target_time = float(job.get("frame_time_sec", ctx.start_sec + clip_duration * 0.5))
        if save_scene_path:
            _save_scene_preserving_baselines(save_scene_path, target_time)
        update_scene_for_time(ctx, target_time)
        out_png = Path(job["output_path"])
        out_png.parent.mkdir(parents=True, exist_ok=True)
        scene.render.filepath = str(out_png.resolve())
        bpy.ops.render.render(write_still=True)
    elif mode == "clip":
        frames_dir = Path(job["output_dir"])
        frames_dir.mkdir(parents=True, exist_ok=True)
        total_frames = max(1, int(round(clip_duration * fps)))
        resume = bool(job.get("resume", False))
        if save_scene_path:
            _save_scene_preserving_baselines(save_scene_path, ctx.start_sec + clip_duration * 0.5)
        skipped_count = 0
        for frame_i in range(total_frames):
            frame_png = frames_dir / f"frame_{frame_i + 1:05d}.png"
            if resume and frame_png.is_file() and frame_png.stat().st_size >= 64:
                with frame_png.open("rb") as fh:
                    sig = fh.read(8)
                    fh.seek(-12, 2)
                    trailer = fh.read(12)
                if sig == b"\x89PNG\r\n\x1a\n" and trailer == b"\x00\x00\x00\x00IEND\xaeB`\x82":
                    skipped_count += 1
                    print(
                        "__HZLOOM_FRAME_PROGRESS__="
                        + json.dumps(
                            {
                                "completed": frame_i + 1,
                                "total": total_frames,
                                "skipped": skipped_count,
                            }
                        ),
                        flush=True,
                    )
                    continue
            update_scene_for_time(ctx, ctx.start_sec + frame_i / float(fps))
            scene.frame_set(frame_i + 1)
            part_png = frames_dir / f"frame_{frame_i + 1:05d}.part.png"
            scene.render.filepath = str(part_png.resolve())
            bpy.ops.render.render(write_still=True)
            part_png.replace(frame_png)
            print(
                "__HZLOOM_FRAME_PROGRESS__="
                + json.dumps(
                    {
                        "completed": frame_i + 1,
                        "total": total_frames,
                        "skipped": skipped_count,
                    }
                ),
                flush=True,
            )
    else:
        raise ValueError(f"Unsupported render mode: {mode!r}")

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


def main() -> None:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    parser = argparse.ArgumentParser(description="Universal HzLoom Blender 5.x scene driver.")
    parser.add_argument("--job", required=True, help="Path to render_job.json")
    args = parser.parse_args(argv)
    run_render_job(Path(args.job))


if __name__ == "__main__":
    main()
