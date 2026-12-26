"""HTTP seam tests for unified scene_source, custom-scene bound settings, and queued drift."""

from __future__ import annotations

import io
import math
import shutil
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
from fastapi.testclient import TestClient
from PIL import Image

from hzloom.api import create_app
from hzloom.project_store import FilesystemProjectStore
from hzloom.render_manifest import load_render_manifest
from hzloom.scene_source import resolve_project_scene_binding
from hzloom.visual_components import VisualComponents

_MINIMAL_PNG = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    b"\x00\x00\x00\x1cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0"
    b"0123456789abcdef"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)
_LEGACY_MANUAL = Path(__file__).parent / "fixtures" / "legacy" / "cases" / "legacy-manual-scene"


def _synth_wav_bytes(duration_sec: float = 2.0, sr: int = 44100) -> bytes:
    n = int(sr * duration_sec)
    t = np.arange(n, dtype=np.float64) / sr
    sig = 0.25 * np.sin(2.0 * math.pi * 220.0 * t)
    buf = io.BytesIO()
    sf.write(buf, np.stack([sig, sig], axis=-1).astype(np.float32), sr, format="WAV")
    return buf.getvalue()


class _RecordingEscapeRunner:
    def export_scene(
        self,
        *,
        project_id: str,
        template_id: str,
        components: VisualComponents,
        audio_path: Path,
        audio_features_path: Path,
        cover_path: Path | None,
        background_path: Path | None,
        output_blend: Path,
        hud_dir: Path,
        preview_time_sec: float,
    ) -> None:
        del project_id, audio_path, audio_features_path, cover_path, background_path
        del preview_time_sec
        hud_dir.mkdir(parents=True, exist_ok=True)
        for name in (
            "hud_backplate.png",
            "hud_foreground.png",
            "cover_resolved.png",
            "background_resolved.png",
            "timecode_0000.png",
        ):
            (hud_dir / name).write_bytes(_MINIMAL_PNG)
        output_blend.parent.mkdir(parents=True, exist_ok=True)
        output_blend.write_bytes(f"EXPORTED:{template_id}:{components.spectrum.style}".encode())


def _seed_legacy_hud(project_dir: Path) -> None:
    hud_dir = project_dir / "escape_hatch" / "hud"
    hud_dir.mkdir(parents=True, exist_ok=True)
    for name in (
        "hud_backplate.png",
        "hud_foreground.png",
        "cover_resolved.png",
        "background_resolved.png",
        "timecode_0000.png",
    ):
        (hud_dir / name).write_bytes(
            (project_dir / "legacy-art" / name).read_bytes()
            if (project_dir / "legacy-art" / name).is_file()
            else _MINIMAL_PNG
        )


class _RecordingPreviewRunner:
    def __init__(self) -> None:
        self.frame_calls: list[dict[str, Any]] = []
        self.clip_calls: list[dict[str, Any]] = []
        self.gate_first = False
        self.first_started = threading.Event()
        self.release_first = threading.Event()

    def render_frame(self, **kwargs: Any) -> None:
        if self.gate_first and not self.first_started.is_set():
            self.first_started.set()
            assert self.release_first.wait(timeout=5.0)
        self.frame_calls.append(
            {
                "template_id": kwargs["template_id"],
                "style": kwargs["components"].spectrum.style,
                "bloom": kwargs["components"].effects.bloom_intensity,
                "custom_scene_blend": kwargs["custom_scene_blend"],
            }
        )
        out: Path = kwargs["output_png"]
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(_MINIMAL_PNG)

    def render_clip(self, **kwargs: Any) -> None:
        self.clip_calls.append(
            {
                "template_id": kwargs["template_id"],
                "style": kwargs["components"].spectrum.style,
                "bloom": kwargs["components"].effects.bloom_intensity,
                "custom_scene_blend": kwargs["custom_scene_blend"],
            }
        )
        out: Path = kwargs["output_mp4"]
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"\x00\x00\x00\x18ftypmp42clip")


