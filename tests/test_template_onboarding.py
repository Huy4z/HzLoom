"""Seam tests for resilient template discovery, scene contract validation, and onboarding."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hzloom.api import create_app
from hzloom.llm_settings import FilesystemLlmSettingsStore
from hzloom.project_store import FilesystemProjectStore
from hzloom.template_registry import TemplatePackError, discover_templates_with_errors
from hzloom.template_scene_contract import validate_scene_contract


def _default_components_dict() -> dict[str, object]:
    return {
        "background": {"mode": "artwork", "blur_strength": 0.1, "bass_zoom_strength": 0.35},
        "cover": {
            "shape": "circle",
            "rect": {"x": 0.05, "y": 0.14, "w": 0.253125, "h": 0.45},
            "show_border": True,
            "glow_enabled": False,
        },
        "spectrum": {
            "style": "radial",
            "rect": {"x": 0.42, "y": 0.56, "w": 0.52, "h": 0.32},
            "primary_color": "#F4A261",
            "secondary_color": "#2EC4B6",
            "sensitivity": 1.1,
        },
        "text_overlay": {
            "style": "artistic",
            "rect": {"x": 0.42, "y": 0.14, "w": 0.52, "h": 0.34},
            "primary_color": "#FFF8F0",
            "show_progress": False,
        },
        "effects": {
            "bloom_intensity": 0.25,
            "floating_particles": False,
            "bass_shake": 0.15,
            "chromatic_aberration": 0.004,
        },
    }


def _write_minimal_pack(
    root: Path,
    template_id: str,
    *,
    create_blend: bool = True,
    extra_manifest: dict[str, object] | None = None,
) -> Path:
    pack_dir = root / template_id
    pack_dir.mkdir(parents=True, exist_ok=True)
    if create_blend:
        (pack_dir / "master.blend").write_bytes(b"BLENDER_STUB")
    manifest: dict[str, object] = {
        "schema_version": "2.0",
        "template_id": template_id,
        "version": "1.0.0",
        "name": f"Template {template_id}",
        "description": "Minimal drop-in pack.",
        "style_tags": ["minimal"],
        "aspect_ratio": "16:9",
        "default_resolution": [1920, 1080],
        "default_fps": 60,
        "entry_blend": "master.blend",
        "build_script": None,
        "render_script": None,
        "layout": {
            "hud_panel": {"x": 0.42, "y": 0.14, "w": 0.52, "h": 0.34},
            "cover_box": {"x": 0.05, "y": 0.14, "w": 0.253125, "h": 0.45},
            "mini_eq_box": {"x": 0.05, "y": 0.65, "w": 0.08, "h": 0.20},
            "spectrum_box": {"x": 0.42, "y": 0.56, "w": 0.52, "h": 0.32},
            "progress_bar": {"x": 0.42, "y": 0.48, "w": 0.52, "h": 0.005},
        },
        "defaults": {
            "accent_color": "#F4A261",
            "secondary_color": "#2EC4B6",
            "bloom_intensity": 0.25,
            "chromatic_aberration": 0.004,
            "bass_shake": 0.15,
        },
        "default_components": _default_components_dict(),
    }
    if extra_manifest:
        manifest.update(extra_manifest)
    (pack_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return pack_dir


def test_discovery_reports_broken_pack_with_id_and_missing_item_without_breaking_valid_packs(
    tmp_path: Path,
) -> None:
    templates_root = tmp_path / "templates"
    _write_minimal_pack(templates_root, "valid-studio")
    _write_minimal_pack(
        templates_root,
        "broken-font-pack",
        extra_manifest={"assets": {"fonts": {"display": "assets/fonts/missing.otf"}}},
    )
    _write_minimal_pack(templates_root, "broken-blend-pack", create_blend=False)

    result = discover_templates_with_errors(templates_root=templates_root)
    assert [pack.manifest.template_id for pack in result.packs] == ["valid-studio"]
    by_id = {diag.template_id: diag.message for diag in result.errors}
    assert set(by_id) == {"broken-font-pack", "broken-blend-pack"}
    assert "broken-font-pack" in by_id["broken-font-pack"]
    assert "assets/fonts/missing.otf" in by_id["broken-font-pack"]
    assert "broken-blend-pack" in by_id["broken-blend-pack"]
    assert "master.blend" in by_id["broken-blend-pack"]

    client = TestClient(
        create_app(
            store=FilesystemProjectStore(tmp_path / "projects"),
            llm_settings_store=FilesystemLlmSettingsStore(tmp_path / "config"),
            templates_root=templates_root,
        )
    )
    resp = client.get("/api/templates")
    assert resp.status_code == 200
    assert [item["template_id"] for item in resp.json()["items"]] == ["valid-studio"]


def test_scene_contract_allows_omitted_optional_decorations_and_flags_missing_required_hooks() -> (
    None
):
    base_components: dict[str, object] = {
        "cover": {"shape": "circle", "show_border": True},
        "text_overlay": {"style": "artistic", "show_progress": False},
    }
    base_objects = {
        "HZ_Camera": "CAMERA",
        "HZ_Backdrop": "MESH",
        "HZ_HudBackplate": "MESH",
        "HZ_CoverArt": "MESH",
    }
    # Minimal scene with ONLY required hooks (no optional glow, particles, progress, bloom)
    validate_scene_contract(
        "minimal-studio",
        contract={},
        components=base_components,
        object_types=base_objects,
        compositor_node_names={"HZ_Comp_HudForeground"},
    )

    # Missing backdrop must name template_id and exact missing object
    with pytest.raises(TemplatePackError, match="minimal-studio.*backdrop.*HZ_Backdrop"):
        validate_scene_contract(
            "minimal-studio",
            contract={},
            components=base_components,
            object_types={
                "HZ_Camera": "CAMERA",
                "HZ_HudBackplate": "MESH",
                "HZ_CoverArt": "MESH",
            },
            compositor_node_names={"HZ_Comp_HudForeground"},
        )

    # Missing compositor_timecode_node when show_progress=True must name template_id and node
    with pytest.raises(
        TemplatePackError,
        match="minimal-studio.*compositor_timecode_node.*Custom_TC",
    ):
        validate_scene_contract(
            "minimal-studio",
            contract={"compositor_timecode_node": "Custom_TC"},
            components={
                "cover": {"shape": "hidden"},
                "text_overlay": {"style": "artistic", "show_progress": True},
            },
            object_types={
                "HZ_Camera": "CAMERA",
                "HZ_Backdrop": "MESH",
                "HZ_HudBackplate": "MESH",
            },
            compositor_node_names={"HZ_Comp_HudForeground"},
        )


def test_scene_contract_allows_hidden_cover_and_text_without_compositor_nodes() -> None:
    validate_scene_contract(
        "minimal-studio",
        contract={},
        components={
            "cover": {"shape": "hidden"},
            "text_overlay": {"style": "hidden", "show_progress": False},
        },
        object_types={
            "HZ_Camera": "CAMERA",
            "HZ_Backdrop": "MESH",
            "HZ_HudBackplate": "MESH",
        },
        compositor_node_names=None,
    )


def test_scene_contract_requires_hud_backplate_and_hud_foreground_for_borders_overlays() -> None:
    required_objects = {
        "HZ_Camera": "CAMERA",
        "HZ_Backdrop": "MESH",
        "HZ_HudBackplate": "MESH",
    }
    # Missing HZ_HudBackplate is rejected even with otherwise complete scene hooks.
    with pytest.raises(TemplatePackError, match="hud_backplate.*HZ_HudBackplate"):
        validate_scene_contract(
            "minimal-studio",
            contract={},
            components={
                "cover": {"shape": "hidden"},
                "text_overlay": {"style": "hidden", "show_progress": False},
            },
            object_types={"HZ_Camera": "CAMERA", "HZ_Backdrop": "MESH"},
            compositor_node_names=None,
        )

    # Cover border still uses HUD foreground layer even when text overlay is hidden.
    with pytest.raises(TemplatePackError, match="compositor_hud_node.*HZ_Comp_HudForeground"):
        validate_scene_contract(
            "minimal-studio",
            contract={},
            components={
                "cover": {"shape": "circle", "show_border": True},
                "text_overlay": {"style": "hidden", "show_progress": False},
            },
            object_types=required_objects,
            compositor_node_names=None,
        )

    # Foreground overlay vectors also require the HUD foreground compositor node.
    with pytest.raises(TemplatePackError, match="compositor_hud_node.*HZ_Comp_HudForeground"):
        validate_scene_contract(
            "minimal-studio",
            contract={},
            components={
                "cover": {"shape": "hidden", "show_border": False},
                "text_overlay": {"style": "hidden", "show_progress": False},
            },
            object_types=required_objects,
            compositor_node_names={"HZ_Comp_Timecode"},
            has_foreground_overlay=True,
        )

    # Hidden text + borderless hidden cover + no foreground overlay needs no HUD node.
    validate_scene_contract(
        "minimal-studio",
        contract={},
        components={
            "cover": {"shape": "hidden", "show_border": False},
            "text_overlay": {"style": "hidden", "show_progress": False},
        },
        object_types=required_objects,
        compositor_node_names=None,
    )


def test_user_saved_components_override_dropin_template_defaults_via_api(tmp_path: Path) -> None:
    templates_root = tmp_path / "templates"
    _write_minimal_pack(templates_root, "dropin-studio")
    client = TestClient(
        create_app(
            store=FilesystemProjectStore(tmp_path / "projects"),
            llm_settings_store=FilesystemLlmSettingsStore(tmp_path / "config"),
            templates_root=templates_root,
        )
    )
    created = client.post(
        "/api/projects",
        json={"name": "Studio Track", "template_id": "dropin-studio"},
    )
    assert created.status_code == 201
    proj = created.json()
    assert proj["template_id"] == "dropin-studio"
    assert proj["visual_components"]["spectrum"]["style"] == "radial"
    assert proj["visual_components"]["cover"]["shape"] == "circle"

    custom_vc = proj["visual_components"]
    custom_vc["spectrum"]["style"] = "bars"
    custom_vc["spectrum"]["primary_color"] = "#11AAFF"
    custom_vc["text_overlay"]["title"] = "自定义曲名 Custom Title"
    patched = client.patch(
        f"/api/projects/{proj['project_id']}",
        json={
            "expected_edit_version": proj["edit_version"],
            "visual_components": custom_vc,
        },
    )
    assert patched.status_code == 200
    reloaded = client.get(f"/api/projects/{proj['project_id']}").json()
    assert reloaded["visual_components"]["spectrum"]["style"] == "bars"
    assert reloaded["visual_components"]["spectrum"]["primary_color"] == "#11AAFF"
    assert reloaded["visual_components"]["text_overlay"]["title"] == "自定义曲名 Custom Title"


def test_builtin_third_template_and_legacy_entrypoints_coexist_cleanly(tmp_path: Path) -> None:
    client = TestClient(
        create_app(
            store=FilesystemProjectStore(tmp_path / "projects"),
            llm_settings_store=FilesystemLlmSettingsStore(tmp_path / "config"),
        )
    )
    resp = client.get("/api/templates")
    assert resp.status_code == 200
    by_id = {item["template_id"]: item for item in resp.json()["items"]}
    assert {"cyber-hud", "anime-ambient", "minimal-studio"} <= set(by_id)
    assert by_id["minimal-studio"]["default_components"]["cover"]["shape"] == "circle"
    assert by_id["minimal-studio"]["default_components"]["spectrum"]["style"] == "radial"
    assert by_id["minimal-studio"]["default_components"]["text_overlay"]["style"] == "artistic"

    # Legacy Cyber HUD render_scene.py compatibility shim remains intact
    legacy_shim = (
        Path(__file__).resolve().parents[1] / "templates" / "cyber-hud" / "render_scene.py"
    )
    assert legacy_shim.is_file()

    # Minimal Studio uses universal driver (render_script is empty/null)
    from hzloom.template_registry import load_template_pack

    pack = load_template_pack("minimal-studio")
    assert pack.manifest.render_script is None
    assert pack.render_script_path.name == "blender_driver.py"
    assert pack.entry_blend_path.is_file()
    assert "foreground_overlay" in pack.resolved_vectors
    assert pack.resolved_vectors["foreground_overlay"].is_file()
    raw_manifest = json.loads(
        (Path(__file__).resolve().parents[1] / "templates/minimal-studio/manifest.json").read_text(
            encoding="utf-8"
        )
    )
    assert "compositor_streaks_node" not in raw_manifest["scene_contract"]
    assert "compositor_post_glow_node" not in raw_manifest["scene_contract"]


def test_discovery_reports_missing_manifest_and_directory_entry_blend_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    templates_root = tmp_path / "templates"
    _write_minimal_pack(templates_root, "valid-studio")
    (templates_root / "missing-manifest").mkdir(parents=True)
    dir_pack = _write_minimal_pack(templates_root, "dir-blend-pack", create_blend=False)
    (dir_pack / "master.blend").mkdir()
    (dir_pack / "build_template.py").write_text("# build stub\n", encoding="utf-8")
    manifest = json.loads((dir_pack / "manifest.json").read_text(encoding="utf-8"))
    manifest["build_script"] = "build_template.py"
    (dir_pack / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    broken_read = _write_minimal_pack(templates_root, "unreadable-pack")
    unreadable_manifest = (broken_read / "manifest.json").resolve()
    original_read_text = Path.read_text

    def _read_text(self: Path, *args: object, **kwargs: object) -> str:
        if self.resolve() == unreadable_manifest:
            raise OSError("simulated read failure")
        return original_read_text(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "read_text", _read_text)
    result = discover_templates_with_errors(templates_root=templates_root)
    assert [pack.manifest.template_id for pack in result.packs] == ["valid-studio"]
    by_id = {diag.template_id: diag.message for diag in result.errors}
    assert set(by_id) == {"missing-manifest", "dir-blend-pack", "unreadable-pack"}
    assert "missing-manifest" in by_id["missing-manifest"]
    assert "manifest.json" in by_id["missing-manifest"]
    assert "entry_blend" in by_id["dir-blend-pack"] and "file" in by_id["dir-blend-pack"]
    assert "Invalid manifest.json" in by_id["unreadable-pack"]
