"""Real RTX 4060 GPU smoke tests for dual reference TemplatePacks & all 5 VisualComponents."""

from __future__ import annotations

import json
import math
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from PIL import Image

from hzloom.audio import analyze_audio
from hzloom.blender_env import build_nvidia_gpu_env, find_blender_executable
from hzloom.models import PreviewRenderConfig
from hzloom.overlay import build_overlay_assets
from hzloom.pipeline import run_preview_pipeline
from hzloom.renderer import load_template_pack, render_single_frame
from hzloom.visual_components import VisualComponents, resolve_visual_components


def _write_beat_wav(path: Path, sr: int = 44100, duration_sec: float = 3.0) -> None:
    n = int(sr * duration_sec)
    t = np.arange(n, dtype=np.float64) / sr
    beat_phase = t % 0.5
    kick = 0.78 * np.exp(-beat_phase * 16.0) * np.sin(2.0 * math.pi * 58.0 * t)
    lead = 0.28 * np.sin(2.0 * math.pi * 660.0 * t) + 0.18 * np.sin(2.0 * math.pi * 3800.0 * t)
    sig = np.clip(kick + lead, -0.95, 0.95).astype(np.float32)
    sf.write(str(path), np.stack([sig, sig], axis=-1), sr, subtype="PCM_16")


def _load_rgb(path: Path) -> np.ndarray:
    with Image.open(path) as img:
        return np.asarray(img.convert("RGB"), dtype=np.float32)


def _mean_abs_diff(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.mean(np.abs(a - b)))


