"""HTTP API seam tests for Spec #34 #47: AI kickstart propose/apply, notes & manual independence."""

from __future__ import annotations

import io
import json
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from PIL import Image

from hzloom.api import create_app
from hzloom.llm_gateway import LlmConfig, LlmGatewayError, LlmTestResult
from hzloom.llm_settings import FilesystemLlmSettingsStore
from hzloom.models import AudioFeatures, ClimaxWindow, TrackMetadata
from hzloom.output_verification import OutputVerificationResult
from hzloom.project_store import FilesystemProjectStore
from hzloom.visual_components import VisualComponents


class _StubGateway:
    """Controllable LLM gateway stub at the outer HTTP boundary."""

    def __init__(
        self, *, responses: list[str] | None = None, error: Exception | None = None
    ) -> None:
        self._responses = list(responses or [])
        self._error = error
        self.calls: list[dict[str, Any]] = []

    def test_connection(self, config: LlmConfig, api_key: str) -> LlmTestResult:
        return LlmTestResult(ok=True, model=config.model, latency_ms=5, message="OK")

    def chat_completion(
        self, config: LlmConfig, api_key: str, *, system_prompt: str, user_prompt: str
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


class _FakePreviewRunner:
    def render_frame(self, *, output_png: Path, **_kwargs: Any) -> None:
        output_png.parent.mkdir(parents=True, exist_ok=True)
        buf = io.BytesIO()
        Image.new("RGB", (320, 180), color=(24, 96, 180)).save(buf, format="PNG")
        output_png.write_bytes(buf.getvalue())

    def render_clip(self, *, output_mp4: Path, **_kwargs: Any) -> None:
        output_mp4.parent.mkdir(parents=True, exist_ok=True)
        output_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42clip")


class _FakeRenderRunner:
    def render_frames(
        self,
        *,
        frames_dir: Path,
        width: int,
        height: int,
        fps: int,
        duration_sec: float,
        on_progress: Callable[[int, int, int], None],
        **_kwargs: Any,
    ) -> tuple[int, int]:
        frames_dir.mkdir(parents=True, exist_ok=True)
        total = max(1, min(3, int(round(duration_sec * fps))))
        buf = io.BytesIO()
        Image.new("RGB", (width, height), color=(16, 48, 96)).save(buf, format="PNG")
        png_bytes = buf.getvalue()
        for idx in range(1, total + 1):
            (frames_dir / f"frame_{idx:05d}.png").write_bytes(png_bytes)
            on_progress(idx, total, 0)
        return total, 0

    def encode_mp4(self, *, output_mp4: Path, **_kwargs: Any) -> None:
        output_mp4.parent.mkdir(parents=True, exist_ok=True)
        output_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42final")


class _FakeVerifier:
    def verify_mp4(
        self,
        *,
        mp4_path: Path,
        expected_width: int,
        expected_height: int,
        expected_fps: int,
        expected_duration_sec: float,
        cancel_event: threading.Event,
        on_process_started: Callable[[int], Callable[[], None] | None] | None = None,
    ) -> OutputVerificationResult:
        del mp4_path, cancel_event, on_process_started
        return OutputVerificationResult(
            width=expected_width,
            height=expected_height,
            fps=float(expected_fps),
            nb_video_frames=3,
            duration_sec=expected_duration_sec,
            summary="verified-stub",
        )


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
            title="Raw_Filename_FINAL_v3",
            artist="Filename_Artist",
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


def _make_env(
    tmp_path: Path,
    *,
    responses: list[str] | None = None,
    error: Exception | None = None,
    configure_llm: bool = True,
    auto_kickstart: bool = False,
    with_render_stubs: bool = False,
) -> tuple[TestClient, FilesystemProjectStore, _StubGateway]:
    store = FilesystemProjectStore(tmp_path / "projects")
    settings_store = FilesystemLlmSettingsStore(tmp_path / "config")
    gateway = _StubGateway(responses=responses, error=error)
    app = create_app(
        store=store,
        analyzer=_stub_analyzer,
        preview_runner=_FakePreviewRunner() if with_render_stubs else None,
        render_runner=_FakeRenderRunner() if with_render_stubs else None,
        render_verifier=_FakeVerifier() if with_render_stubs else None,
        llm_settings_store=settings_store,
        llm_gateway=gateway,
    )
    client = TestClient(app)
    if configure_llm:
        client.put(
            "/api/llm/config",
            json={
                "base_url": "https://api.deepseek.com/v1",
                "model": "deepseek-chat",
                "api_key": "sk-secret-ks-9999",
                "auto_kickstart": auto_kickstart,
            },
        )
    return client, store, gateway


def _sample_kickstart_reply(*, template_id: str = "anime-ambient") -> str:
    return json.dumps(
        {
            "template_id": template_id,
            "visual_components": {
                "cover": {"shape": "circle", "glow_enabled": True},
                "spectrum": {"style": "radial", "primary_color": "#1E88E5"},
            },
            "track": {"title": "AI Cleaned Title", "artist": "AI Artist", "genre": "Synthwave"},
            "recommended_preview_window": {"start_sec": 22.0, "end_sec": 28.5},
            "rationale": "夜景氛围电音推荐使用插画模板与圆环频谱。",
            "publishing_notes": {
                "titles": ["【音乐可视化】AI 推荐标题"],
                "description": "AI 宣发简介草稿",
                "tags": ["Synthwave", "音乐可视化"],
                "cover_ideas": ["圆形封面居中"],
            },
        },
        ensure_ascii=False,
    )


def _upload_audio(client: TestClient, pid: str) -> dict[str, Any]:
    resp = client.post(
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
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_kickstart_propose_is_non_mutating_protects_hand_edits_and_returns_notes_draft(
    tmp_path: Path,
) -> None:
    client, _store, gateway = _make_env(tmp_path, responses=[_sample_kickstart_reply()])
    pid = client.post("/api/projects", json={"name": "Midnight"}).json()["project_id"]
    client.patch(f"/api/projects/{pid}", json={"track": {"title": "手写不可覆盖标题"}})
    client.put(f"/api/projects/{pid}/notes", json={"content": "我的手写笔记"})
    analyzed = _upload_audio(client, pid)

    resp = client.post(f"/api/projects/{pid}/ai-kickstart/propose")
    assert resp.status_code == 200, resp.text
    prop = resp.json()
    assert (prop["status"], prop["source"], prop["can_apply"]) == ("ready", "llm", True)
    assert prop["base_edit_version"] == analyzed["edit_version"]
    assert prop["base_notes_version"] == analyzed["notes_version"]
    assert prop["existing_notes_non_empty"] is True
    assert "AI 推荐标题" in prop["notes_draft"]
    assert "track.title" in prop["protected_fields"]

    diff_fields = {d["field"]: d for d in prop["diffs"]}
    assert "track.title" not in diff_fields
    assert diff_fields["template_id"]["sensitive"] is True
    assert diff_fields["template_id"]["default_selected"] is False
    assert diff_fields["track.artist"]["sensitive"] is True
    assert diff_fields["track.artist"]["default_selected"] is False
    assert diff_fields["visual_components.spectrum.style"]["default_selected"] is False
    assert diff_fields["visual_components.background.mode"]["default_selected"] is False

    assert client.get(f"/api/projects/{pid}").json()["edit_version"] == analyzed["edit_version"]
    assert client.get(f"/api/projects/{pid}/notes").json()["content"] == "我的手写笔记"
    sent = gateway.calls[-1]["system_prompt"] + gateway.calls[-1]["user_prompt"]
    assert "sk-secret-ks-9999" not in sent
    assert str(tmp_path) not in sent


def test_kickstart_apply_checks_notes_version_before_writing(tmp_path: Path) -> None:
    client, _store, _gateway = _make_env(
        tmp_path, responses=[_sample_kickstart_reply(template_id="cyber-hud")]
    )
    pid = client.post("/api/projects", json={"name": "Notes Guard"}).json()["project_id"]
    client.put(f"/api/projects/{pid}/notes", json={"content": "原有手写宣发笔记"})
    _upload_audio(client, pid)
    prop = client.post(f"/api/projects/{pid}/ai-kickstart/propose").json()

    applied = client.post(
        f"/api/projects/{pid}/ai-kickstart/apply",
        json={
            "expected_edit_version": prop["base_edit_version"],
            "expected_notes_version": prop["base_notes_version"],
            "patch": prop["patch"],
            "selected_fields": ["visual_components.spectrum.style"],
            "authorized_sensitive_fields": [],
            "notes_action": "none",
            "notes_draft": prop["notes_draft"],
        },
    )
    assert applied.status_code == 200, applied.text
    assert applied.json()["notes_written"] is False
    assert client.get(f"/api/projects/{pid}/notes").json()["content"] == "原有手写宣发笔记"

    client.put(f"/api/projects/{pid}/notes", json={"content": "最新手写笔记"})
    stale = client.post(
        f"/api/projects/{pid}/ai-kickstart/apply",
        json={
            "expected_edit_version": applied.json()["project"]["edit_version"],
            "expected_notes_version": prop["base_notes_version"],
            "patch": prop["patch"],
            "selected_fields": ["visual_components.cover.shape"],
            "authorized_sensitive_fields": [],
            "notes_action": "append",
            "notes_draft": prop["notes_draft"],
        },
    )
    assert stale.status_code == 409
    assert stale.json()["code"] == "notes_edit_conflict"
    assert (
        client.get(f"/api/projects/{pid}").json()["visual_components"]["cover"]["shape"] == "square"
    )


def test_kickstart_apply_explicit_notes_append_and_replace(tmp_path: Path) -> None:
    client, _store, _gateway = _make_env(tmp_path, responses=[_sample_kickstart_reply()])
    pid = client.post("/api/projects", json={"name": "Notes Append"}).json()["project_id"]
    manual_note = client.put(f"/api/projects/{pid}/notes", json={"content": "最新手写笔记"}).json()
    analyzed = _upload_audio(client, pid)
    prop = client.post(f"/api/projects/{pid}/ai-kickstart/propose").json()

    appended = client.post(
        f"/api/projects/{pid}/ai-kickstart/apply",
        json={
            "expected_edit_version": analyzed["edit_version"],
            "expected_notes_version": manual_note["notes_version"],
            "patch": {},
            "selected_fields": [],
            "notes_action": "append",
            "notes_draft": prop["notes_draft"],
        },
    )
    assert appended.status_code == 200, appended.text
    combined = client.get(f"/api/projects/{pid}/notes").json()["content"]
    assert combined.startswith("最新手写笔记") and "AI 推荐标题" in combined

    replaced = client.post(
        f"/api/projects/{pid}/ai-kickstart/apply",
        json={
            "expected_edit_version": appended.json()["project"]["edit_version"],
            "expected_notes_version": appended.json()["notes"]["notes_version"],
            "patch": {},
            "selected_fields": [],
            "notes_action": "replace",
            "notes_draft": "# 替换后的宣发笔记\n",
        },
    )
    assert replaced.status_code == 200
    assert client.get(f"/api/projects/{pid}/notes").json()["content"] == "# 替换后的宣发笔记\n"


def test_auto_kickstart_protects_hand_edits_existing_notes_and_never_auto_writes_on_failure(
    tmp_path: Path,
) -> None:
    client_err, _store_err, _gw_err = _make_env(
        tmp_path / "err", error=LlmGatewayError("Request timed out"), auto_kickstart=True
    )
    pid_err = client_err.post("/api/projects", json={"name": "Timeout Track"}).json()["project_id"]
    client_err.patch(f"/api/projects/{pid_err}", json={"track": {"title": "手填标题"}})
    client_err.put(f"/api/projects/{pid_err}/notes", json={"content": "手写笔记"})
    res_err = _upload_audio(client_err, pid_err)
    assert res_err["ai_kickstart"]["status"] == "fallback"
    assert res_err["ai_kickstart"]["source"] == "deterministic_fallback"
    assert "Request timed out" in (res_err["ai_kickstart"]["warning"] or "")
    assert res_err["steps"]["ai_kickstart"] == "pending"
    assert res_err["template_id"] == "cyber-hud"
    assert res_err["track"]["title"] == "手填标题"
    assert client_err.get(f"/api/projects/{pid_err}/notes").json()["content"] == "手写笔记"

    client_ok, _store_ok, _gw_ok = _make_env(
        tmp_path / "ok", responses=[_sample_kickstart_reply()], auto_kickstart=True
    )
    pid_ok = client_ok.post("/api/projects", json={"name": "Protected Auto"}).json()["project_id"]
    client_ok.patch(f"/api/projects/{pid_ok}", json={"track": {"title": "保留我的标题"}})
    client_ok.put(f"/api/projects/{pid_ok}/notes", json={"content": "保留我的笔记"})
    res_ok = _upload_audio(client_ok, pid_ok)
    assert res_ok["ai_kickstart"]["status"] == "applied"
    assert res_ok["template_id"] == "anime-ambient"
    assert res_ok["track"]["title"] == "保留我的标题"
    assert res_ok["track"]["artist"] == "AI Artist"
    assert client_ok.get(f"/api/projects/{pid_ok}/notes").json()["content"] == "保留我的笔记"


def test_auto_kickstart_skips_non_default_customized_project(tmp_path: Path) -> None:
    client, _store, gateway = _make_env(
        tmp_path, responses=[_sample_kickstart_reply()], auto_kickstart=True
    )
    proj = client.post("/api/projects", json={"name": "Customized"}).json()
    pid = proj["project_id"]
    custom_vc = json.loads(json.dumps(proj["visual_components"]))
    custom_vc["spectrum"]["style"] = "bars"
    client.patch(f"/api/projects/{pid}", json={"visual_components": custom_vc})

    uploaded = _upload_audio(client, pid)
    assert uploaded["visual_components"]["spectrum"]["style"] == "bars"
    assert uploaded["ai_kickstart"]["status"] == "not_run"
    assert len(gateway.calls) == 0


def test_kickstart_propose_unconfigured_and_timeout_never_commit(tmp_path: Path) -> None:
    client, _store, _gw = _make_env(
        tmp_path, error=LlmGatewayError("Network unreachable"), configure_llm=False
    )
    pid = client.post("/api/projects", json={"name": "Offline Song"}).json()["project_id"]
    analyzed = _upload_audio(client, pid)
    base_edit_ver = analyzed["edit_version"]

    unconf = client.post(f"/api/projects/{pid}/ai-kickstart/propose")
    assert unconf.status_code == 200
    assert unconf.json()["status"] == "unconfigured"
    assert unconf.json()["source"] == "deterministic_fallback"
    assert client.get(f"/api/projects/{pid}").json()["edit_version"] == base_edit_ver

    client.put(
        "/api/llm/config",
        json={"base_url": "http://127.0.0.1:9999/v1", "model": "offline", "api_key": "sk-off-1234"},
    )
    failed = client.post(f"/api/projects/{pid}/ai-kickstart/propose")
    assert failed.status_code == 200
    assert failed.json()["status"] == "fallback"
    assert "Network unreachable" in (failed.json()["warning"] or "")
    assert client.get(f"/api/projects/{pid}").json()["edit_version"] == base_edit_ver


def test_manual_edit_preview_and_export_complete_independently_when_ai_fails(
    tmp_path: Path,
) -> None:
    client, _store, _gw = _make_env(
        tmp_path,
        error=LlmGatewayError("Gateway timeout"),
        configure_llm=True,
        with_render_stubs=True,
    )
    pid = client.post("/api/projects", json={"name": "Manual Solo"}).json()["project_id"]
    analyzed = _upload_audio(client, pid)

    # AI tune fails with timeout -> project untouched
    tune_err = client.post(f"/api/projects/{pid}/ai-tune/propose", json={"instruction": "换颜色"})
    assert tune_err.status_code == 200
    assert (tune_err.json()["status"], tune_err.json()["can_apply"]) == ("error", False)

    # Manual edit + notes + frame preview + full MP4 export all succeed end-to-end
    vc = VisualComponents.model_validate(analyzed["visual_components"]).model_dump()
    vc["spectrum"]["style"] = "bars"
    saved = client.patch(
        f"/api/projects/{pid}",
        json={"visual_components": vc, "expected_edit_version": analyzed["edit_version"]},
    )
    assert saved.status_code == 200
    notes = client.put(
        f"/api/projects/{pid}/notes",
        json={"content": "纯手动笔记", "expected_notes_version": analyzed["notes_version"]},
    )
    assert notes.status_code == 200
    preview = client.post(f"/api/projects/{pid}/preview/frame", json={"width": 320, "height": 180})
    assert preview.status_code == 200
    assert client.get(preview.json()["url"]).status_code == 200

    started = client.post(
        f"/api/projects/{pid}/render", json={"preset": "1080p30", "width": 320, "height": 180}
    )
    assert started.status_code == 202
    deadline = time.monotonic() + 5.0
    final_state: dict[str, Any] = {}
    while time.monotonic() < deadline:
        final_state = client.get(f"/api/projects/{pid}/render").json()["render_state"]
        if final_state["status"] in {"completed", "failed", "cancelled"}:
            break
        time.sleep(0.02)
    assert final_state["status"] == "completed"
    assert client.get(final_state["output_url"]).status_code == 200
