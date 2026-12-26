"""Regression tests for recommended_preview_window bounds validation (no HTTP 500)."""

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
            title="Window Track",
            artist="Artist",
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
        beat_times=[0.5, 1.0],
        climax=ClimaxWindow(start_sec=20.0, end_sec=25.0, duration_sec=5.0, energy_score=0.8),
        loudness=[0.4] * num_frames,
        sub_bass=[0.5] * num_frames,
        bass=[0.5] * num_frames,
        mids=[0.3] * num_frames,
        highs=[0.25] * num_frames,
        onset_strength=[0.2] * num_frames,
        fft_bands=[[0.2] * bands_count for _ in range(num_frames)],
        fft_peaks=[[0.25] * bands_count for _ in range(num_frames)],
    )


def _make_analyzed_project(tmp_path: Path) -> tuple[TestClient, str, float, int]:
    store = FilesystemProjectStore(tmp_path / "projects")
    client = TestClient(
        create_app(
            store=store,
            analyzer=_stub_analyzer,
            llm_settings_store=FilesystemLlmSettingsStore(tmp_path / "config"),
        )
    )
    pid = str(client.post("/api/projects", json={"name": "Bounds"}).json()["project_id"])
    uploaded = client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": ("bounds.wav", b"RIFF0000WAVEfmt ", "audio/wav")},
        data={"auto_analyze": "true"},
    )
    assert uploaded.status_code == 200, uploaded.text
    duration = float(store.get(pid).audio_overview.duration_sec)  # type: ignore[union-attr]
    return client, pid, duration, int(uploaded.json()["edit_version"])


def _assert_window_rejected(
    client: TestClient,
    pid: str,
    *,
    edit_version: int,
    window: dict[str, float],
) -> None:
    resp = client.post(
        f"/api/projects/{pid}/ai-tune/apply",
        json={
            "expected_edit_version": edit_version,
            "patch": {"recommended_preview_window": window},
            "selected_fields": ["recommended_preview_window"],
            "authorized_sensitive_fields": [],
        },
    )
    assert resp.status_code == 400, resp.text
    assert resp.json()["code"] == "ai_proposal_invalid"


def test_preview_window_bounds_are_rejected_with_zero_writes(tmp_path: Path) -> None:
    client, pid, duration, edit_version = _make_analyzed_project(tmp_path)
    project_path = tmp_path / "projects" / pid / "project.json"
    before_bytes = project_path.read_bytes()
    invalid_windows = [
        {"start_sec": -1.0, "end_sec": 5.0},
        {"start_sec": 10.0, "end_sec": 10.0},
        {"start_sec": 12.0, "end_sec": 11.0},
        {"start_sec": duration + 0.01, "end_sec": duration + 0.04},
        {"start_sec": duration, "end_sec": duration + 0.02},
        {"start_sec": 10.0001, "end_sec": 10.0002},
        {"start_sec": 1.0, "end_sec": duration + 0.5},
    ]
    for window in invalid_windows:
        _assert_window_rejected(client, pid, edit_version=edit_version, window=window)
    assert project_path.read_bytes() == before_bytes


def test_preview_window_small_end_overshoot_is_clamped_to_duration(tmp_path: Path) -> None:
    client, pid, duration, edit_version = _make_analyzed_project(tmp_path)
    resp = client.post(
        f"/api/projects/{pid}/ai-tune/apply",
        json={
            "expected_edit_version": edit_version,
            "patch": {
                "recommended_preview_window": {
                    "start_sec": duration - 1.0,
                    "end_sec": duration + 0.03,
                }
            },
            "selected_fields": ["recommended_preview_window"],
            "authorized_sensitive_fields": [],
        },
    )
    assert resp.status_code == 200, resp.text
    window = resp.json()["project"]["recommended_preview_window"]
    assert window["end_sec"] == round(duration, 3)
    assert window["duration_sec"] == 1.0
