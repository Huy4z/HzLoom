"""Regression tests for audio-replacement metadata protection and AI apply persistence."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from hzloom.api import create_app
from hzloom.llm_settings import FilesystemLlmSettingsStore
from hzloom.models import AudioFeatures, ClimaxWindow, TrackMetadata
from hzloom.project_store import FilesystemProjectStore


def _stub_analyzer(
    audio_path: Path,
    *,
    fps: int = 60,
    bands_count: int = 64,
    climax_duration_sec: float = 5.0,
    cover_path: Path | None = None,
) -> AudioFeatures:
    del climax_duration_sec, cover_path
    num_frames = 300
    return AudioFeatures(
        metadata=TrackMetadata(
            title="Raw Filename",
            artist="Filename Artist",
            genre="Electronic",
            duration_sec=60.0,
            sample_rate=44100,
            channels=2,
            source_filename=audio_path.name,
            metadata_source="filename_fallback",
        ),
        fps=fps,
        num_frames=num_frames,
        bands_count=bands_count,
        bpm=126.0,
        beat_times=[0.5, 1.0, 1.5],
        climax=ClimaxWindow(start_sec=20.0, end_sec=25.0, duration_sec=5.0, energy_score=0.82),
        loudness=[0.4] * num_frames,
        sub_bass=[0.5] * num_frames,
        bass=[0.5] * num_frames,
        mids=[0.3] * num_frames,
        highs=[0.25] * num_frames,
        onset_strength=[0.2] * num_frames,
        fft_bands=[[0.2] * bands_count for _ in range(num_frames)],
        fft_peaks=[[0.25] * bands_count for _ in range(num_frames)],
        cover_palette=["#1E88E5", "#38E4FF", "#0D1117"],
    )


def _make_client(tmp_path: Path) -> tuple[TestClient, FilesystemProjectStore]:
    store = FilesystemProjectStore(tmp_path / "projects")
    client = TestClient(
        create_app(
            store=store,
            analyzer=_stub_analyzer,
            llm_settings_store=FilesystemLlmSettingsStore(tmp_path / "config"),
        )
    )
    return client, store


def _upload_analyzed(client: TestClient, pid: str) -> dict[str, object]:
    resp = client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": ("first.wav", b"RIFF0000WAVEfmt ", "audio/wav")},
        data={"auto_analyze": "true"},
    )
    assert resp.status_code == 200, resp.text
    return dict(resp.json())


def _create_analyzed(client: TestClient, name: str) -> dict[str, object]:
    pid = client.post("/api/projects", json={"name": name}).json()["project_id"]
    return _upload_analyzed(client, pid)


def test_audio_replacement_without_analysis_preserves_manual_track_fields(
    tmp_path: Path,
) -> None:
    client, store = _make_client(tmp_path)
    pid = str(client.post("/api/projects", json={"name": "Manual Track"}).json()["project_id"])
    first = client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": ("first.wav", b"RIFF0000WAVEfmt ", "audio/wav")},
        data={"auto_analyze": "true"},
    )
    assert first.status_code == 200
    patched = client.patch(
        f"/api/projects/{pid}",
        json={"track": {"title": "手填标题", "artist": "手填歌手", "genre": "Lo-Fi"}},
    )
    assert patched.status_code == 200

    replaced = client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": ("second.wav", b"RIFF0000WAVEfmt ", "audio/wav")},
        data={"auto_analyze": "false"},
    )
    assert replaced.status_code == 200, replaced.text
    track = replaced.json()["track"]
    assert track["title"] == "手填标题"
    assert track["artist"] == "手填歌手"
    assert track["genre"] == "Lo-Fi"
    assert track["manual_fields"] == ["title", "artist", "genre"]
    assert track["metadata_source"] == "manual"
    assert replaced.json()["status"] == "assets_uploaded"
    assert store.get(pid).track.genre == "Lo-Fi"


def test_ai_tune_apply_persists_preview_window_and_undo_restores_it(tmp_path: Path) -> None:
    client, store = _make_client(tmp_path)
    analyzed = _create_analyzed(client, "Window Persist")
    pid = str(analyzed["project_id"])
    original_window = analyzed["recommended_preview_window"]

    applied = client.post(
        f"/api/projects/{pid}/ai-tune/apply",
        json={
            "expected_edit_version": analyzed["edit_version"],
            "instruction": "调整试看段与辉光",
            "patch": {
                "visual_components": {"effects": {"bloom_intensity": 0.9}},
                "recommended_preview_window": {"start_sec": 30.0, "end_sec": 36.0},
            },
            "selected_fields": [
                "visual_components.effects.bloom_intensity",
                "recommended_preview_window",
            ],
            "authorized_sensitive_fields": [],
        },
    )
    assert applied.status_code == 200, applied.text
    body = applied.json()
    project = body["project"]
    assert project["recommended_preview_window"]["start_sec"] == 30.0
    assert project["recommended_preview_window"]["end_sec"] == 36.0
    assert "recommended_preview_window" in body["changed_fields"]
    snapshot = store.get(pid).last_ai_tune_snapshot
    assert snapshot is not None
    assert {change.field for change in snapshot.applied_changes} == {
        "visual_components.effects.bloom_intensity",
        "recommended_preview_window",
    }

    undo = client.post(f"/api/projects/{pid}/ai-tune/undo")
    assert undo.status_code == 200, undo.text
    undo_body = undo.json()
    assert undo_body["reverted"] is True
    assert undo_body["project"]["recommended_preview_window"] == original_window


def test_kickstart_notes_only_apply_does_not_bump_edit_version(tmp_path: Path) -> None:
    client, _store = _make_client(tmp_path)
    pid = str(client.post("/api/projects", json={"name": "Notes Only"}).json()["project_id"])
    manual_notes = client.put(f"/api/projects/{pid}/notes", json={"content": "我的手写笔记"}).json()
    analyzed = _upload_analyzed(client, pid)
    base_edit = analyzed["edit_version"]
    base_notes = manual_notes["notes_version"]

    appended = client.post(
        f"/api/projects/{pid}/ai-kickstart/apply",
        json={
            "expected_edit_version": base_edit,
            "expected_notes_version": base_notes,
            "patch": {},
            "notes_action": "append",
            "notes_draft": "# 追加草稿\n",
        },
    )
    assert appended.status_code == 200, appended.text
    assert appended.json()["applied"] is False
    assert appended.json()["notes_written"] is True
    assert appended.json()["project"]["edit_version"] == base_edit
    assert appended.json()["project"]["notes_version"] == base_notes + 1
    assert "我的手写笔记" in client.get(f"/api/projects/{pid}/notes").json()["content"]

    replaced = client.post(
        f"/api/projects/{pid}/ai-kickstart/apply",
        json={
            "expected_edit_version": base_edit,
            "expected_notes_version": base_notes + 1,
            "patch": {},
            "selected_fields": [],
            "notes_action": "replace",
            "notes_draft": "# 替换草稿\n",
        },
    )
    assert replaced.status_code == 200, replaced.text
    assert replaced.json()["project"]["edit_version"] == base_edit
    assert client.get(f"/api/projects/{pid}/notes").json()["content"] == "# 替换草稿\n"


def test_kickstart_apply_without_edits_or_notes_rejects_with_zero_writes(tmp_path: Path) -> None:
    client, _store = _make_client(tmp_path)
    analyzed = _create_analyzed(client, "No Edits")
    pid = str(analyzed["project_id"])
    project_path = tmp_path / "projects" / pid / "project.json"
    before_bytes = project_path.read_bytes()

    rejected = client.post(
        f"/api/projects/{pid}/ai-kickstart/apply",
        json={
            "expected_edit_version": analyzed["edit_version"],
            "patch": {},
            "selected_fields": [],
            "notes_action": "none",
        },
    )
    assert rejected.status_code == 400
    assert rejected.json()["code"] == "ai_proposal_invalid"
    assert project_path.read_bytes() == before_bytes
