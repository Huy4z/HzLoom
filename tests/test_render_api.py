"""FastAPI HTTP seam tests for full-track MP4 rendering, resume, cancel, and step reruns (#15)."""

from __future__ import annotations

import io
import math
import threading
import time
from collections.abc import Callable
from pathlib import Path

import numpy as np
import soundfile as sf
from fastapi.testclient import TestClient
from PIL import Image

from hzloom.api import create_app
from hzloom.project_models import RenderPresetId
from hzloom.project_store import FilesystemProjectStore
from hzloom.render_service import compute_render_fingerprint, is_valid_png_frame
from hzloom.visual_components import VisualComponents


def _synth_wav_bytes(duration_sec: float = 2.0, sr: int = 44100) -> bytes:
    n_samples = int(sr * duration_sec)
    t = np.arange(n_samples, dtype=np.float64) / sr
    sig = 0.2 * np.sin(2.0 * math.pi * 220.0 * t)
    stereo = np.stack([sig, sig], axis=-1).astype(np.float32)
    buf = io.BytesIO()
    sf.write(buf, stereo, sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


_PNG_BYTES_CACHE: dict[tuple[int, int], bytes] = {}


def _write_valid_png(path: Path, size: tuple[int, int] = (1920, 1080)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    cached = _PNG_BYTES_CACHE.get(size)
    if cached is None:
        buf = io.BytesIO()
        Image.new("RGB", size, color=(32, 128, 220)).save(buf, format="PNG", compress_level=1)
        cached = buf.getvalue()
        _PNG_BYTES_CACHE[size] = cached
    path.write_bytes(cached)


def _wait_until_terminal(client: TestClient, project_id: str, timeout_sec: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout_sec
    last: dict = {}
    while time.monotonic() < deadline:
        resp = client.get(f"/api/projects/{project_id}/render")
        assert resp.status_code == 200
        last = resp.json()
        if last["render_state"]["status"] in {"completed", "cancelled", "failed"}:
            return last
        time.sleep(0.02)
    raise AssertionError(f"Render job did not finish in time; last={last}")


class _FakeFullRenderRunner:
    """Deterministic test double for FullRenderRunner."""

    def __init__(self, *, block_event: threading.Event | None = None) -> None:
        self.render_calls: list[dict[str, object]] = []
        self.encode_calls: list[dict[str, object]] = []
        self.rendered_indices: list[int] = []
        self.started_event = threading.Event()
        self._block_event = block_event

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
        self.render_calls.append({"width": width, "height": height, "fps": fps, "resume": resume})
        frames_dir.mkdir(parents=True, exist_ok=True)
        total = max(1, int(round(duration_sec * fps)))
        skipped = 0
        completed = 0
        self.started_event.set()

        for idx in range(1, total + 1):
            if cancel_event.is_set():
                raise InterruptedError("Render cancelled by user")
            if self._block_event is not None:
                while not self._block_event.is_set():
                    if cancel_event.is_set():
                        raise InterruptedError("Render cancelled by user")
                    time.sleep(0.01)
            frame_path = frames_dir / f"frame_{idx:05d}.png"
            if resume and is_valid_png_frame(frame_path, expected_size=(width, height)):
                skipped += 1
                completed += 1
                on_progress(completed, total, skipped)
                continue
            _write_valid_png(frame_path, size=(width, height))
            self.rendered_indices.append(idx)
            completed += 1
            on_progress(completed, total, skipped)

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
        del frames_dir, audio_path
        if cancel_event.is_set():
            raise InterruptedError("Encode cancelled by user")
        self.encode_calls.append({"fps": fps, "duration_sec": duration_sec})
        output_mp4.parent.mkdir(parents=True, exist_ok=True)
        output_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42fake-mp4-data")


def _create_analyzed_project(client: TestClient, duration_sec: float = 2.0) -> str:
    created = client.post("/api/projects", json={"name": "Render Test Track"}).json()
    pid = created["project_id"]
    upload = client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": ("track.wav", _synth_wav_bytes(duration_sec=duration_sec), "audio/wav")},
        data={"auto_analyze": "true"},
    )
    assert upload.status_code == 200, upload.text
    return pid


def _optional_asset(store: FilesystemProjectStore, pid: str, relpath: str | None) -> Path | None:
    if not relpath:
        return None
    path = store.resolve_asset_path(pid, relpath)
    return path if path.is_file() else None


def _write_matching_legacy_fingerprint(
    store: FilesystemProjectStore,
    pid: str,
    frames_dir: Path,
    *,
    preset: RenderPresetId,
    width: int,
    height: int,
    fps: int,
) -> None:
    project = store.get(pid)
    assert project.assets.audio_relpath is not None
    token = compute_render_fingerprint(
        preset=preset,
        width=width,
        height=height,
        fps=fps,
        project=project,
        audio_path=store.resolve_asset_path(pid, project.assets.audio_relpath),
        cover_path=_optional_asset(store, pid, project.assets.cover_relpath),
        background_path=_optional_asset(store, pid, project.assets.effective_background_relpath),
        custom_scene_blend=None,
    )
    frames_dir.mkdir(parents=True, exist_ok=True)
    (frames_dir / ".render_fingerprint").write_text(token, encoding="utf-8")


def test_full_render_lifecycle_presets_and_output_serving(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    runner = _FakeFullRenderRunner()
    client = TestClient(create_app(store=store, render_runner=runner))
    pid = _create_analyzed_project(client, duration_sec=2.0)

    # Default preset: 1080p60
    start_resp = client.post(f"/api/projects/{pid}/render", json={})
    assert start_resp.status_code == 202
    final = _wait_until_terminal(client, pid)
    rs = final["render_state"]
    assert rs["status"] == "completed"
    assert rs["preset"] == "1080p60"
    assert rs["width"] == 1920
    assert rs["height"] == 1080
    assert rs["fps"] == 60
    assert rs["completed_frames"] == rs["total_frames"] == 120
    assert rs["progress_pct"] == 100.0
    assert rs["output_url"]
    assert final["steps"]["render"] == "completed"

    # Output MP4 is downloadable/playable via HTTP
    mp4_resp = client.get(rs["output_url"])
    assert mp4_resp.status_code == 200
    assert mp4_resp.headers["content-type"].startswith("video/mp4")
    assert b"ftypmp42" in mp4_resp.content

    # Project status updated to rendered
    proj = client.get(f"/api/projects/{pid}").json()
    assert proj["status"] == "rendered"
    assert proj["render_state"]["status"] == "completed"

    # Switch preset to 4k30
    start_4k = client.post(f"/api/projects/{pid}/render", json={"preset": "4k30"})
    assert start_4k.status_code == 202
    final_4k = _wait_until_terminal(client, pid)
    assert final_4k["render_state"]["status"] == "completed"
    assert final_4k["render_state"]["width"] == 3840
    assert final_4k["render_state"]["height"] == 2160
    assert final_4k["render_state"]["fps"] == 30


def test_full_render_resume_skips_completed_frames(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    runner = _FakeFullRenderRunner()
    client = TestClient(create_app(store=store, render_runner=runner))
    pid = _create_analyzed_project(client, duration_sec=2.0)

    # Pre-populate 5 valid PNG frames and 1 truncated/corrupt frame_00006.png
    frames_dir = store.resolve_asset_path(pid, "render/frames_1080p30")
    for idx in range(1, 6):
        _write_valid_png(frames_dir / f"frame_{idx:05d}.png")
    (frames_dir / "frame_00006.png").write_bytes(b"\x89PNG\r\n\x1a\ncorrupt-partial")
    _write_matching_legacy_fingerprint(
        store, pid, frames_dir, preset="1080p30", width=1920, height=1080, fps=30
    )

    start_resp = client.post(
        f"/api/projects/{pid}/render",
        json={"preset": "1080p30", "resume": True},
    )
    assert start_resp.status_code == 202
    final = _wait_until_terminal(client, pid)
    rs = final["render_state"]
    assert rs["status"] == "completed"
    assert rs["total_frames"] == 60
    assert rs["skipped_frames"] == 5
    assert rs["resumed"] is True
    # Frames 1..5 skipped; frame 6 (corrupt) and 7..60 rendered
    assert runner.rendered_indices == list(range(6, 61))


def test_full_render_cancel_stops_running_job(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    block_event = threading.Event()
    runner = _FakeFullRenderRunner(block_event=block_event)
    client = TestClient(create_app(store=store, render_runner=runner))
    pid = _create_analyzed_project(client, duration_sec=2.0)

    start_resp = client.post(f"/api/projects/{pid}/render", json={"preset": "1080p30"})
    assert start_resp.status_code == 202
    assert runner.started_event.wait(timeout=2.0)

    # Second concurrent start returns 409 Conflict
    dup_resp = client.post(f"/api/projects/{pid}/render", json={"preset": "1080p30"})
    assert dup_resp.status_code == 409

    # Cancel running job
    cancel_resp = client.post(f"/api/projects/{pid}/render/cancel")
    assert cancel_resp.status_code == 200

    final = _wait_until_terminal(client, pid)
    assert final["render_state"]["status"] == "cancelled"
    assert any(
        "取消" in log["message"] or "cancel" in log["message"].lower()
        for log in final["pipeline_logs"]
    )


def test_single_step_rerun_analyze_and_encode_only(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    runner = _FakeFullRenderRunner()
    client = TestClient(create_app(store=store, render_runner=runner))
    pid = _create_analyzed_project(client, duration_sec=2.0)

    # 1. Rerun analyze step
    rerun_analyze = client.post(f"/api/projects/{pid}/steps/analyze/rerun")
    assert rerun_analyze.status_code == 200
    body = rerun_analyze.json()
    assert body["step"] == "analyze"
    assert body["status"] == "completed"

    # 2. Pre-populate all 60 frames for 1080p30, then rerun encode step only
    frames_dir = store.resolve_asset_path(pid, "render/frames_1080p30")
    for idx in range(1, 61):
        _write_valid_png(frames_dir / f"frame_{idx:05d}.png")
    _write_matching_legacy_fingerprint(
        store, pid, frames_dir, preset="1080p30", width=1920, height=1080, fps=30
    )

    rerun_encode = client.post(
        f"/api/projects/{pid}/steps/encode/rerun",
        json={"preset": "1080p30"},
    )
    assert rerun_encode.status_code == 202
    final = _wait_until_terminal(client, pid)
    assert final["render_state"]["status"] == "completed"
    # Blender frame rendering was NOT called during encode-only rerun!
    assert len(runner.render_calls) == 0
    assert len(runner.encode_calls) == 1


def test_full_render_resume_invalidates_stale_frames_on_input_change(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    runner = _FakeFullRenderRunner()
    client = TestClient(create_app(store=store, render_runner=runner))
    pid = _create_analyzed_project(client, duration_sec=1.0)

    # 1. Initial render produces 30 frames
    resp1 = client.post(f"/api/projects/{pid}/render", json={"preset": "1080p30", "resume": True})
    assert resp1.status_code == 202
    final1 = _wait_until_terminal(client, pid)
    assert final1["render_state"]["status"] == "completed"
    assert final1["render_state"]["skipped_frames"] == 0
    assert len(runner.rendered_indices) == 30

    # 2. Re-render with identical inputs resumes and skips all 30 frames
    runner.rendered_indices.clear()
    resp2 = client.post(f"/api/projects/{pid}/render", json={"preset": "1080p30", "resume": True})
    assert resp2.status_code == 202
    final2 = _wait_until_terminal(client, pid)
    assert final2["render_state"]["status"] == "completed"
    assert final2["render_state"]["skipped_frames"] == 30
    assert final2["render_state"]["resumed"] is True
    assert runner.rendered_indices == []

    # 3. Changing visual_components invalidates stale PNG frames instead of reusing them
    proj = client.get(f"/api/projects/{pid}").json()
    vc = proj["visual_components"]
    vc["effects"]["bloom_intensity"] = 1.75
    patch_resp = client.patch(f"/api/projects/{pid}", json={"visual_components": vc})
    assert patch_resp.status_code == 200

    runner.rendered_indices.clear()
    resp3 = client.post(f"/api/projects/{pid}/render", json={"preset": "1080p30", "resume": True})
    assert resp3.status_code == 202
    final3 = _wait_until_terminal(client, pid)
    assert final3["render_state"]["status"] == "completed"
    assert final3["render_state"]["skipped_frames"] == 0
    assert final3["render_state"]["resumed"] is False
    assert len(runner.rendered_indices) == 30

    # 4. Switching to custom_scene_blend and modifying it invalidates stale PNG frames
    blend_path = store.resolve_asset_path(pid, "scene/scene.blend")
    blend_path.parent.mkdir(parents=True, exist_ok=True)
    blend_path.write_bytes(b"BLENDER-v500-initial")
    stored = store.get(pid)
    store.save(
        stored.model_copy(
            update={
                "escape_hatch": stored.escape_hatch.model_copy(
                    update={"scene_blend_relpath": "scene/scene.blend"}
                )
            }
        )
    )

    runner.rendered_indices.clear()
    resp4 = client.post(
        f"/api/projects/{pid}/render",
        json={"preset": "1080p30", "resume": True, "use_custom_scene": True},
    )
    assert resp4.status_code == 202
    final4 = _wait_until_terminal(client, pid)
    assert final4["render_state"]["status"] == "completed"
    assert final4["render_state"]["skipped_frames"] == 0
    assert len(runner.rendered_indices) == 30

    # Modify custom_scene_blend content -> must invalidate again
    blend_path.write_bytes(b"BLENDER-v500-user-edited-v2")
    runner.rendered_indices.clear()
    resp5 = client.post(
        f"/api/projects/{pid}/render",
        json={"preset": "1080p30", "resume": True, "use_custom_scene": True},
    )
    assert resp5.status_code == 202
    final5 = _wait_until_terminal(client, pid)
    assert final5["render_state"]["status"] == "completed"
    assert final5["render_state"]["skipped_frames"] == 0
    assert len(runner.rendered_indices) == 30
