"""HTTP seam tests for 7-day preview cleanup and resumable frame cache policy (#40)."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from PIL import Image
from test_asset_publishing import _png_bytes, _sample_features, _wav_bytes

from hzloom.api import create_app
from hzloom.llm_settings import FilesystemLlmSettingsStore
from hzloom.preview_service import PreviewRunner
from hzloom.project_store import FilesystemProjectStore
from hzloom.render_service import FullRenderRunner
from hzloom.visual_components import VisualComponents


class _FakeClock:
    def __init__(self, start: datetime) -> None:
        self.current = start

    def now(self) -> datetime:
        return self.current

    def advance(self, *, days: int = 0, hours: int = 0) -> None:
        self.current = self.current + timedelta(days=days, hours=hours)


class _PreviewRunnerStub(PreviewRunner):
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
        del cancel_event, stall_timeout_sec, on_process_started
        output_png.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (32, 18), color=(30, 90, 180)).save(output_png, format="PNG")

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
        del cancel_event, stall_timeout_sec, on_process_started
        output_mp4.parent.mkdir(parents=True, exist_ok=True)
        output_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42CLIP")


class _RenderRunnerStub(FullRenderRunner):
    def __init__(self, *, block: bool = False) -> None:
        self.block = block
        self.started = threading.Event()
        self.release = threading.Event()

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
        self.started.set()
        if self.block:
            assert self.release.wait(timeout=5.0)
        frames_dir.mkdir(parents=True, exist_ok=True)
        total = max(1, int(round(duration_sec * fps)))
        for idx in range(1, total + 1):
            Image.new("RGB", (32, 18), color=(20, 180, 90)).save(
                frames_dir / f"frame_{idx:05d}.png", format="PNG"
            )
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
        output_mp4.parent.mkdir(parents=True, exist_ok=True)
        output_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42FINAL")


def _wait_render_done(client: TestClient, pid: str) -> dict[str, Any]:
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        body = client.get(f"/api/projects/{pid}/render").json()
        if body["render_state"]["status"] in {"completed", "failed", "cancelled"}:
            return body
        time.sleep(0.02)
    raise AssertionError("Render timed out")


def test_preview_retention_keeps_current_and_fresh_previews_and_cleans_7_day_unused(
    tmp_path: Path,
) -> None:
    clock = _FakeClock(datetime.now(UTC))
    store = FilesystemProjectStore(tmp_path / "projects")
    client = TestClient(
        create_app(
            store=store,
            analyzer=lambda _p, **_k: _sample_features(title="Retention Track"),
            preview_runner=_PreviewRunnerStub(),
            llm_settings_store=FilesystemLlmSettingsStore(tmp_path / "cfg"),
            now_fn=clock.now,
        )
    )
    pid = str(client.post("/api/projects", json={"name": "Retention"}).json()["project_id"])
    assert (
        client.post(
            f"/api/projects/{pid}/assets",
            files={"audio": ("song.wav", _wav_bytes(), "audio/wav")},
        ).status_code
        == 200
    )

    # Day 0: generate old preview #1 (will become unused) and leased preview #2
    p1 = client.post(f"/api/projects/{pid}/preview/frame", json={"frame_time_sec": 0.2}).json()
    p2 = client.post(f"/api/projects/{pid}/preview/frame", json={"frame_time_sec": 0.4}).json()

    # Day 5: generate preview #3 (fresh unused after 2 more days)
    clock.advance(days=5)
    p3 = client.post(f"/api/projects/{pid}/preview/frame", json={"frame_time_sec": 0.6}).json()

    # Day 8: p1 and p2 are 8 days old (>7d), p3 is 3 days old (<7d), p3 is current frame preview
    clock.advance(days=3)
    with store.acquire_file_lease(pid, [f"previews/{p2['filename']}"], holder="媒体文件发送"):
        # Trigger default cleanup while p2 is leased
        cleanup = client.post(f"/api/projects/{pid}/cache/cleanup", json={})
        assert cleanup.status_code == 200
        body = cleanup.json()
        assert p1["filename"] in body["removed_previews"]
        assert p2["filename"] not in body["removed_previews"]
        assert p3["filename"] in body["kept_current_previews"]

    assert client.get(p1["url"]).status_code == 404
    assert client.get(p2["url"]).status_code == 200
    assert client.get(p3["url"]).status_code == 200

    # Day 18: current preview p3 stays protected while now-unleased p2 cleans up
    clock.advance(days=10)
    cleanup2 = client.post(f"/api/projects/{pid}/cache/cleanup", json={}).json()
    assert p2["filename"] in cleanup2["removed_previews"]
    assert p3["filename"] in cleanup2["kept_current_previews"]
    assert client.get(p2["url"]).status_code == 404
    assert client.get(p3["url"]).status_code == 200

    # Generating a new current preview p4 automatically cleans now-unused >7d preview p3
    p4 = client.post(f"/api/projects/{pid}/preview/frame", json={"frame_time_sec": 0.8}).json()
    assert client.get(p3["url"]).status_code == 404
    assert client.get(p4["url"]).status_code == 200


def _setup_full_project_with_scene_and_render(
    tmp_path: Path,
) -> tuple[TestClient, str, Path, bytes, bytes, dict[str, Any], str]:
    root = tmp_path / "projects"
    store = FilesystemProjectStore(root)
    client = TestClient(
        create_app(
            store=store,
            analyzer=lambda _p, **_k: _sample_features(title="Cache Policy"),
            preview_runner=_PreviewRunnerStub(),
            render_runner=_RenderRunnerStub(),
            llm_settings_store=FilesystemLlmSettingsStore(tmp_path / "cfg"),
        )
    )
    pid = str(client.post("/api/projects", json={"name": "Cache Safe"}).json()["project_id"])
    audio_bytes, cover_bytes = _wav_bytes(duration_sec=1.0), _png_bytes((90, 40, 200))
    up = client.post(
        f"/api/projects/{pid}/assets",
        files={
            "audio": ("track.wav", audio_bytes, "audio/wav"),
            "cover": ("cover.png", cover_bytes, "image/png"),
        },
    ).json()
    assert (
        client.put(f"/api/projects/{pid}/notes", json={"content": "保留我的宣发笔记"}).status_code
        == 200
    )
    preview = client.post(f"/api/projects/{pid}/preview/frame", json={}).json()
    scene_path = root / pid / "scene.blend"
    scene_path.write_bytes(b"HAND-EDITED-SCENE-V5")
    _seed_required_hud(root / pid)
    eh_patch = {
        "scene_blend_relpath": "scene.blend",
        "exported_sha256": "different-original-sha",
        "is_custom_edited": True,
        "use_custom_scene_for_render": True,
    }
    store.update(
        pid,
        lambda cur: cur.model_copy(
            update={"escape_hatch": cur.escape_hatch.model_copy(update=eh_patch)}
        ),
    )
    assert (
        client.post(
            f"/api/projects/{pid}/render",
            json={"preset": "1080p30", "width": 320, "height": 180, "fps": 15},
        ).status_code
        == 202
    )
    output_url = str(_wait_render_done(client, pid)["render_state"]["output_url"])
    return (
        client,
        pid,
        scene_path,
        audio_bytes,
        cover_bytes,
        {"up": up, "preview": preview},
        output_url,
    )


def _seed_required_hud(project_dir: Path) -> None:
    hud_dir = project_dir / "escape_hatch" / "hud"
    hud_dir.mkdir(parents=True, exist_ok=True)
    for name in (
        "hud_backplate.png",
        "hud_foreground.png",
        "cover_resolved.png",
        "background_resolved.png",
        "timecode_0000.png",
    ):
        (hud_dir / name).write_bytes(_png_bytes((40, 60, 80)))


def test_resumable_frames_kept_by_default_and_explicit_cleanup_warns_and_preserves_artifacts(
    tmp_path: Path,
) -> None:
    client, pid, scene_path, audio_bytes, cover_bytes, refs, output_url = (
        _setup_full_project_with_scene_and_render(tmp_path)
    )
    summary = client.get(f"/api/projects/{pid}/cache").json()
    assert summary["has_resumable_frames"] is True
    assert summary["resumable_frame_count"] > 0
    assert "重新渲染" in summary["clear_frames_warning"]

    default_clean = client.post(f"/api/projects/{pid}/cache/cleanup", json={}).json()
    assert default_clean["removed_frame_count"] == 0
    assert client.get(f"/api/projects/{pid}/cache").json()["resumable_frame_count"] > 0

    unconfirmed = client.post(
        f"/api/projects/{pid}/cache/cleanup",
        json={"clear_resumable_frames": True, "confirm_lose_resume": False},
    )
    assert unconfirmed.status_code == 400
    assert "重新渲染" in unconfirmed.json()["detail"]

    stage = next(scene_path.parent.glob("render/frames_*/frame_*.png")).with_suffix(".part.tga")
    stage.touch()
    confirmed = client.post(
        f"/api/projects/{pid}/cache/cleanup",
        json={"clear_resumable_frames": True, "confirm_lose_resume": True},
    )
    assert confirmed.status_code == 200
    assert not stage.exists()
    cbody = confirmed.json()
    assert cbody["removed_frame_count"] > 0 and cbody["requires_rerender"] is True
    assert "重新渲染" in (cbody["warning"] or "")

    assert client.get(refs["up"]["asset_urls"]["audio"]).content == audio_bytes
    assert client.get(refs["up"]["asset_urls"]["cover"]).content == cover_bytes
    assert client.get(f"/api/projects/{pid}/notes").json()["content"] == "保留我的宣发笔记"
    assert scene_path.read_bytes() == b"HAND-EDITED-SCENE-V5"
    assert client.get(f"/api/projects/{pid}/escape-hatch").json()["is_custom_edited"] is True
    assert client.get(output_url).status_code == 200
    assert client.get(refs["preview"]["url"]).status_code == 200
    reencode = client.post(
        f"/api/projects/{pid}/steps/encode/rerun",
        json={"preset": "1080p30", "width": 320, "height": 180, "fps": 15},
    )
    assert reencode.status_code == 400


def test_cache_cleanup_blocked_while_render_is_active(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    runner = _RenderRunnerStub(block=True)
    client = TestClient(
        create_app(
            store=store,
            analyzer=lambda _p, **_k: _sample_features(title="Busy Cache"),
            render_runner=runner,
            llm_settings_store=FilesystemLlmSettingsStore(tmp_path / "cfg"),
        )
    )
    pid = str(client.post("/api/projects", json={"name": "Busy Cache"}).json()["project_id"])
    client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": ("track.wav", _wav_bytes(duration_sec=1.0), "audio/wav")},
    )
    assert client.post(f"/api/projects/{pid}/render", json={"preset": "1080p30"}).status_code == 202
    assert runner.started.wait(timeout=5.0)

    blocked = client.post(
        f"/api/projects/{pid}/cache/cleanup",
        json={"clear_resumable_frames": True, "confirm_lose_resume": True},
    )
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "project_in_use"

    runner.release.set()
    _wait_render_done(client, pid)
