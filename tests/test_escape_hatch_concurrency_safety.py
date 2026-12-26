"""Escape hatch scene protection, commit guards, HUD rollback, and scene-source errors."""

from __future__ import annotations

import shutil
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from test_asset_publishing import _png_bytes, _sample_features, _wav_bytes

from hzloom.api import create_app
from hzloom.escape_hatch_service import (
    EscapeHatchConflictError,
    EscapeHatchRunner,
    EscapeHatchService,
    TrackedBlenderLaunch,
    scene_blend_relpath_for_project,
)
from hzloom.llm_settings import FilesystemLlmSettingsStore
from hzloom.project_models import SongProject
from hzloom.project_store import FilesystemProjectStore
from hzloom.visual_components import VisualComponents


class _EscapeRunner(EscapeHatchRunner):
    requires_live_hud_dir = False

    def __init__(
        self,
        *,
        blend_bytes: bytes = b"BLENDER-ASSEMBLED",
        hud_bytes: bytes = b"NEW-HUD",
    ) -> None:
        self.blend_bytes = blend_bytes
        self.hud_bytes = hud_bytes
        self.calls = 0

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
        del project_id, template_id, components, audio_path, audio_features_path
        del cover_path, background_path, preview_time_sec
        self.calls += 1
        hud_dir.mkdir(parents=True, exist_ok=True)
        (hud_dir / "hud_backplate.png").write_bytes(self.hud_bytes)
        output_blend.parent.mkdir(parents=True, exist_ok=True)
        output_blend.write_bytes(self.blend_bytes)


class _GatedEscapeRunner(_EscapeRunner):
    def __init__(self, *, raise_error: bool = False, live_hud: bool = False) -> None:
        super().__init__()
        self.requires_live_hud_dir = live_hud
        self.raise_error = raise_error
        self.started = threading.Event()
        self.release = threading.Event()

    def export_scene(self, **kwargs: Any) -> None:
        hud_dir: Path = kwargs["hud_dir"]
        hud_dir.mkdir(parents=True, exist_ok=True)
        (hud_dir / "hud_backplate.png").write_bytes(b"PARTIAL-NEW-HUD")
        (hud_dir / "partial.png").write_bytes(b"PARTIAL")
        self.started.set()
        assert self.release.wait(timeout=5.0)
        if self.raise_error:
            raise RuntimeError("simulated assembly failure")
        output_blend: Path = kwargs["output_blend"]
        output_blend.parent.mkdir(parents=True, exist_ok=True)
        output_blend.write_bytes(b"NEW-BLEND")


class _TrackedLauncher:
    def __init__(self) -> None:
        self.alive = True
        self.opened: list[Path] = []

    def launch_session(self, blend_path: Path) -> TrackedBlenderLaunch:
        self.opened.append(blend_path)
        return TrackedBlenderLaunch(
            message="opened",
            is_alive=lambda: self.alive,
        )

    def open_blend(self, blend_path: Path) -> str:
        self.opened.append(blend_path)
        return "opened"


class _GatedPreviewRunner:
    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        self.calls: list[dict[str, Any]] = []

    def render_frame(self, **kwargs: Any) -> None:
        self.calls.append(kwargs)
        if not self.started.is_set():
            self.started.set()
            assert self.release.wait(timeout=5.0)
        out: Path = kwargs["output_png"]
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(_png_bytes((5, 10, 15)))

    def render_clip(self, **kwargs: Any) -> None:
        raise AssertionError("clip not expected")


def _client(
    store: FilesystemProjectStore,
    tmp_path: Path,
    *,
    escape_runner: EscapeHatchRunner | None = None,
    launcher: _TrackedLauncher | None = None,
    preview_runner: Any = None,
) -> TestClient:
    return TestClient(
        create_app(
            store=store,
            analyzer=lambda _p, **_k: _sample_features(title="Escape Safety"),
            escape_hatch_runner=escape_runner,
            blender_launcher=launcher,
            preview_runner=preview_runner,
            llm_settings_store=FilesystemLlmSettingsStore(tmp_path / "cfg"),
        )
    )


