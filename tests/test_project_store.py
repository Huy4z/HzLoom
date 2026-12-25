"""Reusable ProjectStore contract test suite and FilesystemProjectStore tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from hzloom.models import AudioFeatures, AudioStemsExtension, ClimaxWindow, TrackMetadata
from hzloom.project_models import SongProject
from hzloom.project_store import (
    FilesystemProjectStore,
    InvalidProjectPathError,
    NotesEditConflictError,
    ProjectAlreadyExistsError,
    ProjectEditConflictError,
    ProjectNotFoundError,
    ProjectStore,
)


def _sample_audio_features() -> AudioFeatures:
    num_frames = 4
    bands_count = 8
    return AudioFeatures(
        fps=60,
        num_frames=num_frames,
        bands_count=bands_count,
        metadata=TrackMetadata(
            title="Night Drive",
            artist="Neon Pulse",
            genre="Synthwave",
            duration_sec=120.0,
            sample_rate=44100,
            channels=2,
            has_embedded_cover=False,
            source_filename="Neon Pulse - Night Drive.mp3",
            metadata_source="filename_fallback",
        ),
        bpm=124.5,
        beat_times=[0.5, 1.0, 1.5],
        climax=ClimaxWindow(start_sec=42.0, end_sec=47.0, duration_sec=5.0, energy_score=0.88),
        loudness=[0.2, 0.5, 0.9, 0.7],
        sub_bass=[0.1, 0.4, 0.8, 0.6],
        bass=[0.2, 0.5, 0.85, 0.65],
        mids=[0.3, 0.4, 0.7, 0.5],
        highs=[0.1, 0.3, 0.6, 0.4],
        onset_strength=[0.0, 0.6, 0.9, 0.2],
        fft_bands=[[0.2] * bands_count for _ in range(num_frames)],
        fft_peaks=[[0.3] * bands_count for _ in range(num_frames)],
        cover_palette=["#FF0A28", "#38E4FF", "#101420"],
        stems=AudioStemsExtension(),
    )


class ProjectStoreContractTests:
    """Backend-agnostic contract suite every ProjectStore implementation must satisfy.

    Subclass this test class and implement the `store` fixture when introducing
    SQLite or any other database-backed ProjectStore implementation.
    """

    @pytest.fixture
    def store(self, tmp_path: Path) -> ProjectStore:
        raise NotImplementedError

    def test_create_and_get_round_trips_song_project(self, store: ProjectStore) -> None:
        project = SongProject(project_id="track-alpha", name="Alpha Neon")

        created = store.create(project)
        loaded = store.get("track-alpha")

        assert created.project_id == "track-alpha"
        assert created.version == 1
        assert loaded.project_id == "track-alpha"
        assert loaded.name == "Alpha Neon"
        assert loaded.status == "draft"
        assert loaded.version == 1
        assert loaded.archived is False

    def test_create_rejects_duplicate_project_id(self, store: ProjectStore) -> None:
        store.create(SongProject(project_id="dup-track", name="First"))

        with pytest.raises(ProjectAlreadyExistsError):
            store.create(SongProject(project_id="dup-track", name="Second"))

    def test_get_unknown_project_raises_not_found(self, store: ProjectStore) -> None:
        with pytest.raises(ProjectNotFoundError):
            store.get("does-not-exist")

    def test_save_bumps_version_and_persists_changes(self, store: ProjectStore) -> None:
        created = store.create(SongProject(project_id="track-beta", name="Beta"))
        updated_input = created.model_copy(update={"name": "Beta Remastered", "status": "analyzed"})

        saved = store.save(updated_input)
        reloaded = store.get("track-beta")

        assert saved.version == 2
        assert saved.updated_at >= created.updated_at
        assert reloaded.version == 2
        assert reloaded.name == "Beta Remastered"
        assert reloaded.status == "analyzed"

    def test_save_unknown_project_raises_not_found(self, store: ProjectStore) -> None:
        ghost = SongProject(project_id="ghost-track", name="Ghost")
        with pytest.raises(ProjectNotFoundError):
            store.save(ghost)

    def test_update_enforces_edit_version_and_isolates_background_writes(
        self, store: ProjectStore
    ) -> None:
        store.create(SongProject(project_id="ver-track", name="V1"))

        bg = store.update(
            "ver-track",
            lambda cur: cur.model_copy(update={"status": "preview_ready"}),
            bump_edit_version=False,
        )
        assert bg.version == 2
        assert bg.edit_version == 1

        edited = store.update(
            "ver-track",
            lambda cur: cur.model_copy(update={"name": "V2"}),
            expected_edit_version=1,
            bump_edit_version=True,
        )
        assert edited.edit_version == 2

        with pytest.raises(ProjectEditConflictError) as exc_info:
            store.update(
                "ver-track",
                lambda cur: cur.model_copy(update={"name": "Stale"}),
                expected_edit_version=1,
                bump_edit_version=True,
            )
        assert exc_info.value.current_project.edit_version == 2
        assert exc_info.value.current_project.name == "V2"

    def test_read_and_update_notes_enforces_independent_notes_version(
        self, store: ProjectStore
    ) -> None:
        store.create(SongProject(project_id="notes-track", name="Notes"))
        initial = store.read_notes("notes-track")
        assert initial.notes_version == 1
        assert initial.content == ""

        saved = store.update_notes("notes-track", "First draft", expected_notes_version=1)
        assert saved.notes_version == 2
        assert store.get("notes-track").edit_version == 1

        with pytest.raises(NotesEditConflictError) as exc_info:
            store.update_notes("notes-track", "Stale draft", expected_notes_version=1)
        assert exc_info.value.current_notes_version == 2
        assert exc_info.value.current_content == "First draft"

    def test_list_orders_most_recently_updated_first_and_supports_filtering_and_pagination(
        self, store: ProjectStore
    ) -> None:
        p1 = store.create(SongProject(project_id="p-one", name="One", status="draft"))
        p2 = store.create(SongProject(project_id="p-two", name="Two", status="analyzed"))
        p3 = store.create(SongProject(project_id="p-three", name="Three", status="analyzed"))
        # Touch p1 last so it moves to the top of updated_at descending order.
        store.save(p1.model_copy(update={"name": "One Updated"}))

        ordered = store.list_projects()
        assert [p.project_id for p in ordered] == ["p-one", "p-three", "p-two"]
        assert store.count_projects() == 3

        analyzed_only = store.list_projects(status="analyzed")
        assert [p.project_id for p in analyzed_only] == [p3.project_id, p2.project_id]
        assert store.count_projects(status="analyzed") == 2

        paged = store.list_projects(limit=2, offset=1)
        assert [p.project_id for p in paged] == ["p-three", "p-two"]

    def test_archive_hides_from_default_list_and_delete_removes_project(
        self, store: ProjectStore
    ) -> None:
        store.create(SongProject(project_id="keep-me", name="Keep"))
        store.create(SongProject(project_id="arch-me", name="Archive"))

        archived = store.archive("arch-me")
        assert archived.archived is True
        assert archived.status == "archived"

        default_ids = [p.project_id for p in store.list_projects()]
        all_ids = [p.project_id for p in store.list_projects(include_archived=True)]
        assert default_ids == ["keep-me"]
        assert set(all_ids) == {"keep-me", "arch-me"}
        assert store.count_projects() == 1
        assert store.count_projects(include_archived=True) == 2

        store.delete("arch-me")
        with pytest.raises(ProjectNotFoundError):
            store.get("arch-me")
        assert [p.project_id for p in store.list_projects(include_archived=True)] == ["keep-me"]

    def test_status_archived_filter_returns_archived_projects_directly(
        self, store: ProjectStore
    ) -> None:
        store.create(SongProject(project_id="live-one", name="Live"))
        store.create(SongProject(project_id="arch-one", name="Archived"))
        store.archive("arch-one")

        archived_items = store.list_projects(status="archived")
        assert [p.project_id for p in archived_items] == ["arch-one"]
        assert store.count_projects(status="archived") == 1

    def test_unknown_and_invalid_project_ids_raise_contract_errors(
        self, store: ProjectStore
    ) -> None:
        with pytest.raises(ProjectNotFoundError):
            store.archive("missing-id")
        with pytest.raises(ProjectNotFoundError):
            store.delete("missing-id")
        with pytest.raises(ProjectNotFoundError):
            store.save_asset_bytes("missing-id", "inputs/audio.wav", b"data")
        with pytest.raises(ProjectNotFoundError):
            store.resolve_asset_path("missing-id", "inputs/audio.wav")
        with pytest.raises(ProjectNotFoundError):
            store.save_audio_features("missing-id", _sample_audio_features())
        with pytest.raises(ProjectNotFoundError):
            store.load_audio_features("missing-id")

        for bad_id in ("../escape", "/abs", "bad/id", ""):
            with pytest.raises(InvalidProjectPathError):
                store.get(bad_id)
            with pytest.raises(InvalidProjectPathError):
                store.delete(bad_id)

    def test_save_resolve_and_remove_project_assets_with_path_isolation(
        self, store: ProjectStore
    ) -> None:
        store.create(SongProject(project_id="asset-proj", name="Assets"))

        saved_path = store.save_asset_bytes("asset-proj", "inputs/audio.wav", b"RIFF-TEST-DATA")
        resolved = store.resolve_asset_path("asset-proj", "inputs/audio.wav")

        assert saved_path == resolved
        assert resolved.read_bytes() == b"RIFF-TEST-DATA"

        for bad_relpath in ("../escape.txt", "/etc/passwd", "inputs/../../secret.bin"):
            with pytest.raises(InvalidProjectPathError):
                store.save_asset_bytes("asset-proj", bad_relpath, b"bad")
            with pytest.raises(InvalidProjectPathError):
                store.resolve_asset_path("asset-proj", bad_relpath)

        store.remove_asset("asset-proj", "inputs/audio.wav")
        assert not resolved.exists()

    def test_audio_features_round_trip_preserves_stems_extension(self, store: ProjectStore) -> None:
        store.create(SongProject(project_id="feat-proj", name="Features"))
        assert store.load_audio_features("feat-proj") is None

        features = _sample_audio_features()
        relpath = store.save_audio_features("feat-proj", features)
        loaded = store.load_audio_features("feat-proj")

        assert relpath == "audio_features.json"
        assert loaded is not None
        assert loaded.bpm == 124.5
        assert loaded.climax.start_sec == 42.0
        assert loaded.stems.enabled is False
        assert loaded.stems.drums is None
        assert loaded.stems.vocals is None


class TestFilesystemProjectStore(ProjectStoreContractTests):
    """Run the full ProjectStore contract suite against FilesystemProjectStore."""

    @pytest.fixture
    def store(self, tmp_path: Path) -> ProjectStore:
        return FilesystemProjectStore(tmp_path / "projects")

    def test_filesystem_layout_organizes_one_song_per_folder(self, tmp_path: Path) -> None:
        root = tmp_path / "projects"
        store = FilesystemProjectStore(root)
        store.create(SongProject(project_id="song-01", name="Song 01"))
        store.save_asset_bytes("song-01", "inputs/audio.mp3", b"ID3-DATA")
        store.save_audio_features("song-01", _sample_audio_features())

        proj_dir = root / "song-01"
        assert (proj_dir / "project.json").is_file()
        assert (proj_dir / "audio_features.json").is_file()
        assert (proj_dir / "inputs" / "audio.mp3").is_file()
        assert (proj_dir / "previews").is_dir()
        assert (proj_dir / "frames").is_dir()
