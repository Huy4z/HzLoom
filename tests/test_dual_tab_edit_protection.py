"""Dual-tab editing protection, independent edit/notes versions, and progress interleaving (#38)."""

from __future__ import annotations

import json
import shutil
import threading
import time
from collections.abc import Callable
from pathlib import Path

from fastapi.testclient import TestClient

from hzloom.api import create_app
from hzloom.llm_settings import FilesystemLlmSettingsStore
from hzloom.project_store import FilesystemProjectStore
from hzloom.render_service import FullRenderRunner
from hzloom.visual_components import VisualComponents

LEGACY_PROJECTS = Path(__file__).parent / "fixtures" / "legacy" / "cases"


def _make_client(tmp_path: Path, *, copy_legacy: bool = False) -> TestClient:
    root = tmp_path / "projects"
    if copy_legacy:
        shutil.copytree(LEGACY_PROJECTS, root)
    store = FilesystemProjectStore(root)
    return TestClient(
        create_app(
            store=store,
            llm_settings_store=FilesystemLlmSettingsStore(tmp_path / "config"),
        )
    )


def test_legacy_project_opens_edits_with_edit_version_and_reopens(tmp_path: Path) -> None:
    client = _make_client(tmp_path, copy_legacy=True)
    url = "/api/projects/legacy-draft-minimal"

    loaded = client.get(url).json()
    assert loaded["edit_version"] == 1
    assert loaded["notes_version"] == 1

    saved = client.patch(
        url,
        json={
            "name": "Legacy Renamed",
            "track": {"title": "Legacy Renamed", "artist": "Archivist"},
            "expected_edit_version": 1,
        },
    )
    assert saved.status_code == 200
    body = saved.json()
    assert body["edit_version"] == 2
    assert body["notes_version"] == 1
    assert body["name"] == "Legacy Renamed"

    reopened = client.get(url).json()
    assert reopened["edit_version"] == 2
    assert reopened["track"]["artist"] == "Archivist"


def test_dual_tab_stale_project_save_returns_409_with_latest_and_preserves_first_save(
    tmp_path: Path,
) -> None:
    client = _make_client(tmp_path)
    created = client.post("/api/projects", json={"name": "Original Track"}).json()
    pid = created["project_id"]
    assert created["edit_version"] == 1

    # Tab A and Tab B both start from edit_version=1.
    tab_a = client.patch(
        f"/api/projects/{pid}",
        json={
            "name": "Tab A Title",
            "track": {"title": "Tab A Title"},
            "expected_edit_version": 1,
        },
    )
    assert tab_a.status_code == 200
    assert tab_a.json()["edit_version"] == 2

    # Tab B saves a different field based on stale edit_version=1 -> must return 409.
    tab_b = client.patch(
        f"/api/projects/{pid}",
        json={
            "track": {"artist": "Tab B Artist"},
            "expected_edit_version": 1,
        },
    )
    assert tab_b.status_code == 409
    conflict = tab_b.json()
    assert conflict["code"] == "project_edit_conflict"
    assert conflict["expected_edit_version"] == 1
    assert conflict["current_edit_version"] == 2
    assert conflict["latest_project"]["edit_version"] == 2
    assert conflict["latest_project"]["name"] == "Tab A Title"
    assert conflict["latest_project"]["track"]["title"] == "Tab A Title"

    # Server retains Tab A's saved version untouched.
    current = client.get(f"/api/projects/{pid}").json()
    assert current["edit_version"] == 2
    assert current["name"] == "Tab A Title"
    assert current["track"]["artist"] == ""

    # Tab B can review latest and re-apply against edit_version=2.
    reapplied = client.patch(
        f"/api/projects/{pid}",
        json={
            "track": {"artist": "Tab B Artist"},
            "expected_edit_version": conflict["current_edit_version"],
        },
    )
    assert reapplied.status_code == 200
    assert reapplied.json()["edit_version"] == 3
    assert reapplied.json()["name"] == "Tab A Title"
    assert reapplied.json()["track"]["artist"] == "Tab B Artist"


def test_notes_version_is_independent_and_rejects_stale_tab_with_409(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    pid = client.post("/api/projects", json={"name": "Notes Song"}).json()["project_id"]

    # Editing project fields does NOT bump notes_version.
    patched = client.patch(
        f"/api/projects/{pid}",
        json={"track": {"artist": "Composer"}, "expected_edit_version": 1},
    ).json()
    assert patched["edit_version"] == 2
    assert patched["notes_version"] == 1

    # Tab A saves notes at notes_version=1 -> succeeds and leaves edit_version at 2.
    notes_a = client.put(
        f"/api/projects/{pid}/notes",
        json={"content": "Tab A notes", "expected_notes_version": 1},
    )
    assert notes_a.status_code == 200
    assert notes_a.json()["notes_version"] == 2
    assert client.get(f"/api/projects/{pid}").json()["edit_version"] == 2

    # Tab B saves stale notes at notes_version=1 -> 409 with latest notes.
    notes_b = client.put(
        f"/api/projects/{pid}/notes",
        json={"content": "Tab B draft", "expected_notes_version": 1},
    )
    assert notes_b.status_code == 409
    conflict = notes_b.json()
    assert conflict["code"] == "notes_edit_conflict"
    assert conflict["expected_notes_version"] == 1
    assert conflict["current_notes_version"] == 2
    assert conflict["latest_notes"]["content"] == "Tab A notes"
    assert conflict["latest_notes"]["notes_version"] == 2

    # Disk keeps Tab A's notes intact.
    assert client.get(f"/api/projects/{pid}/notes").json()["content"] == "Tab A notes"


def test_legacy_unversioned_patch_updates_only_explicit_fields(tmp_path: Path) -> None:
    client = _make_client(tmp_path, copy_legacy=True)
    url = "/api/projects/legacy-analyzed"

    first = client.patch(url, json={"track": {"title": "Saved Title"}, "expected_edit_version": 1})
    assert first.status_code == 200
    assert first.json()["edit_version"] == 2

    # Legacy client omits expected_edit_version and submits only artist.
    legacy = client.patch(url, json={"track": {"artist": "Legacy Artist"}})
    assert legacy.status_code == 200
    body = legacy.json()
    assert body["edit_version"] == 3
    assert body["track"]["title"] == "Saved Title"
    assert body["track"]["artist"] == "Legacy Artist"

    # Legacy unversioned notes PUT still works and bumps notes_version.
    notes = client.put(f"{url}/notes", json={"content": "Legacy client notes"})
    assert notes.status_code == 200
    assert notes.json()["notes_version"] == 2


class _InterleavingRenderRunner(FullRenderRunner):
    """Fake runner that pauses mid-render so edits interleave with progress writes."""

    def __init__(self) -> None:
        self.mid_render = threading.Event()
        self.allow_finish = threading.Event()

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
        on_progress: Callable[[int, int, int], None] | None = None,
        custom_scene_blend: Path | None = None,
    ) -> tuple[int, int]:
        total = 60
        for frame_idx in range(1, 31):
            if on_progress is not None:
                on_progress(frame_idx, total, 0)
        self.mid_render.set()
        assert self.allow_finish.wait(timeout=5.0)
        for frame_idx in range(31, total + 1):
            if on_progress is not None:
                on_progress(frame_idx, total, 0)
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
        output_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42fake-mp4")