def _analyzed_project(client: TestClient, name: str = "Escape Safety") -> str:
    pid = str(client.post("/api/projects", json={"name": name}).json()["project_id"])
    resp = client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": ("song.wav", _wav_bytes(), "audio/wav")},
        data={"auto_analyze": "true"},
    )
    assert resp.status_code == 200
    return pid


def test_legacy_scene_relpath_is_leased_for_preview_and_used_for_reassemble(
    tmp_path: Path,
) -> None:
    root = tmp_path / "projects"
    store = FilesystemProjectStore(root)
    preview_runner = _GatedPreviewRunner()
    escape_runner = _EscapeRunner()
    client = _client(
        store,
        tmp_path,
        escape_runner=escape_runner,
        preview_runner=preview_runner,
    )
    pid = _analyzed_project(client)
    legacy = root / pid / "scene" / "scene.blend"
    legacy.parent.mkdir(parents=True)
    legacy.write_bytes(b"LEGACY-SCENE")
    store.update(
        pid,
        lambda cur: cur.model_copy(
            update={
                "escape_hatch": cur.escape_hatch.model_copy(
                    update={
                        "scene_blend_relpath": "scene/scene.blend",
                        "is_custom_edited": True,
                        "use_custom_scene_for_render": True,
                    }
                )
            }
        ),
        bump_edit_version=False,
    )
    assert scene_blend_relpath_for_project(SongProject(project_id="x", name="x")) == "scene.blend"
    codes: list[int] = []
    t = threading.Thread(
        target=lambda: codes.append(
            client.post(f"/api/projects/{pid}/preview/frame", json={}).status_code
        )
    )
    t.start()
    assert preview_runner.started.wait(timeout=5.0)
    assert store.is_file_leased(pid, "scene/scene.blend")
    assert not store.is_file_leased(pid, "scene.blend")
    preview_runner.release.set()
    t.join(timeout=5.0)
    assert codes == [200]
    assert preview_runner.calls[-1]["custom_scene_blend"] == legacy
    assert (
        client.post(
            f"/api/projects/{pid}/escape-hatch/reassemble", json={"confirm": True}
        ).status_code
        == 200
    )
    assert legacy.read_bytes() == b"BLENDER-ASSEMBLED"
    assert not (root / pid / "scene.blend").exists()
    assert store.get(pid).escape_hatch.scene_blend_relpath == "scene/scene.blend"


def test_tracked_blender_session_blocks_export_and_reassemble_until_exit(
    tmp_path: Path,
) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    escape_runner = _EscapeRunner(blend_bytes=b"INITIAL-BLEND")
    launcher = _TrackedLauncher()
    client = _client(store, tmp_path, escape_runner=escape_runner, launcher=launcher)
    pid = _analyzed_project(client)
    assert client.post(f"/api/projects/{pid}/escape-hatch/export").status_code == 200
    scene_path = store.resolve_asset_path(pid, "scene.blend")
    original = scene_path.read_bytes()
    assert client.post(f"/api/projects/{pid}/escape-hatch/open").status_code == 200
    assert store.blocking_lease_holder(pid, ["scene.blend"]) == "Blender 本地编辑会话"
    blocked_export = client.post(f"/api/projects/{pid}/escape-hatch/export")
    assert blocked_export.status_code == 409
    blocked_reassemble = client.post(
        f"/api/projects/{pid}/escape-hatch/reassemble", json={"confirm": True}
    )
    assert blocked_reassemble.status_code == 409
    assert scene_path.read_bytes() == original
    launcher.alive = False
    assert store.blocking_lease_holder(pid, ["scene.blend"]) is None
    assert client.post(f"/api/projects/{pid}/escape-hatch/export").status_code == 200
    assert scene_path.read_bytes() == b"INITIAL-BLEND"


