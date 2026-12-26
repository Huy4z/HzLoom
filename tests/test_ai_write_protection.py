"""HTTP API seam tests for Spec #34 Ticket #47: AI preview-before-apply & write protection."""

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


class StubLlmGateway:
    """Deterministic OpenAI-Compatible gateway stub at the outer HTTP seam."""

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
        return LlmTestResult(ok=True, model=config.model, latency_ms=5, message="OK")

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
            raise RuntimeError("No stub LLM response queued")
        return self._responses.pop(0)


def _stub_analyzer(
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
            title="Raw_Filename_FINAL_v3",
            artist="Filename_Artist",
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
        bpm=126.0,
        beat_times=[0.5, 1.0, 1.5],
        climax=ClimaxWindow(start_sec=35.0, end_sec=40.0, duration_sec=5.0, energy_score=0.82),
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


def _make_env(
    tmp_path: Path,
    *,
    responses: list[str] | None = None,
    error: Exception | None = None,
    configure_llm: bool = True,
    auto_kickstart: bool = False,
) -> tuple[TestClient, FilesystemProjectStore, StubLlmGateway]:
    store = FilesystemProjectStore(tmp_path / "projects")
    settings_store = FilesystemLlmSettingsStore(tmp_path / "config")
    gateway = StubLlmGateway(responses=responses, error=error)
    client = TestClient(
        create_app(
            store=store,
            analyzer=_stub_analyzer,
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
                "api_key": "sk-secret-do-not-leak-9999",
                "auto_kickstart": auto_kickstart,
            },
        )
    return client, store, gateway


def test_hand_edited_track_fields_are_tracked_and_preserved_on_upload(tmp_path: Path) -> None:
    client, _store, _gateway = _make_env(tmp_path, configure_llm=False)
    pid = client.post("/api/projects", json={"name": "Author Song"}).json()["project_id"]

    patched = client.patch(
        f"/api/projects/{pid}",
        json={"track": {"title": "作者手填标题"}},
    )
    assert patched.status_code == 200
    assert patched.json()["track"]["manual_fields"] == ["title"]
    assert patched.json()["track"]["metadata_source"] == "manual"

    uploaded = client.post(
        f"/api/projects/{pid}/assets",
        files={
            "audio": (
                "Filename_Artist - Raw_Filename_FINAL_v3.wav",
                b"RIFF0000WAVEfmt ",
                "audio/wav",
            )
        },
        data={"auto_analyze": "true"},
    )
    assert uploaded.status_code == 200
    track = uploaded.json()["track"]
    assert track["title"] == "作者手填标题"
    assert track["artist"] == "Filename_Artist"
    assert track["manual_fields"] == ["title"]
    assert track["metadata_source"] == "manual"


def test_legacy_manual_metadata_without_manual_fields_is_protected(tmp_path: Path) -> None:
    client, store, _gateway = _make_env(tmp_path, configure_llm=False)
    pid = client.post("/api/projects", json={"name": "Legacy Manual"}).json()["project_id"]
    raw_path = tmp_path / "projects" / pid / "project.json"
    raw = json.loads(raw_path.read_text(encoding="utf-8"))
    raw["track"]["title"] = "旧工程手改标题"
    raw["track"]["artist"] = "旧工程手改歌手"
    raw["track"]["metadata_source"] = "manual"
    raw["track"].pop("manual_fields", None)
    raw_path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")

    uploaded = client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": ("Other - Raw.wav", b"RIFF0000WAVEfmt ", "audio/wav")},
        data={"auto_analyze": "true"},
    )
    assert uploaded.status_code == 200
    assert uploaded.json()["track"]["title"] == "旧工程手改标题"
    assert uploaded.json()["track"]["artist"] == "旧工程手改歌手"
    assert store.get(pid).track.metadata_source == "manual"


def _sample_mixed_tune_reply() -> str:
    return json.dumps(
        {
            "template_id": "anime-ambient",
            "visual_components": {
                "spectrum": {"style": "particles", "primary_color": "#38E4FF"},
                "effects": {"bloom_intensity": 1.1},
            },
            "track": {"title": "AI Suggested Title"},
            "explanation": "切换粒子频谱与柔和辉光，并建议更换模板与标题。",
        },
        ensure_ascii=False,
    )


def _sample_visual_tune_reply() -> str:
    return json.dumps(
        {
            "visual_components": {
                "spectrum": {"style": "particles"},
                "effects": {"bloom_intensity": 1.1},
            },
            "track": {"title": "AI Suggested Title"},
            "explanation": "只调整视觉参数。",
        },
        ensure_ascii=False,
    )


