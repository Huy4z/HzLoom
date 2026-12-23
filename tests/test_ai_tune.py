"""HTTP API seam tests for Issue #18: Natural language parameter tuning Agent."""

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
    ) -> None:
        self._responses = list(responses or [])
        self._error = error
        self.calls: list[dict[str, Any]] = []

    def test_connection(self, config: LlmConfig, api_key: str) -> LlmTestResult:
        return LlmTestResult(ok=True, model=config.model, latency_ms=10, message="OK")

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
    num_frames = 300
    return AudioFeatures(
        metadata=TrackMetadata(
            title="Starlight",
            artist="Luna",
            genre="Electronic",
            duration_sec=90.0,
            sample_rate=44100,
            channels=2,
            source_filename=audio_path.name,
            metadata_source="filename_fallback",
        ),
        fps=fps,
        num_frames=num_frames,
        bands_count=bands_count,
        bpm=124.0,
        beat_times=[0.5, 1.0, 1.5],
        climax=ClimaxWindow(start_sec=30.0, end_sec=35.0, duration_sec=5.0, energy_score=0.8),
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


def _setup_client(
    tmp_path: Path,
    *,
    responses: list[str] | None = None,
    error: Exception | None = None,
    configure_llm: bool = True,
) -> tuple[TestClient, FakeLlmGateway, dict[str, Any]]:
    store = FilesystemProjectStore(tmp_path / "projects")
    settings_store = FilesystemLlmSettingsStore(tmp_path / "config")
    gateway = FakeLlmGateway(responses=responses, error=error)
    client = TestClient(
        create_app(
            store=store,
            analyzer=_fake_analyzer,
            llm_settings_store=settings_store,
            llm_gateway=gateway,
        )
    )
    if configure_llm:
        client.put(
            "/api/llm/config",
            json={
                "base_url": "https://api.deepseek.com/v1",
                "model": "deepseek-chat",
                "api_key": "sk-test-tune-key-1234",
                "auto_kickstart": False,
            },
        )
    created = client.post("/api/projects", json={"name": "Starlight"}).json()
    return client, gateway, created


def test_ai_tune_valid_multi_field_patch_and_undo(tmp_path: Path) -> None:
    valid_patch_reply = json.dumps(
        {
            "visual_components": {
                "spectrum": {
                    "style": "particles",
                    "primary_color": "#38E4FF",
                    "secondary_color": "#1E88E5",
                },
                "cover": {
                    "shape": "circle",
                    "rect": {"x": 0.04, "y": 0.05, "w": 0.18, "h": 0.32},
                },
                "effects": {
                    "bloom_intensity": 1.15,
                },
            },
            "explanation": (
                "已将频谱切换为粒子形态并调整为冷蓝色调，"
                "封面改为圆形置于左上角，同时增强高潮辉光。"
            ),
        },
        ensure_ascii=False,
    )
    client, gateway, project = _setup_client(tmp_path, responses=[valid_patch_reply])
    pid = project["project_id"]
    orig_components = project["visual_components"]

    resp = client.post(
        f"/api/projects/{pid}/ai-tune",
        json={"instruction": "频谱换成粒子、封面改为圆形放左上角、整体偏冷蓝色调、高潮辉光强一点"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["status"] == "applied"
    assert data["applied"] is True
    assert data["can_undo"] is True
    assert data["suggest_preview"] is True
    assert "粒子" in data["message"]
    assert "spectrum.style" in data["changed_fields"]
    assert "cover.shape" in data["changed_fields"]
    assert "effects.bloom_intensity" in data["changed_fields"]

    updated_vc = data["project"]["visual_components"]
    assert updated_vc["spectrum"]["style"] == "particles"
    assert updated_vc["spectrum"]["primary_color"] == "#38E4FF"
    assert updated_vc["cover"]["shape"] == "circle"
    assert updated_vc["cover"]["rect"] == {"x": 0.04, "y": 0.05, "w": 0.18, "h": 0.32}
    assert updated_vc["effects"]["bloom_intensity"] == 1.15
    # Untouched fields preserved
    assert updated_vc["background"] == orig_components["background"]
    assert len(gateway.calls) == 1

    # Undo reverts to original visual_components
    undo_resp = client.post(f"/api/projects/{pid}/ai-tune/undo")
    assert undo_resp.status_code == 200, undo_resp.text
    undo_data = undo_resp.json()
    assert undo_data["reverted"] is True
    assert undo_data["can_undo"] is False
    assert undo_data["project"]["visual_components"] == orig_components


def test_ai_tune_rejects_weak_model_invalid_outputs_without_overwriting(tmp_path: Path) -> None:
    bad_outputs = [
        # 1. Malformed JSON
        "当然可以！以下是修改建议：```json {broken json",
        # 2. Hallucinated / unknown field
        json.dumps(
            {
                "visual_components": {
                    "spectrum": {"style": "particles", "laser_beams": True},
                },
                "explanation": "加了激光束",
            }
        ),
        # 3. Out-of-bounds numeric value (bloom_intensity > 2.0)
        json.dumps(
            {
                "visual_components": {
                    "effects": {"bloom_intensity": 9.9},
                },
                "explanation": "超高辉光",
            }
        ),
        # 4. Out-of-bounds normalized coordinates (x + w > 1.0)
        json.dumps(
            {
                "visual_components": {
                    "cover": {"rect": {"x": 0.85, "y": 0.1, "w": 0.35, "h": 0.3}},
                },
                "explanation": "放最右边",
            }
        ),
        # 5. Unknown template_id
        json.dumps(
            {
                "template_id": "hallucinated-template-99",
                "visual_components": {},
                "explanation": "换模板",
            }
        ),
    ]
    client, _gateway, project = _setup_client(tmp_path, responses=bad_outputs)
    pid = project["project_id"]
    orig_version = project["version"]
    orig_components = project["visual_components"]

    for idx, _ in enumerate(bad_outputs):
        resp = client.post(
            f"/api/projects/{pid}/ai-tune",
            json={"instruction": f"测试非法输出 #{idx + 1}"},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["status"] == "rejected"
        assert data["applied"] is False
        assert data["suggest_preview"] is False
        assert data["message"]  # readable reason provided
        assert data["project"]["version"] == orig_version
        assert data["project"]["visual_components"] == orig_components

    # Verify persisted project on disk was never modified
    persisted = client.get(f"/api/projects/{pid}").json()
    assert persisted["version"] == orig_version
    assert persisted["visual_components"] == orig_components


def test_ai_tune_unconfigured_llm_degrades_gracefully(tmp_path: Path) -> None:
    client, gateway, project = _setup_client(tmp_path, configure_llm=False)
    pid = project["project_id"]
    orig_version = project["version"]

    resp = client.post(
        f"/api/projects/{pid}/ai-tune",
        json={"instruction": "把频谱改成柱状"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["status"] == "unconfigured"
    assert data["applied"] is False
    assert data["suggest_preview"] is False
    assert "API Key" in data["message"] or "未配置" in data["message"]
    assert data["project"]["version"] == orig_version
    assert len(gateway.calls) == 0


def test_ai_tune_gateway_error_does_not_corrupt_project(tmp_path: Path) -> None:
    client, _gateway, project = _setup_client(
        tmp_path,
        error=LlmGatewayError("Upstream timeout"),
    )
    pid = project["project_id"]
    orig_version = project["version"]

    resp = client.post(
        f"/api/projects/{pid}/ai-tune",
        json={"instruction": "整体偏冷蓝色调"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["status"] == "error"
    assert data["applied"] is False
    assert "Upstream timeout" in data["message"]
    assert data["project"]["version"] == orig_version