def test_assembly_commit_rejects_manual_scene_edit(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    client = _client(store, tmp_path, escape_runner=_EscapeRunner())
    pid = _analyzed_project(client)
    assert client.post(f"/api/projects/{pid}/escape-hatch/export").status_code == 200
    scene_path = store.resolve_asset_path(pid, "scene.blend")
    gated = _GatedEscapeRunner()
    service = EscapeHatchService(store=store, runner=gated)
    first_errors: list[Exception] = []
    t = threading.Thread(target=lambda: _capture(lambda: service.export_scene(pid), first_errors))
    t.start()
    assert gated.started.wait(timeout=5.0)
    scene_path.write_bytes(b"MANUAL-EDIT-DURING-ASSEMBLY")
    gated.release.set()
    t.join(timeout=5.0)
    assert first_errors and isinstance(first_errors[0], EscapeHatchConflictError)
    assert scene_path.read_bytes() == b"MANUAL-EDIT-DURING-ASSEMBLY"
    assert store.blocking_lease_holder(pid, ["scene.blend"]) is None


def test_assembly_commit_rejects_tampered_exported_sha(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    client = _client(store, tmp_path, escape_runner=_EscapeRunner())
    pid = _analyzed_project(client)
    assert client.post(f"/api/projects/{pid}/escape-hatch/export").status_code == 200
    scene_path = store.resolve_asset_path(pid, "scene.blend")
    initial_blend = scene_path.read_bytes()
    store.update(
        pid,
        lambda cur: cur.model_copy(
            update={
                "escape_hatch": cur.escape_hatch.model_copy(
                    update={"is_custom_edited": False, "exported_sha256": "original-sha"}
                )
            }
        ),
        bump_edit_version=False,
    )
    gated = _GatedEscapeRunner()
    service = EscapeHatchService(store=store, runner=gated)
    errors: list[Exception] = []
    t = threading.Thread(
        target=lambda: _capture(lambda: service.reassemble_scene(pid, confirm=True), errors)
    )
    t.start()
    assert gated.started.wait(timeout=5.0)
    store.update(
        pid,
        lambda cur: cur.model_copy(
            update={
                "escape_hatch": cur.escape_hatch.model_copy(
                    update={"exported_sha256": "tampered-sha"}
                )
            }
        ),
        bump_edit_version=False,
    )
    gated.release.set()
    t.join(timeout=5.0)
    assert errors and isinstance(errors[0], EscapeHatchConflictError)
    assert scene_path.read_bytes() == initial_blend


def _capture(fn: Callable[[], object], errors: list[Exception]) -> None:
    try:
        fn()
    except Exception as exc:
        errors.append(exc)


def test_failed_live_hud_assembly_restores_previous_hud_assets(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    store = FilesystemProjectStore(root)
    client = _client(store, tmp_path, escape_runner=_EscapeRunner())
    pid = _analyzed_project(client)
    live_hud = root / pid / "escape_hatch" / "hud"
    live_hud.mkdir(parents=True)
    (live_hud / "hud_backplate.png").write_bytes(b"OLD-LIVE-HUD")
    runner = _GatedEscapeRunner(raise_error=True, live_hud=True)
    service = EscapeHatchService(store=store, runner=runner)
    errors: list[Exception] = []
    t = threading.Thread(target=lambda: _capture(lambda: service.export_scene(pid), errors))
    t.start()
    assert runner.started.wait(timeout=5.0)
    runner.release.set()
    t.join(timeout=5.0)
    assert errors and "simulated assembly failure" in str(errors[0])
    assert (live_hud / "hud_backplate.png").read_bytes() == b"OLD-LIVE-HUD"
    assert not (live_hud / "partial.png").exists()
    remaining = sorted(p.name for p in (root / pid / "escape_hatch").iterdir())
    assert remaining == ["hud"]
    assert not (root / pid / "scene.blend").exists()


def test_commit_conflict_restores_live_hud_and_preserves_scene(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    store = FilesystemProjectStore(root)
    escape_runner = _EscapeRunner()
    client = _client(store, tmp_path, escape_runner=escape_runner)
    pid = _analyzed_project(client)
    live_hud = root / pid / "escape_hatch" / "hud"
    live_hud.mkdir(parents=True)
    (live_hud / "hud_backplate.png").write_bytes(b"OLD-LIVE-HUD")
    scene_path = root / pid / "scene.blend"
    scene_path.write_bytes(b"INITIAL-SCENE")
    store.update(
        pid,
        lambda cur: cur.model_copy(
            update={
                "escape_hatch": cur.escape_hatch.model_copy(
                    update={"exported_sha256": "expected-sha"}
                )
            }
        ),
        bump_edit_version=False,
    )
    gated = _GatedEscapeRunner(live_hud=True)
    service = EscapeHatchService(store=store, runner=gated)
    errors: list[Exception] = []
    t = threading.Thread(
        target=lambda: _capture(lambda: service.reassemble_scene(pid, confirm=True), errors)
    )
    t.start()
    assert gated.started.wait(timeout=5.0)
    scene_path.write_bytes(b"MANUAL-EDIT")
    gated.release.set()
    t.join(timeout=5.0)
    assert errors and isinstance(errors[0], EscapeHatchConflictError)
    assert scene_path.read_bytes() == b"MANUAL-EDIT"
    assert (live_hud / "hud_backplate.png").read_bytes() == b"OLD-LIVE-HUD"
    assert not (live_hud / "partial.png").exists()
    assert sorted(p.name for p in (root / pid / "escape_hatch").iterdir()) == ["hud"]


def test_preferred_custom_scene_with_missing_blend_fails_and_workbench_opt_out_works(
    tmp_path: Path,
) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    preview_runner = _GatedPreviewRunner()
    preview_runner.release.set()
    client = _client(store, tmp_path, preview_runner=preview_runner)
    pid = _analyzed_project(client)
    store.update(
        pid,
        lambda cur: cur.model_copy(
            update={
                "escape_hatch": cur.escape_hatch.model_copy(
                    update={"is_custom_edited": True, "use_custom_scene_for_render": True}
                )
            }
        ),
        bump_edit_version=False,
    )
    failed = client.post(f"/api/projects/{pid}/preview/frame", json={})
    assert failed.status_code == 400
    assert "scene.blend" in failed.json()["detail"]
    assert "workbench" in failed.json()["detail"]
    assert preview_runner.calls == []
    allowed = client.post(f"/api/projects/{pid}/preview/frame", json={"scene_source": "workbench"})
    assert allowed.status_code == 200


def test_custom_scene_missing_required_bound_hud_assets_fails_actionably(
    tmp_path: Path,
) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    preview_runner = _GatedPreviewRunner()
    preview_runner.release.set()
    client = _client(
        store,
        tmp_path,
        escape_runner=_EscapeRunner(),
        preview_runner=preview_runner,
    )
    pid = _analyzed_project(client)
    assert client.post(f"/api/projects/{pid}/escape-hatch/export").status_code == 200
    store.resolve_asset_path(pid, "escape_hatch/hud/hud_backplate.png").unlink()
    missing_file = client.post(
        f"/api/projects/{pid}/preview/frame", json={"scene_source": "custom_scene"}
    )
    assert missing_file.status_code == 400
    detail = missing_file.json()["detail"]
    assert "hud_backplate.png" in detail and "escape_hatch/hud" in detail
    assert "workbench" in detail
    shutil.rmtree(store.resolve_asset_path(pid, "escape_hatch/hud"))
    missing_dir = client.post(
        f"/api/projects/{pid}/preview/frame", json={"scene_source": "custom_scene"}
    )
    assert missing_dir.status_code == 400
    assert "escape_hatch/hud" in missing_dir.json()["detail"]
    wb = client.post(f"/api/projects/{pid}/preview/frame", json={"scene_source": "workbench"})
    assert wb.status_code == 200
