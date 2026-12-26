"""HTTP API seam tests for Spec #34 Ticket #48: Safe field-level AI undo."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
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

    def __init__(self, responses: list[str] | None = None) -> None:
        self._responses = list(responses or [])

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
            title="Starlight",
            artist="Luna",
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
) -> tuple[TestClient, FilesystemProjectStore]:
    store = FilesystemProjectStore(tmp_path / "projects")
    settings_store = FilesystemLlmSettingsStore(tmp_path / "config")
    gateway = StubLlmGateway(responses=responses)
    client = TestClient(
        create_app(
            store=store,
            analyzer=_stub_analyzer,
            llm_settings_store=settings_store,
            llm_gateway=gateway,
        )
    )
    client.put(
        "/api/llm/config",
        json={
            "base_url": "https://api.deepseek.com/v1",
            "model": "deepseek-chat",
            "api_key": "sk-safe-undo-test-key",
            "auto_kickstart": False,
        },
    )
    return client, store


def _apply_tune_patch(
    client: TestClient,
    pid: str,
    patch: dict[str, Any],
    *,
    selected_fields: list[str] | None = None,
    authorized_sensitive_fields: list[str] | None = None,
    instruction: str = "微调视觉参数",
) -> dict[str, Any]:
    current = client.get(f"/api/projects/{pid}").json()
    payload: dict[str, Any] = {
        "expected_edit_version": current["edit_version"],
        "instruction": instruction,
        "patch": patch,
        "authorized_sensitive_fields": authorized_sensitive_fields or [],
    }
    if selected_fields is not None:
        payload["selected_fields"] = selected_fields
    resp = client.post(f"/api/projects/{pid}/ai-tune/apply", json=payload)
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_safe_undo_restores_only_ai_fields_and_preserves_unrelated_manual_edits(
    tmp_path: Path,
) -> None:
    client, _store = _make_env(tmp_path)
    created = client.post("/api/projects", json={"name": "Original Song"}).json()
    pid = created["project_id"]
    orig_style = created["visual_components"]["spectrum"]["style"]
    orig_bloom = created["visual_components"]["effects"]["bloom_intensity"]

    _apply_tune_patch(
        client,
        pid,
        {
            "visual_components": {
                "spectrum": {"style": "particles"},
                "effects": {"bloom_intensity": 1.25},
            }
        },
    )

    # User manually edits UNRELATED fields after the AI apply
    after_ai = client.get(f"/api/projects/{pid}").json()
    manual_vc = json.loads(json.dumps(after_ai["visual_components"]))
    manual_vc["cover"]["shape"] = "circle"
    manual_vc["effects"]["bass_shake"] = 0.75
    patched = client.patch(
        f"/api/projects/{pid}",
        json={
            "name": "Manually Renamed",
            "visual_components": manual_vc,
            "track": {"title": "手动标题", "artist": "手动歌手"},
            "expected_edit_version": after_ai["edit_version"],
        },
    )
    assert patched.status_code == 200, patched.text

    undo = client.post(f"/api/projects/{pid}/ai-tune/undo")
    assert undo.status_code == 200, undo.text
    body = undo.json()
    assert body["reverted"] is True
    assert body["status"] == "reverted"
    assert body["can_undo"] is False
    assert set(body["restored_fields"]) == {
        "visual_components.spectrum.style",
        "visual_components.effects.bloom_intensity",
    }
    assert body["conflict_fields"] == []
    assert body["conflicts"] == []

    proj = body["project"]
    assert proj["visual_components"]["spectrum"]["style"] == orig_style
    assert proj["visual_components"]["effects"]["bloom_intensity"] == orig_bloom
    # Unrelated manual edits MUST be preserved!
    assert proj["visual_components"]["cover"]["shape"] == "circle"
    assert proj["visual_components"]["effects"]["bass_shake"] == 0.75
    assert proj["name"] == "Manually Renamed"
    assert proj["track"]["title"] == "手动标题"
    assert proj["track"]["artist"] == "手动歌手"
    assert set(proj["track"]["manual_fields"]) == {"title", "artist"}


def test_safe_undo_handles_ai_kickstart_preview_window_and_preserves_later_manual_edits(
    tmp_path: Path,
) -> None:
    client, _store = _make_env(tmp_path)
    pid = client.post("/api/projects", json={"name": "Kickstart Undo"}).json()["project_id"]
    upload = client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": ("starlight.wav", b"RIFF0000WAVEfmt ", "audio/wav")},
        data={"auto_analyze": "true"},
    )
    assert upload.status_code == 200, upload.text
    analyzed = upload.json()
    orig_window = analyzed["recommended_preview_window"]
    orig_style = analyzed["visual_components"]["spectrum"]["style"]

    apply_resp = client.post(
        f"/api/projects/{pid}/ai-kickstart/apply",
        json={
            "expected_edit_version": analyzed["edit_version"],
            "patch": {
                "visual_components": {"spectrum": {"style": "radial"}},
                "recommended_preview_window": {"start_sec": 12.0, "end_sec": 18.0},
            },
            "selected_fields": [
                "visual_components.spectrum.style",
                "recommended_preview_window",
            ],
            "authorized_sensitive_fields": [],
            "notes_action": "none",
            "source": "llm",
        },
    )
    assert apply_resp.status_code == 200, apply_resp.text
    after_ks = apply_resp.json()["project"]
    assert after_ks["recommended_preview_window"]["start_sec"] == 12.0

    # Later manual edits to unrelated fields
    manual_vc = json.loads(json.dumps(after_ks["visual_components"]))
    manual_vc["effects"]["chromatic_aberration"] = 0.08
    patched = client.patch(
        f"/api/projects/{pid}",
        json={"visual_components": manual_vc, "track": {"artist": "后来手改歌手"}},
    )
    assert patched.status_code == 200, patched.text

    undo = client.post(f"/api/projects/{pid}/ai-tune/undo").json()
    assert undo["reverted"] is True
    assert set(undo["restored_fields"]) == {
        "visual_components.spectrum.style",
        "recommended_preview_window",
    }
    proj = undo["project"]
    assert proj["visual_components"]["spectrum"]["style"] == orig_style
    assert proj["recommended_preview_window"] == orig_window
    assert proj["visual_components"]["effects"]["chromatic_aberration"] == 0.08
    assert proj["track"]["artist"] == "后来手改歌手"
    assert proj["track"]["manual_fields"] == ["artist"]


def test_safe_undo_restores_authorized_template_and_title_while_keeping_manual_artist(
    tmp_path: Path,
) -> None:
    client, _store = _make_env(tmp_path)
    created = client.post("/api/projects", json={"name": "Template Track Undo"}).json()
    pid = created["project_id"]

    _apply_tune_patch(
        client,
        pid,
        {
            "template_id": "anime-ambient",
            "track": {"title": "AI 新标题"},
        },
        selected_fields=["template_id", "track.title"],
        authorized_sensitive_fields=["template_id", "track.title"],
    )
    patched = client.patch(f"/api/projects/{pid}", json={"track": {"artist": "手改作者"}})
    assert patched.status_code == 200, patched.text

    undo = client.post(f"/api/projects/{pid}/ai-tune/undo").json()
    assert undo["reverted"] is True
    assert "template_id" in undo["restored_fields"]
    assert "track.title" in undo["restored_fields"]
    proj = undo["project"]
    assert proj["template_id"] == "cyber-hud"
    assert proj["track"]["title"] == ""
    assert proj["track"]["artist"] == "手改作者"
    assert proj["track"]["manual_fields"] == ["artist"]


def test_undo_blocks_all_writes_when_same_field_was_manually_modified(tmp_path: Path) -> None:
    client, _store = _make_env(tmp_path)
    created = client.post("/api/projects", json={"name": "Conflict Song"}).json()
    pid = created["project_id"]
    orig_bloom = created["visual_components"]["effects"]["bloom_intensity"]

    _apply_tune_patch(
        client,
        pid,
        {
            "visual_components": {
                "spectrum": {"style": "particles"},
                "effects": {"bloom_intensity": 1.25},
            }
        },
    )

    after_ai = client.get(f"/api/projects/{pid}").json()
    manual_vc = json.loads(json.dumps(after_ai["visual_components"]))
    manual_vc["effects"]["bloom_intensity"] = 1.8
    patched = client.patch(
        f"/api/projects/{pid}",
        json={
            "visual_components": manual_vc,
            "expected_edit_version": after_ai["edit_version"],
        },
    ).json()

    json_path = tmp_path / "projects" / pid / "project.json"
    bytes_before = json_path.read_bytes()

    undo_resp = client.post(f"/api/projects/{pid}/ai-tune/undo")
    assert undo_resp.status_code == 200, undo_resp.text
    body = undo_resp.json()
    assert body["reverted"] is False
    assert body["status"] == "conflict"
    assert body["can_undo"] is False
    assert body["restored_fields"] == []
    assert body["conflict_fields"] == ["visual_components.effects.bloom_intensity"]
    assert len(body["conflicts"]) == 1
    assert body["conflicts"][0] == {
        "field": "visual_components.effects.bloom_intensity",
        "label": "光学辉光强度",
        "ai_before": orig_bloom,
        "ai_after": 1.25,
        "current": 1.8,
    }
    assert "光学辉光强度" in body["message"]
    assert "visual_components.effects.bloom_intensity" in body["message"]

    # Zero write & no partial revert: spectrum.style stays "particles"
    assert json_path.read_bytes() == bytes_before
    persisted = client.get(f"/api/projects/{pid}").json()
    assert persisted["version"] == patched["version"]
    assert persisted["edit_version"] == patched["edit_version"]
    assert persisted["visual_components"]["spectrum"]["style"] == "particles"
    assert persisted["visual_components"]["effects"]["bloom_intensity"] == 1.8


def test_undo_reports_multiple_conflicting_fields_including_nested_rect(tmp_path: Path) -> None:
    client, _store = _make_env(tmp_path)
    pid = client.post("/api/projects", json={"name": "Multi Conflict"}).json()["project_id"]

    _apply_tune_patch(
        client,
        pid,
        {
            "visual_components": {
                "cover": {"rect": {"x": 0.04, "y": 0.05, "w": 0.18, "h": 0.32}},
                "spectrum": {"primary_color": "#38E4FF"},
            }
        },
    )

    after_ai = client.get(f"/api/projects/{pid}").json()
    manual_vc = json.loads(json.dumps(after_ai["visual_components"]))
    manual_vc["cover"]["rect"] = {"x": 0.12, "y": 0.05, "w": 0.18, "h": 0.32}
    manual_vc["spectrum"]["primary_color"] = "#FFAA00"
    patched = client.patch(f"/api/projects/{pid}", json={"visual_components": manual_vc})
    assert patched.status_code == 200, patched.text

    json_path = tmp_path / "projects" / pid / "project.json"
    bytes_before = json_path.read_bytes()

    body = client.post(f"/api/projects/{pid}/ai-tune/undo").json()
    assert body["reverted"] is False
    assert body["status"] == "conflict"
    assert set(body["conflict_fields"]) == {
        "visual_components.cover.rect",
        "visual_components.spectrum.primary_color",
    }
    assert json_path.read_bytes() == bytes_before


def test_duplicate_and_concurrent_undo_do_not_write_twice(tmp_path: Path) -> None:
    client, _store = _make_env(tmp_path)
    pid = client.post("/api/projects", json={"name": "Idempotent Undo"}).json()["project_id"]
    _apply_tune_patch(client, pid, {"visual_components": {"spectrum": {"style": "particles"}}})

    first = client.post(f"/api/projects/{pid}/ai-tune/undo").json()
    assert first["reverted"] is True
    assert first["status"] == "reverted"
    json_path = tmp_path / "projects" / pid / "project.json"
    bytes_after_first = json_path.read_bytes()
    ver_after_first = first["project"]["version"]
    edit_ver_after_first = first["project"]["edit_version"]

    second = client.post(f"/api/projects/{pid}/ai-tune/undo").json()
    assert second["reverted"] is False
    assert second["status"] == "nothing_to_undo"
    assert second["can_undo"] is False
    assert second["project"]["version"] == ver_after_first
    assert second["project"]["edit_version"] == edit_ver_after_first
    assert json_path.read_bytes() == bytes_after_first

    # Concurrent duplicate undo requests: strictly one writes
    pid2 = client.post("/api/projects", json={"name": "Concurrent Undo"}).json()["project_id"]
    applied = _apply_tune_patch(
        client, pid2, {"visual_components": {"spectrum": {"style": "bars"}}}
    )
    edit_before_undo = applied["project"]["edit_version"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(client.post, f"/api/projects/{pid2}/ai-tune/undo")
        f2 = pool.submit(client.post, f"/api/projects/{pid2}/ai-tune/undo")
        results = [f1.result().json(), f2.result().json()]

    assert sorted(r["reverted"] for r in results) == [False, True]
    assert sorted(r["status"] for r in results) == ["nothing_to_undo", "reverted"]
    assert client.get(f"/api/projects/{pid2}").json()["edit_version"] == edit_before_undo + 1


def test_legacy_snapshot_without_applied_changes_refuses_to_overwrite(tmp_path: Path) -> None:
    client, _store = _make_env(tmp_path)
    created = client.post("/api/projects", json={"name": "Legacy Snap"}).json()
    pid = created["project_id"]
    json_path = tmp_path / "projects" / pid / "project.json"
    raw = json.loads(json_path.read_text(encoding="utf-8"))
    raw["last_ai_tune_snapshot"] = {
        "template_id": "cyber-hud",
        "visual_components": created["visual_components"],
        "track": created["track"],
        "instruction": "legacy tune",
        "applied_changes": [],
    }
    raw["visual_components"]["cover"]["shape"] = "circle"
    json_path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
    bytes_before = json_path.read_bytes()

    body = client.post(f"/api/projects/{pid}/ai-tune/undo").json()
    assert body["reverted"] is False
    assert body["status"] == "conflict"
    assert json_path.read_bytes() == bytes_before
    assert body["project"]["visual_components"]["cover"]["shape"] == "circle"


def test_ai_apply_and_undo_are_isolated_across_projects(tmp_path: Path) -> None:
    client, _store = _make_env(tmp_path)
    proj_a = client.post("/api/projects", json={"name": "Project A"}).json()
    proj_b = client.post("/api/projects", json={"name": "Project B"}).json()
    pid_a, pid_b = proj_a["project_id"], proj_b["project_id"]

    _apply_tune_patch(client, pid_a, {"visual_components": {"spectrum": {"style": "particles"}}})
    a_after_apply = client.get(f"/api/projects/{pid_a}").json()
    a_json = tmp_path / "projects" / pid_a / "project.json"
    a_bytes_after_apply = a_json.read_bytes()

    _apply_tune_patch(client, pid_b, {"visual_components": {"spectrum": {"style": "bars"}}})
    # Applying AI changes on Project B must NOT touch Project A
    assert a_json.read_bytes() == a_bytes_after_apply

    a_before = a_after_apply

    # Undo on Project B must NOT touch Project A
    undo_b = client.post(f"/api/projects/{pid_b}/ai-tune/undo").json()
    assert undo_b["reverted"] is True
    assert (
        undo_b["project"]["visual_components"]["spectrum"]["style"]
        == (proj_b["visual_components"]["spectrum"]["style"])
    )
    assert a_json.read_bytes() == a_bytes_after_apply
    a_after_b = client.get(f"/api/projects/{pid_a}").json()
    assert a_after_b["version"] == a_before["version"]
    assert a_after_b["visual_components"]["spectrum"]["style"] == "particles"
    assert a_after_b["can_undo_ai_tune"] is True

    b_json = tmp_path / "projects" / pid_b / "project.json"
    b_bytes_after_undo = b_json.read_bytes()

    # Project A can still undo independently
    undo_a = client.post(f"/api/projects/{pid_a}/ai-tune/undo").json()
    assert undo_a["reverted"] is True
    assert (
        undo_a["project"]["visual_components"]["spectrum"]["style"]
        == (proj_a["visual_components"]["spectrum"]["style"])
    )
    assert b_json.read_bytes() == b_bytes_after_undo
