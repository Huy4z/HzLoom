"""Regression tests for preview cancellation, stall timeout, and PID tracking plumbing."""

from __future__ import annotations

import io
import math
import os
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from hzloom.api import create_app
from hzloom.preview_jobs import PreviewJobService
from hzloom.preview_service import BlenderPreviewRunner
from hzloom.process_control import ProcessCancelledError
from hzloom.project_store import FilesystemProjectStore
from hzloom.visual_components import VisualComponents

_FEATURES_JSON = (
    Path(__file__).parent
    / "fixtures"
    / "legacy"
    / "cases"
    / "legacy-analyzed"
    / "audio_features.json"
)


def _wav_bytes(duration_sec: float = 1.0, sr: int = 44100) -> bytes:
    n_samples = int(sr * duration_sec)
    t = np.arange(n_samples, dtype=np.float64) / sr
    sig = 0.2 * np.sin(2.0 * math.pi * 220.0 * t)
    buf = io.BytesIO()
    sf.write(
        buf,
        np.stack([sig, sig], axis=-1).astype(np.float32),
        sr,
        format="WAV",
        subtype="PCM_16",
    )
    return buf.getvalue()


def _create_analyzed_project(client: TestClient, name: str) -> str:
    pid = str(client.post("/api/projects", json={"name": name}).json()["project_id"])
    resp = client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": ("tone.wav", _wav_bytes(), "audio/wav")},
        data={"auto_analyze": "true"},
    )
    assert resp.status_code == 200
    return pid


def _poll_terminal(service: PreviewJobService, pid: str, job_id: str) -> Any:
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        job = service.get_job(pid, job_id)
        if job.status in {"completed", "failed", "cancelled"}:
            return job
        time.sleep(0.01)
    raise AssertionError("preview job did not become terminal")


class _CancellablePreviewRunner:
    def __init__(self, store: FilesystemProjectStore) -> None:
        self._store = store
        self.started = threading.Event()
        self.captured: dict[str, object] = {}
        self.seen_occupancies: list[str] = []

    def render_frame(self, **kwargs: Any) -> None:
        self.captured = dict(kwargs)
        callback = kwargs["on_process_started"]
        assert callable(callback)
        release = callback(os.getpid())
        assert callable(release)
        self.seen_occupancies = self._store.active_project_occupancies(kwargs["project_id"])
        self.started.set()
        cancel_event: threading.Event = kwargs["cancel_event"]
        assert cancel_event.wait(timeout=3.0)
        release()
        raise ProcessCancelledError("preview cancelled")

    def render_clip(self, **kwargs: Any) -> None:
        raise AssertionError(f"unexpected render_clip call: {kwargs}")


def test_preview_cancel_job_signals_runner_and_releases_occupancy(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    client = TestClient(create_app(store=store))
    pid = _create_analyzed_project(client, "Preview Cancel")
    runner = _CancellablePreviewRunner(store)
    service = PreviewJobService(store=store, runner=runner, stall_timeout_sec=0.25)

    response, _ = service.submit_frame_job(pid)
    assert runner.started.wait(timeout=3.0)
    assert runner.captured["stall_timeout_sec"] == 0.25
    assert any("PID" in reason for reason in runner.seen_occupancies)

    cancelling = service.cancel_job(pid, response.job_id)
    assert cancelling.status in {"cancelling", "cancelled"}
    done = _poll_terminal(service, pid, response.job_id)
    assert done.status == "cancelled"
    assert runner.captured["cancel_event"] is not None
    deadline = time.monotonic() + 3.0
    while store.active_project_occupancies(pid) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert store.active_project_occupancies(pid) == []


def _patch_preview_runner_calls(
    monkeypatch: pytest.MonkeyPatch, captured: dict[str, dict[str, object]]
) -> None:
    def _fake_single(**kwargs: object) -> None:
        captured["frame"] = dict(kwargs)
        output = kwargs["output_png"]
        assert isinstance(output, Path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"\x89PNG\r\n\x1a\nFRAME")

    def _fake_sequence(**kwargs: object) -> tuple[list[Path], object]:
        captured["clip"] = dict(kwargs)
        return [], object()

    def _fake_encode(**kwargs: object) -> object:
        captured["encode"] = dict(kwargs)
        return object()

    monkeypatch.setattr("hzloom.preview_service.render_single_frame", _fake_single)
    monkeypatch.setattr("hzloom.preview_service.render_frame_sequence", _fake_sequence)
    monkeypatch.setattr("hzloom.preview_service.encode_frames_nvenc", _fake_encode)


def _fake_prepare_overlay(**_kwargs: Any) -> tuple[Any, Any]:
    return object(), object()


def test_blender_preview_runner_plumbs_cancellation_into_frame_render(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = BlenderPreviewRunner()
    monkeypatch.setattr(runner, "_prepare_preview_overlay", _fake_prepare_overlay)
    captured: dict[str, dict[str, object]] = {}
    _patch_preview_runner_calls(monkeypatch, captured)
    cancel = threading.Event()
    callback = lambda pid: None  # noqa: E731

    runner.render_frame(
        project_id="p",
        template_id="cyber-hud",
        components=VisualComponents(),
        audio_path=tmp_path / "a.wav",
        audio_features_path=_FEATURES_JSON,
        cover_path=None,
        background_path=None,
        output_png=tmp_path / "out.png",
        frame_time_sec=0.5,
        width=320,
        height=180,
        cancel_event=cancel,
        stall_timeout_sec=1.5,
        on_process_started=callback,
    )
    assert captured["frame"]["cancel_event"] is cancel
    assert captured["frame"]["stall_timeout_sec"] == 1.5
    assert captured["frame"]["on_process_started"] is callback


def test_blender_preview_runner_plumbs_cancellation_into_clip_render_and_encode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = BlenderPreviewRunner()
    monkeypatch.setattr(runner, "_prepare_preview_overlay", _fake_prepare_overlay)
    captured: dict[str, dict[str, object]] = {}
    _patch_preview_runner_calls(monkeypatch, captured)
    cancel = threading.Event()
    callback = lambda pid: None  # noqa: E731

    runner.render_clip(
        project_id="p",
        template_id="cyber-hud",
        components=VisualComponents(),
        audio_path=tmp_path / "a.wav",
        audio_features_path=_FEATURES_JSON,
        cover_path=None,
        background_path=None,
        output_mp4=tmp_path / "out.mp4",
        start_sec=0.0,
        duration_sec=1.0,
        width=320,
        height=180,
        fps=30,
        cancel_event=cancel,
        stall_timeout_sec=1.5,
        on_process_started=callback,
    )
    assert captured["clip"]["cancel_event"] is cancel
    assert captured["encode"]["cancel_event"] is cancel
    assert captured["encode"]["stall_timeout_sec"] == 1.5
    assert captured["encode"]["on_process_started"] is callback
