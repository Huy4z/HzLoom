"""Seam tests for asset occupancy leases, legacy compatibility, and crash recovery (#39)."""

from __future__ import annotations

import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from test_asset_publishing import _png_bytes, _sample_features, _wav_bytes

from hzloom.api import create_app
from hzloom.escape_hatch_service import EscapeHatchRunner
from hzloom.llm_settings import FilesystemLlmSettingsStore
from hzloom.preview_service import PreviewRunner
from hzloom.project_models import ProjectAssets, SongProject
from hzloom.project_store import AssetInUseError, FilesystemProjectStore
from hzloom.render_service import FullRenderRunner
from hzloom.visual_components import VisualComponents

LEGACY_PROJECTS = Path(__file__).parent / "fixtures" / "legacy" / "cases"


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
        source = project_dir / "legacy-art" / name
        target = hud_dir / name
        if source.is_file():
            target.write_bytes(source.read_bytes())


class _FakeEscapeHatchRunner(EscapeHatchRunner):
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
        output_blend.write_bytes(b"REASSEMBLED-BLEND")


class _BlockingRenderRunner(FullRenderRunner):
    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        self.observed_audio: bytes | None = None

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
        assert self.release.wait(timeout=5.0)
        self.observed_audio = audio_path.read_bytes()
        frames_dir.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (16, 16), color=(0, 128, 255)).save(frames_dir / "frame_00001.png")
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
        output_mp4.write_bytes(b"FAKE-MP4")


class _BlockingPreviewRunner(PreviewRunner):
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
        Image.new("RGB", (width, height), color=(10, 20, 30)).save(output_png)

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
        output_mp4.write_bytes(b"FAKE-CLIP")


def test_store_blocks_in_place_overwrite_or_delete_of_leased_file_and_defers_cleanup(
    tmp_path: Path,
) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    store.create(SongProject(project_id="lease-proj", name="Lease Test"))
    audio_path = store.save_asset_bytes("lease-proj", "inputs/audio.wav", b"AUDIO-V1")

    with store.acquire_file_lease(
        "lease-proj", ["inputs/audio.wav"], holder="测试任务", block_replace=True
    ):
        assert store.is_file_leased("lease-proj", "inputs/audio.wav") is True
        assert store.blocking_lease_holder("lease-proj", ["inputs/audio.wav"]) == "测试任务"
        with pytest.raises(AssetInUseError):
            store.save_asset_bytes("lease-proj", "inputs/audio.wav", b"AUDIO-V2")
        with pytest.raises(AssetInUseError):
            store.remove_asset("lease-proj", "inputs/audio.wav")
        assert audio_path.read_bytes() == b"AUDIO-V1"
        store.defer_asset_cleanup("lease-proj", "inputs/audio.wav")
        assert audio_path.is_file()

    assert store.is_file_leased("lease-proj", "inputs/audio.wav") is False
    assert not audio_path.exists()


def test_store_loads_committed_versioned_audio_features_and_keeps_legacy_default(
    tmp_path: Path,
) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    store.create(SongProject(project_id="feat-ver", name="Feature Versions"))

    v1_rel = store.save_audio_features(
        "feat-ver",
        _sample_features(title="V1", bpm=118.0),
        relpath="audio_features_112233445566.json",
    )
    assert v1_rel == "audio_features_112233445566.json"
    store.update("feat-ver", lambda cur: cur.model_copy(update={"audio_features_relpath": v1_rel}))

    loaded = store.load_audio_features("feat-ver")
    assert loaded is not None and loaded.metadata.title == "V1" and loaded.bpm == 118.0


