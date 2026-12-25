"""Seam tests for project occupancy protection, tombstone deletion, and startup recovery (#40)."""

from __future__ import annotations

import subprocess
import sys
import threading
from pathlib import Path

import pytest

from hzloom.project_models import SongProject
from hzloom.project_store import FilesystemProjectStore, ProjectInUseError, ProjectNotFoundError


def test_store_delete_blocks_when_file_lease_or_project_occupancy_active(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    store.create(SongProject(project_id="busy-proj", name="Busy Track"))
    store.save_asset_bytes("busy-proj", "inputs/audio.wav", b"WAV-DATA")

    with store.acquire_file_lease("busy-proj", ["inputs/audio.wav"], holder="音频特征分析"):
        with pytest.raises(ProjectInUseError) as exc_info:
            store.delete("busy-proj")
        assert "音频特征分析" in str(exc_info.value)
        assert store.get("busy-proj").project_id == "busy-proj"

    with store.acquire_project_occupancy("busy-proj", kind="render", holder="全片渲染排队中"):
        with pytest.raises(ProjectInUseError) as exc_info:
            store.delete("busy-proj")
        assert "全片渲染排队中" in str(exc_info.value)

    store.delete("busy-proj")
    with pytest.raises(ProjectNotFoundError):
        store.get("busy-proj")


def test_store_delete_preserves_project_when_tombstone_move_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    store.create(SongProject(project_id="move-fail", name="Keep Intact"))
    audio_path = store.save_asset_bytes("move-fail", "inputs/audio.wav", b"AUDIO-INTACT")

    def _fail_rename(_src: str | Path, _dst: str | Path) -> None:
        raise OSError("Simulated move failure")

    monkeypatch.setattr("hzloom.project_deletion.os.replace", _fail_rename)

    with pytest.raises(OSError, match="Simulated move failure"):
        store.delete("move-fail")

    assert store.get("move-fail").name == "Keep Intact"
    assert audio_path.read_bytes() == b"AUDIO-INTACT"
    assert [p.project_id for p in store.list_projects()] == ["move-fail"]


def test_store_delete_moves_to_private_trash_and_startup_recovery_finishes_purge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "projects"
    store = FilesystemProjectStore(root)
    store.create(SongProject(project_id="trash-proj", name="Trash Me"))
    store.save_asset_bytes("trash-proj", "inputs/audio.wav", b"AUDIO-BYTES")

    def _fail_rmtree(_path: Path) -> None:
        raise OSError("Simulated busy disk during physical purge")

    monkeypatch.setattr("hzloom.project_deletion.shutil.rmtree", _fail_rmtree)

    # Move to .trash succeeds -> delete succeeds and project disappears immediately
    store.delete("trash-proj")
    with pytest.raises(ProjectNotFoundError):
        store.get("trash-proj")
    assert store.list_projects() == []

    trash_dir = root / ".trash"
    assert trash_dir.is_dir()
    tombstones = [p for p in trash_dir.iterdir() if p.is_dir()]
    assert len(tombstones) == 1

    # Restart with normal rmtree -> startup recovery removes pending tombstone, no resurrection
    monkeypatch.undo()
    reopened = FilesystemProjectStore(root)
    assert reopened.list_projects() == []
    with pytest.raises(ProjectNotFoundError):
        reopened.get("trash-proj")
    assert [p for p in trash_dir.iterdir() if p.is_dir()] == []


def _run_delete_vs_occupancy_once(store: FilesystemProjectStore, pid: str) -> None:
    store.create(SongProject(project_id=pid, name=f"Race {pid}"))
    barrier = threading.Barrier(2)
    attempt_done = threading.Event()
    results: dict[str, str] = {}
    held_handle: list[object] = []

    def _do_delete() -> None:
        barrier.wait()
        try:
            store.delete(pid)
            results["delete"] = "ok"
        except ProjectInUseError:
            results["delete"] = "blocked"
        finally:
            attempt_done.set()

    def _do_occupy() -> None:
        barrier.wait()
        try:
            handle = store.acquire_project_occupancy(pid, kind="preview", holder="局部真渲染预览")
            held_handle.append(handle)
            results["occupy"] = "ok"
            attempt_done.wait(timeout=5.0)
        except (ProjectNotFoundError, ProjectInUseError):
            results["occupy"] = "rejected"

    t1 = threading.Thread(target=_do_delete)
    t2 = threading.Thread(target=_do_occupy)
    t1.start()
    t2.start()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)
    for handle in held_handle:
        handle.release()  # type: ignore[attr-defined]

    assert (results["delete"] == "ok") != (results["occupy"] == "ok"), results


def test_store_delete_vs_occupancy_race_allows_only_one_winner(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    for idx in range(20):
        _run_delete_vs_occupancy_once(store, f"race-{idx}")


def test_startup_recovery_checks_persisted_process_occupancy_and_releases_dead_records(
    tmp_path: Path,
) -> None:
    root = tmp_path / "projects"
    store = FilesystemProjectStore(root)
    store.create(SongProject(project_id="live-proc", name="Live Blender"))
    store.create(SongProject(project_id="stale-proc", name="Dead Blender"))

    # Spawn a short-lived subprocess we control (never touches pre-existing host processes)
    live = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(15)"])
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait(timeout=5.0)
    try:
        store.register_tracked_process(
            "live-proc",
            pid=live.pid,
            kind="blender_session",
            holder="Blender 本地编辑会话",
        )
        store.register_tracked_process(
            "stale-proc",
            pid=dead.pid,
            kind="blender_session",
            holder="Blender 本地编辑会话",
        )

        # Simulate server restart on same storage root
        reopened = FilesystemProjectStore(root)

        # Live process still blocks deletion after restart
        with pytest.raises(ProjectInUseError) as exc_info:
            reopened.delete("live-proc")
        assert "Blender 本地编辑会话" in str(exc_info.value)

        # Dead process does NOT permanently lock the project after restart
        reopened.delete("stale-proc")
        with pytest.raises(ProjectNotFoundError):
            reopened.get("stale-proc")
    finally:
        live.terminate()
        live.wait(timeout=5.0)

    # Once live process exits, deletion succeeds
    reopened.delete("live-proc")
    with pytest.raises(ProjectNotFoundError):
        reopened.get("live-proc")
