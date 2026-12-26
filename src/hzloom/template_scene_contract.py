"""Pure-Python Blender scene contract validation for TemplatePacks (CPU & Blender safe)."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any


class TemplatePackError(ValueError):
    """Raised when a TemplatePack directory or scene violates the HzLoom template contract."""


def _missing_object_items(
    contract: Mapping[str, str],
    components: Mapping[str, Any],
    object_types: Mapping[str, str],
) -> list[str]:
    missing: list[str] = []
    cam_name = contract.get("camera", "HZ_Camera")
    if object_types.get(cam_name) != "CAMERA":
        missing.append(f"camera ({cam_name!r}, type CAMERA)")

    backdrop_name = contract.get("backdrop", "HZ_Backdrop")
    if backdrop_name not in object_types:
        missing.append(f"backdrop ({backdrop_name!r})")

    cover_cfg = components.get("cover")
    cover_shape = cover_cfg.get("shape", "square") if isinstance(cover_cfg, Mapping) else "square"
    if cover_shape != "hidden":
        cover_name = contract.get("cover_art", "HZ_CoverArt")
        if cover_name not in object_types:
            missing.append(f"cover_art ({cover_name!r})")
    return missing


def _missing_compositor_items(
    contract: Mapping[str, str],
    components: Mapping[str, Any],
    compositor_node_names: Collection[str] | None,
) -> list[str]:
    text_cfg = components.get("text_overlay")
    if not isinstance(text_cfg, Mapping):
        return []
    if text_cfg.get("style", "hud") == "hidden":
        return []

    hud_node = contract.get("compositor_hud_node", "HZ_Comp_HudForeground")
    if compositor_node_names is None:
        return [f"compositing_node_group (required for compositor_hud_node {hud_node!r})"]

    missing: list[str] = []
    if hud_node not in compositor_node_names:
        missing.append(f"compositor_hud_node ({hud_node!r})")
    if bool(text_cfg.get("show_progress", False)):
        tc_node = contract.get("compositor_timecode_node", "HZ_Comp_Timecode")
        if tc_node not in compositor_node_names:
            missing.append(f"compositor_timecode_node ({tc_node!r})")
    return missing


def validate_scene_contract(
    template_id: str,
    contract: Mapping[str, str],
    components: Mapping[str, Any],
    *,
    object_types: Mapping[str, str],
    compositor_node_names: Collection[str] | None,
) -> None:
    """Verify required scene objects and compositor nodes exist; optional items may be omitted."""
    missing = _missing_object_items(contract, components, object_types)
    missing.extend(_missing_compositor_items(contract, components, compositor_node_names))
    if missing:
        joined = ", ".join(missing)
        raise TemplatePackError(
            f"TemplatePack {template_id!r} master scene is missing required contract item(s): "
            f"{joined}"
        )
