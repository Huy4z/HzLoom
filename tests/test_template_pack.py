"""Contract & seam tests for VisualComponents, TemplatePack registry, and 2D overlays."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
from pydantic import ValidationError

from hzloom.models import NormalizedRect, PreviewRenderConfig, TrackMetadata
from hzloom.template_registry import (
    TemplatePackError,
    discover_templates,
    load_template_pack,
    validate_template_pack,
)
from hzloom.visual_components import (
    BackgroundComponent,
    CoverComponent,
    EffectsComponent,
    SpectrumComponent,
    TemplatePackManifest,
    TextOverlayComponent,
    VisualComponents,
    resolve_visual_components,
)


def _sample_manifest_dict(template_id: str = "custom-dropin") -> dict[str, object]:
    return {
        "schema_version": "2.0",
        "template_id": template_id,
        "version": "1.0.0",
        "name": "Community Drop-In Template",
        "description": "Custom community Blender pack adhering to the standard HZ_* contract.",
        "style_tags": ["community", "minimal"],
        "aspect_ratio": "16:9",
        "default_resolution": [1920, 1080],
        "default_fps": 60,
        "entry_blend": "master.blend",
        "build_script": None,
        "render_script": None,
        "layout": {
            "hud_panel": {"x": 0.05, "y": 0.15, "w": 0.45, "h": 0.30},
            "cover_box": {"x": 0.65, "y": 0.20, "w": 0.25, "h": 0.44},
            "mini_eq_box": {"x": 0.05, "y": 0.60, "w": 0.10, "h": 0.20},
            "spectrum_box": {"x": 0.05, "y": 0.72, "w": 0.55, "h": 0.22},
            "progress_bar": {"x": 0.05, "y": 0.90, "w": 0.55, "h": 0.006},
        },
        "defaults": {
            "accent_color": "#50E3C2",
            "secondary_color": "#B8E986",
            "bloom_intensity": 0.40,
            "chromatic_aberration": 0.006,
            "bass_shake": 0.25,
        },
        "default_components": {
            "background": {
                "mode": "artwork",
                "blur_strength": 0.0,
                "bass_zoom_strength": 0.5,
            },
            "cover": {
                "shape": "circle",
                "rect": {"x": 0.65, "y": 0.20, "w": 0.25, "h": 0.44},
                "show_border": True,
                "glow_enabled": True,
            },
            "spectrum": {
                "style": "radial",
                "rect": {"x": 0.05, "y": 0.55, "w": 0.40, "h": 0.38},
                "primary_color": "#50E3C2",
                "secondary_color": "#B8E986",
                "sensitivity": 1.15,
            },
            "text_overlay": {
                "style": "artistic",
                "rect": {"x": 0.05, "y": 0.15, "w": 0.45, "h": 0.30},
                "primary_color": "#F5FAFF",
                "show_progress": False,
            },
            "effects": {
                "bloom_intensity": 0.40,
                "floating_particles": True,
                "bass_shake": 0.25,
                "chromatic_aberration": 0.006,
            },
        },
    }


def test_visual_components_validates_all_five_groups_and_rejects_invalid_inputs() -> None:
    vc = VisualComponents(
        background=BackgroundComponent(mode="artwork", blur_strength=0.2, bass_zoom_strength=1.2),
        cover=CoverComponent(shape="circle", show_border=True, glow_enabled=False),
        spectrum=SpectrumComponent(
            style="particles",
            primary_color="#38E4FF",
            secondary_color="#FF40AA",
            sensitivity=1.4,
        ),
        text_overlay=TextOverlayComponent(
            style="artistic",
            title="Custom Title",
            artist="Custom Artist",
            genre="Synthwave",
            primary_color="#F0F6FF",
            show_progress=False,
        ),
        effects=EffectsComponent(
            bloom_intensity=0.8,
            floating_particles=False,
            bass_shake=0.0,
            chromatic_aberration=0.02,
        ),
    )
    assert vc.background.mode == "artwork"
    assert vc.cover.shape == "circle"
    assert vc.spectrum.style == "particles"
    assert vc.text_overlay.style == "artistic"
    assert vc.effects.floating_particles is False

    # Reject unknown extra keys (protects against weak LLM hallucinated fields)
    with pytest.raises(ValidationError):
        VisualComponents.model_validate({"unknown_group": {}})

    # Reject out-of-bounds rectangle extending outside [0, 1] canvas
    with pytest.raises(ValidationError):
        CoverComponent.model_validate(
            {"shape": "square", "rect": {"x": 0.8, "y": 0.1, "w": 0.35, "h": 0.2}}
        )

    # Reject unsupported spectrum style & invalid hex color
    with pytest.raises(ValidationError):
        SpectrumComponent.model_validate({"style": "laser_beams"})
    with pytest.raises(ValidationError):
        SpectrumComponent.model_validate({"primary_color": "red"})


def test_resolve_visual_components_preserves_template_defaults_for_unset_preview_config() -> None:
    manifest = TemplatePackManifest.model_validate(_sample_manifest_dict("anime-dropin"))

    # Passing PreviewRenderConfig with only template_id must NOT overwrite template defaults
    resolved_default = resolve_visual_components(
        manifest, preview_config=PreviewRenderConfig(template_id="anime-dropin")
    )
    assert resolved_default.background.mode == "artwork"
    assert resolved_default.spectrum.style == "radial"
    assert resolved_default.spectrum.primary_color == "#50E3C2"
    assert resolved_default.effects.bloom_intensity == pytest.approx(0.40)

    # Deserialized JSON round-trip of PreviewRenderConfig must NOT clobber non-cyber-hud defaults
    round_tripped = PreviewRenderConfig.model_validate_json(
        PreviewRenderConfig(template_id="anime-dropin").model_dump_json()
    )
    resolved_rt = resolve_visual_components(manifest, preview_config=round_tripped)
    assert resolved_rt.spectrum.primary_color == "#50E3C2"
    assert resolved_rt.effects.bloom_intensity == pytest.approx(0.40)

    # Explicitly set fields on PreviewRenderConfig override the template defaults
    resolved_override = resolve_visual_components(
        manifest,
        preview_config=PreviewRenderConfig(
            template_id="anime-dropin",
            accent_color="#112233",
            bloom_intensity=0.95,
        ),
    )
    assert resolved_override.spectrum.primary_color == "#112233"
    assert resolved_override.effects.bloom_intensity == pytest.approx(0.95)
    # Unset fields keep template defaults
    assert resolved_override.spectrum.secondary_color == "#B8E986"

    # Partial dict override merges cleanly while validating schema
    merged = resolve_visual_components(
        manifest,
        overrides={
            "spectrum": {"style": "bars"},
            "cover": {"shape": "hidden"},
        },
    )
    assert merged.spectrum.style == "bars"
    assert merged.spectrum.primary_color == "#50E3C2"
    assert merged.cover.shape == "hidden"
    assert merged.background.mode == "artwork"


def test_template_registry_discovers_drop_in_pack_without_code_changes(tmp_path: Path) -> None:
    pack_dir = tmp_path / "custom-dropin"
    fonts_dir = pack_dir / "assets" / "fonts"
    fonts_dir.mkdir(parents=True)
    (pack_dir / "master.blend").write_bytes(b"BLENDER_PLACEHOLDER")
    (fonts_dir / "display.otf").write_bytes(b"OTTO_PLACEHOLDER")

    manifest_data = _sample_manifest_dict("custom-dropin")
    manifest_data["assets"] = {"fonts": {"display": "assets/fonts/display.otf"}}
    (pack_dir / "manifest.json").write_text(json.dumps(manifest_data, indent=2), encoding="utf-8")

    packs = discover_templates(templates_root=tmp_path)
    assert [p.manifest.template_id for p in packs] == ["custom-dropin"]

    loaded = load_template_pack("custom-dropin", templates_root=tmp_path)
    assert loaded.entry_blend_path == (pack_dir / "master.blend").resolve()
    assert loaded.render_script_path.name == "blender_driver.py"
    assert loaded.resolved_fonts["display"] == (fonts_dir / "display.otf").resolve()


def test_validate_template_pack_rejects_path_traversal_and_id_mismatch(tmp_path: Path) -> None:
    bad_id_dir = tmp_path / "wrong-folder"
    bad_id_dir.mkdir()
    (bad_id_dir / "master.blend").write_bytes(b"BLENDER")
    (bad_id_dir / "manifest.json").write_text(
        json.dumps(_sample_manifest_dict("expected-id")), encoding="utf-8"
    )
    with pytest.raises(TemplatePackError, match="template_id"):
        validate_template_pack(bad_id_dir)

    traversal_dir = tmp_path / "evil-pack"
    traversal_dir.mkdir()
    (traversal_dir / "master.blend").write_bytes(b"BLENDER")
    bad_manifest = _sample_manifest_dict("evil-pack")
    bad_manifest["render_script"] = "../../outside.py"
    (traversal_dir / "manifest.json").write_text(json.dumps(bad_manifest), encoding="utf-8")
    with pytest.raises(TemplatePackError, match="inside template pack"):
        validate_template_pack(traversal_dir)

    # Typo in scene_contract or assets must fail validation loudly (extra="forbid")
    typo_dir = tmp_path / "typo-pack"
    typo_dir.mkdir()
    (typo_dir / "master.blend").write_bytes(b"BLENDER")
    typo_manifest = _sample_manifest_dict("typo-pack")
    typo_manifest["scene_contract"] = {"compositor_bloom": "HZ_Comp_Bloom"}
    (typo_dir / "manifest.json").write_text(json.dumps(typo_manifest), encoding="utf-8")
    with pytest.raises(TemplatePackError, match="Invalid manifest.json"):
        validate_template_pack(typo_dir)


def _sample_track_metadata() -> TrackMetadata:
    return TrackMetadata(
        title="Mercury Lamp",
        artist="Shiki",
        genre="Ambient",
        duration_sec=214.5,
        sample_rate=48000,
        channels=2,
        has_embedded_cover=False,
        source_filename="Shiki - Mercury Lamp.mp3",
        metadata_source="filename_fallback",
    )


def test_overlay_pipeline_renders_circle_cover_artistic_text_and_crisp_artwork_bg(
    tmp_path: Path,
) -> None:
    from PIL import Image, ImageDraw

    from hzloom.overlay import build_overlay_assets

    # High-contrast synthetic artwork to verify blur_strength=0 preserves sharp detail
    artwork_path = tmp_path / "sharp_art.png"
    art = Image.new("RGB", (640, 360), (14, 22, 48))
    draw = ImageDraw.Draw(art)
    for x in range(0, 640, 16):
        draw.line([(x, 0), (x, 360)], fill=(230, 240, 255), width=2)
    art.save(artwork_path)

    cfg = PreviewRenderConfig(
        width=640,
        height=360,
        fps=30,
        start_sec=10.0,
        duration_sec=2.0,
        background_path=str(artwork_path),
    )
    artistic_vc = VisualComponents(
        background=BackgroundComponent(mode="artwork", blur_strength=0.0, bass_zoom_strength=0.4),
        cover=CoverComponent(
            shape="circle",
            rect=NormalizedRect(x=0.70, y=0.15, w=0.20, h=0.36),
            show_border=True,
            glow_enabled=True,
        ),
        spectrum=SpectrumComponent(
            style="bars",
            primary_color="#EAF4FF",
            secondary_color="#6EC6FF",
        ),
        text_overlay=TextOverlayComponent(
            style="artistic",
            rect=NormalizedRect(x=0.03, y=0.28, w=0.45, h=0.30),
            title="Mercury Lamp",
            artist="Shiki ~ Link to you ?",
            primary_color="#FFFFFF",
            show_progress=False,
        ),
        effects=EffectsComponent(bloom_intensity=0.42),
    )

    assets = build_overlay_assets(
        output_dir=tmp_path / "artistic",
        metadata=_sample_track_metadata(),
        bpm=128.0,
        config=cfg,
        components=artistic_vc,
    )

    # 1. Circular cover must have transparent corners and opaque center
    with Image.open(assets.cover_png) as cov:
        assert cov.mode == "RGBA"
        cov_arr = np.asarray(cov)
        assert int(cov_arr[4, 4, 3]) == 0
        assert int(cov_arr[512, 512, 3]) == 255

    # 2. Artistic text overlay must render visible calligraphy in left-center text rect,
    #    with NO opaque HUD backplate card over the text region
    with Image.open(assets.foreground_png) as fg, Image.open(assets.backplate_png) as bp:
        fg_arr = np.asarray(fg)
        bp_arr = np.asarray(bp)
        text_region_fg = fg_arr[
            int(360 * 0.28) : int(360 * 0.58), int(640 * 0.03) : int(640 * 0.48)
        ]
        text_region_bp = bp_arr[
            int(360 * 0.28) : int(360 * 0.58), int(640 * 0.03) : int(640 * 0.48)
        ]
        assert int(np.max(text_region_fg[:, :, 3])) > 180
        assert int(np.max(text_region_bp[:, :, 3])) == 0

    # 3. Crisp artwork (blur=0.0) must keep much higher edge variance than blurred_cover
    blurred_vc = artistic_vc.model_copy(
        update={"background": BackgroundComponent(mode="blurred_cover", blur_strength=0.85)}
    )
    blurred_assets = build_overlay_assets(
        output_dir=tmp_path / "blurred",
        metadata=_sample_track_metadata(),
        bpm=128.0,
        config=cfg,
        components=blurred_vc,
    )
    with (
        Image.open(assets.background_png) as crisp_bg,
        Image.open(blurred_assets.background_png) as blur_bg,
    ):
        crisp_dx = np.abs(np.diff(np.asarray(crisp_bg, dtype=np.float32), axis=1)).mean()
        blur_dx = np.abs(np.diff(np.asarray(blur_bg, dtype=np.float32), axis=1)).mean()
        assert crisp_dx > blur_dx * 3.0


def test_overlay_pipeline_hidden_text_and_hidden_cover_yield_clean_transparent_layers(
    tmp_path: Path,
) -> None:
    from PIL import Image

    from hzloom.overlay import build_overlay_assets

    cfg = PreviewRenderConfig(width=640, height=360, fps=30, start_sec=0.0, duration_sec=1.0)
    hidden_vc = VisualComponents(
        cover=CoverComponent(shape="hidden"),
        text_overlay=TextOverlayComponent(style="hidden", show_progress=False),
    )

    assets = build_overlay_assets(
        output_dir=tmp_path / "hidden",
        metadata=_sample_track_metadata(),
        bpm=120.0,
        config=cfg,
        components=hidden_vc,
    )

    with Image.open(assets.backplate_png) as bp, Image.open(assets.foreground_png) as fg:
        assert int(np.max(np.asarray(bp)[:, :, 3])) == 0
        assert int(np.max(np.asarray(fg)[:, :, 3])) == 0


def test_builtin_templates_discover_both_reference_packs() -> None:
    packs = discover_templates()
    ids = [p.manifest.template_id for p in packs]
    assert "cyber-hud" in ids
    assert "anime-ambient" in ids

    by_id = {p.manifest.template_id: p for p in packs}
    cyber_vc = by_id["cyber-hud"].manifest.resolved_default_components()
    anime_vc = by_id["anime-ambient"].manifest.resolved_default_components()

    assert cyber_vc.background.mode == "blurred_cover"
    assert cyber_vc.cover.shape == "square"
    assert cyber_vc.spectrum.style == "waveform"
    assert cyber_vc.text_overlay.style == "hud"
    assert cyber_vc.text_overlay.show_progress is True

    assert anime_vc.background.mode == "artwork"
    assert anime_vc.background.blur_strength == 0.0
    assert anime_vc.cover.shape == "hidden"
    assert anime_vc.spectrum.style == "bars"
    assert anime_vc.text_overlay.style == "artistic"
    assert anime_vc.text_overlay.show_progress is False
    # Cover box and artistic title rect must not vertically collide when cover is enabled
    assert anime_vc.cover.rect.y + anime_vc.cover.rect.h <= anime_vc.text_overlay.rect.y - 0.04


def test_overlay_blurred_cover_uses_cover_over_bg_and_composites_custom_vectors(
    tmp_path: Path,
) -> None:
    from PIL import Image

    from hzloom.overlay import build_overlay_assets

    # Solid green cover vs solid blue background so we can verify source selection
    cover_path = tmp_path / "cover_green.png"
    bg_path = tmp_path / "bg_blue.png"
    Image.new("RGB", (256, 256), (20, 220, 40)).save(cover_path)
    Image.new("RGB", (640, 360), (20, 40, 230)).save(bg_path)

    # Custom template vector/overlay stamp in top-right corner
    vec_path = tmp_path / "stamp.png"
    stamp = Image.new("RGBA", (640, 360), (0, 0, 0, 0))
    stamp.paste((255, 200, 0, 255), (580, 10, 620, 50))
    stamp.save(vec_path)

    cfg = PreviewRenderConfig(
        width=640,
        height=360,
        fps=30,
        start_sec=2.0,
        duration_sec=1.0,
        cover_path=str(cover_path),
        background_path=str(bg_path),
    )

    vc_art = VisualComponents(
        background=BackgroundComponent(mode="artwork", blur_strength=0.0),
        cover=CoverComponent(shape="hidden"),
        text_overlay=TextOverlayComponent(
            style="artistic",
            title="月光",
            artist="测试歌手",
            primary_color="#FF8800",
            show_progress=True,
        ),
    )
    art_assets = build_overlay_assets(
        output_dir=tmp_path / "mode_art",
        metadata=_sample_track_metadata(),
        bpm=120.0,
        config=cfg,
        components=vc_art,
        custom_vectors={"foreground_overlay": vec_path},
    )
    vc_blur = vc_art.model_copy(
        update={"background": BackgroundComponent(mode="blurred_cover", blur_strength=0.5)}
    )
    blur_assets = build_overlay_assets(
        output_dir=tmp_path / "mode_blur",
        metadata=_sample_track_metadata(),
        bpm=120.0,
        config=cfg,
        components=vc_blur,
    )

    with (
        Image.open(art_assets.background_png) as img_a,
        Image.open(blur_assets.background_png) as img_b,
    ):
        arr_a = np.asarray(img_a, dtype=np.float32)
        arr_b = np.asarray(img_b, dtype=np.float32)
        # artwork mode uses blue background_path -> B > G
        assert float(arr_a[:, :, 2].mean()) > float(arr_a[:, :, 1].mean()) + 30.0
        # blurred_cover mode uses green cover_path -> G > B
        assert float(arr_b[:, :, 1].mean()) > float(arr_b[:, :, 2].mean()) + 15.0

    # Custom foreground_overlay vector asset must appear in top-right of foreground_png
    with Image.open(art_assets.foreground_png) as fg_img:
        fg_arr = np.asarray(fg_img)
        assert int(fg_arr[25, 600, 3]) > 200

    # artistic + show_progress=True must draw empty rail on backplate (behind 3D playhead)
    with Image.open(art_assets.backplate_png) as bp_img:
        assert int(np.max(np.asarray(bp_img)[:, :, 3])) > 30
