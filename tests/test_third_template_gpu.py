"""Real RTX 4060 GPU end-to-end onboarding verification for Minimal Studio 3rd TemplatePack."""

from __future__ import annotations

import json
import math
import shutil
import subprocess
import time
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from hzloom.api import create_app
from hzloom.audio import analyze_audio
from hzloom.blender_env import build_nvidia_gpu_env, find_blender_executable
from hzloom.ffmpeg_encoder import probe_media, validate_mp4_spec, verify_mp4_decoded_frames
from hzloom.llm_settings import FilesystemLlmSettingsStore
from hzloom.models import PreviewRenderConfig
from hzloom.overlay import build_overlay_assets
from hzloom.project_store import FilesystemProjectStore
from hzloom.renderer import load_template_pack, render_single_frame
from hzloom.visual_components import resolve_visual_components


def _write_studio_media(root: Path) -> tuple[Path, Path]:
    wav_path = root / "Studio Artist - 星光唱片 Studio Night.wav"
    sr, dur = 44100, 1.5
    t = np.arange(int(sr * dur), dtype=np.float64) / sr
    kick = 0.80 * np.exp(-(t % 0.5) * 15.0) * np.sin(2.0 * math.pi * 60.0 * t)
    mel = 0.30 * np.sin(2.0 * math.pi * 520.0 * t) + 0.16 * np.sin(2.0 * math.pi * 2400.0 * t)
    sig = np.clip(kick + mel, -0.95, 0.95).astype(np.float32)
    sf.write(str(wav_path), np.stack([sig, sig], axis=-1), sr, subtype="PCM_16")

    cover_path = root / "studio_cover.png"
    cov = Image.new("RGB", (512, 512), (28, 36, 54))
    draw = ImageDraw.Draw(cov)
    draw.ellipse([96, 96, 416, 416], fill=(244, 162, 97), outline=(46, 196, 182), width=12)
    cov.save(cover_path, format="PNG")
    return wav_path, cover_path


def _poll_render_complete(client: TestClient, project_id: str, timeout_sec: float = 180.0) -> dict:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        state = client.get(f"/api/projects/{project_id}/render").json()["render_state"]
        if state["status"] in {"completed", "failed", "cancelled"}:
            return dict(state)
        time.sleep(0.5)
    raise TimeoutError(f"Full render did not finish within {timeout_sec}s")


def _assert_optional_decorations_absent(blend_path: Path) -> None:
    expr = "import bpy, json; print('__OBJS__=' + json.dumps(sorted(bpy.data.objects.keys())))"
    proc = subprocess.run(
        [
            find_blender_executable(),
            "--background",
            str(blend_path),
            "--python-exit-code",
            "1",
            "--python-expr",
            expr,
        ],
        env=build_nvidia_gpu_env(),
        capture_output=True,
        text=True,
        check=True,
    )
    marker = next(line for line in proc.stdout.splitlines() if line.startswith("__OBJS__="))
    objs = set(json.loads(marker.split("=", 1)[1]))
    for omitted in (
        "HZ_Particles",
        "HZ_CoverGlow",
        "HZ_MiniEQ",
        "HZ_AmbientOrb",
        "HZ_ProgressFill",
    ):
        assert omitted not in objs


def _patch_five_component_overrides(client: TestClient, pid: str) -> None:
    latest = client.get(f"/api/projects/{pid}").json()
    vc = latest["visual_components"]
    vc["background"]["mode"] = "blurred_cover"
    vc["background"]["blur_strength"] = 0.45
    vc["cover"]["shape"] = "square"
    vc["spectrum"]["style"] = "bars"
    vc["spectrum"]["primary_color"] = "#FF7733"
    vc["text_overlay"]["style"] = "hud"
    vc["text_overlay"]["title"] = "星光唱片 Studio Night"
    vc["text_overlay"]["artist"] = "极简工作室 Minimal"
    vc["text_overlay"]["show_progress"] = True
    vc["effects"]["bloom_intensity"] = 0.45
    patched = client.patch(
        f"/api/projects/{pid}",
        json={"expected_edit_version": latest["edit_version"], "visual_components": vc},
    )
    assert patched.status_code == 200


def _assert_clip_and_full_export_valid(
    client: TestClient,
    store: FilesystemProjectStore,
    pid: str,
) -> None:
    clip_resp = client.post(
        f"/api/projects/{pid}/preview/clip",
        json={"start_sec": 0.2, "duration_sec": 1.0, "width": 640, "height": 360, "fps": 24},
    )
    assert clip_resp.status_code == 200
    clip_mp4 = store.resolve_asset_path(pid, f"previews/{clip_resp.json()['filename']}")
    assert client.get(clip_resp.json()["url"]).status_code == 200
    validate_mp4_spec(
        probe_media(clip_mp4),
        expected_width=640,
        expected_height=360,
        expected_fps=24,
        expected_duration_sec=1.0,
    )
    start_resp = client.post(
        f"/api/projects/{pid}/render",
        json={"preset": "1080p30", "width": 640, "height": 360, "fps": 24},
    )
    assert start_resp.status_code == 202
    final_state = _poll_render_complete(client, pid)
    assert final_state["status"] == "completed", final_state
    final_mp4 = store.resolve_asset_path(pid, final_state["output_relpath"])
    validate_mp4_spec(
        probe_media(final_mp4),
        expected_width=640,
        expected_height=360,
        expected_fps=24,
        expected_duration_sec=1.5,
    )
    assert verify_mp4_decoded_frames(final_mp4, expected_size=(640, 360), duration_sec=1.5)