def test_store_reopen_recovers_uncommitted_residue_without_removing_committed_or_legacy_files(
    tmp_path: Path,
) -> None:
    root = tmp_path / "projects"
    shutil.copytree(LEGACY_PROJECTS, root)
    _seed_legacy_hud(root / "legacy-manual-scene")
    store = FilesystemProjectStore(root)

    committed_audio = "inputs/audio_112233445566.wav"
    committed_features = "audio_features_112233445566.json"
    store.create(
        SongProject(
            project_id="versioned-proj",
            name="Versioned",
            assets=ProjectAssets(audio_filename="v1.wav", audio_relpath=committed_audio),
            audio_features_relpath=committed_features,
        )
    )
    store.save_asset_bytes("versioned-proj", committed_audio, b"COMMITTED-WAV")
    store.save_audio_features(
        "versioned-proj", _sample_features(title="Committed"), relpath=committed_features
    )

    legacy_dir = root / "legacy-analyzed"
    (legacy_dir / ".project.json.crash.tmp").write_text("{broken", encoding="utf-8")
    (legacy_dir / "inputs" / ".audio_deadbeefcafe.wav.tmp").write_bytes(b"half")
    (legacy_dir / "inputs" / "audio_deadbeefcafe.wav").write_bytes(b"uncommitted")
    (legacy_dir / "audio_features_deadbeefcafe.json").write_text("{}", encoding="utf-8")

    ver_dir = root / "versioned-proj"
    (ver_dir / "inputs" / "cover_abcdef012345.png").write_bytes(b"uncommitted-cover")
    (ver_dir / "audio_features_abcdef012345.json").write_text("{}", encoding="utf-8")

    reopened = FilesystemProjectStore(root)
    assert not (legacy_dir / ".project.json.crash.tmp").exists()
    assert not (legacy_dir / "inputs" / ".audio_deadbeefcafe.wav.tmp").exists()
    assert not (legacy_dir / "inputs" / "audio_deadbeefcafe.wav").exists()
    assert not (legacy_dir / "audio_features_deadbeefcafe.json").exists()
    assert not (ver_dir / "inputs" / "cover_abcdef012345.png").exists()
    assert not (ver_dir / "audio_features_abcdef012345.json").exists()

    assert (legacy_dir / "inputs" / "audio.wav").is_file()
    assert (legacy_dir / "audio_features.json").is_file()
    assert (root / "legacy-manual-scene" / "scene.blend").is_file()
    assert (root / "legacy-manual-scene" / "legacy-art" / "cover_resolved.png").is_file()
    assert reopened.resolve_asset_path("versioned-proj", committed_audio).read_bytes() == (
        b"COMMITTED-WAV"
    )
    loaded = reopened.load_audio_features("versioned-proj")
    assert loaded is not None and loaded.metadata.title == "Committed"


def test_active_render_blocks_conflicting_asset_replacement_until_released(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    runner = _BlockingRenderRunner()
    client = TestClient(
        create_app(
            store=store,
            analyzer=lambda _p, **_k: _sample_features(title="V1"),
            render_runner=runner,
            llm_settings_store=FilesystemLlmSettingsStore(tmp_path / "cfg"),
        )
    )
    pid = client.post("/api/projects", json={"name": "Render Guard"}).json()["project_id"]
    audio_v1, cover_v1 = _wav_bytes(freq=440.0), _png_bytes((20, 40, 200))
    client.post(
        f"/api/projects/{pid}/assets",
        files={
            "audio": ("v1.wav", audio_v1, "audio/wav"),
            "cover": ("v1.png", cover_v1, "image/png"),
        },
    )

    assert client.post(f"/api/projects/{pid}/render", json={"preset": "1080p30"}).status_code == 202
    assert runner.started.wait(timeout=5.0)

    blocked = client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": ("v2.wav", _wav_bytes(freq=880.0), "audio/wav")},
        data={"auto_analyze": "false"},
    )
    assert blocked.status_code == 409
    assert client.post(f"/api/projects/{pid}/analyze").status_code == 409
    assert client.get(f"/api/projects/{pid}/files/audio").content == audio_v1

    runner.release.set()
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        state = client.get(f"/api/projects/{pid}/render").json()["render_state"]["status"]
        if state == "completed":
            break
        time.sleep(0.02)

    assert runner.observed_audio == audio_v1
    audio_v2 = _wav_bytes(freq=880.0)
    after = client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": ("v2.wav", audio_v2, "audio/wav")},
        data={"auto_analyze": "false"},
    )
    assert after.status_code == 200
    assert client.get(after.json()["asset_urls"]["audio"]).content == audio_v2


def test_active_preview_blocks_conflicting_asset_replacement_until_finished(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    runner = _BlockingPreviewRunner()
    client = TestClient(
        create_app(
            store=store,
            analyzer=lambda _p, **_k: _sample_features(title="Preview V1"),
            preview_runner=runner,
            llm_settings_store=FilesystemLlmSettingsStore(tmp_path / "cfg"),
        )
    )
    pid = client.post("/api/projects", json={"name": "Preview Guard"}).json()["project_id"]
    audio_v1 = _wav_bytes(freq=440.0)
    client.post(f"/api/projects/{pid}/assets", files={"audio": ("v1.wav", audio_v1, "audio/wav")})

    preview_status: list[int] = []
    thread = threading.Thread(
        target=lambda: preview_status.append(
            client.post(f"/api/projects/{pid}/preview/frame", json={}).status_code
        )
    )
    thread.start()
    assert runner.started.wait(timeout=5.0)

    blocked = client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": ("v2.wav", _wav_bytes(freq=880.0), "audio/wav")},
        data={"auto_analyze": "false"},
    )
    assert blocked.status_code == 409
    assert client.get(f"/api/projects/{pid}/files/audio").content == audio_v1

    runner.release.set()
    thread.join(timeout=5.0)
    assert preview_status == [200]
    assert (
        client.post(
            f"/api/projects/{pid}/assets",
            files={"audio": ("v2.wav", _wav_bytes(freq=880.0), "audio/wav")},
            data={"auto_analyze": "false"},
        ).status_code
        == 200
    )


