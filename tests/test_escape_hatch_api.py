"""HTTP seam tests for BlenderEscapeHatch bidirectional collaboration (Issue #16)."""

from __future__ import annotations

import io
import math
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
from fastapi.testclient import TestClient

from hzloom.api import create_app
from hzloom.project_store import FilesystemProjectStore
from hzloom.visual_components import VisualComponents

_MINIMAL_VALID_PNG = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    b"\x00\x00\x00\x1cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0"
    b"0123456789abcdef"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _synth_wav_bytes(duration_sec: float = 2.0, sr: int = 44100) -> bytes:
    n_samples = int(sr * duration_sec)
    t = np.arange(n_samples, dtype=np.float64) / sr
    sig = 0.25 * np.sin(2.0 * math.pi * 220.0 * t)
    stereo = np.stack([sig, sig], axis=-1).astype(np.float32)
    buf = io.BytesIO()
    sf.write(buf, stereo, sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


class FakeEscapeHatchRunner:
    def __init__(self) -> None:
        self.export_calls: list[dict[str, Any]] = []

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
        self.export_calls.append(
            {
                "project_id": project_id,
                "template_id": template_id,
                "style": components.spectrum.style,
                "output_blend": output_blend,
                "hud_dir": hud_dir,
                "preview_time_sec": preview_time_sec,
            }
        )
        hud_dir.mkdir(parents=True, exist_ok=True)
        for name in (
            "hud_backplate.png",
            "hud_foreground.png",
            "cover_resolved.png",
            "background_resolved.png",
            "timecode_0000.png",
        ):
            (hud_dir / name).write_bytes(_MINIMAL_VALID_PNG)
        output_blend.parent.mkdir(parents=True, exist_ok=True)
        output_blend.write_bytes(
            f"BLENDER-FAKE-V5:{template_id}:{components.spectrum.style}".encode()
        )


class FakeBlenderLauncher:
    def __init__(self) -> None:
        self.opened_paths: list[Path] = []

    def open_blend(self, blend_path: Path) -> str:
        self.opened_paths.append(blend_path)
        return f"Launched Blender GUI for {blend_path.name}"


class FakePreviewRunner:
    def __init__(self) -> None:
        self.frame_calls: list[dict[str, Any]] = []
        self.clip_calls: list[dict[str, Any]] = []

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
        del project_id, template_id, components, audio_path, audio_features_path
        del cover_path, background_path, frame_time_sec, width, height
        del cancel_event, stall_timeout_sec, on_process_started
        self.frame_calls.append({"custom_scene_blend": custom_scene_blend})
        output_png.parent.mkdir(parents=True, exist_ok=True)
        output_png.write_bytes(_MINIMAL_VALID_PNG)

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
        del project_id, template_id, components, audio_path, audio_features_path
        del cover_path, background_path, start_sec, duration_sec, width, height, fps
        del cancel_event, stall_timeout_sec, on_process_started
        self.clip_calls.append({"custom_scene_blend": custom_scene_blend})
        output_mp4.parent.mkdir(parents=True, exist_ok=True)
        output_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42fake")


class FakeFullRenderRunner:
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
        del project_id, template_id, components, audio_path, audio_features_path
        del cover_path, background_path, width, height, resume, cancel_event
        self.render_calls.append({"custom_scene_blend": custom_scene_blend})
        frames_dir.mkdir(parents=True, exist_ok=True)
        total = max(1, int(round(duration_sec * fps)))
        for idx in range(1, total + 1):
            (frames_dir / f"frame_{idx:05d}.png").write_bytes(_MINIMAL_VALID_PNG)
        on_progress(total, total, 0)
        return total, 0

    def encode_mp4(
        self,
        *,
        frames_dir: Path,
        audio_path: Path,
        output_mp4: Path,
        fps: int,
        duration_sec: float,
        cancel_event: threading.Event,
    ) -> None:
        del frames_dir, audio_path, fps, duration_sec, cancel_event
        output_mp4.parent.mkdir(parents=True, exist_ok=True)
        output_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42final")


def _create_analyzed_project(client: TestClient) -> str:
    created = client.post("/api/projects", json={"name": "Escape Song"}).json()
    pid = created["project_id"]
    resp = client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": ("track.wav", _synth_wav_bytes(2.0), "audio/wav")},
        data={"auto_analyze": "true"},
    )
    assert resp.status_code == 200
    return str(pid)


