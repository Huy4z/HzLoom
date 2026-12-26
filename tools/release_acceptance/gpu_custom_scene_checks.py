"""Real GPU checks for legacy hand-edited scene and fresh Blender 5.1 slotted-action edits."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tools.release_acceptance.blender_actions import (
    find_blender_executable,
    hand_edit_with_slotted_action,
)
from tools.release_acceptance.capture import capture_image_metrics, capture_preview_png
from tools.release_acceptance.errors import ReleaseAcceptanceError
from tools.release_acceptance.gpu_rendering import (
    assert_gpu_idle,
    complete_and_verify_mp4,
    project_audio_path,
    project_duration,
    render_payload,
)
from tools.release_acceptance.http_client import expect_json
from tools.release_acceptance.release_inputs import sha256_file
from tools.release_acceptance.reporting import CheckRecorder
from tools.release_acceptance.workspace import ReleaseWorkspace


def _legacy_manual_scene_render(ws: ReleaseWorkspace) -> dict[str, Any]:
    assert_gpu_idle("legacy manual scene render")
    project_id = "legacy-manual-scene"
    result = complete_and_verify_mp4(
        ws,
        name="manual-scene",
        project_id=project_id,
        payload=render_payload(resume=True, scene_source="custom_scene"),
        source_audio=project_audio_path(ws, project_id),
        duration=project_duration(ws, project_id),
    )
    mid_frame = next(frame for frame in result["media"]["keyframes"] if frame["label"] == "mid")
    extracted = capture_image_metrics(
        ws, name="manual-scene-extracted-mid-image", image_path=Path(mid_frame["path"])
    )
    if not extracted.get("green_dominant"):
        raise ReleaseAcceptanceError(
            f"Legacy manual scene green marker missing in final MP4: {extracted}"
        )
    preview = capture_preview_png(
        ws,
        name="manual-scene-preview",
        project_id=project_id,
        payload={
            "frame_time_sec": 0.0,
            "width": 640,
            "height": 360,
            "scene_source": "custom_scene",
        },
        dest_path=ws.keyframes_dir / "manual-scene" / "preview_t0.000.png",
    )
    preview_metrics = capture_image_metrics(
        ws, name="manual-scene-preview-image", image_path=Path(preview["path"])
    )
    return {
        "metrics": {
            "manual_scene": result,
            "extracted_mid_image": extracted,
            "preview_png": preview,
            "preview_image_metrics": preview_metrics,
        },
        "artifacts": [
            *result["media"]["artifacts"],
            preview["path"],
            str(extracted["evidence"]["output"]),
            str(preview_metrics["evidence"]["output"]),
        ],
    }


def _capture_slotted_previews(ws: ReleaseWorkspace) -> dict[str, Any]:
    captures: dict[str, Any] = {}
    for label, time_sec in (("early", 0.2), ("late", 0.8)):
        preview = capture_preview_png(
            ws,
            name=f"escape-hatch-{label}",
            project_id="legacy-analyzed",
            payload={
                "frame_time_sec": time_sec,
                "width": 640,
                "height": 360,
                "scene_source": "custom_scene",
            },
            dest_path=ws.keyframes_dir / "escape-hatch" / f"slotted_t{time_sec:.3f}.png",
        )
        image = capture_image_metrics(
            ws, name=f"escape-hatch-{label}-image", image_path=Path(preview["path"])
        )
        captures[label] = {"preview": preview, "image": image}
    return captures


def _verify_slotted_shift(captures: dict[str, Any]) -> float:
    early = captures["early"]["image"]
    late = captures["late"]["image"]
    if not early.get("green_dominant") or not late.get("green_dominant"):
        raise ReleaseAcceptanceError(
            f"Slotted-action green marker missing: early={early}, late={late}"
        )
    if early["green_centroid_x"] is None or late["green_centroid_x"] is None:
        raise ReleaseAcceptanceError("Slotted-action marker centroid unavailable")
    shift = abs(float(late["green_centroid_x"]) - float(early["green_centroid_x"]))
    if shift < 0.1:
        raise ReleaseAcceptanceError(
            f"Slotted-action keyframe animation did not move marker: shift={shift}"
        )
    return round(shift, 4)


def _assert_edit_protection(
    ws: ReleaseWorkspace, scene_path: Path, sha_before: str
) -> dict[str, Any]:
    status = expect_json(
        ws.http("GET", "/api/projects/legacy-analyzed/escape-hatch"),
        200,
        "GET edited escape-hatch",
    )
    if not status.get("is_custom_edited") or not status.get("use_custom_scene_for_render"):
        raise ReleaseAcceptanceError(f"Fresh slotted-action edit not detected/protected: {status}")
    if sha256_file(scene_path) != sha_before:
        raise ReleaseAcceptanceError("Scene file changed after slotted-action edit")
    export = ws.http(
        "POST", "/api/projects/legacy-analyzed/escape-hatch/export", payload={}, timeout=180.0
    )
    if export.status != 409:
        raise ReleaseAcceptanceError(
            f"Edited scene export should be 409 protected, got {export.status}"
        )
    if sha256_file(scene_path) != sha_before:
        raise ReleaseAcceptanceError("Scene file overwritten despite 409 protection")
    return {"status": status, "protection_export_status": export.status}


def _detect_and_verify_slotted_edit(
    ws: ReleaseWorkspace, *, scene_path: Path, edit: dict[str, Any]
) -> dict[str, Any]:
    protection = _assert_edit_protection(ws, scene_path, edit["scene_sha256"])
    captures = _capture_slotted_previews(ws)
    shift = _verify_slotted_shift(captures)
    return {
        **protection,
        "scene_sha256": edit["scene_sha256"],
        "early_preview": captures["early"]["preview"],
        "late_preview": captures["late"]["preview"],
        "early_image": captures["early"]["image"],
        "late_image": captures["late"]["image"],
        "marker_centroid_shift": shift,
    }


def fresh_escape_hatch_slotted_edit(ws: ReleaseWorkspace) -> dict[str, Any]:
    """Export legacy scene with real Blender, hand-edit with slotted action, verify protection."""
    assert_gpu_idle("fresh escape hatch slotted action")
    exported = expect_json(
        ws.http(
            "POST", "/api/projects/legacy-analyzed/escape-hatch/export", payload={}, timeout=300.0
        ),
        200,
        "export escape hatch",
    )
    if not exported.get("exists") or exported.get("is_custom_edited"):
        raise ReleaseAcceptanceError(f"Fresh escape hatch export state unexpected: {exported}")
    scene_path = Path(str(exported.get("scene_blend_abspath")))
    if not scene_path.is_file():
        raise ReleaseAcceptanceError(f"Exported scene.blend missing: {scene_path}")
    edit = hand_edit_with_slotted_action(
        find_blender_executable(),
        scene_path,
        scripts_dir=ws.scripts_dir,
        logs_dir=ws.logs_dir,
    )
    verified = _detect_and_verify_slotted_edit(ws, scene_path=scene_path, edit=edit)
    return {
        "metrics": {"export": exported, "slotted_action_edit": edit, "verification": verified},
        "artifacts": [
            edit["edit_log"],
            edit["inspect_log"],
            verified["early_preview"]["path"],
            verified["late_preview"]["path"],
            str(verified["early_image"]["evidence"]["output"]),
            str(verified["late_image"]["evidence"]["output"]),
        ],
    }


def run_custom_scene_gpu_checks(ws: ReleaseWorkspace, recorder: CheckRecorder) -> None:
    """Run legacy manual-scene GPU render and fresh Blender 5.1 slotted-action edit checks."""
    recorder.run("legacy_manual_scene_custom_gpu", lambda: _legacy_manual_scene_render(ws))
    recorder.run("escape_hatch_slotted_action_gpu", lambda: fresh_escape_hatch_slotted_edit(ws))
