"""Seam tests for public media hardening, published records, and leased streaming (#40)."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import Callable, MutableMapping
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient
from PIL import Image
from test_asset_publishing import _png_bytes, _sample_features, _wav_bytes

from hzloom.api import create_app
from hzloom.llm_settings import FilesystemLlmSettingsStore
from hzloom.preview_service import PreviewRunner
from hzloom.project_store import FilesystemProjectStore
from hzloom.render_service import FullRenderRunner
from hzloom.visual_components import VisualComponents

_VALID_PNG_HEADER = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)
_VALID_MP4_HEADER = b"\x00\x00\x00\x18ftypmp42" + b"0" * 128


class _SimplePreviewRunner(PreviewRunner):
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
        output_png.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (32, 18), color=(40, 80, 160)).save(output_png, format="PNG")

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
        output_mp4.parent.mkdir(parents=True, exist_ok=True)
        output_mp4.write_bytes(_VALID_MP4_HEADER)


class _SimpleRenderRunner(FullRenderRunner):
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
        frames_dir.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (32, 18), color=(10, 200, 120)).save(frames_dir / "frame_00001.png")
        on_progress(1, 1, 0)
        return 1, 0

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
        output_mp4.write_bytes(_VALID_MP4_HEADER)


def _create_ready_project(client: TestClient, name: str = "Media Track") -> str:
    pid = str(client.post("/api/projects", json={"name": name}).json()["project_id"])
    resp = client.post(
        f"/api/projects/{pid}/assets",
        files={
            "audio": ("track.wav", _wav_bytes(duration_sec=1.0), "audio/wav"),
            "cover": ("cover.png", _png_bytes((20, 40, 80)), "image/png"),
        },
    )
    assert resp.status_code == 200
    return pid


def _wait_render_done(client: TestClient, pid: str) -> dict[str, Any]:
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        body = client.get(f"/api/projects/{pid}/render").json()
        if body["render_state"]["status"] in {"completed", "failed", "cancelled"}:
            return body
        time.sleep(0.02)
    raise AssertionError("Render timed out")


def _plant_forbidden_media_files(proj_a: Path, proj_b: Path, secret_file: Path) -> None:
    (proj_a / "previews" / "frame_0123456789abcdef.png").write_bytes(_VALID_PNG_HEADER)
    (proj_a / "previews" / ".tmp_half_frame_0123456789abcdef.png").write_bytes(b"half")
    (proj_a / "previews" / "blender.log").write_text("raw log", encoding="utf-8")
    (proj_a / "previews" / "project.json").write_text("{}", encoding="utf-8")
    (proj_a / "previews" / "frame_aaaaaaaaaaaaaaaa.png").symlink_to(proj_a / "project.json")
    (proj_a / "previews" / "frame_bbbbbbbbbbbbbbbb.png").symlink_to(secret_file)
    other_input = next((proj_b / "inputs").iterdir())
    (proj_a / "previews" / "frame_cccccccccccccccc.png").symlink_to(other_input)
    (proj_a / "output" / "final_4k60.mp4").write_bytes(_VALID_MP4_HEADER)
    (proj_a / "output" / ".tmp_job_final_1080p60.mp4").write_bytes(b"half-mp4")
    (proj_a / "output" / "ffmpeg.log").write_text("ffmpeg raw", encoding="utf-8")
    (proj_a / "output" / "final_2k60.mp4").symlink_to(secret_file)


def _http_get_scope(path: str) -> dict[str, Any]:
    return {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }


def test_public_media_blocks_unpublished_internal_logs_tmp_secrets_and_symlinks(
    tmp_path: Path,
) -> None:
    root, cfg_dir = tmp_path / "projects", tmp_path / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    secret_file = cfg_dir / ".llm_secret"
    secret_file.write_text("sk-top-secret-key", encoding="utf-8")

    client = TestClient(
        create_app(
            store=FilesystemProjectStore(root),
            analyzer=lambda _p, **_k: _sample_features(title="Media Guard"),
            preview_runner=_SimplePreviewRunner(),
            render_runner=_SimpleRenderRunner(),
            llm_settings_store=FilesystemLlmSettingsStore(cfg_dir),
        )
    )
    pid_a = _create_ready_project(client, "Project A")
    pid_b = _create_ready_project(client, "Project B")

    frame = client.post(f"/api/projects/{pid_a}/preview/frame", json={}).json()
    assert client.get(frame["url"]).status_code == 200
    assert (
        client.post(f"/api/projects/{pid_a}/render", json={"preset": "1080p30"}).status_code == 202
    )
    done = _wait_render_done(client, pid_a)
    assert client.get(done["render_state"]["output_url"]).status_code == 200

    _plant_forbidden_media_files(root / pid_a, root / pid_b, secret_file)
    forbidden_urls = [
        f"/api/projects/{pid_a}/previews/frame_0123456789abcdef.png",
        f"/api/projects/{pid_a}/previews/.tmp_half_frame_0123456789abcdef.png",
        f"/api/projects/{pid_a}/previews/blender.log",
        f"/api/projects/{pid_a}/previews/project.json",
        f"/api/projects/{pid_a}/previews/frame_aaaaaaaaaaaaaaaa.png",
        f"/api/projects/{pid_a}/previews/frame_bbbbbbbbbbbbbbbb.png",
        f"/api/projects/{pid_a}/previews/frame_cccccccccccccccc.png",
        f"/api/projects/{pid_a}/previews/frame_00001.png",
        f"/api/projects/{pid_a}/output/final_4k60.mp4",
        f"/api/projects/{pid_a}/output/.tmp_job_final_1080p60.mp4",
        f"/api/projects/{pid_a}/output/ffmpeg.log",
        f"/api/projects/{pid_a}/output/final_2k60.mp4",
        f"/api/projects/{pid_a}/files/project.json",
        f"/api/projects/{pid_a}/files/notes.md",
        f"/api/projects/{pid_b}/previews/{frame['filename']}",
        f"/api/projects/{pid_b}/output/final_1080p30.mp4",
    ]
    for url in forbidden_urls:
        resp = client.get(url)
        assert resp.status_code in {404, 422}, (url, resp.status_code, resp.text)


def test_legacy_project_valid_previews_and_output_are_adopted_while_logs_stay_blocked(
    tmp_path: Path,
) -> None:
    root = tmp_path / "projects"
    pdir = root / "legacy-media-proj"
    (pdir / "previews").mkdir(parents=True)
    (pdir / "output").mkdir(parents=True)
    (pdir / "inputs").mkdir(parents=True)
    (pdir / "inputs" / "audio.wav").write_bytes(_wav_bytes(duration_sec=1.0))
    (pdir / "previews" / "frame_abcdef0123456789.png").write_bytes(_VALID_PNG_HEADER)
    (pdir / "previews" / "internal.log").write_text("secret log", encoding="utf-8")
    (pdir / "output" / "final_1080p30.mp4").write_bytes(_VALID_MP4_HEADER)
    (pdir / "project.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "project_id": "legacy-media-proj",
                "version": 1,
                "name": "Legacy Media",
                "status": "rendered",
                "assets": {"audio_filename": "audio.wav", "audio_relpath": "inputs/audio.wav"},
                "render_state": {
                    "status": "completed",
                    "preset": "1080p30",
                    "output_relpath": "output/final_1080p30.mp4",
                    "output_url": "/api/projects/legacy-media-proj/output/final_1080p30.mp4",
                },
            }
        ),
        encoding="utf-8",
    )

    store = FilesystemProjectStore(root)
    client = TestClient(
        create_app(
            store=store,
            llm_settings_store=FilesystemLlmSettingsStore(tmp_path / "cfg"),
        )
    )
    assert (
        client.get(
            "/api/projects/legacy-media-proj/previews/frame_abcdef0123456789.png"
        ).status_code
        == 200
    )
    assert client.get("/api/projects/legacy-media-proj/output/final_1080p30.mp4").status_code == 200
    assert client.get("/api/projects/legacy-media-proj/previews/internal.log").status_code == 404


def test_in_flight_media_streaming_holds_lease_and_blocks_delete_until_stream_ends(
    tmp_path: Path,
) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    app = create_app(
        store=store,
        analyzer=lambda _p, **_k: _sample_features(title="Stream Lease"),
        llm_settings_store=FilesystemLlmSettingsStore(tmp_path / "cfg"),
    )
    client = TestClient(app)
    pid = _create_ready_project(client, "Stream Guard")
    audio_rel = store.get(pid).assets.audio_relpath
    assert audio_rel is not None

    mid_status: list[int] = []
    mid_detail: list[str] = []
    mid_leased: list[bool] = []

    async def _run_streaming_probe() -> None:
        checked = False
        disconnect_gate = asyncio.Event()

        async def _receive() -> MutableMapping[str, Any]:
            await disconnect_gate.wait()
            return {"type": "http.disconnect"}

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as async_client:

            async def _send(message: MutableMapping[str, Any]) -> None:
                nonlocal checked
                if message["type"] == "http.response.body" and not checked:
                    checked = True
                    mid_leased.append(store.is_file_leased(pid, audio_rel))
                    resp = await async_client.delete(f"/api/projects/{pid}")
                    mid_status.append(resp.status_code)
                    mid_detail.append(resp.json().get("detail", ""))

            await app(_http_get_scope(f"/api/projects/{pid}/files/audio"), _receive, _send)

    asyncio.run(_run_streaming_probe())

    assert mid_leased == [True]
    assert mid_status == [409]
    assert "媒体文件发送" in mid_detail[0]
    assert store.is_file_leased(pid, audio_rel) is False
    assert client.delete(f"/api/projects/{pid}").status_code == 204
