"""Regression tests for non-strict TemplatePack discovery in AI workflows and undo."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from hzloom.ai_template_discovery import discover_ai_template_packs
from hzloom.api import create_app
from hzloom.llm_gateway import LlmConfig, LlmTestResult
from hzloom.llm_settings import FilesystemLlmSettingsStore
from hzloom.models import AudioFeatures, ClimaxWindow, TrackMetadata
from hzloom.project_store import FilesystemProjectStore


class StubGateway:
    """Deterministic gateway stub for broken-pack isolation tests."""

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


def _templates_with_broken_pack(tmp_path: Path, *, include_valid: bool = True) -> Path:
    root = tmp_path / "templates"
    root.mkdir()
    repo_templates = Path(__file__).resolve().parents[1] / "templates"
    if include_valid:
        for name in ("cyber-hud", "anime-ambient"):
            shutil.copytree(repo_templates / name, root / name)
    broken = root / "broken-pack"
    broken.mkdir()
    (broken / "manifest.json").write_text("{}", encoding="utf-8")
    return root


def _make_env(
    tmp_path: Path,
    *,
    responses: list[str],
) -> tuple[TestClient, dict[str, Any]]:
    templates_root = _templates_with_broken_pack(tmp_path)
    store = FilesystemProjectStore(tmp_path / "projects")
    settings_store = FilesystemLlmSettingsStore(tmp_path / "config")
    gateway = StubGateway(responses)
    client = TestClient(
        create_app(
            store=store,
            analyzer=_stub_analyzer,
            llm_settings_store=settings_store,
            llm_gateway=gateway,
            templates_root=templates_root,
        )
    )
    saved = client.put(
        "/api/llm/config",
        json={
            "base_url": "https://api.deepseek.com/v1",
            "model": "deepseek-chat",
            "api_key": "sk-broken-pack-1234",
            "auto_kickstart": False,
        },
    )
    assert saved.status_code == 200
    return client, {"templates_root": templates_root}


def _kickstart_reply() -> str:
    return json.dumps(
        {
            "template_id": "anime-ambient",
            "visual_components": {"spectrum": {"style": "radial"}},
            "track": {"title": "AI Title"},
            "recommended_preview_window": {"start_sec": 22.0, "end_sec": 28.0},
            "rationale": "stub",
            "publishing_notes": {"titles": ["AI 标题"]},
        },
        ensure_ascii=False,
    )


def test_kickstart_propose_apply_and_undo_survive_one_broken_pack(tmp_path: Path) -> None:
    client, _ctx = _make_env(tmp_path, responses=[_kickstart_reply()])
    pid = str(client.post("/api/projects", json={"name": "Broken Pack"}).json()["project_id"])
    uploaded = client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": ("broken.wav", b"RIFF0000WAVEfmt ", "audio/wav")},
        data={"auto_analyze": "true"},
    )
    assert uploaded.status_code == 200, uploaded.text
    proposed = client.post(f"/api/projects/{pid}/ai-kickstart/propose")
    assert proposed.status_code == 200, proposed.text
    prop = proposed.json()
    assert prop["status"] == "ready"
    assert prop["can_apply"] is True
    applied = client.post(
        f"/api/projects/{pid}/ai-kickstart/apply",
        json={
            "expected_edit_version": uploaded.json()["edit_version"],
            "patch": prop["patch"],
            "selected_fields": ["template_id"],
            "authorized_sensitive_fields": ["template_id"],
            "notes_action": "none",
        },
    )
    assert applied.status_code == 200, applied.text
    assert applied.json()["project"]["template_id"] == "anime-ambient"
    undo = client.post(f"/api/projects/{pid}/ai-tune/undo")
    assert undo.status_code == 200, undo.text
    assert undo.json()["reverted"] is True
    assert undo.json()["project"]["template_id"] == "cyber-hud"


def test_tune_propose_and_apply_survive_one_broken_pack(tmp_path: Path) -> None:
    reply = json.dumps(
        {"visual_components": {"effects": {"bloom_intensity": 0.9}}, "explanation": "调整辉光。"}
    )
    client, _ctx = _make_env(tmp_path, responses=[reply])
    pid = str(client.post("/api/projects", json={"name": "Broken Pack Tune"}).json()["project_id"])
    proposed = client.post(f"/api/projects/{pid}/ai-tune/propose", json={"instruction": "增强辉光"})
    assert proposed.status_code == 200, proposed.text
    prop = proposed.json()
    assert prop["status"] == "ready"
    applied = client.post(
        f"/api/projects/{pid}/ai-tune/apply",
        json={
            "expected_edit_version": prop["base_edit_version"],
            "patch": prop["patch"],
            "selected_fields": ["visual_components.effects.bloom_intensity"],
            "authorized_sensitive_fields": [],
        },
    )
    assert applied.status_code == 200, applied.text
    assert applied.json()["project"]["visual_components"]["effects"]["bloom_intensity"] == 0.9


def test_zero_valid_packs_raises_existing_clear_error(tmp_path: Path) -> None:
    templates_root = _templates_with_broken_pack(tmp_path, include_valid=False)
    with pytest.raises(RuntimeError, match="No valid TemplatePacks found"):
        discover_ai_template_packs(templates_root)
