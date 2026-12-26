"""Regression tests for AI kickstart concurrency, validation, and template preservation."""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from hzloom import ai_workflows
from hzloom.ai_agent import AiKickstartOutcome
from hzloom.api import create_app
from hzloom.llm_gateway import LlmConfig, LlmTestResult
from hzloom.llm_settings import FilesystemLlmSettingsStore
from hzloom.models import AudioFeatures, ClimaxWindow, TrackMetadata
from hzloom.project_models import AiKickstartState, PipelineLogEntry
from hzloom.project_store import FilesystemProjectStore
from hzloom.visual_components import VisualComponents


class CallbackGateway:
    """Stub LLM gateway that can mutate project state mid-call to simulate races."""

    def __init__(self, responses: list[str] | None = None) -> None:
        self._responses = list(responses or [])
        self.on_chat: Callable[[], None] | None = None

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
        if self.on_chat is not None:
            self.on_chat()
        if not self._responses:
            raise RuntimeError("No stub response queued")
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
) -> tuple[TestClient, FilesystemProjectStore, CallbackGateway]:
    store = FilesystemProjectStore(tmp_path / "projects")
    settings_store = FilesystemLlmSettingsStore(tmp_path / "config")
    gateway = CallbackGateway(responses)
    client = TestClient(
        create_app(
            store=store,
            analyzer=_stub_analyzer,
            llm_settings_store=settings_store,
            llm_gateway=gateway,
        )
    )
    return client, store, gateway


def _configure_llm(client: TestClient, *, auto_kickstart: bool) -> None:
    saved = client.put(
        "/api/llm/config",
        json={
            "base_url": "https://api.deepseek.com/v1",
            "model": "deepseek-chat",
            "api_key": "sk-kickstart-safety-1234",
            "auto_kickstart": auto_kickstart,
        },
    )
    assert saved.status_code == 200


def _upload_analyzed(client: TestClient, pid: str) -> dict[str, Any]:
    resp = client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": ("kick.wav", b"RIFF0000WAVEfmt ", "audio/wav")},
        data={"auto_analyze": "true"},
    )
    assert resp.status_code == 200, resp.text
    return dict(resp.json())


def _kickstart_reply() -> str:
    return json.dumps(
        {
            "template_id": "anime-ambient",
            "visual_components": {"spectrum": {"style": "radial"}},
            "track": {"title": "AI Title"},
            "recommended_preview_window": {"start_sec": 22.0, "end_sec": 28.0},
            "rationale": "stub rationale",
            "publishing_notes": {"titles": ["Stale Title Draft"]},
        },
        ensure_ascii=False,
    )


def _make_outcome(
    *,
    template_id: str,
    window: ClimaxWindow,
) -> AiKickstartOutcome:
    return AiKickstartOutcome(
        template_id=template_id,
        visual_components=VisualComponents(),
        track_title="AI Title",
        track_artist="AI Artist",
        track_genre="Electronic",
        recommended_preview_window=window,
        notes_markdown="# draft notes\n",
        state=AiKickstartState(status="applied", source="llm", model="stub-model", rationale="r"),
        log_entry=PipelineLogEntry(step="ai_kickstart", level="info", message="stub kickstart"),
    )


def test_auto_kickstart_aborts_stale_notes_and_edit_bump_on_concurrent_edit(
    tmp_path: Path,
) -> None:
    client, store, gateway = _make_env(tmp_path, responses=[_kickstart_reply()])
    _configure_llm(client, auto_kickstart=True)
    pid = str(client.post("/api/projects", json={"name": "Auto Race"}).json()["project_id"])
    concurrent: dict[str, int] = {}

    def _edit_during_llm() -> None:
        updated = store.update(
            pid,
            lambda p: p.model_copy(
                update={
                    "name": "Concurrent Name",
                    "track": p.track.model_copy(update={"artist": "Concurrent Artist"}),
                }
            ),
            bump_edit_version=True,
        )
        concurrent["edit_version"] = updated.edit_version

    gateway.on_chat = _edit_during_llm
    uploaded = _upload_analyzed(client, pid)
    assert uploaded["name"] == "Concurrent Name"
    assert uploaded["track"]["artist"] == "Concurrent Artist"
    assert uploaded["edit_version"] == concurrent["edit_version"]
    assert uploaded["notes_version"] == 1
    assert uploaded["template_id"] == "cyber-hud"
    assert uploaded["ai_kickstart"]["status"] == "not_run"
    assert client.get(f"/api/projects/{pid}/notes").json()["content"] == ""
    assert store.get(pid).edit_version == concurrent["edit_version"]


def test_legacy_manual_kickstart_rejects_stale_plan_on_concurrent_edit(tmp_path: Path) -> None:
    client, store, gateway = _make_env(tmp_path, responses=[_kickstart_reply()])
    _configure_llm(client, auto_kickstart=False)
    pid = str(client.post("/api/projects", json={"name": "Manual Race"}).json()["project_id"])
    analyzed = _upload_analyzed(client, pid)
    concurrent: dict[str, int] = {}

    def _edit_during_llm() -> None:
        updated = store.update(
            pid,
            lambda p: p.model_copy(update={"name": "Edited During Kickstart"}),
            bump_edit_version=True,
        )
        concurrent["edit_version"] = updated.edit_version

    gateway.on_chat = _edit_during_llm
    resp = client.post(f"/api/projects/{pid}/ai-kickstart")
    assert resp.status_code == 409
    assert resp.json()["code"] == "project_edit_conflict"
    current = store.get(pid)
    assert current.name == "Edited During Kickstart"
    assert current.template_id == "cyber-hud"
    assert current.edit_version == concurrent["edit_version"]
    assert current.notes_version == analyzed["notes_version"]
    assert client.get(f"/api/projects/{pid}/notes").json()["content"] == ""
    assert current.ai_kickstart.status == "not_run"


