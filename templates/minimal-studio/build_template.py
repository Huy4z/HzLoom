"""Author build script for the Minimal Studio Vinyl 2.0 Blender TemplatePack.

Intentionally omits optional 3D decorations (mini-EQ, radial halo, ambient orb/arcs,
floating particles, cover glow, progress meshes, streaks/post-glow nodes) to prove
the universal HzLoom driver handles minimal packs cleanly.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

import bpy

WORLD_W = 16.0
WORLD_H = 9.0
CAM_DIST = 200.0 / 9.0


def _make_collection(name: str) -> Any:
    coll = bpy.data.collections.new(name)
    bpy.context.scene.collection.children.link(coll)
    return coll


def _create_plane(
    name: str,
    width: float,
    height: float,
    z: float,
    material: Any,
    collection: Any,
) -> Any:
    mesh = bpy.data.meshes.new(f"{name}_Mesh")
    hw, hh = width * 0.5, height * 0.5
    verts = [(-hw, -hh, z), (hw, -hh, z), (hw, hh, z), (-hw, hh, z)]
    mesh.from_pydata(verts, [], [(0, 1, 2, 3)])
    uv = mesh.uv_layers.new(name="UVMap")
    for idx, co in enumerate(((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0))):
        uv.data[idx].uv = co
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    obj.data.materials.append(material)
    collection.objects.link(obj)
    return obj


def _build_backdrop_material() -> Any:
    mat = bpy.data.materials.new("HZ_Mat_Backdrop")
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    tc = nt.nodes.new("ShaderNodeTexCoord")
    img = nt.nodes.new("ShaderNodeTexImage")
    img.name = "HZ_BackdropImage"
    img.extension = "EXTEND"
    emit = nt.nodes.new("ShaderNodeEmission")
    emit.name = "HZ_BackdropEmission"
    emit.inputs["Strength"].default_value = 0.92
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    nt.links.new(tc.outputs["UV"], img.inputs["Vector"])
    nt.links.new(img.outputs["Color"], emit.inputs["Color"])
    nt.links.new(emit.outputs["Emission"], out.inputs["Surface"])
    return mat


def _build_blended_image_material(
    mat_name: str,
    tex_name: str,
    emit_name: str,
    strength: float,
) -> Any:
    mat = bpy.data.materials.new(mat_name)
    mat.use_nodes = True
    if hasattr(mat, "surface_render_method"):
        mat.surface_render_method = "BLENDED"
    nt = mat.node_tree
    nt.nodes.clear()
    tex = nt.nodes.new("ShaderNodeTexImage")
    tex.name = tex_name
    transp = nt.nodes.new("ShaderNodeBsdfTransparent")
    emit = nt.nodes.new("ShaderNodeEmission")
    emit.name = emit_name
    emit.inputs["Strength"].default_value = strength
    mix_s = nt.nodes.new("ShaderNodeMixShader")
    mix_s.name = "HZ_CoverAlphaMix" if mat_name == "HZ_Mat_CoverArt" else "HZ_AlphaMix"
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    nt.links.new(tex.outputs["Color"], emit.inputs["Color"])
    nt.links.new(tex.outputs["Alpha"], mix_s.inputs["Fac"])
    nt.links.new(transp.outputs["BSDF"], mix_s.inputs[1])
    nt.links.new(emit.outputs["Emission"], mix_s.inputs[2])
    nt.links.new(mix_s.outputs["Shader"], out.inputs["Surface"])
    return mat


def _configure_render_scene(scene: Any) -> None:
    scene.render.engine = "BLENDER_EEVEE"
    scene.render.resolution_x = 1920
    scene.render.resolution_y = 1080
    scene.render.resolution_percentage = 100
    scene.render.fps = 60
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    scene.eevee.taa_render_samples = 16
    scene.view_settings.view_transform = "AgX"
    scene.view_settings.look = "AgX - Punchy"
    scene.view_settings.exposure = 0.0
    if scene.world is None:
        scene.world = bpy.data.worlds.new("HZ_MinimalStudio_World")
    scene.world.use_nodes = True
    bg = scene.world.node_tree.nodes.get("Background")
    if bg is not None:
        bg.inputs["Color"].default_value = (0.015, 0.012, 0.018, 1.0)
        bg.inputs["Strength"].default_value = 1.0


def _setup_minimal_compositor(scene: Any) -> None:
    ng = bpy.data.node_groups.new("HZ_MinimalStudio_Compositor", "CompositorNodeTree")
    ng.interface.new_socket(name="Image", in_out="OUTPUT", socket_type="NodeSocketColor")
    scene.compositing_node_group = ng
    nodes, links = ng.nodes, ng.links

    rl = nodes.new("CompositorNodeRLayers")
    bloom = nodes.new("CompositorNodeGlare")
    bloom.name = "HZ_Comp_Bloom"
    bloom.inputs["Type"].default_value = "Bloom"
    bloom.inputs["Quality"].default_value = "High"
    bloom.inputs["Threshold"].default_value = 1.4
    bloom.inputs["Strength"].default_value = 0.28
    bloom.inputs["Size"].default_value = 0.55

    hud_img = nodes.new("CompositorNodeImage")
    hud_img.name = "HZ_Comp_HudForeground"
    ao_hud = nodes.new("CompositorNodeAlphaOver")
    ao_hud.inputs["Factor"].default_value = 1.0
    ao_hud.inputs["Type"].default_value = "Over"

    tc_img = nodes.new("CompositorNodeImage")
    tc_img.name = "HZ_Comp_Timecode"
    ao_tc = nodes.new("CompositorNodeAlphaOver")
    ao_tc.inputs["Factor"].default_value = 1.0
    ao_tc.inputs["Type"].default_value = "Over"

    shake = nodes.new("CompositorNodeTransform")
    shake.name = "HZ_Comp_CameraShake"
    shake.inputs["Scale"].default_value = 1.006
    shake.inputs["Interpolation"].default_value = "Bilinear"

    lens = nodes.new("CompositorNodeLensdist")
    lens.name = "HZ_Comp_LensDist"
    lens.inputs["Type"].default_value = "Radial"
    lens.inputs["Dispersion"].default_value = 0.004
    lens.inputs["Fit"].default_value = True

    out = nodes.new("NodeGroupOutput")
    links.new(rl.outputs["Image"], bloom.inputs["Image"])
    links.new(bloom.outputs["Image"], ao_hud.inputs["Background"])
    links.new(hud_img.outputs["Image"], ao_hud.inputs["Foreground"])
    links.new(ao_hud.outputs["Image"], ao_tc.inputs["Background"])
    links.new(tc_img.outputs["Image"], ao_tc.inputs["Foreground"])
    links.new(ao_tc.outputs["Image"], shake.inputs["Image"])
    links.new(shake.outputs["Image"], lens.inputs["Image"])
    links.new(lens.outputs["Image"], out.inputs["Image"])


def build_master_template(output_path: Path) -> None:
    """Build and save the Minimal Studio Vinyl master.blend scene."""
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.context.preferences.filepaths.save_version = 0
    scene = bpy.context.scene
    _configure_render_scene(scene)

    cam_coll = _make_collection("00_Camera")
    stage_coll = _make_collection("01_Stage")

    cam_data = bpy.data.cameras.new("HZ_Camera_Data")
    cam_data.lens = 50.0
    cam_data.sensor_width = 36.0
    cam_obj = bpy.data.objects.new("HZ_Camera", cam_data)
    cam_obj.location = (0.0, 0.0, CAM_DIST)
    cam_coll.objects.link(cam_obj)
    scene.camera = cam_obj

    mat_bg = _build_backdrop_material()
    mat_bp = _build_blended_image_material(
        "HZ_Mat_HudBackplate", "HZ_BackplateImage", "HZ_BpEmit", 1.0
    )
    mat_cov = _build_blended_image_material(
        "HZ_Mat_CoverArt", "HZ_CoverImage", "HZ_CoverEmission", 1.05
    )

    _create_plane("HZ_Backdrop", WORLD_W * 1.10, WORLD_H * 1.10, -0.35, mat_bg, stage_coll)
    _create_plane("HZ_HudBackplate", WORLD_W, WORLD_H, -0.10, mat_bp, stage_coll)
    _create_plane("HZ_CoverArt", 4.16, 4.16, -0.004, mat_cov, stage_coll)

    _setup_minimal_compositor(scene)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.wm.save_as_mainfile(filepath=str(output_path.resolve()))


def main() -> None:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    parser = argparse.ArgumentParser(description="Build Minimal Studio Vinyl master.blend.")
    parser.add_argument("--output", required=True, help="Output path for master.blend")
    args = parser.parse_args(argv)
    build_master_template(Path(args.output))


if __name__ == "__main__":
    main()
