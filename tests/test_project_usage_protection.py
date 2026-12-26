"""HTTP seam tests for active usage protection on project deletion (#40)."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image
from test_asset_publishing import _sample_features, _wav_bytes

from hzloom.api import create_app
from hzloom.escape_hatch_service import EscapeHatchRunner, TrackedBlenderLaunch
from hzloom.llm_settings import FilesystemLlmSettingsStore
from hzloom.models import AudioFeatures
from hzloom.preview_service import PreviewRunner
from hzloom.project_store import FilesystemProjectStore
from hzloom.render_service import FullRenderRunner
from hzloom.visual_components import VisualComponents


class _GateRenderRunner(FullRenderRunner):
    def __init__(self, *, hold_on_cancel: bool = False) -> None:
        self.frame_started = threading.Event()
        self.frame_release = threading.Event()
        self.encode_started = threading.Event()
        self.encode_release = threading.Event()
        self.cancel_release = threading.Event()
        self._hold_on_cancel = hold_on_cancel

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
        self.frame_started.set()
        if self._hold_on_cancel:
            while not cancel_event.is_set():
                time.sleep(0.01)
            assert self.cancel_release.wait(timeout=5.0)
            raise InterruptedError("Cancelled after delayed process exit")
        assert self.frame_release.wait(timeout=5.0)
        if cancel_event.is_set():
            raise InterruptedError("Cancelled")
        frames_dir.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (16, 16), color=(0, 120, 255)).save(frames_dir / "frame_00001.png")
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
        self.encode_started.set()
        assert self.encode_release.wait(timeout=5.0)
        output_mp4.parent.mkdir(parents=True, exist_ok=True)
        output_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42FAKE-MP4")


class _GateEscapeHatchRunner(EscapeHatchRunner):
    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()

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
        self.started.set()
        assert self.release.wait(timeout=5.0)
        output_blend.write_bytes(b"FAKE-BLEND-SCENE")


class _TrackedFakeLauncher:
    def __init__(self) -> None:
        self.alive = True

    def open_blend(self, blend_path: Path) -> str:
        return f"Opened {blend_path.name}"

    def launch_session(self, blend_path: Path) -> TrackedBlenderLaunch:
        return TrackedBlenderLaunch(
            message=f"已在本地 Blender 中打开 {blend_path.name}",
            is_alive=lambda: self.alive,
        )


class _GatePreviewRunner(PreviewRunner):
    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()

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
        self.started.set()
        assert self.release.wait(timeout=5.0)
        output_png.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (width, height), color=(15, 25, 40)).save(output_png)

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
        output_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42CLIP")


def _setup_analyzed_project(client: TestClient, name: str = "Protected Track") -> str:
    pid = str(client.post("/api/projects", json={"name": name}).json()["project_id"])
    resp = client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": ("song.wav", _wav_bytes(), "audio/wav")},
    )
    assert resp.status_code == 200
    return pid


def _wait_render_terminal(client: TestClient, pid: str) -> str:
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        status = str(client.get(f"/api/projects/{pid}/render").json()["render_state"]["status"])
        if status in {"completed", "cancelled", "failed"}:
            return status
        time.sleep(0.02)
    raise AssertionError("Render did not terminate")


def test_delete_blocked_during_render_encoding_and_canceling_until_real_exit(
    tmp_path: Path,
) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    runner = _GateRenderRunner(hold_on_cancel=True)
    client = TestClient(
        create_app(
            store=store,
            analyzer=lambda _p, **_k: _sample_features(title="Cancel Guard"),
            render_runner=runner,
            llm_settings_store=FilesystemLlmSettingsStore(tmp_path / "cfg"),
        )
    )
    pid = _setup_analyzed_project(client)

    assert client.post(f"/api/projects/{pid}/render", json={"preset": "1080p30"}).status_code == 202
    assert runner.frame_started.wait(timeout=5.0)

    # Blocked while rendering frames
    busy_resp = client.delete(f"/api/projects/{pid}")
    assert busy_resp.status_code == 409
    assert busy_resp.json()["code"] == "project_in_use"
    assert "渲染" in busy_resp.json()["detail"]

    # Cancel requested, but runner still hasn't exited -> MUST stay 409 with canceling reason
    assert client.post(f"/api/projects/{pid}/render/cancel").status_code == 200
    canceling_resp = client.delete(f"/api/projects/{pid}")
    assert canceling_resp.status_code == 409
    assert "取消" in canceling_resp.json()["detail"]

    # Release runner so cancel truly exits and writes final status
    runner.cancel_release.set()
    assert _wait_render_terminal(client, pid) == "cancelled"
    assert client.delete(f"/api/projects/{pid}").status_code == 204
    assert client.get(f"/api/projects/{pid}").status_code == 404


def test_delete_blocked_during_encoding_stage(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    runner = _GateRenderRunner(hold_on_cancel=False)
    client = TestClient(
        create_app(
            store=store,
            analyzer=lambda _p, **_k: _sample_features(title="Encode Guard"),
            render_runner=runner,
            llm_settings_store=FilesystemLlmSettingsStore(tmp_path / "cfg"),
        )
    )
    pid = _setup_analyzed_project(client)

    assert client.post(f"/api/projects/{pid}/render", json={"preset": "1080p30"}).status_code == 202
    assert runner.frame_started.wait(timeout=5.0)
    runner.frame_release.set()
    assert runner.encode_started.wait(timeout=5.0)

    resp = client.delete(f"/api/projects/{pid}")
    assert resp.status_code == 409
    assert resp.json()["code"] == "project_in_use"

    runner.encode_release.set()
    assert _wait_render_terminal(client, pid) == "completed"
    assert client.delete(f"/api/projects/{pid}").status_code == 204


def test_delete_blocked_during_scene_assembly_and_tracked_blender_session(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    eh_runner = _GateEscapeHatchRunner()
    launcher = _TrackedFakeLauncher()
    client = TestClient(
        create_app(
            store=store,
            analyzer=lambda _p, **_k: _sample_features(title="Escape Guard"),
            escape_hatch_runner=eh_runner,
            blender_launcher=launcher,
            llm_settings_store=FilesystemLlmSettingsStore(tmp_path / "cfg"),
        )
    )
    pid = _setup_analyzed_project(client)

    export_codes: list[int] = []
    t = threading.Thread(
        target=lambda: export_codes.append(
            client.post(f"/api/projects/{pid}/escape-hatch/export").status_code
        )
    )
    t.start()
    assert eh_runner.started.wait(timeout=5.0)

    blocked = client.delete(f"/api/projects/{pid}")
    assert blocked.status_code == 409
    assert "装配" in blocked.json()["detail"]

    eh_runner.release.set()
    t.join(timeout=5.0)
    assert export_codes == [200]

    # Opening tracked Blender session blocks deletion until Blender exits
    assert client.post(f"/api/projects/{pid}/escape-hatch/open").status_code == 200
    session_blocked = client.delete(f"/api/projects/{pid}")
    assert session_blocked.status_code == 409
    assert "Blender" in session_blocked.json()["detail"]

    launcher.alive = False
    assert client.delete(f"/api/projects/{pid}").status_code == 204


def test_delete_blocked_during_preview_and_draft_upload_analysis(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    preview_runner = _GatePreviewRunner()
    analyze_started = threading.Event()
    analyze_release = threading.Event()

    def _gated_analyzer(_path: Path, **_kw: object) -> AudioFeatures:
        analyze_started.set()
        assert analyze_release.wait(timeout=5.0)
        return _sample_features(title="Gated Analysis")

    client = TestClient(
        create_app(
            store=store,
            analyzer=_gated_analyzer,
            preview_runner=preview_runner,
            llm_settings_store=FilesystemLlmSettingsStore(tmp_path / "cfg"),
        )
    )
    pid = str(client.post("/api/projects", json={"name": "Draft Upload"}).json()["project_id"])

    upload_codes: list[int] = []
    t_up = threading.Thread(
        target=lambda: upload_codes.append(
            client.post(
                f"/api/projects/{pid}/assets",
                files={"audio": ("draft.wav", _wav_bytes(), "audio/wav")},
            ).status_code
        )
    )
    t_up.start()
    assert analyze_started.wait(timeout=5.0)

    up_blocked = client.delete(f"/api/projects/{pid}")
    assert up_blocked.status_code == 409
    assert up_blocked.json()["code"] == "project_in_use"

    analyze_release.set()
    t_up.join(timeout=5.0)
    assert upload_codes == [200]

    prev_codes: list[int] = []
    t_prev = threading.Thread(
        target=lambda: prev_codes.append(
            client.post(f"/api/projects/{pid}/preview/frame", json={}).status_code
        )
    )
    t_prev.start()
    assert preview_runner.started.wait(timeout=5.0)

    prev_blocked = client.delete(f"/api/projects/{pid}")
    assert prev_blocked.status_code == 409
    assert "预览" in prev_blocked.json()["detail"]

    preview_runner.release.set()
    t_prev.join(timeout=5.0)
    assert prev_codes == [200]
    assert client.delete(f"/api/projects/{pid}").status_code == 204


def test_stale_running_render_record_after_restart_does_not_permanently_block_delete(
    tmp_path: Path,
) -> None:
    root = tmp_path / "projects"
    store = FilesystemProjectStore(root)
    client = TestClient(
        create_app(
            store=store,
            analyzer=lambda _p, **_k: _sample_features(title="Crashed Render"),
            llm_settings_store=FilesystemLlmSettingsStore(tmp_path / "cfg"),
        )
    )
    pid = _setup_analyzed_project(client)
    store.update(
        pid,
        lambda cur: cur.model_copy(
            update={
                "render_state": cur.render_state.model_copy(update={"status": "rendering_frames"})
            }
        ),
    )

    reopened_client = TestClient(
        create_app(
            store=FilesystemProjectStore(root),
            llm_settings_store=FilesystemLlmSettingsStore(tmp_path / "cfg"),
        )
    )
    assert reopened_client.delete(f"/api/projects/{pid}").status_code == 204
    assert reopened_client.get(f"/api/projects/{pid}").status_code == 404


def _run_http_delete_vs_render_once(
    store: FilesystemProjectStore, tmp_path: Path, idx: int
) -> None:
    runner = _GateRenderRunner(hold_on_cancel=False)
    client = TestClient(
        create_app(
            store=store,
            analyzer=lambda _p, **_k: _sample_features(title=f"Race {idx}"),
            render_runner=runner,
            llm_settings_store=FilesystemLlmSettingsStore(tmp_path / "cfg"),
        )
    )
    pid = _setup_analyzed_project(client, name=f"Race {idx}")
    barrier = threading.Barrier(2)
    statuses: dict[str, int] = {}

    def _delete() -> None:
        barrier.wait()
        statuses["delete"] = client.delete(f"/api/projects/{pid}").status_code

    def _render() -> None:
        barrier.wait()
        statuses["render"] = client.post(
            f"/api/projects/{pid}/render", json={"preset": "1080p30"}
        ).status_code

    t1 = threading.Thread(target=_delete)
    t2 = threading.Thread(target=_render)
    t1.start()
    t2.start()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)
    if statuses["render"] == 202:
        assert statuses["delete"] == 409
        runner.frame_release.set()
        runner.encode_release.set()
        assert _wait_render_terminal(client, pid) == "completed"
    else:
        assert statuses["delete"] == 204
        assert statuses["render"] in {404, 409}


def test_http_delete_vs_render_start_race_allows_only_one_winner(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    for idx in range(6):
        _run_http_delete_vs_render_once(store, tmp_path, idx)