def test_kickstart_propose_rejects_out_of_range_outcome_without_writing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, store, _gateway = _make_env(tmp_path)
    pid = str(client.post("/api/projects", json={"name": "Bad Window"}).json()["project_id"])
    _upload_analyzed(client, pid)
    duration = float(store.get(pid).audio_overview.duration_sec)  # type: ignore[union-attr]
    window = ClimaxWindow(
        start_sec=duration + 0.01,
        end_sec=duration + 0.04,
        duration_sec=0.03,
        energy_score=0.8,
    )

    def _fake_run(*_args: Any, **_kwargs: Any) -> AiKickstartOutcome:
        return _make_outcome(template_id="cyber-hud", window=window)

    monkeypatch.setattr(ai_workflows, "run_ai_kickstart", _fake_run)
    project_path = tmp_path / "projects" / pid / "project.json"
    before_bytes = project_path.read_bytes()
    resp = client.post(f"/api/projects/{pid}/ai-kickstart/propose")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "rejected"
    assert body["can_apply"] is False
    assert "推荐试看段" in (body["warning"] or "")
    assert project_path.read_bytes() == before_bytes


def test_kickstart_propose_rejects_unknown_template_and_malformed_patch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _store, _gateway = _make_env(tmp_path)
    pid = str(client.post("/api/projects", json={"name": "Bad Outcome"}).json()["project_id"])
    _upload_analyzed(client, pid)
    window = ClimaxWindow(start_sec=20.0, end_sec=25.0, duration_sec=5.0, energy_score=0.8)

    def _fake_run(*_args: Any, **_kwargs: Any) -> AiKickstartOutcome:
        return _make_outcome(template_id="missing-template", window=window)

    monkeypatch.setattr(ai_workflows, "run_ai_kickstart", _fake_run)
    project_path = tmp_path / "projects" / pid / "project.json"
    before_bytes = project_path.read_bytes()
    unknown = client.post(f"/api/projects/{pid}/ai-kickstart/propose")
    assert unknown.status_code == 200, unknown.text
    assert unknown.json()["status"] == "rejected"
    assert unknown.json()["can_apply"] is False
    assert "未知模板" in (unknown.json()["warning"] or "")
    assert project_path.read_bytes() == before_bytes

    def _bad_patch(_outcome: AiKickstartOutcome) -> dict[str, Any]:
        return {"delete_project": True}

    monkeypatch.setattr(ai_workflows, "run_ai_kickstart", _fake_run)
    monkeypatch.setattr(ai_workflows, "_kickstart_outcome_to_patch", _bad_patch)
    malformed = client.post(f"/api/projects/{pid}/ai-kickstart/propose")
    assert malformed.status_code == 200, malformed.text
    assert malformed.json()["status"] == "rejected"
    assert malformed.json()["can_apply"] is False
    assert project_path.read_bytes() == before_bytes


def test_deterministic_kickstart_preserves_project_template(tmp_path: Path) -> None:
    client, _store, _gateway = _make_env(tmp_path)
    created = client.post(
        "/api/projects", json={"name": "Studio Song", "template_id": "minimal-studio"}
    ).json()
    pid = str(created["project_id"])
    _upload_analyzed(client, pid)
    proposed = client.post(f"/api/projects/{pid}/ai-kickstart/propose")
    assert proposed.status_code == 200, proposed.text
    body = proposed.json()
    assert body["source"] == "deterministic_fallback"
    assert body["status"] == "unconfigured"
    assert body["patch"]["template_id"] == "minimal-studio"
    assert "template_id" not in {item["field"] for item in body["diffs"]}


def test_legacy_untracked_project_manual_kickstart_works_with_default_edit_version(
    tmp_path: Path,
) -> None:
    fixtures = Path(__file__).parent / "fixtures" / "legacy" / "cases" / "legacy-analyzed"
    root = tmp_path / "projects"
    shutil.copytree(fixtures, root / "legacy-analyzed")
    store = FilesystemProjectStore(root)
    reply = json.dumps(
        {
            "template_id": "anime-ambient",
            "visual_components": {},
            "track": {"title": "Legacy AI Title"},
            "rationale": "legacy fixture",
        },
        ensure_ascii=False,
    )
    gateway = CallbackGateway([reply])
    client = TestClient(
        create_app(
            store=store,
            analyzer=_stub_analyzer,
            llm_settings_store=FilesystemLlmSettingsStore(tmp_path / "config"),
            llm_gateway=gateway,
        )
    )
    _configure_llm(client, auto_kickstart=False)
    raw_before = json.loads((root / "legacy-analyzed" / "project.json").read_text())
    assert "edit_version" not in raw_before
    resp = client.post("/api/projects/legacy-analyzed/ai-kickstart")
    assert resp.status_code == 200, resp.text
    assert resp.json()["template_id"] == "anime-ambient"
    assert resp.json()["edit_version"] == 2
