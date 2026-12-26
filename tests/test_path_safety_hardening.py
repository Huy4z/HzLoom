"""Path traversal, symlink containment, preview metadata, and cache cleanup safety."""

from __future__ import annotations

import io
import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest
from PIL import Image

from hzloom.asset_leases import normalize_relpath, recover_project_directory
from hzloom.cache_cleanup import (
    CacheCleanupService,
    ProjectCacheCleanupRequest,
    cleanup_expired_previews,
)
from hzloom.project_errors import InvalidProjectPathError
from hzloom.project_models import PublishedPreviewRecord, SongProject
from hzloom.project_store import FilesystemProjectStore
from hzloom.published_artifacts import (
    adopt_legacy_published_artifacts,
    open_published_preview,
)


def _png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), color=(10, 20, 30)).save(buf, format="PNG")
    return buf.getvalue()


def _expired_preview(filename: str, relpath: str, *, old: datetime) -> PublishedPreviewRecord:
    return PublishedPreviewRecord(
        kind="frame",
        cache_key="deadbeef",
        filename=filename,
        relpath=relpath,
        media_type="image/png",
        created_at=old,
        last_accessed_at=old,
    )


def test_normalize_relpath_rejects_traversal_absolute_dot_and_empty_paths() -> None:
    assert normalize_relpath("inputs/audio_123456789012.wav") == "inputs/audio_123456789012.wav"
    assert normalize_relpath("previews/frame_0123456789abcdef.png") == (
        "previews/frame_0123456789abcdef.png"
    )
    bad = [
        "../escape",
        "/abs/path",
        ".hidden/x",
        "a/../b",
        "a\\b",
        "",
        "./inputs/audio.wav",
        "a/./b",
        "a//b",
        "notes.md/",
        "previews/../notes.md",
    ]
    for relpath in bad:
        with pytest.raises(InvalidProjectPathError):
            normalize_relpath(relpath)


def test_store_rejects_symlinked_project_alias_and_symlinked_subdirs(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    store = FilesystemProjectStore(root)
    store.create(SongProject(project_id="victim", name="Victim"))
    (root / "alias").symlink_to(root / "victim")
    with pytest.raises(InvalidProjectPathError):
        store.get("alias")
    assert [p.project_id for p in store.list_projects()] == ["victim"]

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "marker.txt").write_text("keep", encoding="utf-8")
    for subdir in ("inputs", "previews", "output", "render", "escape_hatch"):
        pid = f"proj-{subdir}"
        store.create(SongProject(project_id=pid, name=pid))
        target = root / pid / subdir
        if target.exists():
            target.rmdir()
        target.symlink_to(outside)
        with pytest.raises(InvalidProjectPathError):
            store.resolve_asset_path(pid, f"{subdir}/marker.txt")
        with pytest.raises(InvalidProjectPathError):
            store.save_asset_bytes(pid, f"{subdir}/new.bin", b"bad")
    assert (outside / "marker.txt").read_text(encoding="utf-8") == "keep"
    assert not (outside / "new.bin").exists()


