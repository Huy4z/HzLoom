"""HTTP API seam tests for templates, VisualComponents persistence, and TruePreview caching."""

from __future__ import annotations

import io
import math
import threading
from collections.abc import Callable
from pathlib import Path

import numpy as np
import soundfile as sf
from fastapi.testclient import TestClient

from hzloom.api import create_app
from hzloom.project_store import FilesystemProjectStore
from hzloom.visual_components import VisualComponents


def _synth_wav_bytes(duration_sec: float = 12.0, sr: int = 44100) -> bytes:
    n_samples = int(sr * duration_sec)
    t = np.arange(n_samples, dtype=np.float64) / sr
    sig = 0.04 * np.sin(2.0 * math.pi * 440.0 * t)
    climax = (t >= 4.0) & (t < 9.0)
    tc = t[climax] - 4.0
    sig[climax] += 0.65 * np.exp(-(tc % 0.5) * 16.0) * np.sin(2.0 * math.pi * 65.0 * tc)
    stereo = np.stack([np.clip(sig, -0.95, 0.95)] * 2, axis=-1).astype(np.float32)
    buf = io.BytesIO()
    sf.write(buf, stereo, sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


def test_list_templates_and_persist_validated_visual_components(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    client = TestClient(create_app(store=store))

    # 1. Discover built-in templates with resolved default_components
    tpl_resp = client.get("/api/templates")
    assert tpl_resp.status_code == 200
    templates = tpl_resp.json()["items"]
    tpl_ids = {t["template_id"] for t in templates}
    assert {"cyber-hud", "anime-ambient"}.issubset(tpl_ids)
    anime_tpl = next(t for t in templates if t["template_id"] == "anime-ambient")
    assert anime_tpl["default_components"]["spectrum"]["style"] == "bars"
    assert anime_tpl["default_components"]["text_overlay"]["style"] == "artistic"

    # 2. Create project -> initializes visual_components from template defaults
    created = client.post(
        "/api/projects",
        json={"name": "Layout Test", "template_id": "cyber-hud"},
    ).json()
    project_id = created["project_id"]
    assert created["visual_components"]["spectrum"]["style"] == "waveform"
    assert created["visual_components"]["cover"]["shape"] == "square"

    # 3. Update 5-group visual_components & normalized layout rects
    updated_components = created["visual_components"]
    updated_components["background"]["mode"] = "artwork"
    updated_components["background"]["blur_strength"] = 0.2
    updated_components["cover"]["shape"] = "circle"
    updated_components["cover"]["rect"] = {"x": 0.05, "y": 0.1, "w": 0.2, "h": 0.35}
    updated_components["spectrum"]["style"] = "radial"
    updated_components["spectrum"]["rect"] = {"x": 0.35, "y": 0.45, "w": 0.5, "h": 0.35}
    updated_components["text_overlay"]["style"] = "artistic"
    updated_components["effects"]["bloom_intensity"] = 0.85

    patch_resp = client.patch(
        f"/api/projects/{project_id}",
        json={"visual_components": updated_components},
    )
    assert patch_resp.status_code == 200
    patched = patch_resp.json()
    assert patched["visual_components"]["cover"]["shape"] == "circle"
    assert patched["visual_components"]["cover"]["rect"]["x"] == 0.05
    assert patched["visual_components"]["spectrum"]["style"] == "radial"
    assert patched["visual_components"]["effects"]["bloom_intensity"] == 0.85

    # Reload from store confirms persistence
    reloaded = client.get(f"/api/projects/{project_id}").json()
    assert reloaded["visual_components"]["spectrum"]["style"] == "radial"
    assert reloaded["visual_components"]["cover"]["shape"] == "circle"

    # 4. Out-of-bounds normalized rect or unknown field is rejected with 422
    bad_components = dict(updated_components)
    bad_components["cover"] = {
        **updated_components["cover"],
        "rect": {"x": 0.85, "y": 0.1, "w": 0.3, "h": 0.3},
    }
    bad_resp = client.patch(
        f"/api/projects/{project_id}",
        json={"visual_components": bad_components},
    )
    assert bad_resp.status_code == 422


class _FakePreviewRunner:
    def __init__(self) -> None:
        self.frame_calls: list[dict[str, object]] = []
        self.clip_calls: list[dict[str, object]] = []

    def render_frame(
        self,
        *,
        project_id: str,
        template_id: str,
        components: VisualComponents,
        audio_path: Path,
        audio_features_path: Path,
        cover_path: Path | None,
        background_path: Path | None,
        output_png: Path,
        frame_time_sec: float,
        width: int,
        height: int,
        custom_scene_blend: Path | None = None,
        cancel_event: threading.Event | None = None,
        stall_timeout_sec: float | None = None,
        on_process_started: Callable[[int], Callable[[], None] | None] | None = None,
    ) -> None:
        del custom_scene_blend, cancel_event, stall_timeout_sec, on_process_started
        self.frame_calls.append(
            {
                "project_id": project_id,
                "template_id": template_id,
                "components": components,
                "frame_time_sec": frame_time_sec,
                "width": width,
                "height": height,
            }
        )
        output_png.parent.mkdir(parents=True, exist_ok=True)
        output_png.write_bytes(b"\x89PNG\r\n\x1a\nFAKE_PNG_FRAME")

    def render_clip(
        self,
        *,
        project_id: str,
        template_id: str,
        components: VisualComponents,
        audio_path: Path,
        audio_features_path: Path,
        cover_path: Path | None,
        background_path: Path | None,
        output_mp4: Path,
        start_sec: float,
        duration_sec: float,
        width: int,
        height: int,
        fps: int,
        custom_scene_blend: Path | None = None,
        cancel_event: threading.Event | None = None,
        stall_timeout_sec: float | None = None,
        on_process_started: Callable[[int], Callable[[], None] | None] | None = None,
    ) -> None:
        del custom_scene_blend, cancel_event, stall_timeout_sec, on_process_started
        self.clip_calls.append(
            {
                "project_id": project_id,
                "template_id": template_id,
                "components": components,
                "start_sec": start_sec,
                "duration_sec": duration_sec,
                "width": width,
                "height": height,
                "fps": fps,
            }
        )
        output_mp4.parent.mkdir(parents=True, exist_ok=True)
        output_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42FAKE_CLIP")


def test_single_frame_and_clip_preview_dispatch_and_hash_cache_hit(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    runner = _FakePreviewRunner()
    client = TestClient(create_app(store=store, preview_runner=runner))

    # Preview before audio upload returns 400
    pid = client.post("/api/projects", json={"name": "Preview Track"}).json()["project_id"]
    no_audio_resp = client.post(f"/api/projects/{pid}/preview/frame", json={})
    assert no_audio_resp.status_code == 400

    # Upload audio -> auto-analyzes
    wav_bytes = _synth_wav_bytes(duration_sec=12.0)
    up_resp = client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": ("Artist - Drop.wav", wav_bytes, "audio/wav")},
    )
    assert up_resp.status_code == 200

    # 1. Single-frame preview -> cache miss -> invokes runner -> serves PNG
    f1 = client.post(
        f"/api/projects/{pid}/preview/frame",
        json={"frame_time_sec": 5.5, "width": 1280, "height": 720},
    )
    assert f1.status_code == 200
    f1_body = f1.json()
    assert f1_body["kind"] == "frame"
    assert f1_body["cache_hit"] is False
    assert len(runner.frame_calls) == 1
    assert client.get(f1_body["url"]).content == b"\x89PNG\r\n\x1a\nFAKE_PNG_FRAME"

    # Project status transitions to preview_ready and step preview=completed
    proj_after = client.get(f"/api/projects/{pid}").json()
    assert proj_after["status"] == "preview_ready"
    assert proj_after["steps"]["preview"] == "completed"

    # 2. Identical single-frame request -> cache hit (no second runner call)
    f2 = client.post(
        f"/api/projects/{pid}/preview/frame",
        json={"frame_time_sec": 5.5, "width": 1280, "height": 720},
    )
    assert f2.status_code == 200
    assert f2.json()["cache_hit"] is True
    assert f2.json()["cache_key"] == f1_body["cache_key"]
    assert len(runner.frame_calls) == 1

    # 3. Updating visual_components invalidates cache -> cache miss
    vc = proj_after["visual_components"]
    vc["spectrum"]["style"] = "bars"
    assert client.patch(f"/api/projects/{pid}", json={"visual_components": vc}).status_code == 200

    f3 = client.post(
        f"/api/projects/{pid}/preview/frame",
        json={"frame_time_sec": 5.5, "width": 1280, "height": 720},
    )
    assert f3.status_code == 200
    assert f3.json()["cache_hit"] is False
    assert f3.json()["cache_key"] != f1_body["cache_key"]
    assert len(runner.frame_calls) == 2

    # 4. Clip preview (5-8s window) -> miss then hit, different window -> miss
    c1 = client.post(
        f"/api/projects/{pid}/preview/clip",
        json={"start_sec": 4.0, "duration_sec": 6.0, "width": 1280, "height": 720, "fps": 30},
    )
    assert c1.status_code == 200
    c1_body = c1.json()
    assert c1_body["kind"] == "clip"
    assert c1_body["cache_hit"] is False
    assert len(runner.clip_calls) == 1
    assert client.get(c1_body["url"]).content == b"\x00\x00\x00\x18ftypmp42FAKE_CLIP"

    c2 = client.post(
        f"/api/projects/{pid}/preview/clip",
        json={"start_sec": 4.0, "duration_sec": 6.0, "width": 1280, "height": 720, "fps": 30},
    )
    assert c2.status_code == 200
    assert c2.json()["cache_hit"] is True
    assert len(runner.clip_calls) == 1

    c3 = client.post(
        f"/api/projects/{pid}/preview/clip",
        json={"start_sec": 2.0, "duration_sec": 6.0, "width": 1280, "height": 720, "fps": 30},
    )
    assert c3.status_code == 200
    assert c3.json()["cache_hit"] is False
    assert len(runner.clip_calls) == 2

    # 5. Out-of-bounds clip duration rejected with 422
    bad_clip = client.post(
        f"/api/projects/{pid}/preview/clip",
        json={"start_sec": 1.0, "duration_sec": 20.0},
    )
    assert bad_clip.status_code == 422
