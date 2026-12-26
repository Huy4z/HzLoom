"""Guarded occupancy acquisition, delete atomicity, recovery rules, and cache races."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_asset_publishing import _png_bytes, _sample_features, _wav_bytes

from hzloom import project_store as project_store_module
from hzloom.api import create_app
from hzloom.llm_settings import FilesystemLlmSettingsStore
from hzloom.project_errors import ProjectInUseError, ProjectNotFoundError
from hzloom.project_models import SongProject
from hzloom.project_store import FilesystemProjectStore


def _make_store(tmp_path: Path) -> FilesystemProjectStore:
    return FilesystemProjectStore(tmp_path / "projects")


def _make_client(store: FilesystemProjectStore, tmp_path: Path) -> TestClient:
    return TestClient(
        create_app(
            store=store,
            analyzer=lambda _p, **_k: _sample_features(title="Guard Test"),
            llm_settings_store=FilesystemLlmSettingsStore(tmp_path / "cfg"),
        )
    )


def _create_analyzed(client: TestClient, name: str = "Guard") -> tuple[str, bytes]:
    pid = str(client.post("/api/projects", json={"name": name}).json()["project_id"])
    audio = _wav_bytes()
    resp = client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": ("audio.wav", audio, "audio/wav")},
        data={"auto_analyze": "true"},
    )
    assert resp.status_code == 200
    return pid, audio


def test_guarded_occupancy_honors_kind_filter_deletion_and_blocking_leases(
    tmp_path: Path,
) -> None:
    store = _make_store(tmp_path)
    store.create(SongProject(project_id="guarded", name="Guarded"))
    with store.acquire_project_occupancy("guarded", kind="render", holder="全片渲染"):
        with store.acquire_guarded_project_occupancy(
            "guarded",
            kind="asset_upload",
            holder="上传",
            blocking_kinds=("cache_cleanup",),
        ):
            pass
        with pytest.raises(ProjectInUseError) as exc_info:
            store.acquire_guarded_project_occupancy(
                "guarded",
                kind="asset_upload",
                holder="上传",
                blocking_kinds=("render",),
            )
        assert "全片渲染" in str(exc_info.value)
        with pytest.raises(ProjectInUseError):
            store.acquire_guarded_project_occupancy(
                "guarded", kind="asset_upload", holder="上传", blocking_kinds=None
            )
    with store.acquire_file_lease(
        "guarded", ["inputs/audio.wav"], holder="reader", block_replace=False
    ):
        with store.acquire_guarded_project_occupancy(
            "guarded",
            kind="cache_cleanup",
            holder="清理",
            include_blocking_leases=True,
        ):
            pass
    with store.acquire_file_lease(
        "guarded", ["inputs/audio.wav"], holder="渲染", block_replace=True
    ):
        with pytest.raises(ProjectInUseError) as exc_info:
            store.acquire_guarded_project_occupancy(
                "guarded",
                kind="cache_cleanup",
                holder="清理",
                include_blocking_leases=True,
            )
        assert "渲染" in str(exc_info.value)
        with store.acquire_guarded_project_occupancy(
            "guarded", kind="cache_cleanup", holder="清理"
        ):
            pass


def test_delete_holds_lock_through_tombstone_move_and_blocks_orphan_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "projects"
    store = FilesystemProjectStore(root)
    store.create(SongProject(project_id="atomic-del", name="Atomic Delete"))
    started, release = threading.Event(), threading.Event()
    real_move_fn = project_store_module.move_project_to_tombstone

    def _slow_move(root_dir: Path, project_id: str, project_dir: Path) -> Path:
        started.set()
        assert release.wait(timeout=5.0)
        return real_move_fn(root_dir, project_id, project_dir)

    monkeypatch.setattr("hzloom.project_store.move_project_to_tombstone", _slow_move)
    errors: list[Exception] = []

    def _delete() -> None:
        store.delete("atomic-del")

    def _write() -> None:
        try:
            store.save_asset_bytes("atomic-del", "inputs/new.wav", b"late")
        except Exception as exc:
            errors.append(exc)

    t_del = threading.Thread(target=_delete)
    t_del.start()
    assert started.wait(timeout=5.0)
    t_write = threading.Thread(target=_write)
    t_write.start()
    release.set()
    t_del.join(timeout=5.0)
    t_write.join(timeout=5.0)
    assert errors and isinstance(errors[0], ProjectNotFoundError)
    assert not (root / "atomic-del").exists()
    assert store.list_projects() == []


def test_persisted_process_records_survive_release_of_another_live_process(
    tmp_path: Path,
) -> None:
    root = tmp_path / "projects"
    store = FilesystemProjectStore(root)
    store.create(SongProject(project_id="pid-proj", name="PID Project"))
    live = [
        subprocess.Popen([sys.executable, "-c", "import time; time.sleep(15)"]) for _ in range(2)
    ]
    try:
        handles = [
            store.register_tracked_process(
                "pid-proj",
                pid=proc.pid,
                kind="render_process",
                holder=f"渲染进程 {idx}",
            )
            for idx, proc in enumerate(live)
        ]
        handles[0].release()
        occ_path = store.resolve_asset_path("pid-proj", ".runtime/occupancy.json")
        records = json.loads(occ_path.read_text(encoding="utf-8"))
        assert [rec["pid"] for rec in records] == [live[1].pid]
        reopened = FilesystemProjectStore(root)
        with pytest.raises(ProjectInUseError) as exc_info:
            reopened.delete("pid-proj")
        assert "渲染进程 1" in str(exc_info.value)
    finally:
        for proc in live:
            proc.terminate()
            proc.wait(timeout=5.0)
    reopened.delete("pid-proj")


@pytest.mark.parametrize("kind", ["render_process", "scene_assembly_process"])
def test_recovery_protects_live_process_files_and_blocks_asset_updates(
    tmp_path: Path, kind: str
) -> None:
    root = tmp_path / "projects"
    store = FilesystemProjectStore(root)
    client = _make_client(store, tmp_path)
    pid, original_audio = _create_analyzed(client, name=f"Recovered {kind}")
    live = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(15)"])
    try:
        store.register_tracked_process(pid, pid=live.pid, kind=kind, holder="恢复中的后台任务")
        active_tmp = root / pid / "output" / ".tmp_job_final_1080p30.mp4"
        active_tmp.parent.mkdir(parents=True, exist_ok=True)
        active_tmp.write_bytes(b"active-render-output")
        scene_tmp = root / pid / ".tmp_scene_active.blend"
        scene_tmp.write_bytes(b"active-scene-temp")
        reopened = FilesystemProjectStore(root)
        assert active_tmp.is_file() and scene_tmp.is_file()
        assert pid not in reopened.recover_uncommitted_files()
        assert active_tmp.is_file() and scene_tmp.is_file()
        guarded_client = _make_client(reopened, tmp_path)
        blocked_upload = guarded_client.post(
            f"/api/projects/{pid}/assets",
            files={"audio": ("v2.wav", _wav_bytes(freq=880.0), "audio/wav")},
            data={"auto_analyze": "false"},
        )
        assert blocked_upload.status_code == 409
        assert blocked_upload.json()["code"] == "project_in_use"
        blocked_analyze = guarded_client.post(f"/api/projects/{pid}/analyze")
        assert blocked_analyze.status_code == 409
        assert blocked_analyze.json()["code"] == "project_in_use"
        assert guarded_client.get(f"/api/projects/{pid}/files/audio").content == original_audio
    finally:
        live.terminate()
        live.wait(timeout=5.0)


def test_cache_cleanup_blocks_blocking_lease_and_cleanup_occupancy_blocks_writes(
    tmp_path: Path,
) -> None:
    store = _make_store(tmp_path)
    client = _make_client(store, tmp_path)
    pid, _ = _create_analyzed(client, name="Cache Race")
    audio_rel = store.get(pid).assets.audio_relpath
    assert audio_rel is not None
    with store.acquire_file_lease(pid, [audio_rel], holder="全片渲染任务", block_replace=True):
        blocked = client.post(f"/api/projects/{pid}/cache/cleanup", json={})
        assert blocked.status_code == 409
        assert blocked.json()["code"] == "project_in_use"
    with store.acquire_file_lease(pid, [audio_rel], holder="媒体读取", block_replace=False):
        allowed = client.post(f"/api/projects/{pid}/cache/cleanup", json={})
        assert allowed.status_code == 200
    with store.acquire_project_occupancy(pid, kind="cache_cleanup", holder="缓存清理"):
        upload = client.post(
            f"/api/projects/{pid}/assets",
            files={"cover": ("c.png", _png_bytes((10, 20, 30)), "image/png")},
            data={"auto_analyze": "false"},
        )
        assert upload.status_code == 409
        assert upload.json()["code"] == "project_in_use"
        analyze = client.post(f"/api/projects/{pid}/analyze")
        assert analyze.status_code == 409
        assert analyze.json()["code"] == "project_in_use"
