"""HTTP API seam tests for Issue #17: Custom OpenAI-Compatible LLM config, AI kickstart & notes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from hzloom.api import create_app
from hzloom.llm_gateway import LlmConfig, LlmGatewayError, LlmTestResult
from hzloom.llm_settings import FilesystemLlmSettingsStore
from hzloom.models import AudioFeatures, ClimaxWindow, TrackMetadata
from hzloom.project_store import FilesystemProjectStore


class FakeLlmGateway:
    """Controllable OpenAI-Compatible gateway stub at the outer HTTP seam."""

    def __init__(
        self,
        *,
        responses: list[str] | None = None,
        error: Exception | None = None,
        test_result: LlmTestResult | None = None,
    ) -> None:
        self._responses = list(responses or [])
        self._error = error
        self._test_result = test_result
        self.calls: list[dict[str, Any]] = []

    def test_connection(self, config: LlmConfig, api_key: str) -> LlmTestResult:
        self.calls.append({"op": "test", "config": config, "api_key": api_key})
        if self._test_result is not None:
            return self._test_result
        if self._error is not None:
            return LlmTestResult(
                ok=False,
                model=config.model,
                latency_ms=12,
                message=str(self._error),
            )
        return LlmTestResult(
            ok=True,
            model=config.model,
            latency_ms=42,
            message="Connected to OpenAI-Compatible endpoint",
        )

    def chat_completion(
        self,
        config: LlmConfig,
        api_key: str,
        *,
        system_prompt: str,
        user_prompt: str,
    ) -> str:
        self.calls.append(
            {
                "op": "chat",
                "config": config,
                "api_key": api_key,
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
            }
        )
        if self._error is not None:
            raise self._error
        if not self._responses:
            raise RuntimeError("No fake LLM response queued")
        return self._responses.pop(0)


def _fake_analyzer(
    audio_path: Path,
    *,
    fps: int = 60,
    bands_count: int = 64,
    climax_duration_sec: float = 5.0,
    cover_path: Path | None = None,
) -> AudioFeatures:
    num_frames = 600
    return AudioFeatures(
        metadata=TrackMetadata(
            title="Night_Drive_FINAL_v2",
            artist="Neon_Pulse",
            genre="Electronic",
            duration_sec=120.0,
            sample_rate=44100,
            channels=2,
            source_filename=audio_path.name,
            metadata_source="filename_fallback",
        ),
        fps=fps,
        num_frames=num_frames,
        bands_count=bands_count,
        bpm=128.0,
        beat_times=[0.5, 1.0, 1.5, 2.0],
        climax=ClimaxWindow(start_sec=42.0, end_sec=47.0, duration_sec=5.0, energy_score=0.84),
        loudness=[0.4] * num_frames,
        sub_bass=[0.5] * num_frames,
        bass=[0.5] * num_frames,
        mids=[0.3] * num_frames,
        highs=[0.25] * num_frames,
        onset_strength=[0.2] * num_frames,
        fft_bands=[[0.2] * bands_count for _ in range(num_frames)],
        fft_peaks=[[0.25] * bands_count for _ in range(num_frames)],
        cover_palette=["#1E88E5", "#FF4081", "#0D1117"],
    )


def _create_analyzed_project(client: TestClient, *, auto_analyze: bool = True) -> dict[str, Any]:
    created = client.post("/api/projects", json={"name": "Night Drive"}).json()
    pid = created["project_id"]
    audio_file = ("Neon_Pulse - Night_Drive_FINAL_v2.wav", b"RIFF0000WAVEfmt ", "audio/wav")
    resp = client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": audio_file},
        data={"auto_analyze": "true" if auto_analyze else "false"},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_llm_config_secret_isolation_and_connectivity_test(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    settings_store = FilesystemLlmSettingsStore(tmp_path / "config")
    gateway = FakeLlmGateway()
    client = TestClient(
        create_app(
            store=store,
            analyzer=_fake_analyzer,
            llm_settings_store=settings_store,
            llm_gateway=gateway,
        )
    )

    initial = client.get("/api/llm/config")
    assert initial.status_code == 200
    initial_data = initial.json()
    assert initial_data["configured"] is False
    assert initial_data["has_api_key"] is False
    assert "api_key" not in initial_data

    secret_key = "sk-deepseek-super-secret-9876"
    saved = client.put(
        "/api/llm/config",
        json={
            "base_url": "https://api.deepseek.com/v1",
            "model": "deepseek-chat",
            "api_key": secret_key,
            "auto_kickstart": True,
        },
    )
    assert saved.status_code == 200
    saved_data = saved.json()
    assert saved_data["configured"] is True
    assert saved_data["has_api_key"] is True
    assert saved_data["base_url"] == "https://api.deepseek.com/v1"
    assert saved_data["model"] == "deepseek-chat"
    assert saved_data["auto_kickstart"] is True
    assert secret_key not in saved.text
    assert "api_key" not in saved_data
    assert saved_data["api_key_masked"] is not None
    assert saved_data["api_key_masked"].endswith("9876")

    public_config_file = tmp_path / "config" / "llm_config.json"
    assert public_config_file.is_file()
    assert secret_key not in public_config_file.read_text(encoding="utf-8")

    test_resp = client.post("/api/llm/test", json={})
    assert test_resp.status_code == 200
    test_data = test_resp.json()
    assert test_data["ok"] is True
    assert test_data["model"] == "deepseek-chat"
    assert gateway.calls[-1]["api_key"] == secret_key


def test_ai_kickstart_auto_and_manual_produces_valid_config_and_notes(tmp_path: Path) -> None:
    valid_ai_reply = json.dumps(
        {
            "template_id": "anime-ambient",
            "visual_components": {
                "cover": {"shape": "circle", "glow_enabled": True},
                "spectrum": {
                    "style": "radial",
                    "primary_color": "#1E88E5",
                    "secondary_color": "#FF4081",
                    "sensitivity": 1.3,
                },
                "effects": {"bloom_intensity": 0.65, "floating_particles": True},
            },
            "track": {
                "title": "Night Drive",
                "artist": "Neon Pulse",
                "genre": "Synthwave",
            },
            "recommended_preview_window": {"start_sec": 40.0, "end_sec": 46.5},
            "rationale": "夜景氛围电音适合圆环频谱与柔和蓝粉辉光。",
            "publishing_notes": {
                "titles": ["【音乐可视化】Neon Pulse - Night Drive | 深夜兜风 Synthwave"],
                "description": "深夜霓虹氛围感拉满，戴上耳机食用更佳。",
                "tags": ["Synthwave", "音乐可视化", "深夜电音"],
                "cover_ideas": ["圆形封面居中，搭配蓝粉氛围光晕。"],
            },
        },
        ensure_ascii=False,
    )
    store = FilesystemProjectStore(tmp_path / "projects")
    settings_store = FilesystemLlmSettingsStore(tmp_path / "config")
    gateway = FakeLlmGateway(responses=[valid_ai_reply])
    client = TestClient(
        create_app(
            store=store,
            analyzer=_fake_analyzer,
            llm_settings_store=settings_store,
            llm_gateway=gateway,
        )
    )

    client.put(
        "/api/llm/config",
        json={
            "base_url": "https://api.deepseek.com/v1",
            "model": "deepseek-chat",
            "api_key": "sk-test-valid-key-1234",
            "auto_kickstart": True,
        },
    )

    analyzed = _create_analyzed_project(client, auto_analyze=True)
    pid = analyzed["project_id"]

    assert analyzed["template_id"] == "anime-ambient"
    assert analyzed["visual_components"]["cover"]["shape"] == "circle"
    assert analyzed["visual_components"]["spectrum"]["style"] == "radial"
    assert analyzed["visual_components"]["spectrum"]["primary_color"] == "#1E88E5"
    assert analyzed["track"]["title"] == "Night Drive"
    assert analyzed["track"]["artist"] == "Neon Pulse"
    assert analyzed["track"]["genre"] == "Synthwave"
    assert analyzed["recommended_preview_window"]["start_sec"] == 40.0
    assert analyzed["recommended_preview_window"]["end_sec"] == 46.5
    assert analyzed["ai_kickstart"]["status"] == "applied"
    assert analyzed["ai_kickstart"]["source"] == "llm"
    assert analyzed["steps"]["ai_kickstart"] == "completed"
    assert any(log["step"] == "ai_kickstart" for log in analyzed["pipeline_logs"])

    # Notes generated and freely editable (including arbitrary or empty text)
    notes_resp = client.get(f"/api/projects/{pid}/notes")
    assert notes_resp.status_code == 200
    assert "Night Drive" in notes_resp.json()["content"]
    assert "#Synthwave" in notes_resp.json()["content"]

    edited_notes = client.put(
        f"/api/projects/{pid}/notes",
        json={"content": "我的自定义 B 站标题，完全自由格式！"},
    )
    assert edited_notes.status_code == 200
    assert edited_notes.json()["content"] == "我的自定义 B 站标题，完全自由格式！"

    cleared_notes = client.put(f"/api/projects/{pid}/notes", json={"content": ""})
    assert cleared_notes.status_code == 200
    assert cleared_notes.json()["content"] == ""


def test_ai_kickstart_invalid_outputs_intercepted_and_fallback_safely(tmp_path: Path) -> None:
    bad_outputs = [
        "NOT VALID JSON AT ALL {{{",
        json.dumps({"template_id": "non-existent-template", "visual_components": {}}),
        json.dumps(
            {
                "template_id": "cyber-hud",
                "visual_components": {"effects": {"bloom_intensity": 999.0}},
            }
        ),
    ]
    store = FilesystemProjectStore(tmp_path / "projects")
    settings_store = FilesystemLlmSettingsStore(tmp_path / "config")
    gateway = FakeLlmGateway(responses=bad_outputs)
    client = TestClient(
        create_app(
            store=store,
            analyzer=_fake_analyzer,
            llm_settings_store=settings_store,
            llm_gateway=gateway,
        )
    )

    client.put(
        "/api/llm/config",
        json={
            "base_url": "https://api.deepseek.com/v1",
            "model": "deepseek-chat",
            "api_key": "sk-test-key-5678",
            "auto_kickstart": False,
        },
    )

    project = _create_analyzed_project(client, auto_analyze=True)
    pid = project["project_id"]

    for _ in bad_outputs:
        resp = client.post(f"/api/projects/{pid}/ai-kickstart")
        assert resp.status_code == 200
        data = resp.json()
        assert data["ai_kickstart"]["status"] == "fallback"
        assert data["ai_kickstart"]["source"] == "deterministic_fallback"
        assert data["ai_kickstart"]["warning"]
        assert data["template_id"] in {"cyber-hud", "anime-ambient"}
        assert data["visual_components"] is not None
        assert data["pipeline_logs"][-1]["level"] == "warning"


def test_unconfigured_or_failing_llm_keeps_manual_workflow_100_percent_usable(
    tmp_path: Path,
) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    settings_store = FilesystemLlmSettingsStore(tmp_path / "config")
    gateway = FakeLlmGateway(error=LlmGatewayError("Connection refused"))
    client = TestClient(
        create_app(
            store=store,
            analyzer=_fake_analyzer,
            llm_settings_store=settings_store,
            llm_gateway=gateway,
        )
    )

    # No LLM key configured -> upload, analyze, manual edit, notes all work seamlessly
    project = _create_analyzed_project(client, auto_analyze=True)
    pid = project["project_id"]
    assert project["status"] == "analyzed"

    # Manual metadata update works
    patched = client.patch(
        f"/api/projects/{pid}",
        json={"track": {"title": "Manual Title", "artist": "Manual Artist", "genre": "Lo-Fi"}},
    )
    assert patched.status_code == 200
    assert patched.json()["track"]["title"] == "Manual Title"

    # Manual kickstart with no key degrades gracefully to deterministic defaults
    ks_no_key = client.post(f"/api/projects/{pid}/ai-kickstart")
    assert ks_no_key.status_code == 200
    assert ks_no_key.json()["ai_kickstart"]["status"] == "skipped"
    assert ks_no_key.json()["visual_components"] is not None

    # Configure key pointing to failing gateway -> kickstart still degrades safely
    client.put(
        "/api/llm/config",
        json={
            "base_url": "http://127.0.0.1:9999/v1",
            "model": "broken-model",
            "api_key": "sk-broken-key-0000",
        },
    )
    ks_err = client.post(f"/api/projects/{pid}/ai-kickstart")
    assert ks_err.status_code == 200
    assert ks_err.json()["ai_kickstart"]["status"] == "fallback"
    assert "Connection refused" in (ks_err.json()["ai_kickstart"]["warning"] or "")


def test_llm_test_rejects_invalid_base_url_with_422(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    settings_store = FilesystemLlmSettingsStore(tmp_path / "config")
    gateway = FakeLlmGateway()
    client = TestClient(
        create_app(
            store=store,
            analyzer=_fake_analyzer,
            llm_settings_store=settings_store,
            llm_gateway=gateway,
        )
    )

    resp = client.post("/api/llm/test", json={"base_url": "ftp://invalid.example/v1"})
    assert resp.status_code == 422


def test_manual_notes_save_persists_notes_relpath(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    settings_store = FilesystemLlmSettingsStore(tmp_path / "config")
    gateway = FakeLlmGateway()
    client = TestClient(
        create_app(
            store=store,
            analyzer=_fake_analyzer,
            llm_settings_store=settings_store,
            llm_gateway=gateway,
        )
    )

    created = client.post("/api/projects", json={"name": "Manual Notes Track"}).json()
    pid = created["project_id"]
    stored = store.get(pid)
    store.save(stored.model_copy(update={"notes_relpath": ""}))
    assert store.get(pid).notes_relpath == ""

    saved_notes = client.put(f"/api/projects/{pid}/notes", json={"content": "# My manual notes"})
    assert saved_notes.status_code == 200
    assert saved_notes.json()["notes_relpath"] == "notes.md"
    assert store.get(pid).notes_relpath == "notes.md"

    fetched = client.get(f"/api/projects/{pid}/notes")
    assert fetched.status_code == 200
    assert fetched.json()["notes_relpath"] == "notes.md"
    assert fetched.json()["content"] == "# My manual notes"