class _RecordingFullRenderRunner:
    def __init__(self) -> None:
        self.render_calls: list[dict[str, Any]] = []

    def render_frames(
        self,
        *,
        project_id: str,
        template_id: str,
        components: VisualComponents,
        audio_path: Path,
        audio_features_path: Path,
        cover_path: Path | None,
        background_path: Path | None,
        frames_dir: Path,
        width: int,
        height: int,
        fps: int,
        duration_sec: float,
        resume: bool,
        cancel_event: threading.Event,
        on_progress: Callable[[int, int, int], None],
        custom_scene_blend: Path | None = None,
    ) -> tuple[int, int]:
        del project_id, audio_path, audio_features_path, cover_path, background_path
        del resume, cancel_event
        self.render_calls.append(
            {
                "template_id": template_id,
                "style": components.spectrum.style,
                "bloom": components.effects.bloom_intensity,
                "custom_scene_blend": custom_scene_blend,
            }
        )
        frames_dir.mkdir(parents=True, exist_ok=True)
        total = max(1, int(round(duration_sec * fps)))
        buf = io.BytesIO()
        Image.new("RGB", (width, height), color=(16, 32, 64)).save(buf, format="PNG")
        png_bytes = buf.getvalue()
        for idx in range(1, total + 1):
            (frames_dir / f"frame_{idx:05d}.png").write_bytes(png_bytes)
        on_progress(total, total, 0)
        return total, 0

    def encode_mp4(self, **kwargs: Any) -> None:
        out: Path = kwargs["output_mp4"]
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"\x00\x00\x00\x18ftypmp42final")


def _wait_render(client: TestClient, pid: str) -> dict[str, Any]:
    for _ in range(100):
        data = client.get(f"/api/projects/{pid}/render").json()
        if data["render_state"]["status"] in {"completed", "failed", "cancelled"}:
            return data["render_state"]
        time.sleep(0.02)
    raise AssertionError("render did not settle")


def _setup_hand_edited_project(client: TestClient) -> tuple[str, Path, bytes]:
    pid = str(client.post("/api/projects", json={"name": "Source Song"}).json()["project_id"])
    assert (
        client.post(
            f"/api/projects/{pid}/assets",
            files={"audio": ("song.wav", _synth_wav_bytes(1.0), "audio/wav")},
            data={"auto_analyze": "true"},
        ).status_code
        == 200
    )
    exp = client.post(f"/api/projects/{pid}/escape-hatch/export")
    assert exp.status_code == 200
    blend = Path(exp.json()["scene_blend_abspath"])
    manual_bytes = b"HAND-EDITED-SCENE-V1-CAMERA-AND-LIGHTS"
    blend.write_bytes(manual_bytes)
    assert client.get(f"/api/projects/{pid}/escape-hatch").json()["is_custom_edited"] is True
    return pid, blend, manual_bytes


def _patch_workbench_style(client: TestClient, pid: str, style: str, bloom: float) -> None:
    vc = client.get(f"/api/projects/{pid}").json()["visual_components"]
    vc["spectrum"]["style"] = style
    vc["effects"]["bloom_intensity"] = bloom
    resp = client.patch(
        f"/api/projects/{pid}",
        json={"visual_components": vc, "track": {"title": "New Workbench Title"}},
    )
    assert resp.status_code == 200


def test_custom_scene_uses_bound_settings_across_preview_and_full_render(
    tmp_path: Path,
) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    p_runner = _RecordingPreviewRunner()
    r_runner = _RecordingFullRenderRunner()
    client = TestClient(
        create_app(
            store=store,
            preview_runner=p_runner,
            render_runner=r_runner,
            escape_hatch_runner=_RecordingEscapeRunner(),
        )
    )
    pid, blend, manual_bytes = _setup_hand_edited_project(client)
    _patch_workbench_style(client, pid, "bars", 0.9)

    f_custom = client.post(
        f"/api/projects/{pid}/preview/frame",
        json={"frame_time_sec": 0.4, "scene_source": "custom_scene"},
    )
    assert f_custom.status_code == 200 and f_custom.json()["scene_source"] == "custom_scene"
    assert p_runner.frame_calls[-1] == {
        "template_id": "cyber-hud",
        "style": "waveform",
        "bloom": 0.34,
        "custom_scene_blend": blend,
    }
    c_custom = client.post(
        f"/api/projects/{pid}/preview/clip",
        json={"start_sec": 0.1, "duration_sec": 1.0, "scene_source": "custom_scene"},
    )
    assert c_custom.status_code == 200 and c_custom.json()["scene_source"] == "custom_scene"
    assert p_runner.clip_calls[-1]["style"] == "waveform"

    render_payload = {
        "preset": "1080p30",
        "width": 640,
        "height": 360,
        "fps": 15,
        "scene_source": "custom_scene",
    }
    assert client.post(f"/api/projects/{pid}/render", json=render_payload).status_code == 202
    custom_rs = _wait_render(client, pid)
    assert custom_rs["status"] == "completed" and custom_rs["scene_source"] == "custom_scene"
    assert r_runner.render_calls[-1]["style"] == "waveform"
    assert load_render_manifest(store.resolve_asset_path(pid, custom_rs["frames_dir_relpath"]))
    assert blend.read_bytes() == manual_bytes