def test_ai_tune_propose_returns_diffs_without_writing_or_leaking_secrets(tmp_path: Path) -> None:
    client, _store, gateway = _make_env(tmp_path, responses=[_sample_mixed_tune_reply()])
    pid = client.post("/api/projects", json={"name": "Night Run"}).json()["project_id"]
    edited = client.patch(f"/api/projects/{pid}", json={"track": {"title": "我的手写标题"}}).json()
    base_edit_ver = edited["edit_version"]

    proposed = client.post(
        f"/api/projects/{pid}/ai-tune/propose",
        json={"instruction": "频谱换粒子，增强辉光"},
    )
    assert proposed.status_code == 200, proposed.text
    prop = proposed.json()
    assert prop["status"] == "ready"
    assert prop["can_apply"] is True
    assert prop["base_edit_version"] == base_edit_ver
    assert client.get(f"/api/projects/{pid}").json()["edit_version"] == base_edit_ver

    sent_prompt = gateway.calls[-1]["system_prompt"] + gateway.calls[-1]["user_prompt"]
    assert "sk-secret-do-not-leak-9999" not in sent_prompt
    assert str(tmp_path) not in sent_prompt
    assert "pipeline_logs" not in sent_prompt

    diffs = {d["field"]: d for d in prop["diffs"]}
    assert diffs["visual_components.spectrum.style"]["before"] == "waveform"
    assert diffs["visual_components.spectrum.style"]["after"] == "particles"
    assert diffs["visual_components.spectrum.style"]["sensitive"] is False
    assert diffs["visual_components.spectrum.style"]["default_selected"] is False
    assert diffs["template_id"]["sensitive"] is True
    assert diffs["template_id"]["default_selected"] is False
    assert diffs["track.title"]["sensitive"] is True
    assert diffs["track.title"]["protected_hand_edit"] is True
    assert diffs["track.title"]["default_selected"] is False


def test_ai_tune_apply_enforces_opt_in_and_records_field_changes(tmp_path: Path) -> None:
    client, store, _gateway = _make_env(
        tmp_path, responses=[_sample_mixed_tune_reply(), _sample_visual_tune_reply()]
    )
    pid = client.post("/api/projects", json={"name": "Night Run"}).json()["project_id"]
    edited = client.patch(f"/api/projects/{pid}", json={"track": {"title": "我的手写标题"}}).json()
    base_ver = edited["edit_version"]
    prop = client.post(
        f"/api/projects/{pid}/ai-tune/propose", json={"instruction": "换粒子"}
    ).json()

    unauth = client.post(
        f"/api/projects/{pid}/ai-tune/apply",
        json={
            "expected_edit_version": base_ver,
            "instruction": prop["instruction"],
            "patch": prop["patch"],
            "selected_fields": ["template_id", "visual_components.spectrum.style"],
            "authorized_sensitive_fields": [],
        },
    )
    assert unauth.status_code == 400
    assert unauth.json()["code"] == "ai_proposal_invalid"
    assert client.get(f"/api/projects/{pid}").json()["edit_version"] == base_ver

    visual_prop = client.post(
        f"/api/projects/{pid}/ai-tune/propose", json={"instruction": "换粒子"}
    ).json()
    applied = client.post(
        f"/api/projects/{pid}/ai-tune/apply",
        json={
            "expected_edit_version": base_ver,
            "instruction": visual_prop["instruction"],
            "patch": visual_prop["patch"],
            "selected_fields": [
                "visual_components.spectrum.style",
                "visual_components.effects.bloom_intensity",
            ],
            "authorized_sensitive_fields": [],
        },
    )
    assert applied.status_code == 200, applied.text
    proj = applied.json()["project"]
    assert proj["template_id"] == "cyber-hud"
    assert proj["track"]["title"] == "我的手写标题"
    assert proj["visual_components"]["spectrum"]["style"] == "particles"
    snap = store.get(pid).last_ai_tune_snapshot
    assert snap is not None
    assert (snap.base_edit_version, snap.applied_edit_version) == (base_ver, base_ver + 1)
    assert {c.field for c in snap.applied_changes} == {
        "visual_components.spectrum.style",
        "visual_components.effects.bloom_intensity",
    }


