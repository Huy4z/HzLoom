"""Regression tests for freezing bound custom-scene settings on AI writes and undo."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from hzloom.api import create_app
from hzloom.llm_gateway import LlmConfig, LlmTestResult
from hzloom.llm_settings import FilesystemLlmSettingsStore
from hzloom.models import AudioFeatures, ClimaxWindow, TrackMetadata
from hzloom.project_models import SongProject
from hzloom.project_store import FilesystemProjectStore


class StubGateway:
    """Deterministic gateway stub for legacy kickstart freeze tests."""

    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)

    def test_connection(self, config: LlmConfig, api_key: str) -> LlmTestResult:
        del api_key
        return LlmTestResult(ok=True, model=config.model, latency_ms=5, message="OK")

    def chat_completion(
        self,
        config: LlmConfig,
        api_key: str,
        *,
        system_prompt: str,
        user_prompt: str,
    ) -> str:
        del config, api_key, system_prompt, user_prompt
        return self._responses.pop(0)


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


def _make_env(
    tmp_path: Path,
    *,
    responses: list[str] | None = None,
) -> tuple[TestClient, FilesystemProjectStore]:
    store = FilesystemProjectStore(tmp_path / "projects")
    settings_store = FilesystemLlmSettingsStore(tmp_path / "config")
    gateway = StubGateway(responses or [])
    client = TestClient(
        create_app(
            store=store,
            analyzer=_stub_analyzer,
            llm_settings_store=settings_store,
            llm_gateway=gateway,
        )
    )
    return client, store


def _mark_custom_edited(store: FilesystemProjectStore, pid: str) -> SongProject:
    return store.update(
        pid,
        lambda p: p.model_copy(
            update={
                "escape_hatch": p.escape_hatch.model_copy(
                    update={
                        "is_custom_edited": True,
                        "bound_template_id": None,
                        "bound_visual_components": None,
                    }
                )
            }
        ),
        bump_edit_version=False,
    )


def _upload_analyzed(client: TestClient, pid: str) -> dict[str, object]:
    resp = client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": ("freeze.wav", b"RIFF0000WAVEfmt ", "audio/wav")},
        data={"auto_analyze": "true"},
    )
    assert resp.status_code == 200, resp.text
    return dict(resp.json())


def test_ai_tune_apply_and_undo_freeze_custom_scene_bindings(tmp_path: Path) -> None:
    client, store = _make_env(tmp_path)
    created = client.post("/api/projects", json={"name": "Freeze Tune"}).json()
    pid = str(created["project_id"])
    pre = _mark_custom_edited(store, pid)
    applied = client.post(
        f"/api/projects/{pid}/ai-tune/apply",
        json={
            "expected_edit_version": created["edit_version"],
            "patch": {
                "template_id": "anime-ambient",
                "visual_components": {"effects": {"bloom_intensity": 0.9}},
            },
            "selected_fields": ["template_id", "visual_components.effects.bloom_intensity"],
            "authorized_sensitive_fields": ["template_id"],
        },
    )
    assert applied.status_code == 200, applied.text
    after = store.get(pid)
    assert after.escape_hatch.bound_template_id == pre.template_id
    assert after.escape_hatch.bound_visual_components == pre.visual_components
    undo = client.post(f"/api/projects/{pid}/ai-tune/undo")
    assert undo.status_code == 200, undo.text
    restored = store.get(pid)
    assert restored.escape_hatch.bound_template_id == pre.template_id
    assert restored.escape_hatch.bound_visual_components == pre.visual_components


def test_ai_kickstart_apply_freezes_custom_scene_bindings(tmp_path: Path) -> None:
    client, store = _make_env(tmp_path)
    created = client.post("/api/projects", json={"name": "Freeze Kickstart"}).json()
    pid = str(created["project_id"])
    uploaded = _upload_analyzed(client, pid)
    pre = _mark_custom_edited(store, pid)
    applied = client.post(
        f"/api/projects/{pid}/ai-kickstart/apply",
        json={
            "expected_edit_version": uploaded["edit_version"],
            "patch": {"template_id": "anime-ambient"},
            "selected_fields": ["template_id"],
            "authorized_sensitive_fields": ["template_id"],
            "notes_action": "none",
        },
    )
    assert applied.status_code == 200, applied.text
    after = store.get(pid)
    assert after.escape_hatch.bound_template_id == pre.template_id
    assert after.escape_hatch.bound_visual_components == pre.visual_components


def test_legacy_kickstart_commit_freezes_custom_scene_bindings(tmp_path: Path) -> None:
    reply = json.dumps(
        {
            "template_id": "anime-ambient",
            "visual_components": {"effects": {"bloom_intensity": 0.7}},
            "track": {"title": "AI Legacy Title"},
            "recommended_preview_window": {"start_sec": 22.0, "end_sec": 28.0},
            "rationale": "legacy",
            "publishing_notes": {"titles": ["Legacy"]},
        },
        ensure_ascii=False,
    )
    client, store = _make_env(tmp_path, responses=[reply])
    saved = client.put(
        "/api/llm/config",
        json={
            "base_url": "https://api.deepseek.com/v1",
            "model": "deepseek-chat",
            "api_key": "sk-freeze-1234",
            "auto_kickstart": False,
        },
    )
    assert saved.status_code == 200
    pid = str(client.post("/api/projects", json={"name": "Freeze Legacy"}).json()["project_id"])
    _upload_analyzed(client, pid)
    pre = _mark_custom_edited(store, pid)
    resp = client.post(f"/api/projects/{pid}/ai-kickstart")
    assert resp.status_code == 200, resp.text
    assert resp.json()["template_id"] == "anime-ambient"
    after = store.get(pid)
    assert after.escape_hatch.bound_template_id == pre.template_id
    assert after.escape_hatch.bound_visual_components == pre.visual_components


def test_undo_freezes_missing_bindings_from_pre_undo_state(tmp_path: Path) -> None:
    client, store = _make_env(tmp_path)
    created = client.post("/api/projects", json={"name": "Freeze Undo"}).json()
    pid = str(created["project_id"])
    applied = client.post(
        f"/api/projects/{pid}/ai-tune/apply",
        json={
            "expected_edit_version": created["edit_version"],
            "patch": {
                "template_id": "anime-ambient",
                "visual_components": {"effects": {"bloom_intensity": 0.9}},
            },
            "selected_fields": ["template_id", "visual_components.effects.bloom_intensity"],
            "authorized_sensitive_fields": ["template_id"],
        },
    )
    assert applied.status_code == 200, applied.text
    pre_undo = _mark_custom_edited(store, pid)
    assert pre_undo.template_id == "anime-ambient"
    undo = client.post(f"/api/projects/{pid}/ai-tune/undo")
    assert undo.status_code == 200, undo.text
    assert undo.json()["reverted"] is True
    restored = store.get(pid)
    assert restored.template_id == "cyber-hud"
    assert restored.escape_hatch.bound_template_id == pre_undo.template_id
    assert restored.escape_hatch.bound_visual_components == pre_undo.visual_components