def test_custom_scene_cache_and_manifest_ignore_later_workbench_edits(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    p_runner = _RecordingPreviewRunner()
    r_runner = _RecordingFullRenderRunner()
    client = TestClient(
        create_app(
            store=store,
            preview_runner=p_runner,
            render_runner=r_runner,
            escape_hatch_runner=_RecordingEscapeRunner(),
        )
    )
    pid, blend, manual_bytes = _setup_hand_edited_project(client)

    f1 = client.post(
        f"/api/projects/{pid}/preview/frame",
        json={"frame_time_sec": 0.4, "scene_source": "custom_scene"},
    ).json()
    assert (
        client.post(
            f"/api/projects/{pid}/render",
            json={
                "preset": "1080p30",
                "width": 640,
                "height": 360,
                "fps": 15,
                "scene_source": "custom_scene",
            },
        ).status_code
        == 202
    )
    assert _wait_render(client, pid)["status"] == "completed"

    vc = client.get(f"/api/projects/{pid}").json()["visual_components"]
    vc["spectrum"]["style"] = "bars"
    vc["effects"]["bloom_intensity"] = 0.1
    assert client.patch(f"/api/projects/{pid}", json={"visual_components": vc}).status_code == 200

    f_hit = client.post(
        f"/api/projects/{pid}/preview/frame",
        json={"frame_time_sec": 0.4, "scene_source": "custom_scene"},
    ).json()
    assert f_hit["cache_hit"] is True and f_hit["cache_key"] == f1["cache_key"]
    assert client.get(f"/api/projects/{pid}/render").json()["render_state"]["recovery_status"] == (
        "encode_ready"
    )

    f_wb = client.post(
        f"/api/projects/{pid}/preview/frame",
        json={"frame_time_sec": 0.4, "scene_source": "workbench"},
    )
    assert f_wb.status_code == 200 and f_wb.json()["scene_source"] == "workbench"
    assert f_wb.json()["cache_key"] != f1["cache_key"]
    assert p_runner.frame_calls[-1] == {
        "template_id": "cyber-hud",
        "style": "bars",
        "bloom": 0.1,
        "custom_scene_blend": None,
    }
    assert blend.read_bytes() == manual_bytes


def test_scene_source_validation_and_legacy_manual_fixture_binding(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    legacy_dir = root / "legacy-manual-scene"
    shutil.copytree(_LEGACY_MANUAL, legacy_dir)
    _seed_legacy_hud(legacy_dir)
    p_runner = _RecordingPreviewRunner()
    client = TestClient(create_app(store=FilesystemProjectStore(root), preview_runner=p_runner))

    # Contradictory scene_source vs use_custom_scene is rejected with 400
    bad = client.post(
        "/api/projects/legacy-manual-scene/preview/frame",
        json={"scene_source": "workbench", "use_custom_scene": True},
    )
    assert bad.status_code == 400

    # Patching legacy hand-edited project before status sync still freezes original bound settings
    legacy_proj = client.get("/api/projects/legacy-manual-scene").json()
    vc = legacy_proj["visual_components"]
    vc["spectrum"]["style"] = "radial"
    assert (
        client.patch(
            "/api/projects/legacy-manual-scene", json={"visual_components": vc}
        ).status_code
        == 200
    )

    resp = client.post(
        "/api/projects/legacy-manual-scene/preview/frame",
        json={"frame_time_sec": 0.3, "use_custom_scene": True},
    )
    assert resp.status_code == 200
    assert p_runner.frame_calls[-1]["style"] == "waveform"

    # Requesting custom_scene on project without scene.blend returns 400
    pid = str(client.post("/api/projects", json={"name": "No Scene"}).json()["project_id"])
    assert (
        client.post(
            f"/api/projects/{pid}/assets",
            files={"audio": ("a.wav", _synth_wav_bytes(1.0), "audio/wav")},
            data={"auto_analyze": "true"},
        ).status_code
        == 200
    )
    missing = client.post(f"/api/projects/{pid}/render", json={"scene_source": "custom_scene"})
    assert missing.status_code == 400


def test_scene_source_accepts_complete_legacy_art_hud_without_hud_copy(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    legacy_dir = root / "legacy-manual-scene"
    shutil.copytree(_LEGACY_MANUAL, legacy_dir)
    store = FilesystemProjectStore(root)
    _, binding = resolve_project_scene_binding(
        store, "legacy-manual-scene", scene_source="custom_scene"
    )
    assert binding.use_custom_scene
    assert binding.bound_assets_dir == store.resolve_asset_path("legacy-manual-scene", "legacy-art")


def test_queued_full_render_fails_resubmit_if_custom_scene_changes_before_start(
    tmp_path: Path,
) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    p_runner = _RecordingPreviewRunner()
    p_runner.gate_first = True
    r_runner = _RecordingFullRenderRunner()
    client = TestClient(
        create_app(
            store=store,
            preview_runner=p_runner,
            render_runner=r_runner,
            escape_hatch_runner=_RecordingEscapeRunner(),
        )
    )
    pid_a = str(client.post("/api/projects", json={"name": "GPU Blocker"}).json()["project_id"])
    assert (
        client.post(
            f"/api/projects/{pid_a}/assets",
            files={"audio": ("a.wav", _synth_wav_bytes(1.0), "audio/wav")},
            data={"auto_analyze": "true"},
        ).status_code
        == 200
    )
    pid_b, blend_b, _ = _setup_hand_edited_project(client)

    assert (
        client.post(
            f"/api/projects/{pid_a}/preview/jobs/frame", json={"frame_time_sec": 0.2}
        ).status_code
        == 202
    )
    assert p_runner.first_started.wait(timeout=3.0)

    queued = client.post(
        f"/api/projects/{pid_b}/render",
        json={
            "preset": "1080p30",
            "width": 640,
            "height": 360,
            "fps": 15,
            "scene_source": "custom_scene",
        },
    )
    assert queued.status_code == 202
    assert queued.json()["render_state"]["status"] == "queued"

    # Mutate scene.blend externally while queued before execution begins
    blend_b.write_bytes(b"MODIFIED-WHILE-QUEUED-SHOULD-NOT-RENDER")
    p_runner.release_first.set()

    final_b = _wait_render(client, pid_b)
    assert final_b["status"] == "failed"
    assert final_b["phase"] == "needs_resubmit"
    assert "重新提交" in str(final_b["error"])
    assert len(r_runner.render_calls) == 0


def test_queued_custom_scene_fails_when_bound_hud_asset_disappears(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    p_runner = _RecordingPreviewRunner()
    p_runner.gate_first = True
    r_runner = _RecordingFullRenderRunner()
    client = TestClient(
        create_app(
            store=store,
            preview_runner=p_runner,
            render_runner=r_runner,
            escape_hatch_runner=_RecordingEscapeRunner(),
        )
    )
    pid_a = str(client.post("/api/projects", json={"name": "Blocker 2"}).json()["project_id"])
    assert (
        client.post(
            f"/api/projects/{pid_a}/assets",
            files={"audio": ("a.wav", _synth_wav_bytes(1.0), "audio/wav")},
            data={"auto_analyze": "true"},
        ).status_code
        == 200
    )
    pid_b, _, _ = _setup_hand_edited_project(client)
    assert (
        client.post(
            f"/api/projects/{pid_a}/preview/jobs/frame", json={"frame_time_sec": 0.2}
        ).status_code
        == 202
    )
    assert p_runner.first_started.wait(timeout=3.0)

    queued = client.post(
        f"/api/projects/{pid_b}/render",
        json={
            "preset": "1080p30",
            "width": 640,
            "height": 360,
            "fps": 15,
            "scene_source": "custom_scene",
        },
    )
    assert queued.status_code == 202

    # Remove required bound HUD asset while queued
    hud_dir = store.resolve_asset_path(pid_b, "escape_hatch/hud")
    shutil.rmtree(hud_dir)
    p_runner.release_first.set()

    final_b = _wait_render(client, pid_b)
    assert final_b["status"] == "failed" and final_b["phase"] == "needs_resubmit"
    assert "缺失" in str(final_b["error"]) and "重新提交" in str(final_b["error"])
    assert len(r_runner.render_calls) == 0