def test_recovery_skips_symlinked_project_dirs_and_subdirs(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    store = FilesystemProjectStore(root)
    store.create(SongProject(project_id="real", name="Real"))
    outside = tmp_path / "outside"
    outside_inputs = outside / "inputs"
    outside_inputs.mkdir(parents=True)
    external_residue = outside_inputs / "audio_deadbeefcafe.wav"
    external_residue.write_bytes(b"external")
    real_inputs = root / "real" / "inputs"
    real_inputs.rmdir()
    real_inputs.symlink_to(outside_inputs)
    external_project = tmp_path / "external-project"
    external_project.mkdir()
    external_temp = external_project / ".tmp_keep.tmp"
    external_temp.write_text("keep", encoding="utf-8")
    (root / "alias").symlink_to(external_project)

    reopened = FilesystemProjectStore(root)
    assert external_residue.is_file()
    assert external_temp.is_file()
    assert recover_project_directory(root / "real") == []
    assert external_residue.is_file()
    del reopened


def test_legacy_adoption_and_preview_open_skip_symlinked_project_and_previews(
    tmp_path: Path,
) -> None:
    root = tmp_path / "projects"
    external = tmp_path / "external"
    external.mkdir()
    (external / "previews").mkdir()
    (external / "previews" / "frame_abcdef0123456789.png").write_bytes(_png_bytes())
    (root).mkdir()
    (root / "alias").symlink_to(external)
    assert adopt_legacy_published_artifacts(root) == {}
    assert adopt_legacy_published_artifacts(root, skip_projects=set()) == {}

    store = FilesystemProjectStore(root)
    store.create(SongProject(project_id="linked", name="Linked"))
    previews = root / "linked" / "previews"
    previews.rmdir()
    previews.symlink_to(external / "previews")
    assert adopt_legacy_published_artifacts(root) == {}
    with pytest.raises(InvalidProjectPathError):
        store.resolve_asset_path("linked", "previews/frame_abcdef0123456789.png")


def test_occupancy_recovery_skips_symlinked_runtime_and_project_alias(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    store = FilesystemProjectStore(root)
    store.create(SongProject(project_id="runtime-link", name="Runtime Link"))
    external_runtime = tmp_path / "external-runtime"
    external_runtime.mkdir()
    record = [{"pid": os.getpid(), "start_ticks": None, "kind": "render", "holder": "live"}]
    occupancy_path = external_runtime / "occupancy.json"
    occupancy_path.write_text(json.dumps(record), encoding="utf-8")
    before = occupancy_path.read_text(encoding="utf-8")
    runtime_dir = root / "runtime-link" / ".runtime"
    if runtime_dir.exists():
        runtime_dir.rmdir()
    runtime_dir.symlink_to(external_runtime)

    external_project = tmp_path / "external-project"
    external_project.mkdir()
    (root / "alias").symlink_to(external_project)
    reopened = FilesystemProjectStore(root)
    assert occupancy_path.read_text(encoding="utf-8") == before
    reopened.delete("runtime-link")
    assert occupancy_path.read_text(encoding="utf-8") == before


def test_open_published_preview_refreshes_last_accessed_without_touching_content(
    tmp_path: Path,
) -> None:
    root = tmp_path / "projects"
    store = FilesystemProjectStore(root)
    store.create(SongProject(project_id="touch-proj", name="Touch"))
    filename = "frame_abcdef0123456789.png"
    png = _png_bytes()
    store.save_asset_bytes("touch-proj", f"previews/{filename}", png)
    old = datetime(2020, 1, 1, tzinfo=UTC)
    record = _expired_preview(filename, f"previews/{filename}", old=old)
    store.update(
        "touch-proj",
        lambda cur: cur.model_copy(
            update={
                "published_previews": [record],
                "current_frame_preview": filename,
                "audio_overview": None,
            }
        ),
        bump_edit_version=False,
    )
    before = store.get("touch-proj")
    media = open_published_preview(store, "touch-proj", filename)
    try:
        assert media.path.read_bytes() == png
    finally:
        media.lease.release()
    after = store.get("touch-proj")
    assert after.edit_version == before.edit_version
    assert after.current_frame_preview == filename
    updated = after.published_previews[0]
    assert updated.created_at == old
    assert updated.last_accessed_at is not None and updated.last_accessed_at > old
    assert (updated.cache_key, updated.filename, updated.relpath, updated.media_type) == (
        record.cache_key,
        record.filename,
        record.relpath,
        record.media_type,
    )


def test_cache_cleanup_never_deletes_persisted_non_preview_records(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    store.create(SongProject(project_id="clean-proj", name="Clean"))
    store.save_asset_bytes("clean-proj", "inputs/audio.wav", b"AUDIO")
    store.save_asset_bytes("clean-proj", "output/final_1080p30.mp4", b"MP4")
    store.save_notes("clean-proj", "KEEP NOTES")
    old = datetime(2020, 1, 1, tzinfo=UTC)
    records = [
        _expired_preview("frame_0000000000000001.png", "notes.md", old=old),
        _expired_preview("frame_0000000000000002.png", "inputs/audio.wav", old=old),
        _expired_preview("frame_0000000000000003.png", "previews/../notes.md", old=old),
        _expired_preview("frame_0000000000000004.png", "output/final_1080p30.mp4", old=old),
    ]
    store.update(
        "clean-proj",
        lambda cur: cur.model_copy(
            update={"published_previews": records, "current_frame_preview": None}
        ),
        bump_edit_version=False,
    )
    removed, _, _ = cleanup_expired_previews(
        store, "clean-proj", now=datetime(2026, 1, 1, tzinfo=UTC)
    )
    assert removed == []
    assert store.load_notes("clean-proj") == "KEEP NOTES"
    assert store.resolve_asset_path("clean-proj", "inputs/audio.wav").read_bytes() == b"AUDIO"
    assert store.resolve_asset_path("clean-proj", "output/final_1080p30.mp4").is_file()
    assert store.get("clean-proj").published_previews == records


def test_cache_cleanup_skips_symlinked_render_frames_and_resets_recovery_fields(
    tmp_path: Path,
) -> None:
    root = tmp_path / "projects"
    store = FilesystemProjectStore(root)
    store.create(SongProject(project_id="frame-proj", name="Frames"))
    frames_dir = root / "frame-proj" / "render" / "frames_1080p30"
    frames_dir.mkdir(parents=True)
    (frames_dir / "frame_00001.png").write_bytes(_png_bytes())
    external = tmp_path / "external-frame.png"
    external.write_bytes(_png_bytes())
    (frames_dir / "frame_00002.png").symlink_to(external)
    external_dir = tmp_path / "external-frames"
    external_dir.mkdir()
    external_frame = external_dir / "frame_00001.png"
    external_frame.write_bytes(_png_bytes())
    (root / "frame-proj" / "render" / "frames_evil").symlink_to(external_dir)
    store.update(
        "frame-proj",
        lambda cur: cur.model_copy(
            update={
                "render_state": cur.render_state.model_copy(
                    update={
                        "status": "cancelled",
                        "phase": "cancelled",
                        "completed_frames": 1,
                        "skipped_frames": 1,
                        "resumed": True,
                        "recovery_status": "resumable",
                        "can_resume": True,
                        "can_encode_only": True,
                        "valid_frames": 1,
                        "missing_frames": 1,
                        "invalid_frames": 0,
                        "resume_reason": "旧原因",
                        "frames_dir_relpath": "render/frames_1080p30",
                    }
                )
            }
        ),
        bump_edit_version=False,
    )
    service = CacheCleanupService(store)
    summary = service.get_summary("frame-proj")
    assert summary.resumable_frame_count == 1
    response = service.cleanup(
        "frame-proj",
        ProjectCacheCleanupRequest(clear_resumable_frames=True, confirm_lose_resume=True),
    )
    assert response.removed_frame_count == 1
    assert not (frames_dir / "frame_00001.png").exists()
    assert external.read_bytes() == _png_bytes()
    assert external_frame.is_file()
    state = store.get("frame-proj").render_state
    assert state.recovery_status == "none"
    assert state.can_resume is False
    assert state.can_encode_only is False
    assert state.frames_dir_relpath is None
    assert (state.valid_frames, state.missing_frames, state.invalid_frames) == (0, 0, 0)
    assert (state.completed_frames, state.skipped_frames, state.resumed) == (0, 0, False)


def test_active_project_occupancies_has_explicit_lease_parameters(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    store.create(SongProject(project_id="lease-params", name="Lease Params"))
    with store.acquire_file_lease(
        "lease-params", ["inputs/audio.wav"], holder="reader", block_replace=False
    ):
        assert "reader" in store.active_project_occupancies(
            "lease-params", exclude_kinds=("media_read",)
        )
        blocking_only = store.active_project_occupancies(
            "lease-params",
            exclude_kinds=("media_read",),
            blocking_lease_holders_only=True,
        )
        assert "reader" not in blocking_only
        assert "reader" not in store.active_project_occupancies(
            "lease-params", include_lease_holders=False
        )