def _wait_render_done(client: TestClient, pid: str) -> dict[str, Any]:
    for _ in range(80):
        data = client.get(f"/api/projects/{pid}/render").json()
        if data["render_state"]["status"] in {"completed", "failed", "cancelled"}:
            return data
        time.sleep(0.02)
    raise AssertionError("Render job did not finish in time")


def test_escape_hatch_export_detect_protect_render_and_reassemble(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    escape_runner = FakeEscapeHatchRunner()
    launcher = FakeBlenderLauncher()
    preview_runner = FakePreviewRunner()
    render_runner = FakeFullRenderRunner()

    app = create_app(
        store=store,
        preview_runner=preview_runner,
        render_runner=render_runner,
        escape_hatch_runner=escape_runner,
        blender_launcher=launcher,
    )
    client = TestClient(app)
    pid = _create_analyzed_project(client)

    # 1. Export scene.blend
    exp_resp = client.post(f"/api/projects/{pid}/escape-hatch/export")
    assert exp_resp.status_code == 200
    exp_data = exp_resp.json()
    assert exp_data["exists"] is True
    assert exp_data["is_custom_edited"] is False
    assert exp_data["scene_blend_relpath"] == "scene.blend"
    assert exp_data["exported_sha256"]
    blend_path = Path(exp_data["scene_blend_abspath"])
    assert blend_path.is_file()
    assert len(escape_runner.export_calls) == 1

    # 2. Open in local Blender GUI via injectable launcher
    open_resp = client.post(f"/api/projects/{pid}/escape-hatch/open")
    assert open_resp.status_code == 200
    assert launcher.opened_paths == [blend_path]

    # 3. Simulate creator manually editing & saving scene.blend in Blender
    manual_bytes = b"BLENDER-MANUALLY-EDITED-SCENE-BYTES-V5"
    blend_path.write_bytes(manual_bytes)

    status_resp = client.get(f"/api/projects/{pid}/escape-hatch")
    assert status_resp.status_code == 200
    status_data = status_resp.json()
    assert status_data["is_custom_edited"] is True
    assert status_data["use_custom_scene_for_render"] is True

    # 4. Protection: attempting to export again must return 409 and NOT overwrite manual edits
    conflict_resp = client.post(f"/api/projects/{pid}/escape-hatch/export")
    assert conflict_resp.status_code == 409
    assert blend_path.read_bytes() == manual_bytes

    # 5. Preview & full MP4 render automatically use the custom-edited scene.blend
    frame_resp = client.post(f"/api/projects/{pid}/preview/frame", json={})
    assert frame_resp.status_code == 200
    assert preview_runner.frame_calls[-1]["custom_scene_blend"] == blend_path

    clip_resp = client.post(f"/api/projects/{pid}/preview/clip", json={"duration_sec": 1.0})
    assert clip_resp.status_code == 200
    assert preview_runner.clip_calls[-1]["custom_scene_blend"] == blend_path

    render_resp = client.post(
        f"/api/projects/{pid}/render",
        json={"preset": "1080p30", "width": 640, "height": 360, "fps": 15},
    )
    assert render_resp.status_code == 202
    final_job = _wait_render_done(client, pid)
    assert final_job["render_state"]["status"] == "completed"
    assert render_runner.render_calls[-1]["custom_scene_blend"] == blend_path

    # 6. Explicit reassemble requires confirm=True
    bad_reassemble = client.post(
        f"/api/projects/{pid}/escape-hatch/reassemble",
        json={"confirm": False},
    )
    assert bad_reassemble.status_code == 400
    assert blend_path.read_bytes() == manual_bytes

    ok_reassemble = client.post(
        f"/api/projects/{pid}/escape-hatch/reassemble",
        json={"confirm": True},
    )
    assert ok_reassemble.status_code == 200
    ok_data = ok_reassemble.json()
    assert ok_data["is_custom_edited"] is False
    assert ok_data["use_custom_scene_for_render"] is False
    assert blend_path.read_bytes() != manual_bytes
    assert len(escape_runner.export_calls) == 2
