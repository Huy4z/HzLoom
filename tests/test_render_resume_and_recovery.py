"""Unit and API seam tests for verified frame resume, strict encode-only, and startup recovery."""

from __future__ import annotations

import io
import json
import math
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
from hzloom.render_artifacts import is_valid_png_frame
from hzloom.visual_components import VisualComponents

_PNG_CACHE: dict[tuple[int, int, tuple[int, int, int]], bytes] = {}


def _png_bytes(
    size: tuple[int, int] = (320, 180), color: tuple[int, int, int] = (20, 90, 200)
) -> bytes:
    key = (size[0], size[1], color)
    cached = _PNG_CACHE.get(key)
    if cached is not None:
        return cached
    buf = io.BytesIO()
    Image.new("RGB", size, color=color).save(buf, format="PNG", compress_level=1)
    data = buf.getvalue()
    _PNG_CACHE[key] = data
    return data


def _wav_bytes(duration_sec: float = 0.5, freq_hz: float = 220.0, sr: int = 44100) -> bytes:
    n_samples = int(sr * duration_sec)
    t = np.arange(n_samples, dtype=np.float64) / sr
    sig = 0.2 * np.sin(2.0 * math.pi * freq_hz * t)
    buf = io.BytesIO()
    sf.write(
        buf,
        np.stack([sig, sig], axis=-1).astype(np.float32),
        sr,
        format="WAV",
        subtype="PCM_16",
    )
    return buf.getvalue()


def _wait_terminal(client: TestClient, pid: str, timeout_sec: float = 5.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_sec
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        last = dict(client.get(f"/api/projects/{pid}/render").json())
        if last["render_state"]["status"] in {"completed", "cancelled", "failed"}:
            return last
        time.sleep(0.015)
    raise AssertionError(f"Render did not finish in time; last={last}")


def _create_project_with_audio(
    client: TestClient,
    *,
    name: str = "Resume Track",
    duration_sec: float = 1.0,
    freq_hz: float = 220.0,
) -> str:
    pid = str(client.post("/api/projects", json={"name": name}).json()["project_id"])
    up = client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": ("v1.wav", _wav_bytes(duration_sec, freq_hz), "audio/wav")},
        data={"auto_analyze": "true"},
    )
    assert up.status_code == 200, up.text
    return pid


class _ResumeRecordingRunner:
    """Fake FullRenderRunner that honors valid on-disk frames, records audio bytes & indices."""

    def __init__(self, *, cancel_after_frame: int | None = None) -> None:
        self.cancel_after_frame = cancel_after_frame
        self.rendered_indices: list[int] = []
        self.encoded_audio_bytes: list[bytes] = []
        self.encoded_frames_dirs: list[Path] = []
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
        del cover_path, background_path, custom_scene_blend
        self.render_calls.append({"frames_dir": frames_dir, "width": width, "height": height})
        frames_dir.mkdir(parents=True, exist_ok=True)
        total = max(1, int(round(duration_sec * fps)))
        skipped = 0
        completed = 0
        for idx in range(1, total + 1):
            if cancel_event.is_set():
                raise InterruptedError("cancelled")
            frame_path = frames_dir / f"frame_{idx:05d}.png"
            if resume and is_valid_png_frame(frame_path, expected_size=(width, height)):
                skipped += 1
                completed += 1
                on_progress(completed, total, skipped)
                continue
            part = frames_dir / f"frame_{idx:05d}.part.png"
            part.write_bytes(_png_bytes((width, height)))
            part.replace(frame_path)
            self.rendered_indices.append(idx)
            completed += 1
            on_progress(completed, total, skipped)
            if self.cancel_after_frame is not None and idx >= self.cancel_after_frame:
                raise InterruptedError("simulated crash/interrupt")
        return completed, skipped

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
        del fps, duration_sec
        if cancel_event.is_set():
            raise InterruptedError("cancelled")
        self.encoded_frames_dirs.append(frames_dir)
        self.encoded_audio_bytes.append(audio_path.read_bytes())
        output_mp4.parent.mkdir(parents=True, exist_ok=True)
        output_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42-encoded")