def test_active_render_blocks_cover_only_upload_and_scene_blend_overwrite(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    shutil.copytree(LEGACY_PROJECTS, root)
    _seed_legacy_hud(root / "legacy-manual-scene")
    store = FilesystemProjectStore(root)
    runner = _BlockingRenderRunner()
    client = TestClient(
        create_app(
            store=store,
            analyzer=lambda _p, **_k: _sample_features(title="Manual"),
            render_runner=runner,
            escape_hatch_runner=_FakeEscapeHatchRunner(),
            llm_settings_store=FilesystemLlmSettingsStore(tmp_path / "cfg"),
        )
    )
    pid = "legacy-manual-scene"
    scene_path = root / pid / "scene.blend"
    original_scene = scene_path.read_bytes()

    assert client.post(f"/api/projects/{pid}/render", json={"preset": "1080p30"}).status_code == 202
    assert runner.started.wait(timeout=5.0)

    assert (
        client.post(
            f"/api/projects/{pid}/escape-hatch/reassemble",
            json={"confirm": True},
        ).status_code
        == 409
    )
    assert scene_path.read_bytes() == original_scene
    assert (
        client.post(
            f"/api/projects/{pid}/assets",
            files={"cover": ("new.png", _png_bytes((200, 10, 10)), "image/png")},
            data={"auto_analyze": "false"},
        ).status_code
        == 409
    )

    runner.release.set()
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        state = client.get(f"/api/projects/{pid}/render").json()["render_state"]["status"]
        if state == "completed":
            break
        time.sleep(0.02)

    assert (
        client.post(
            f"/api/projects/{pid}/escape-hatch/reassemble",
            json={"confirm": True},
        ).status_code
        == 200
    )
    assert scene_path.read_bytes() == b"REASSEMBLED-BLEND"


def test_subprocess_crash_mid_replacement_reopens_cleanly_on_legacy_project(
    tmp_path: Path,
) -> None:
    root = tmp_path / "projects"
    shutil.copytree(LEGACY_PROJECTS, root)
    expected_audio = (root / "legacy-analyzed" / "inputs" / "audio.wav").read_bytes()
    expected_cover = (root / "legacy-analyzed" / "inputs" / "cover.png").read_bytes()

    crash_script = (
        "import os, pathlib\n"
        "from hzloom.project_service import ProjectService, UploadedPayload\n"
        "from hzloom.project_store import FilesystemProjectStore\n"
        f"root = pathlib.Path({str(root)!r})\n"
        "store = FilesystemProjectStore(root)\n"
        "def _crash_analyzer(audio_path, **kw):\n"
        "    (root / 'legacy-analyzed' / '.project.json.killed.tmp').write_text('{half', 'utf-8')\n"
        "    os._exit(137)\n"
        "svc = ProjectService(store=store, analyzer=_crash_analyzer)\n"
        "svc.upload_assets(\n"
        "    'legacy-analyzed',\n"
        "    audio=UploadedPayload('next.wav', b'RIFF-CRASH'),\n"
        "    auto_analyze=True,\n"
        ")\n"
    )
    proc = subprocess.run([sys.executable, "-c", crash_script], check=False)
    assert proc.returncode == 137

    reopened = TestClient(
        create_app(
            store=FilesystemProjectStore(root),
            llm_settings_store=FilesystemLlmSettingsStore(tmp_path / "cfg"),
        )
    )
    proj = reopened.get("/api/projects/legacy-analyzed").json()
    assert proj["project_id"] == "legacy-analyzed"
    assert proj["assets"]["audio_relpath"] == "inputs/audio.wav"
    assert proj["audio_features_relpath"] == "audio_features.json"
    assert reopened.get(proj["asset_urls"]["audio"]).content == expected_audio
    assert reopened.get(proj["asset_urls"]["cover"]).content == expected_cover
    assert reopened.get("/api/projects/legacy-analyzed/audio-features").json()["num_frames"] == 30
    assert list((root / "legacy-analyzed").glob(".*.tmp")) == []
    assert list((root / "legacy-analyzed" / "inputs").glob("audio_*.wav")) == []