@pytest.mark.gpu
def test_minimal_studio_third_template_end_to_end_api_preview_and_full_export(
    tmp_path: Path,
) -> None:
    pack = load_template_pack("minimal-studio")
    _assert_optional_decorations_absent(pack.entry_blend_path)
    wav_path, cover_path = _write_studio_media(tmp_path)
    store = FilesystemProjectStore(tmp_path / "projects")
    client = TestClient(
        create_app(store=store, llm_settings_store=FilesystemLlmSettingsStore(tmp_path / "config"))
    )

    templates = {item["template_id"] for item in client.get("/api/templates").json()["items"]}
    assert "minimal-studio" in templates
    proj = client.post(
        "/api/projects", json={"name": "星光唱片 Studio Night", "template_id": "minimal-studio"}
    ).json()
    pid = proj["project_id"]

    with wav_path.open("rb") as audio_fh:
        assert (
            client.post(
                f"/api/projects/{pid}/assets",
                files={"audio": (wav_path.name, audio_fh, "audio/wav")},
            ).status_code
            == 200
        )
    no_cover_resp = client.post(
        f"/api/projects/{pid}/preview/frame",
        json={"frame_time_sec": 0.5, "width": 640, "height": 360},
    )
    assert no_cover_resp.status_code == 200
    assert client.get(no_cover_resp.json()["url"]).status_code == 200
    no_cover_png = store.resolve_asset_path(pid, f"previews/{no_cover_resp.json()['filename']}")

    with cover_path.open("rb") as cov_fh:
        assert (
            client.post(
                f"/api/projects/{pid}/assets",
                files={"cover": (cover_path.name, cov_fh, "image/png")},
            ).status_code
            == 200
        )
    _patch_five_component_overrides(client, pid)
    with_cover_resp = client.post(
        f"/api/projects/{pid}/preview/frame",
        json={"frame_time_sec": 0.5, "width": 640, "height": 360},
    )
    assert with_cover_resp.status_code == 200
    assert client.get(with_cover_resp.json()["url"]).status_code == 200
    with_cover_png = store.resolve_asset_path(pid, f"previews/{with_cover_resp.json()['filename']}")
    a = np.asarray(Image.open(no_cover_png).convert("RGB"), dtype=np.float32)
    b = np.asarray(Image.open(with_cover_png).convert("RGB"), dtype=np.float32)
    assert float(np.mean(np.abs(a - b))) > 8.0
    _assert_clip_and_full_export_valid(client, store, pid)


def _create_broken_backdrop_pack(tpl_root: Path) -> Path:
    broken_dir = tpl_root / "broken-studio"
    shutil.copytree(load_template_pack("minimal-studio").root_dir, broken_dir)
    manifest = json.loads((broken_dir / "manifest.json").read_text(encoding="utf-8"))
    manifest["template_id"] = "broken-studio"
    (broken_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    drop_bg = (
        "import bpy; "
        "bpy.data.objects.remove(bpy.data.objects['HZ_Backdrop'], do_unlink=True); "
        "bpy.context.preferences.filepaths.save_version = 0; "
        f"bpy.ops.wm.save_as_mainfile(filepath={str((broken_dir / 'master.blend').resolve())!r})"
    )
    subprocess.run(
        [
            find_blender_executable(),
            "--background",
            str(broken_dir / "master.blend"),
            "--python-exit-code",
            "1",
            "--python-expr",
            drop_bg,
        ],
        env=build_nvidia_gpu_env(),
        check=True,
        capture_output=True,
        text=True,
    )
    return broken_dir


@pytest.mark.gpu
def test_broken_template_missing_required_backdrop_reports_template_id_and_object(
    tmp_path: Path,
) -> None:
    wav_path, _ = _write_studio_media(tmp_path)
    features = analyze_audio(wav_path, fps=24, bands_count=64, climax_duration_sec=1.0)
    feat_json = tmp_path / "features.json"
    feat_json.write_text(features.model_dump_json(), encoding="utf-8")

    tpl_root = tmp_path / "templates"
    _create_broken_backdrop_pack(tpl_root)
    pack = load_template_pack("broken-studio", templates_root=tpl_root)
    cfg = PreviewRenderConfig(
        template_id="broken-studio", width=640, height=360, fps=24, start_sec=0.0, duration_sec=1.0
    )
    vc = resolve_visual_components(pack.manifest, preview_config=cfg)
    assets = build_overlay_assets(
        output_dir=tmp_path / "hud",
        metadata=features.metadata,
        bpm=features.bpm,
        config=cfg,
        components=vc,
        layout=pack.manifest.layout,
        custom_vectors=pack.resolved_vectors,
    )
    with pytest.raises(RuntimeError, match="broken-studio.*backdrop.*HZ_Backdrop"):
        render_single_frame(
            features=features,
            audio_features_json=feat_json,
            hud_assets=assets,
            output_png=tmp_path / "out.png",
            config=cfg,
            components=vc,
            frame_time_sec=0.5,
            templates_root=tpl_root,
        )