def test_ai_tune_apply_rejects_stale_version_and_allows_explicit_sensitive_opt_in(
    tmp_path: Path,
) -> None:
    reply = _sample_mixed_tune_reply()
    client, _store, _gateway = _make_env(tmp_path, responses=[reply, reply])
    pid = client.post("/api/projects", json={"name": "Stale Check"}).json()["project_id"]
    prop = client.post(
        f"/api/projects/{pid}/ai-tune/propose", json={"instruction": "换粒子"}
    ).json()
    client.patch(f"/api/projects/{pid}", json={"name": "Manually Modified"})

    stale = client.post(
        f"/api/projects/{pid}/ai-tune/apply",
        json={
            "expected_edit_version": prop["base_edit_version"],
            "patch": prop["patch"],
            "selected_fields": ["visual_components.spectrum.style"],
            "authorized_sensitive_fields": [],
        },
    )
    assert stale.status_code == 409
    assert stale.json()["code"] == "project_edit_conflict"

    prop2 = client.post(
        f"/api/projects/{pid}/ai-tune/propose", json={"instruction": "换模板"}
    ).json()
    ok = client.post(
        f"/api/projects/{pid}/ai-tune/apply",
        json={
            "expected_edit_version": prop2["base_edit_version"],
            "patch": prop2["patch"],
            "selected_fields": ["template_id"],
            "authorized_sensitive_fields": ["template_id"],
        },
    )
    assert ok.status_code == 200
    assert ok.json()["project"]["template_id"] == "anime-ambient"


def test_ai_tune_rejects_disallowed_actions_and_out_of_range_values(tmp_path: Path) -> None:
    disallowed_replies = [
        "not json {{{",
        json.dumps({"visual_components": {"effects": {"bloom_intensity": 5.5}}}),
        json.dumps({"assets": {"audio_relpath": "inputs/hacked.wav"}, "visual_components": {}}),
        json.dumps({"delete_project": True, "visual_components": {}}),
        json.dumps({"render_state": {"status": "completed"}, "visual_components": {}}),
        json.dumps({"escape_hatch": {"is_custom_edited": False}, "visual_components": {}}),
    ]
    client, _store, _gateway = _make_env(tmp_path, responses=disallowed_replies)
    project = client.post("/api/projects", json={"name": "Guarded"}).json()
    pid = project["project_id"]
    orig_edit_ver = project["edit_version"]

    for idx in range(len(disallowed_replies)):
        resp = client.post(
            f"/api/projects/{pid}/ai-tune/propose",
            json={"instruction": f"bad #{idx}"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "rejected"
        assert body["can_apply"] is False
        assert body["message"]

    # Direct tampered apply payload with disallowed action or out-of-range value -> 400, zero writes
    tampered_payloads = [
        {"visual_components": {"effects": {"bloom_intensity": 9.0}}},
        {"write_file": "/etc/passwd", "visual_components": {"effects": {"bloom_intensity": 0.5}}},
        {"assets": {"cover_relpath": "inputs/x.png"}},
    ]
    for tampered in tampered_payloads:
        bad_apply = client.post(
            f"/api/projects/{pid}/ai-tune/apply",
            json={
                "expected_edit_version": orig_edit_ver,
                "patch": tampered,
            },
        )
        assert bad_apply.status_code == 400
        assert bad_apply.json()["code"] == "ai_proposal_invalid"

    assert client.get(f"/api/projects/{pid}").json()["edit_version"] == orig_edit_ver


def test_legacy_ai_tune_enforces_sensitive_and_hand_edit_protection(tmp_path: Path) -> None:
    reply = json.dumps(
        {
            "template_id": "anime-ambient",
            "visual_components": {"effects": {"bloom_intensity": 0.9}},
            "track": {"title": "Overwritten Title"},
            "explanation": "尝试改模板和标题",
        },
        ensure_ascii=False,
    )
    client, _store, _gateway = _make_env(tmp_path, responses=[reply, reply])
    pid = client.post("/api/projects", json={"name": "Legacy Guard"}).json()["project_id"]
    edited = client.patch(f"/api/projects/{pid}", json={"track": {"title": "手改歌名"}}).json()
    orig_edit_ver = edited["edit_version"]

    blocked = client.post(f"/api/projects/{pid}/ai-tune", json={"instruction": "改模板和标题"})
    assert blocked.status_code == 200
    body = blocked.json()
    assert body["status"] == "rejected"
    assert body["applied"] is False
    assert "单独确认" in body["message"] or "授权" in body["message"]
    assert client.get(f"/api/projects/{pid}").json()["edit_version"] == orig_edit_ver
    assert client.get(f"/api/projects/{pid}").json()["track"]["title"] == "手改歌名"

    # Explicit opt-in on legacy endpoint works when caller explicitly authorizes sensitive fields
    allowed = client.post(
        f"/api/projects/{pid}/ai-tune",
        json={
            "instruction": "改模板和标题",
            "expected_edit_version": orig_edit_ver,
            "authorized_sensitive_fields": ["template_id", "track.title"],
        },
    )
    assert allowed.status_code == 200
    assert allowed.json()["applied"] is True
    assert allowed.json()["project"]["template_id"] == "anime-ambient"
    assert allowed.json()["project"]["track"]["title"] == "Overwritten Title"