def test_background_render_progress_does_not_bump_edit_version_or_overwrite_edits(
    tmp_path: Path,
) -> None:
    root = tmp_path / "projects"
    shutil.copytree(LEGACY_PROJECTS, root)
    store = FilesystemProjectStore(root)
    runner = _InterleavingRenderRunner()
    client = TestClient(
        create_app(
            store=store,
            render_runner=runner,
            llm_settings_store=FilesystemLlmSettingsStore(tmp_path / "config"),
        )
    )
    pid = "legacy-analyzed"
    before = client.get(f"/api/projects/{pid}").json()
    assert before["edit_version"] == 1

    started = client.post(f"/api/projects/{pid}/render", json={"preset": "1080p30"})
    assert started.status_code == 202
    assert runner.mid_render.wait(timeout=5.0)

    mid_project = client.get(f"/api/projects/{pid}").json()
    assert mid_project["edit_version"] == 1
    assert mid_project["version"] > before["version"]

    edited = client.patch(
        f"/api/projects/{pid}",
        json={
            "name": "Edited During Render",
            "track": {"title": "Edited During Render", "artist": "Live Editor"},
            "expected_edit_version": 1,
        },
    )
    assert edited.status_code == 200
    assert edited.json()["edit_version"] == 2

    runner.allow_finish.set()
    deadline = time.monotonic() + 5.0
    final_status = "running"
    while time.monotonic() < deadline:
        job = client.get(f"/api/projects/{pid}/render").json()
        final_status = job["render_state"]["status"]
        if final_status in {"completed", "failed", "cancelled"}:
            break
        time.sleep(0.02)
    assert final_status == "completed"

    reopened = client.get(f"/api/projects/{pid}").json()
    assert reopened["edit_version"] == 2
    assert reopened["name"] == "Edited During Render"
    assert reopened["track"]["artist"] == "Live Editor"
    assert reopened["render_state"]["status"] == "completed"

    raw_json = json.loads((root / pid / "project.json").read_text("utf-8"))
    assert raw_json["edit_version"] == 2
    assert raw_json["name"] == "Edited During Render"


def _write_render_frame_progress(store: FilesystemProjectStore, pid: str, count: int) -> None:
    store.update(
        pid,
        lambda latest: latest.model_copy(
            update={
                "render_state": latest.render_state.model_copy(
                    update={"status": "rendering_frames", "completed_frames": count}
                )
            }
        ),
        bump_edit_version=False,
    )


def test_rapid_concurrent_render_progress_and_edits_preserve_all_saved_edits(
    tmp_path: Path,
) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    client = TestClient(
        create_app(
            store=store,
            llm_settings_store=FilesystemLlmSettingsStore(tmp_path / "config"),
        )
    )
    pid = client.post("/api/projects", json={"name": "Concurrent Song"}).json()["project_id"]
    stop_progress = threading.Event()
    errors: list[BaseException] = []
    progress_writes = 0

    def _progress_writer() -> None:
        nonlocal progress_writes
        try:
            while not stop_progress.is_set():
                progress_writes += 1
                _write_render_frame_progress(store, pid, progress_writes)
        except BaseException as exc:
            errors.append(exc)

    worker = threading.Thread(target=_progress_writer, daemon=True)
    worker.start()
    try:
        for idx in range(1, 16):
            res = client.patch(
                f"/api/projects/{pid}",
                json={
                    "name": f"Title v{idx}",
                    "track": {"title": f"Title v{idx}"},
                    "expected_edit_version": idx,
                },
            )
            assert res.status_code == 200
            assert res.json()["edit_version"] == idx + 1
    finally:
        stop_progress.set()
        worker.join(timeout=5.0)

    assert not worker.is_alive()
    assert progress_writes > 0
    assert not errors
    reopened = client.get(f"/api/projects/{pid}").json()
    assert reopened["edit_version"] == 16
    assert reopened["name"] == "Title v15"
    raw = json.loads((tmp_path / "projects" / pid / "project.json").read_text("utf-8"))
    assert raw["edit_version"] == 16
    assert raw["name"] == "Title v15"