@pytest.mark.gpu
def test_both_reference_templates_and_all_five_visual_components_render_on_rtx_4060(
    tmp_path: Path,
) -> None:
    wav_path = tmp_path / "Shiki - Mercury Lamp.wav"
    _write_beat_wav(wav_path, duration_sec=3.0)
    features = analyze_audio(wav_path, fps=30, bands_count=64, climax_duration_sec=1.5)
    feat_json = tmp_path / "audio_features.json"
    feat_json.write_text(features.model_dump_json(), encoding="utf-8")

    # 1. Render default Cyber HUD and default Anime Ambient frames on RTX 4060
    def _render_variant(
        name: str,
        template_id: str,
        overrides: dict[str, object] | None = None,
        templates_root: Path | None = None,
    ) -> np.ndarray:
        variant_dir = tmp_path / name
        cfg = PreviewRenderConfig(
            template_id=template_id,
            width=640,
            height=360,
            fps=30,
            start_sec=0.5,
            duration_sec=1.0,
            eevee_samples=4,
        )
        pack = load_template_pack(template_id, templates_root=templates_root)
        vc: VisualComponents = resolve_visual_components(
            pack.manifest, overrides=overrides, preview_config=cfg
        )
        overlay_assets = build_overlay_assets(
            output_dir=variant_dir / "hud",
            metadata=features.metadata,
            bpm=features.bpm,
            config=cfg,
            components=vc,
            layout=pack.manifest.layout,
            custom_fonts=pack.resolved_fonts,
        )
        out_png, gpu = render_single_frame(
            features=features,
            audio_features_json=feat_json,
            hud_assets=overlay_assets,
            output_png=variant_dir / "frame.png",
            config=cfg,
            components=vc,
            frame_time_sec=1.02,
            templates_root=templates_root,
        )
        assert gpu.blender_version.startswith("5.")
        assert gpu.is_nvidia_discrete is True
        assert gpu.is_software_fallback is False
        return _load_rgb(out_png)

    cyber_default = _render_variant("cyber_default", "cyber-hud")
    anime_default = _render_variant("anime_default", "anime-ambient")
    assert _mean_abs_diff(cyber_default, anime_default) > 10.0

    # 2. Switch all 4 spectrum styles (bars / waveform / radial / particles) on anime-ambient
    anime_waveform = _render_variant(
        "anime_waveform", "anime-ambient", overrides={"spectrum": {"style": "waveform"}}
    )
    anime_radial = _render_variant(
        "anime_radial", "anime-ambient", overrides={"spectrum": {"style": "radial"}}
    )
    anime_particles = _render_variant(
        "anime_particles", "anime-ambient", overrides={"spectrum": {"style": "particles"}}
    )
    # Spectrum region in bottom-left must clearly differ across every spectrum style pair
    spec_slice = (slice(int(360 * 0.65), 360), slice(0, int(640 * 0.58)))
    for a_name, a_img, b_name, b_img in (
        ("bars", anime_default, "waveform", anime_waveform),
        ("bars", anime_default, "radial", anime_radial),
        ("bars", anime_default, "particles", anime_particles),
        ("waveform", anime_waveform, "radial", anime_radial),
        ("radial", anime_radial, "particles", anime_particles),
    ):
        diff = _mean_abs_diff(a_img[spec_slice], b_img[spec_slice])
        assert diff > 1.8, f"Spectrum styles {a_name} vs {b_name} did not visually diverge ({diff})"

    # 3. Switch cover shape (hidden -> circle -> square) + text overlay (artistic -> hidden -> hud)
    anime_circle_cover = _render_variant(
        "anime_circle_cover",
        "anime-ambient",
        overrides={
            "cover": {"shape": "circle", "show_border": True, "glow_enabled": True},
        },
    )
    anime_square_cover = _render_variant(
        "anime_square_cover",
        "anime-ambient",
        overrides={
            "cover": {"shape": "square", "show_border": True, "glow_enabled": True},
        },
    )
    cover_slice = (slice(int(360 * 0.04), int(360 * 0.32)), slice(int(640 * 0.02), int(640 * 0.20)))
    assert _mean_abs_diff(anime_default[cover_slice], anime_circle_cover[cover_slice]) > 6.0
    assert _mean_abs_diff(anime_circle_cover[cover_slice], anime_square_cover[cover_slice]) > 1.5

    anime_hidden_text = _render_variant(
        "anime_hidden_text",
        "anime-ambient",
        overrides={"text_overlay": {"style": "hidden", "show_progress": False}},
    )
    anime_hud_text = _render_variant(
        "anime_hud_text",
        "anime-ambient",
        overrides={"text_overlay": {"style": "hud", "show_progress": True}},
    )
    text_slice = (slice(int(360 * 0.35), int(360 * 0.64)), slice(int(640 * 0.02), int(640 * 0.48)))
    assert _mean_abs_diff(anime_default[text_slice], anime_hidden_text[text_slice]) > 4.0
    assert _mean_abs_diff(anime_default[text_slice], anime_hud_text[text_slice]) > 4.0

    cyber_artistic_text = _render_variant(
        "cyber_artistic_text",
        "cyber-hud",
        overrides={"text_overlay": {"style": "artistic", "show_progress": False}},
    )
    assert _mean_abs_diff(cyber_default, cyber_artistic_text) > 5.0

    # 4. Toggle background mode + blur and effects (bloom=0, particles=False, shake=0, ca=0)
    cyber_no_fx = _render_variant(
        "cyber_no_fx",
        "cyber-hud",
        overrides={
            "background": {"mode": "artwork", "blur_strength": 0.0, "bass_zoom_strength": 0.0},
            "effects": {
                "bloom_intensity": 0.0,
                "floating_particles": False,
                "bass_shake": 0.0,
                "chromatic_aberration": 0.0,
            },
        },
    )
    assert _mean_abs_diff(cyber_default, cyber_no_fx) > 6.0

    # 5. Drop-in community TemplatePack with custom scene_contract names & standard Blender planes
    dropin_root = tmp_path / "community_templates"
    dropin_pack = dropin_root / "community-glow"
    dropin_pack.mkdir(parents=True)
    src_pack = load_template_pack("anime-ambient")
    custom_blend = dropin_pack / "master.blend"
    shutil.copy2(src_pack.entry_blend_path, custom_blend)

    # Rename objects & replace HZ_CoverArt with Blender's native primitive_plane_add() mesh
    rename_expr = (
        "import bpy; "
        "bpy.data.objects['HZ_Camera'].name = 'Comm_Cam'; "
        "bpy.data.objects['HZ_Backdrop'].name = 'Comm_BG'; "
        "bpy.data.objects['HZ_HudBackplate'].name = 'Comm_BP'; "
        "old_cov = bpy.data.objects['HZ_CoverArt']; "
        "cov_mat = old_cov.data.materials[0]; "
        "cov_mat.name = 'Comm_CoverMat'; "
        "bpy.data.objects.remove(old_cov, do_unlink=True); "
        "bpy.ops.mesh.primitive_plane_add(size=2.0, location=(0, 0, -0.004)); "
        "new_cov = bpy.context.active_object; "
        "new_cov.name = 'Comm_Cover'; "
        "new_cov.data.materials.append(cov_mat); "
        "bpy.context.preferences.filepaths.save_version = 0; "
        f"bpy.ops.wm.save_as_mainfile(filepath={str(custom_blend.resolve())!r})"
    )
    proc = subprocess.run(
        [
            find_blender_executable(),
            "--background",
            str(custom_blend),
            "--python-exit-code",
            "1",
            "--python-expr",
            rename_expr,
        ],
        env=build_nvidia_gpu_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Community blend setup failed: {proc.stderr}"

    manifest_data = src_pack.manifest.model_dump()
    manifest_data["template_id"] = "community-glow"
    manifest_data["name"] = "Community Glow Pack"
    manifest_data["build_script"] = None
    manifest_data["render_script"] = None
    manifest_data["scene_contract"]["camera"] = "Comm_Cam"
    manifest_data["scene_contract"]["backdrop"] = "Comm_BG"
    manifest_data["scene_contract"]["hud_backplate"] = "Comm_BP"
    manifest_data["scene_contract"]["cover_art"] = "Comm_Cover"
    (dropin_pack / "manifest.json").write_text(
        json.dumps(manifest_data, indent=2), encoding="utf-8"
    )
    dropin_frame = _render_variant(
        "dropin_community",
        "community-glow",
        overrides={"cover": {"shape": "circle", "show_border": True}},
        templates_root=dropin_root,
    )
    assert float(np.std(dropin_frame)) > 14.0


@pytest.mark.gpu
def test_anime_ambient_full_preview_pipeline_produces_bt709_mp4(tmp_path: Path) -> None:
    wav_path = tmp_path / "Shiki - Mercury Lamp.wav"
    _write_beat_wav(wav_path, duration_sec=3.0)
    cfg = PreviewRenderConfig(
        template_id="anime-ambient",
        width=640,
        height=360,
        fps=24,
        duration_sec=1.0,
        eevee_samples=4,
    )
    result = run_preview_pipeline(
        audio_path=wav_path,
        output_dir=tmp_path / "anime_mp4",
        config=cfg,
    )
    assert Path(result.scene_blend).is_file()
    assert Path(result.preview_frame_png).is_file()
    assert Path(result.preview_mp4).is_file()
    assert result.gpu.is_nvidia_discrete is True
    assert result.media.video_codec == "h264"
    assert result.media.color_space == "bt709"
    assert result.media.audio_codec == "aac"
