"""Real Blender hand-edit helpers for Blender 5.1.2 slotted-action verification."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from tools.release_acceptance.errors import ReleaseAcceptanceError
from tools.release_acceptance.release_inputs import sha256_file

ACTION_MARKER = "__HZLOOM_ACTION_REPORT__="

_INSPECT_SCRIPT = """
import bpy, json
actions = []
for action in bpy.data.actions:
    slots = []
    for slot in getattr(action, "slots", []) or []:
        slots.append({
            "identifier": slot.identifier,
            "name": getattr(slot, "name_display", getattr(slot, "name", slot.identifier)),
            "target_id_type": slot.target_id_type,
        })
    layers = []
    for layer in getattr(action, "layers", []) or []:
        strips = []
        for strip in layer.strips:
            bags = []
            for bag in getattr(strip, "channelbags", []) or []:
                slot_ref = getattr(getattr(bag, "slot", None), "identifier", None)
                bags.append({"slot": slot_ref, "fcurves": len(bag.fcurves)})
            strips.append({"type": strip.type, "channelbags": bags})
        layers.append(strips)
    actions.append({"name": action.name, "slots": slots, "layers": layers})
scene = bpy.context.scene
payload = {
    "blender_version": bpy.app.version_string,
    "fps": scene.render.fps / scene.render.fps_base,
    "frame_start": scene.frame_start,
    "frame_end": scene.frame_end,
    "objects": sorted(bpy.data.objects.keys()),
    "actions": actions,
}
print("__HZLOOM_ACTION_REPORT__=" + json.dumps(payload))
"""

_EDIT_SCRIPT = """
import bpy
scene = bpy.context.scene
fps = scene.render.fps / scene.render.fps_base
end_frame = max(24, int(round(fps)))
bpy.ops.mesh.primitive_plane_add(size=2.2, location=(-2.2, 0.0, 2.0))
plane = bpy.context.active_object
plane.name = "HZ_Acceptance_Slotted_Marker"
mat = bpy.data.materials.new("HZ_Acceptance_Green")
mat.use_nodes = True
nodes = mat.node_tree
nodes.nodes.clear()
emit = nodes.nodes.new("ShaderNodeEmission")
emit.inputs["Color"].default_value = (0.0, 1.0, 0.0, 1.0)
emit.inputs["Strength"].default_value = 5.0
out = nodes.nodes.new("ShaderNodeOutputMaterial")
nodes.links.new(emit.outputs["Emission"], out.inputs["Surface"])
plane.data.materials.append(mat)
plane.location = (-2.2, 0.0, 2.0)
plane.keyframe_insert(data_path="location", frame=1)
plane.location = (2.2, 0.0, 2.0)
plane.keyframe_insert(data_path="location", frame=end_frame + 1)
plane.location = (2.2, 0.0, 2.0)
plane.keyframe_insert(data_path="location", frame=end_frame + 10)
bpy.context.preferences.filepaths.save_version = 0
bpy.ops.wm.save_as_mainfile(filepath=bpy.data.filepath)
"""


def find_blender_executable() -> str:
    """Locate Blender from explicit env override, ~/.local/bin, or PATH."""
    explicit = os.environ.get("HZLOOM_BLENDER_BIN")
    candidates = [explicit] if explicit else []
    local_bin = Path.home() / ".local" / "bin" / "blender"
    candidates.append(str(local_bin))
    which = shutil.which("blender")
    if which:
        candidates.append(which)
    for candidate in candidates:
        if candidate and Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return str(Path(candidate).resolve())
    raise ReleaseAcceptanceError("Blender executable not found for hand-edit verification")


def _blender_env() -> dict[str, str]:
    env = dict(os.environ)
    local_bin = str(Path.home() / ".local" / "bin")
    env["PATH"] = f"{local_bin}{os.pathsep}{env.get('PATH', '')}"
    env.update(
        {
            "__NV_PRIME_RENDER_OFFLOAD": "1",
            "__GLX_VENDOR_LIBRARY_NAME": "nvidia",
            "__EGL_VENDOR_LIBRARY_FILENAMES": "/usr/share/glvnd/egl_vendor.d/10_nvidia.json",
            "VK_DRIVER_FILES": "/usr/share/vulkan/icd.d/nvidia_icd.json",
            "CUDA_VISIBLE_DEVICES": env.get("CUDA_VISIBLE_DEVICES", "0"),
        }
    )
    return env


def run_blender_script(
    blender: str,
    blend_path: str | Path,
    script_path: str | Path,
    *,
    log_path: str | Path,
    timeout: float = 180.0,
) -> dict[str, Any]:
    """Run a Blender background Python script with captured log and fail-closed check."""
    log = Path(log_path)
    log.parent.mkdir(parents=True, exist_ok=True)
    command = [
        blender,
        "--background",
        str(blend_path),
        "--python-exit-code",
        "1",
        "--python",
        str(script_path),
    ]
    started = datetime.now(UTC)
    proc = subprocess.run(
        command,
        env=_blender_env(),
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )
    duration = round((datetime.now(UTC) - started).total_seconds(), 3)
    log.write_text(
        f"$ {' '.join(command)}\nreturncode: {proc.returncode}\n"
        f"--- stdout ---\n{proc.stdout}\n--- stderr ---\n{proc.stderr}\n",
        encoding="utf-8",
    )
    if proc.returncode != 0:
        raise ReleaseAcceptanceError(
            f"Blender script failed ({proc.returncode}): {script_path}; log: {log}\n"
            f"{(proc.stderr or proc.stdout)[-800:]}"
        )
    return {
        "command": command,
        "log": str(log),
        "stdout": proc.stdout,
        "stderr": proc.stderr,
        "duration_sec": duration,
    }


def parse_marker_json(stdout: str, marker: str) -> dict[str, Any]:
    """Parse the last stdout line carrying a JSON marker payload."""
    payload_line = next((line for line in stdout.splitlines() if line.startswith(marker)), None)
    if payload_line is None:
        raise ReleaseAcceptanceError(f"Blender action marker missing from stdout: {marker}")
    try:
        parsed = json.loads(payload_line[len(marker) :])
    except ValueError as exc:
        raise ReleaseAcceptanceError(f"Blender action marker invalid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ReleaseAcceptanceError("Blender action marker payload must be a JSON object")
    return parsed


def _action_fcurve_count(action: dict[str, Any]) -> int:
    total = 0
    for layer in action.get("layers", []) or []:
        for strip in layer:
            for bag in strip.get("channelbags", []) or []:
                total += int(bag.get("fcurves", 0))
    return total


def slotted_action_summary(report: dict[str, Any]) -> dict[str, Any]:
    """Summarize and require at least one Blender 5.1.2 action slot with F-curves."""
    actions = report.get("actions", []) or []
    summarized: list[dict[str, Any]] = []
    slotted_count = 0
    total_fcurves = 0
    for action in actions:
        slots = action.get("slots", []) or []
        curves = _action_fcurve_count(action)
        total_fcurves += curves
        is_slotted = bool(slots) and curves > 0
        slotted_count += int(is_slotted)
        summarized.append(
            {
                "name": action.get("name"),
                "slot_count": len(slots),
                "slots": slots,
                "fcurve_count": curves,
                "layered": bool(action.get("layers")),
            }
        )
    if slotted_count == 0:
        raise ReleaseAcceptanceError(
            "Blender 5.1.2 slotted action missing: expected an action with slots and F-curves, "
            f"got {summarized}"
        )
    return {
        "blender_version": report.get("blender_version"),
        "fps": report.get("fps"),
        "actions": summarized,
        "slotted_action_count": slotted_count,
        "total_fcurves": total_fcurves,
    }


def inspect_blend_actions(
    blender: str,
    blend_path: str | Path,
    *,
    scripts_dir: str | Path,
    log_path: str | Path,
) -> dict[str, Any]:
    """Inspect objects and Blender 5.1.2 layered/slotted actions in a .blend file."""
    scripts = Path(scripts_dir)
    scripts.mkdir(parents=True, exist_ok=True)
    script = scripts / "inspect_blend_actions.py"
    script.write_text(_INSPECT_SCRIPT, encoding="utf-8")
    run = run_blender_script(blender, blend_path, script, log_path=log_path)
    return parse_marker_json(run["stdout"], ACTION_MARKER)


def hand_edit_with_slotted_action(
    blender: str,
    blend_path: str | Path,
    *,
    scripts_dir: str | Path,
    logs_dir: str | Path,
) -> dict[str, Any]:
    """Apply a real Blender 5.1.2 hand edit creating an animated slotted action and verify it."""
    scripts = Path(scripts_dir)
    scripts.mkdir(parents=True, exist_ok=True)
    logs = Path(logs_dir)
    edit_script = scripts / "escape_hatch_slotted_edit.py"
    edit_script.write_text(_EDIT_SCRIPT, encoding="utf-8")
    edit = run_blender_script(
        blender,
        blend_path,
        edit_script,
        log_path=logs / "blender-slotted-edit.log",
    )
    report = inspect_blend_actions(
        blender,
        blend_path,
        scripts_dir=scripts,
        log_path=logs / "blender-inspect-actions.log",
    )
    summary = slotted_action_summary(report)
    return {
        **summary,
        "scene_objects": report.get("objects", []),
        "scene_sha256": sha256_file(Path(blend_path)),
        "edit_log": edit["log"],
        "inspect_log": str(logs / "blender-inspect-actions.log"),
        "edit_script": str(edit_script),
    }
