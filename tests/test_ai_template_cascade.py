"""Regression tests for template-change confirmation cascade gating and undo consistency."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from hzloom.api import create_app
from hzloom.llm_gateway import LlmConfig, LlmTestResult
from hzloom.llm_settings import FilesystemLlmSettingsStore
from hzloom.models import AudioFeatures, ClimaxWindow, TrackMetadata
from hzloom.project_store import FilesystemProjectStore
from hzloom.template_registry import load_template_pack


class StubGateway:
    """Deterministic gateway stub for propose/apply API tests."""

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
    responses: list[str],
) -> tuple[TestClient, StubGateway]:
    store = FilesystemProjectStore(tmp_path / "projects")
    settings_store = FilesystemLlmSettingsStore(tmp_path / "config")
    gateway = StubGateway(responses)
    client = TestClient(
        create_app(
            store=store,
            analyzer=_stub_analyzer,
            llm_settings_store=settings_store,
            llm_gateway=gateway,
        )
    )
    saved = client.put(
        "/api/llm/config",
        json={
            "base_url": "https://api.deepseek.com/v1",
            "model": "deepseek-chat",
            "api_key": "sk-cascade-1234",
            "auto_kickstart": False,
        },
    )
    assert saved.status_code == 200
    return client, gateway


def _mixed_tune_reply() -> str:
    return json.dumps(
        {
            "template_id": "anime-ambient",
            "visual_components": {"effects": {"bloom_intensity": 0.9}},
            "explanation": "切换模板并调整辉光。",
        },
        ensure_ascii=False,
    )


def _kickstart_reply() -> str:
    return json.dumps(
        {
            "template_id": "anime-ambient",
            "visual_components": {
                "cover": {"shape": "circle", "glow_enabled": True},
                "spectrum": {"style": "radial", "primary_color": "#1E88E5"},
            },
            "track": {"title": "AI Cleaned Title", "artist": "AI Artist"},
            "recommended_preview_window": {"start_sec": 22.0, "end_sec": 28.0},
            "rationale": "切换模板。",
            "publishing_notes": {"titles": ["AI 标题"]},
        },
        ensure_ascii=False,
    )


def _apply_tune(
    client: TestClient,
    pid: str,
    *,
    edit_version: int,
    patch: dict[str, Any],
    selected_fields: list[str],
    authorized_sensitive_fields: list[str],
) -> Any:
    return client.post(
        f"/api/projects/{pid}/ai-tune/apply",
        json={
            "expected_edit_version": edit_version,
            "patch": patch,
            "selected_fields": selected_fields,
            "authorized_sensitive_fields": authorized_sensitive_fields,
        },
    )


def test_template_switch_proposal_marks_all_visual_diffs_unselected(tmp_path: Path) -> None:
    client, _gateway = _make_env(tmp_path, responses=[_mixed_tune_reply()])
    pid = str(client.post("/api/projects", json={"name": "Cascade Prop"}).json()["project_id"])
    prop = client.post(
        f"/api/projects/{pid}/ai-tune/propose", json={"instruction": "切换模板"}
    ).json()
    assert prop["status"] == "ready"
    diffs = {item["field"]: item for item in prop["diffs"]}
    assert diffs["template_id"]["sensitive"] is True
    assert diffs["template_id"]["default_selected"] is False
    visual_diffs = [item for item in prop["diffs"] if item["category"] == "visual_component"]
    assert visual_diffs
    assert all(item["default_selected"] is False for item in visual_diffs)
    assert all(item["sensitive"] is False for item in visual_diffs)
    assert "template_id" in prop["sensitive_fields"]


def test_template_switch_apply_rejects_visual_only_selection_without_writes(
    tmp_path: Path,
) -> None:
    client, _gateway = _make_env(tmp_path, responses=[_mixed_tune_reply()])
    created = client.post("/api/projects", json={"name": "Cascade Gate"}).json()
    pid = str(created["project_id"])
    prop = client.post(
        f"/api/projects/{pid}/ai-tune/propose", json={"instruction": "切换模板"}
    ).json()
    project_path = tmp_path / "projects" / pid / "project.json"
    before_bytes = project_path.read_bytes()

    proposed_only = _apply_tune(
        client,
        pid,
        edit_version=prop["base_edit_version"],
        patch=prop["patch"],
        selected_fields=["visual_components.effects.bloom_intensity"],
        authorized_sensitive_fields=[],
    )
    assert proposed_only.status_code == 400
    assert proposed_only.json()["code"] == "ai_proposal_invalid"
    assert "template_id" in proposed_only.json()["detail"]
    assert project_path.read_bytes() == before_bytes

    explicit = _apply_tune(
        client,
        pid,
        edit_version=created["edit_version"],
        patch={
            "template_id": "anime-ambient",
            "visual_components": {"effects": {"bloom_intensity": 0.9}},
        },
        selected_fields=["visual_components.effects.bloom_intensity"],
        authorized_sensitive_fields=[],
    )
    assert explicit.status_code == 400
    assert explicit.json()["code"] == "ai_proposal_invalid"
    assert project_path.read_bytes() == before_bytes


def test_template_switch_apply_with_template_auth_applies_defaults_and_undo_restores(
    tmp_path: Path,
) -> None:
    client, _gateway = _make_env(tmp_path, responses=[_mixed_tune_reply()])
    created = client.post("/api/projects", json={"name": "Cascade Apply"}).json()
    pid = str(created["project_id"])
    original_components = created["visual_components"]
    anime_defaults = load_template_pack("anime-ambient").manifest.resolved_default_components()
    applied = _apply_tune(
        client,
        pid,
        edit_version=created["edit_version"],
        patch={
            "template_id": "anime-ambient",
            "visual_components": {"effects": {"bloom_intensity": 0.9}},
        },
        selected_fields=["template_id"],
        authorized_sensitive_fields=["template_id"],
    )
    assert applied.status_code == 200, applied.text
    body = applied.json()
    assert body["project"]["template_id"] == "anime-ambient"
    assert body["project"]["visual_components"] == anime_defaults.model_dump()
    assert "template_id" in body["changed_fields"]
    assert "spectrum.style" in body["changed_fields"]
    assert "effects.bloom_intensity" in body["changed_fields"]

    undo = client.post(f"/api/projects/{pid}/ai-tune/undo").json()
    assert undo["reverted"] is True
    assert undo["project"]["template_id"] == "cyber-hud"
    assert undo["project"]["visual_components"] == original_components


def test_template_switch_layers_selected_visual_override_and_undo_restores(
    tmp_path: Path,
) -> None:
    client, _gateway = _make_env(tmp_path, responses=[_mixed_tune_reply()])
    created = client.post("/api/projects", json={"name": "Cascade Layer"}).json()
    pid = str(created["project_id"])
    original_components = created["visual_components"]
    applied = _apply_tune(
        client,
        pid,
        edit_version=created["edit_version"],
        patch={
            "template_id": "anime-ambient",
            "visual_components": {"effects": {"bloom_intensity": 0.9}},
        },
        selected_fields=["template_id", "visual_components.effects.bloom_intensity"],
        authorized_sensitive_fields=["template_id"],
    )
    assert applied.status_code == 200, applied.text
    project = applied.json()["project"]
    assert project["template_id"] == "anime-ambient"
    assert project["visual_components"]["effects"]["bloom_intensity"] == 0.9
    assert project["visual_components"]["spectrum"]["style"] == "bars"
    assert project["visual_components"]["cover"]["shape"] == "hidden"

    undo = client.post(f"/api/projects/{pid}/ai-tune/undo").json()
    assert undo["reverted"] is True
    assert undo["project"]["template_id"] == "cyber-hud"
    assert undo["project"]["visual_components"] == original_components


def test_kickstart_template_switch_gates_visuals_and_applies_new_defaults(
    tmp_path: Path,
) -> None:
    client, _gateway = _make_env(tmp_path, responses=[_kickstart_reply()])
    created = client.post("/api/projects", json={"name": "Kickstart Cascade"}).json()
    pid = str(created["project_id"])
    original_components = created["visual_components"]
    uploaded = client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": ("cascade.wav", b"RIFF0000WAVEfmt ", "audio/wav")},
        data={"auto_analyze": "true"},
    ).json()
    prop = client.post(f"/api/projects/{pid}/ai-kickstart/propose").json()
    assert prop["status"] == "ready"
    visual_diffs = [item for item in prop["diffs"] if item["category"] == "visual_component"]
    assert visual_diffs and all(item["default_selected"] is False for item in visual_diffs)
    anime_defaults = load_template_pack("anime-ambient").manifest.resolved_default_components()

    blocked = client.post(
        f"/api/projects/{pid}/ai-kickstart/apply",
        json={
            "expected_edit_version": uploaded["edit_version"],
            "patch": prop["patch"],
            "selected_fields": ["visual_components.spectrum.style"],
            "authorized_sensitive_fields": [],
            "notes_action": "none",
        },
    )
    assert blocked.status_code == 400
    assert blocked.json()["code"] == "ai_proposal_invalid"

    applied = client.post(
        f"/api/projects/{pid}/ai-kickstart/apply",
        json={
            "expected_edit_version": uploaded["edit_version"],
            "patch": prop["patch"],
            "selected_fields": ["template_id"],
            "authorized_sensitive_fields": ["template_id"],
            "notes_action": "none",
        },
    )
    assert applied.status_code == 200, applied.text
    assert applied.json()["project"]["template_id"] == "anime-ambient"
    assert applied.json()["project"]["visual_components"] == anime_defaults.model_dump()

    undo = client.post(f"/api/projects/{pid}/ai-tune/undo").json()
    assert undo["reverted"] is True
    assert undo["project"]["template_id"] == "cyber-hud"
    assert undo["project"]["visual_components"] == original_components
