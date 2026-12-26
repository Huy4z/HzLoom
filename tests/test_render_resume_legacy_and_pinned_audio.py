"""Pinned audio snapshot, legacy frame compatibility, and inspection mismatch tests."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from test_render_resume_and_recovery import (
    _create_project_with_audio,
    _png_bytes,
    _ResumeRecordingRunner,
    _wait_terminal,
)

from hzloom.api import create_app
from hzloom.asset_leases import acquire_analyzed_project_inputs
from hzloom.project_models import RenderState
from hzloom.project_store import FilesystemProjectStore
from hzloom.render_artifacts import compute_render_fingerprint
from hzloom.render_inspection import inspect_project_resumability
from hzloom.render_manifest import (
    RenderEnvironmentSignature,
    describe_input_mismatch,
)
from hzloom.render_models import FullRenderRequest
from hzloom.render_resume import _build_request_signature, resolve_render_frames_plan
from hzloom.scene_source import resolve_project_scene_binding

_REQUEST = {"preset": "1080p30", "width": 320, "height": 180, "fps": 15}
_TOTAL_FRAMES = 15


def _optional_asset(store: FilesystemProjectStore, pid: str, relpath: str | None) -> Path | None:
    if not relpath:
        return None
    path = store.resolve_asset_path(pid, relpath)
    return path if path.is_file() else None


def _legacy_fingerprint(store: FilesystemProjectStore, pid: str) -> str:
    project = store.get(pid)
    assert project.assets.audio_relpath is not None
    return compute_render_fingerprint(
        preset="1080p30",
        width=320,
        height=180,
        fps=15,
        project=project,
        audio_path=store.resolve_asset_path(pid, project.assets.audio_relpath),
        cover_path=_optional_asset(store, pid, project.assets.cover_relpath),
        background_path=_optional_asset(store, pid, project.assets.effective_background_relpath),
        custom_scene_blend=None,
    )


def _seed_legacy_frames(
    store: FilesystemProjectStore, pid: str, *, fingerprint_token: str | None
) -> Path:
    frames_dir = store.resolve_asset_path(pid, "render/frames_1080p30")
    frames_dir.mkdir(parents=True, exist_ok=True)
    for idx in range(1, _TOTAL_FRAMES + 1):
        (frames_dir / f"frame_{idx:05d}.png").write_bytes(_png_bytes((320, 180)))
    if fingerprint_token is not None:
        (frames_dir / ".render_fingerprint").write_text(fingerprint_token, encoding="utf-8")
    return frames_dir


def test_render_resume_returns_immutable_bound_audio_snapshot(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    client = TestClient(create_app(store=store, render_runner=_ResumeRecordingRunner()))
    pid = _create_project_with_audio(client, duration_sec=1.0)
    inputs = acquire_analyzed_project_inputs(
        store,
        pid,
        holder="test pin",
        audio_missing_msg="missing audio",
        features_missing_msg="missing features",
        files_missing_msg="missing files",
    )
    try:
        _, scene_binding = resolve_project_scene_binding(store, pid)
        sig = _build_request_signature(
            request=FullRenderRequest(preset="1080p30", width=320, height=180, fps=15),
            inputs=inputs,
            duration_sec=1.0,
            binding=scene_binding,
            render_env=RenderEnvironmentSignature(),
            templates_root=None,
        )
        original_audio = inputs.audio_path.read_bytes()
        plan = resolve_render_frames_plan(
            store=store,
            project_id=pid,
            job_id="job-pin",
            inputs=sig,
            audio_path=inputs.audio_path,
            resume=False,
            png_compression=15,
        )
        assert plan.audio_path.name == "bound_audio.wav"
        assert plan.audio_path != inputs.audio_path
        assert plan.audio_path.read_bytes() == original_audio
        assert plan.manifest is not None
        assert plan.manifest.bound_audio_filename == "bound_audio.wav"
        assert (plan.manifest.png_compression, plan.manifest.png_compression_levels) == (15, [15])
        inputs.audio_path.write_bytes(b"changed-after-pinning")
        assert plan.audio_path.read_bytes() == original_audio
    finally:
        inputs.lease.release()


class _MutatingAudioRunner(_ResumeRecordingRunner):
    def __init__(self, original_audio_path: Path) -> None:
        super().__init__()
        self._original_audio_path = original_audio_path
        self.rendered_audio_bytes: list[bytes] = []

    def render_frames(self, **kwargs: Any) -> tuple[int, int]:
        audio_path: Path = kwargs["audio_path"]
        self.rendered_audio_bytes.append(audio_path.read_bytes())
        self._original_audio_path.write_bytes(b"mutated-original-after-pin")
        return super().render_frames(**kwargs)


def test_render_and_encode_use_pinned_audio_even_if_original_changes(tmp_path: Path) -> None:
    from test_render_resume_and_recovery import _wav_bytes

    store = FilesystemProjectStore(tmp_path / "projects")
    original_audio = _wav_bytes(1.0, freq_hz=220.0)
    client = TestClient(create_app(store=store, render_runner=_ResumeRecordingRunner()))
    pid = _create_project_with_audio(client, duration_sec=1.0, freq_hz=220.0)
    audio_path = store.resolve_asset_path(pid, "inputs/audio.wav")
    runner = _MutatingAudioRunner(audio_path)
    client = TestClient(create_app(store=store, render_runner=runner))
    resp = client.post(f"/api/projects/{pid}/render", json=_REQUEST)
    assert resp.status_code == 202
    done = _wait_terminal(client, pid)
    assert done["render_state"]["status"] == "completed"
    assert runner.rendered_audio_bytes == [original_audio]
    assert runner.encoded_audio_bytes == [original_audio]
    assert audio_path.read_bytes() == b"mutated-original-after-pin"


def test_unmanifested_legacy_frames_require_matching_fingerprint(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    runner = _ResumeRecordingRunner()
    client = TestClient(create_app(store=store, render_runner=runner))
    pid = _create_project_with_audio(client, duration_sec=1.0)
    _seed_legacy_frames(store, pid, fingerprint_token=None)
    req = {**_REQUEST, "encode_only": True}
    rejected = client.post(f"/api/projects/{pid}/render", json=req)
    assert rejected.status_code == 409
    assert rejected.json()["code"] == "encode_legacy_unverified"

    resumed = client.post(f"/api/projects/{pid}/render", json={**_REQUEST, "resume": True})
    assert resumed.status_code == 202
    done = _wait_terminal(client, pid)["render_state"]
    assert done["status"] == "completed"
    assert done["skipped_frames"] == 0
    assert done["frames_dir_relpath"] != "render/frames_1080p30"


def test_mismatched_legacy_fingerprint_is_rejected_but_matching_is_reused(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    store = FilesystemProjectStore(root)
    client = TestClient(create_app(store=store, render_runner=_ResumeRecordingRunner()))
    pid = _create_project_with_audio(client, duration_sec=1.0)
    frames_dir = _seed_legacy_frames(store, pid, fingerprint_token="stale-wrong-fingerprint")
    store.update(
        pid,
        lambda p: p.model_copy(
            update={
                "render_state": RenderState(
                    preset="1080p30",
                    width=320,
                    height=180,
                    fps=15,
                    total_frames=_TOTAL_FRAMES,
                    frames_dir_relpath="render/frames_1080p30",
                )
            }
        ),
        bump_edit_version=False,
    )
    insp = inspect_project_resumability(
        store,
        store.get(pid),
        render_env=RenderEnvironmentSignature(),
    )
    assert insp.recovery_status == "not_resumable"
    assert insp.can_resume is False and insp.can_encode_only is False
    assert (frames_dir / ".render_fingerprint").read_text().strip() == "stale-wrong-fingerprint"

    token = _legacy_fingerprint(store, pid)
    (frames_dir / ".render_fingerprint").write_text(token, encoding="utf-8")
    insp_ok = inspect_project_resumability(
        store,
        store.get(pid),
        render_env=RenderEnvironmentSignature(),
    )
    assert insp_ok.recovery_status == "encode_ready"
    assert insp_ok.can_encode_only is True
    runner = _ResumeRecordingRunner()
    api = TestClient(create_app(store=store, render_runner=runner))
    response = api.post(f"/api/projects/{pid}/render", json={**_REQUEST, "encode_only": True})
    assert response.status_code == 202
    done = _wait_terminal(api, pid)
    assert done["render_state"]["status"] == "completed"
    assert runner.render_calls == []
    assert (frames_dir / "bound_audio.wav").is_file()


def test_legacy_fingerprint_matching_adopts_frames_while_mismatch_renders_fresh(
    tmp_path: Path,
) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    seed_client = TestClient(create_app(store=store))
    pid_bad = _create_project_with_audio(seed_client, name="Stale Legacy", duration_sec=1.0)
    _seed_legacy_frames(store, pid_bad, fingerprint_token="stale-token-other-inputs")
    pid_ok = _create_project_with_audio(seed_client, name="Matching Legacy", duration_sec=1.0)
    frames_ok = _seed_legacy_frames(store, pid_ok, fingerprint_token=None)
    (frames_ok / ".render_fingerprint").write_text(_legacy_fingerprint(store, pid_ok))

    runner = _ResumeRecordingRunner()
    client = TestClient(create_app(store=store, render_runner=runner))
    assert (
        client.post(
            f"/api/projects/{pid_bad}/render", json={**_REQUEST, "resume": True}
        ).status_code
        == 202
    )
    done_bad = _wait_terminal(client, pid_bad)["render_state"]
    assert done_bad["status"] == "completed"
    assert done_bad["skipped_frames"] == 0
    assert done_bad["frames_dir_relpath"] != "render/frames_1080p30"

    runner.rendered_indices.clear()
    assert (
        client.post(f"/api/projects/{pid_ok}/render", json={**_REQUEST, "resume": True}).status_code
        == 202
    )
    done_ok = _wait_terminal(client, pid_ok)["render_state"]
    assert (done_ok["status"], done_ok["skipped_frames"]) == ("completed", 15)
    assert done_ok["frames_dir_relpath"] == "render/frames_1080p30"
    assert runner.rendered_indices == []


def test_describe_input_mismatch_covers_duration_and_audio_size() -> None:
    from hzloom.render_manifest import RenderInputSignature

    base = RenderInputSignature(
        preset="1080p30",
        width=320,
        height=180,
        fps=15,
        duration_sec=1.0,
        total_frames=15,
        template_id="cyber-hud",
        audio_sha256="abc",
        audio_size=100,
        visual_components_sha256="vc",
        track_metadata_sha256="tr",
    )
    changed = base.model_copy(update={"duration_sec": 1.5, "audio_size": 200, "total_frames": 22})
    reasons = describe_input_mismatch(base, changed)
    assert any("音频" in reason for reason in reasons)
    assert any("时长" in reason for reason in reasons)