def test_is_valid_png_frame_rejects_corrupt_fake_and_wrong_resolution(tmp_path: Path) -> None:
    good_bytes = _png_bytes((320, 180))
    good = tmp_path / "frame_00001.png"
    good.write_bytes(good_bytes)
    assert is_valid_png_frame(good) is True
    assert is_valid_png_frame(good, expected_size=(320, 180)) is True
    assert is_valid_png_frame(good, expected_size=(640, 360)) is False

    # Fake file with valid PNG header + garbage + valid IEND trailer
    fake = tmp_path / "frame_00002.png"
    fake.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 128 + b"\x00\x00\x00\x00IEND\xaeB`\x82")
    assert is_valid_png_frame(fake) is False

    # Corrupted IDAT bytes inside otherwise valid header + IEND
    corrupt = tmp_path / "frame_00003.png"
    corrupt.write_bytes(good_bytes[:50] + b"\xff" * 40 + good_bytes[90:])
    assert is_valid_png_frame(corrupt) is False

    # Truncated half-written PNG
    truncated = tmp_path / "frame_00004.png"
    truncated.write_bytes(good_bytes[: len(good_bytes) // 2])
    assert is_valid_png_frame(truncated) is False

    # Empty file
    empty = tmp_path / "frame_00005.png"
    empty.write_bytes(b"")
    assert is_valid_png_frame(empty) is False


def test_resume_fills_only_missing_and_invalid_frames_and_cleans_partial_files(
    tmp_path: Path,
) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    runner = _ResumeRecordingRunner(cancel_after_frame=6)
    client = TestClient(create_app(store=store, render_runner=runner))
    pid = _create_project_with_audio(client, duration_sec=1.0)

    # First run renders frames 1..6 (out of 15 at 15fps) and interrupts
    r1 = client.post(
        f"/api/projects/{pid}/render",
        json={"preset": "1080p30", "width": 320, "height": 180, "fps": 15, "resume": True},
    )
    assert r1.status_code == 202
    first = _wait_terminal(client, pid)
    assert first["render_state"]["status"] == "cancelled"
    frames_dir = store.resolve_asset_path(pid, first["render_state"]["frames_dir_relpath"])
    assert (frames_dir / "render_manifest.json").is_file()
    manifest = json.loads((frames_dir / "render_manifest.json").read_text(encoding="utf-8"))
    assert manifest["inputs"]["width"] == 320
    assert manifest["inputs"]["height"] == 180
    assert manifest["inputs"]["audio_sha256"]

    # Corrupt frame 2 (bad IDAT), wrong-size frame 3, and leftover .part.png
    good_bytes = (frames_dir / "frame_00002.png").read_bytes()
    (frames_dir / "frame_00002.png").write_bytes(good_bytes[:48] + b"\xff" * 40 + good_bytes[88:])
    (frames_dir / "frame_00003.png").write_bytes(_png_bytes((640, 360)))
    (frames_dir / "frame_00007.part.png").write_bytes(b"\x89PNG\r\n\x1a\nhalf-written")

    # Inspect live status: only 4 frames valid (1, 4, 5, 6), 2 invalid, 11 missing
    inspected = client.get(f"/api/projects/{pid}/render").json()["render_state"]
    assert inspected["can_resume"] is True
    assert inspected["can_encode_only"] is False
    assert inspected["valid_frames"] == 4
    assert inspected["invalid_frames"] == 2
    assert inspected["missing_frames"] == 11

    # Resume with identical inputs: MUST re-render ONLY [2, 3, 7..15] and clean .part.png
    runner.cancel_after_frame = None
    runner.rendered_indices.clear()
    r2 = client.post(
        f"/api/projects/{pid}/render",
        json={"preset": "1080p30", "width": 320, "height": 180, "fps": 15, "resume": True},
    )
    assert r2.status_code == 202
    done = _wait_terminal(client, pid)
    assert done["render_state"]["status"] == "completed"
    assert done["render_state"]["skipped_frames"] == 4
    assert done["render_state"]["resumed"] is True
    assert runner.rendered_indices == [2, 3, 7, 8, 9, 10, 11, 12, 13, 14, 15]
    assert not (frames_dir / "frame_00007.part.png").exists()


def test_input_or_environment_changes_never_mix_old_frames_and_preserve_old_job(
    tmp_path: Path,
) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    runner = _ResumeRecordingRunner()
    env_state = {"version": "5.0.0", "device": "RTX-4060"}
    client = TestClient(
        create_app(
            store=store,
            render_runner=runner,
            render_env_signature_fn=lambda: {
                "blender_version": env_state["version"],
                "engine": "BLENDER_EEVEE",
                "device": env_state["device"],
            },
        )
    )
    pid = _create_project_with_audio(client, duration_sec=2.0, freq_hz=220.0)
    req = {"preset": "1080p30", "width": 320, "height": 180, "fps": 15, "resume": True}

    # Initial complete job (8 frames)
    assert client.post(f"/api/projects/{pid}/render", json=req).status_code == 202
    job1 = _wait_terminal(client, pid)["render_state"]
    assert job1["status"] == "completed"
    job1_dir = store.resolve_asset_path(pid, job1["frames_dir_relpath"])

    # 1. Change template -> fresh frames dir, 0 skipped, job1 dir preserved
    assert (
        client.patch(f"/api/projects/{pid}", json={"template_id": "anime-ambient"}).status_code
        == 200
    )
    runner.rendered_indices.clear()
    assert client.post(f"/api/projects/{pid}/render", json=req).status_code == 202
    job2 = _wait_terminal(client, pid)["render_state"]
    assert job2["skipped_frames"] == 0
    assert job2["frames_dir_relpath"] != job1["frames_dir_relpath"]
    assert (job1_dir / "frame_00001.png").is_file()

    # 2. Change render environment (Blender upgraded) -> fresh frames dir, 0 skipped
    env_state["version"] = "5.1.0"
    runner.rendered_indices.clear()
    assert client.post(f"/api/projects/{pid}/render", json=req).status_code == 202
    job3 = _wait_terminal(client, pid)["render_state"]
    assert job3["skipped_frames"] == 0
    assert job3["frames_dir_relpath"] != job2["frames_dir_relpath"]

    # 3. Replace audio -> fresh frames dir, 0 skipped, and job1 still preserved with its audio!
    up2 = client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": ("v2.wav", _wav_bytes(2.0, freq_hz=440.0), "audio/wav")},
        data={"auto_analyze": "true"},
    )
    assert up2.status_code == 200
    runner.rendered_indices.clear()
    assert client.post(f"/api/projects/{pid}/render", json=req).status_code == 202
    job4 = _wait_terminal(client, pid)["render_state"]
    assert job4["skipped_frames"] == 0
    assert job4["frames_dir_relpath"] != job3["frames_dir_relpath"]
    assert (job1_dir / "render_manifest.json").is_file()


def test_scene_source_preset_and_settings_changes_never_mix_old_frames(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    runner = _ResumeRecordingRunner()
    client = TestClient(create_app(store=store, render_runner=runner))
    pid = _create_project_with_audio(client, duration_sec=1.0, freq_hz=220.0)
    base_req = {"preset": "1080p30", "width": 320, "height": 180, "fps": 15, "resume": True}

    assert client.post(f"/api/projects/{pid}/render", json=base_req).status_code == 202
    job_wb = _wait_terminal(client, pid)["render_state"]
    assert job_wb["status"] == "completed"

    # 1. Change visual settings (track title) -> fresh frames dir, 0 skipped
    assert (
        client.patch(f"/api/projects/{pid}", json={"track": {"title": "Edited"}}).status_code == 200
    )
    assert client.post(f"/api/projects/{pid}/render", json=base_req).status_code == 202
    job_set = _wait_terminal(client, pid)["render_state"]
    assert job_set["skipped_frames"] == 0
    assert job_set["frames_dir_relpath"] != job_wb["frames_dir_relpath"]

    # 2. Change preset -> fresh frames dir, 0 skipped
    req_2k = {"preset": "2k30", "width": 320, "height": 180, "fps": 15, "resume": True}
    assert client.post(f"/api/projects/{pid}/render", json=req_2k).status_code == 202
    job_preset = _wait_terminal(client, pid)["render_state"]
    assert job_preset["skipped_frames"] == 0
    assert job_preset["frames_dir_relpath"] != job_set["frames_dir_relpath"]

    # 3. Switch to custom_scene and then edit scene.blend -> never mixes workbench or stale scene
    scene_path = store.resolve_asset_path(pid, "scene.blend")
    scene_path.write_bytes(b"BLENDER-CUSTOM-V1")
    req_custom = {**base_req, "use_custom_scene": True}
    assert client.post(f"/api/projects/{pid}/render", json=req_custom).status_code == 202
    job_c1 = _wait_terminal(client, pid)["render_state"]
    assert job_c1["skipped_frames"] == 0
    assert job_c1["frames_dir_relpath"] != job_set["frames_dir_relpath"]

    scene_path.write_bytes(b"BLENDER-CUSTOM-V2")
    assert client.post(f"/api/projects/{pid}/render", json=req_custom).status_code == 202
    job_c2 = _wait_terminal(client, pid)["render_state"]
    assert job_c2["skipped_frames"] == 0
    assert job_c2["frames_dir_relpath"] != job_c1["frames_dir_relpath"]


class _BlockingFrameRunner(_ResumeRecordingRunner):
    """Pauses mid-frame with an active .part.png so concurrent start_render can be tested."""

    def __init__(self) -> None:
        super().__init__()
        self.in_flight = threading.Event()
        self.release = threading.Event()

    def render_frames(self, **kwargs: Any) -> tuple[int, int]:
        frames_dir: Path = kwargs["frames_dir"]
        frames_dir.mkdir(parents=True, exist_ok=True)
        (frames_dir / "frame_00001.part.png").write_bytes(b"\x89PNG\r\n\x1a\nin-flight")
        self.in_flight.set()
        self.release.wait(timeout=5.0)
        return super().render_frames(**kwargs)


def test_duplicate_start_render_returns_409_without_clobbering_inflight_frames_or_manifest(
    tmp_path: Path,
) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    runner = _BlockingFrameRunner()
    client = TestClient(create_app(store=store, render_runner=runner))
    pid = _create_project_with_audio(client, duration_sec=1.0, freq_hz=220.0)
    req = {"preset": "1080p30", "width": 320, "height": 180, "fps": 15, "resume": True}

    r1 = client.post(f"/api/projects/{pid}/render", json=req)
    assert r1.status_code == 202
    job1_id = r1.json()["render_state"]["job_id"]
    frames_dir = store.resolve_asset_path(pid, r1.json()["render_state"]["frames_dir_relpath"])
    assert runner.in_flight.wait(timeout=5.0)

    try:
        dup = client.post(f"/api/projects/{pid}/render", json=req)
        assert dup.status_code == 409
        assert (frames_dir / "frame_00001.part.png").is_file()
        manifest = json.loads((frames_dir / "render_manifest.json").read_text(encoding="utf-8"))
        assert manifest["job_id"] == job1_id
    finally:
        runner.release.set()
    assert _wait_terminal(client, pid)["render_state"]["status"] == "completed"
