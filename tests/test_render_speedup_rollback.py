"""End-to-end API & RenderService tests for per-path speedup policy and legacy rollback."""

from __future__ import annotations

import functools
import io
import math
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import numpy as np
import soundfile as sf
from fastapi.testclient import TestClient
from PIL import Image

from hzloom.api import create_app
from hzloom.llm_settings import FilesystemLlmSettingsStore
from hzloom.project_models import CreateProjectRequest, RenderPresetId, RenderState
from hzloom.project_service import ProjectService, UploadedPayload
from hzloom.project_store import FilesystemProjectStore
from hzloom.render_manifest import load_render_manifest
from hzloom.render_models import FullRenderRequest
from hzloom.render_service import RenderService, is_valid_png_frame
from hzloom.render_speedup_policy import (
    BENCHMARK_REPORT_PATH,
    DEFAULT_RENDER_SPEEDUP_POLICY,
    LEGACY_RENDER_SPEEDUP_POLICY,
    PathQualificationEvidence,
    RenderSpeedupPathRule,
    RenderSpeedupPolicy,
)
from hzloom.scene_source import SceneSource
from hzloom.timeline_mapping import DEFAULT_PNG_COMPRESSION
from hzloom.visual_components import VisualComponents

_MP4_V1 = b"\x00\x00\x00\x18ftypmp42" + b"V1_LEGACY_OK" * 16
_MP4_V2 = b"\x00\x00\x00\x18ftypmp42" + b"V2_RESUMED__" * 16


def _synth_wav_bytes(duration_sec: float = 2.0, sr: int = 44100) -> bytes:
    n_samples = int(sr * duration_sec)
    t = np.arange(n_samples, dtype=np.float64) / sr
    sig = 0.25 * np.sin(2.0 * math.pi * 220.0 * t)
    stereo = np.stack([sig, sig], axis=-1).astype(np.float32)
    buf = io.BytesIO()
    sf.write(buf, stereo, sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


@functools.lru_cache(maxsize=8)
def _cached_png_bytes(width: int, height: int, compress_level: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color=(32, 96, 192)).save(
        buf, format="PNG", compress_level=compress_level
    )
    return buf.getvalue()


def _write_png(path: Path, size: tuple[int, int], compress_level: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_cached_png_bytes(size[0], size[1], compress_level))


class _SpyRenderRunner:
    """Deterministic FullRenderRunner recording png_compression and rendered frame indices."""

    def __init__(
        self,
        *,
        cancel_after_frame: int | None = None,
        mp4_payload: bytes = _MP4_V1,
    ) -> None:
        self.seen_compressions: list[int] = []
        self.rendered_indices: list[int] = []
        self.encode_calls: int = 0
        self.cancel_after_frame = cancel_after_frame
        self.mp4_payload = mp4_payload
        self._active_compression = DEFAULT_PNG_COMPRESSION

    @contextmanager
    def execution_context(
        self,
        *,
        stall_timeout_sec: float = 180.0,
        terminate_grace_sec: float = 10.0,
        on_process_started: Callable[[int], Callable[[], None] | None] | None = None,
        on_encode_progress: Callable[[int, float], None] | None = None,
        png_compression: int = DEFAULT_PNG_COMPRESSION,
    ) -> Iterator[None]:
        del stall_timeout_sec, terminate_grace_sec, on_process_started, on_encode_progress
        prev = self._active_compression
        self._active_compression = png_compression
        try:
            yield
        finally:
            self._active_compression = prev

    def render_frames(
        self,
        *,
        project_id: str,
        template_id: str,
        components: VisualComponents,
        audio_path: Path,
        audio_features_path: Path,
        cover_path: Path | None,
        background_path: Path | None,
        frames_dir: Path,
        width: int,
        height: int,
        fps: int,
        duration_sec: float,
        resume: bool,
        cancel_event: threading.Event,
        on_progress: Callable[[int, int, int], None],
        custom_scene_blend: Path | None = None,
    ) -> tuple[int, int]:
        del project_id, template_id, components, audio_path, audio_features_path
        del cover_path, background_path, custom_scene_blend
        self.seen_compressions.append(self._active_compression)
        total = max(1, int(round(duration_sec * fps)))
        compress_level = 0 if self._active_compression <= 11 else 1
        completed = 0
        skipped = 0
        for idx in range(1, total + 1):
            if cancel_event.is_set():
                raise InterruptedError("cancelled")
            frame_path = frames_dir / f"frame_{idx:05d}.png"
            if resume and is_valid_png_frame(frame_path, expected_size=(width, height)):
                skipped += 1
                completed += 1
                on_progress(completed, total, skipped)
                continue
            _write_png(frame_path, size=(width, height), compress_level=compress_level)
            self.rendered_indices.append(idx)
            completed += 1
            on_progress(completed, total, skipped)
            if self.cancel_after_frame is not None and idx >= self.cancel_after_frame:
                (frames_dir / f"frame_{idx + 1:05d}.part.png").write_bytes(b"half")
                cancel_event.set()
                raise InterruptedError("cancelled after target frame")
        return completed, skipped

    def encode_mp4(
        self,
        *,
        frames_dir: Path,
        audio_path: Path,
        output_mp4: Path,
        fps: int,
        duration_sec: float,
        cancel_event: threading.Event,
    ) -> None:
        del frames_dir, audio_path, fps, duration_sec, cancel_event
        self.encode_calls += 1
        output_mp4.parent.mkdir(parents=True, exist_ok=True)
        output_mp4.write_bytes(self.mp4_payload)


def _verified_1080p60_policy() -> RenderSpeedupPolicy:
    return RenderSpeedupPolicy(
        rules={
            "workbench_1080p60": RenderSpeedupPathRule(
                path_id="workbench_1080p60",
                status="verified_enabled",
                png_compression=10,
                rationale="Test-only verified 1080p60 path",
                qualification=PathQualificationEvidence(
                    path_id="workbench_1080p60",
                    report_path=BENCHMARK_REPORT_PATH,
                    warmup_runs=1,
                    paired_full_runs=3,
                    median_reduction_pct=15.0,
                    all_pairs_faster=True,
                    exceeds_baseline_noise=True,
                    peak_disk_ratio=1.25,
                    visual_parity_passed=True,
                    av_sync_passed=True,
                    resume_and_encode_only_passed=True,
                ),
            ),
        }
    )


def _create_project_with_custom_scene(
    tmp_path: Path, *, duration_sec: float = 2.0
) -> tuple[FilesystemProjectStore, str]:
    store = FilesystemProjectStore(tmp_path / "projects")
    proj_svc = ProjectService(store=store)
    project = proj_svc.create_project(
        CreateProjectRequest(name="Policy Test", template_id="cyber-hud")
    )
    proj_svc.upload_assets(
        project.project_id,
        audio=UploadedPayload(filename="tone.wav", data=_synth_wav_bytes(duration_sec)),
        auto_analyze=True,
    )
    scene_path = store.resolve_asset_path(project.project_id, "scene.blend")
    scene_path.write_bytes(b"BLENDER-v500-custom-scene")
    store.update(
        project.project_id,
        lambda latest: latest.model_copy(
            update={
                "escape_hatch": latest.escape_hatch.model_copy(
                    update={
                        "scene_blend_relpath": "scene.blend",
                        "is_custom_edited": True,
                        "use_custom_scene_for_render": False,
                    }
                )
            }
        ),
        bump_edit_version=False,
    )
    return store, project.project_id


def _make_client(
    store: FilesystemProjectStore,
    cfg_dir: Path,
    runner: _SpyRenderRunner,
    policy: RenderSpeedupPolicy,
) -> TestClient:
    return TestClient(
        create_app(
            store=store,
            render_runner=runner,
            llm_settings_store=FilesystemLlmSettingsStore(cfg_dir),
            render_speedup_policy=policy,
        )
    )


def _wait_http_terminal(client: TestClient, project_id: str) -> dict[str, object]:
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        state = client.get(f"/api/projects/{project_id}/render").json()["render_state"]
        if state["status"] in {"completed", "cancelled", "failed"}:
            return state
        time.sleep(0.01)
    raise AssertionError("Render job did not reach terminal state in time")


def _wait_service_terminal(service: RenderService, project_id: str) -> RenderState:
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        state = service.get_render_status(project_id).render_state
        if state.status in {"completed", "cancelled", "failed"}:
            return state
        time.sleep(0.01)
    raise AssertionError("Render job did not reach terminal state in time")


def test_render_service_enables_speedup_only_on_verified_path_and_keeps_4k_custom_legacy(
    tmp_path: Path,
) -> None:
    store, project_id = _create_project_with_custom_scene(tmp_path)
    runner = _SpyRenderRunner()
    service = RenderService(store=store, runner=runner, speedup_policy=_verified_1080p60_policy())

    service.start_render(
        project_id,
        FullRenderRequest(preset="1080p60", scene_source="workbench", resume=False),
    )
    st_1080 = _wait_service_terminal(service, project_id)
    assert (st_1080.status, st_1080.png_compression) == ("completed", 10)

    service.start_render(
        project_id,
        FullRenderRequest(preset="4k60", scene_source="workbench", resume=False),
    )
    st_4k = _wait_service_terminal(service, project_id)
    assert (st_4k.status, st_4k.png_compression) == ("completed", 15)

    service.start_render(
        project_id,
        FullRenderRequest(preset="1080p60", scene_source="custom_scene", resume=False),
    )
    st_custom = _wait_service_terminal(service, project_id)
    assert (st_custom.status, st_custom.png_compression) == ("completed", 15)
    assert runner.seen_compressions == [10, 15, 15]


def test_default_render_service_keeps_legacy_15_across_all_paths(tmp_path: Path) -> None:
    store, project_id = _create_project_with_custom_scene(tmp_path)
    runner = _SpyRenderRunner()
    service = RenderService(store=store, runner=runner)
    assert service.speedup_policy == DEFAULT_RENDER_SPEEDUP_POLICY

    cases: list[tuple[RenderPresetId, SceneSource]] = [
        ("1080p60", "workbench"),
        ("4k60", "workbench"),
        ("1080p60", "custom_scene"),
    ]
    for preset, source in cases:
        service.start_render(
            project_id,
            FullRenderRequest(
                preset=preset,
                scene_source=source,
                resume=False,
            ),
        )
        done = _wait_service_terminal(service, project_id)
        assert (done.status, done.png_compression) == ("completed", 15)
    assert runner.seen_compressions == [15, 15, 15]


def test_rollback_keeps_existing_mp4_downloadable_across_policy_and_failed_retry(
    tmp_path: Path,
) -> None:
    store, project_id = _create_project_with_custom_scene(tmp_path)
    cfg_dir = tmp_path / "config"
    fast_client = _make_client(
        store, cfg_dir, _SpyRenderRunner(mp4_payload=_MP4_V1), _verified_1080p60_policy()
    )
    assert (
        fast_client.post(
            f"/api/projects/{project_id}/render",
            json={"preset": "1080p60", "scene_source": "workbench", "resume": False},
        ).status_code
        == 202
    )
    done_v1 = _wait_http_terminal(fast_client, project_id)
    assert (done_v1["status"], done_v1["png_compression"]) == ("completed", 10)
    mp4_url = str(done_v1["output_url"])

    # Roll back to DEFAULT_RENDER_SPEEDUP_POLICY (legacy png=15): v1 MP4 remains downloadable.
    legacy_runner = _SpyRenderRunner(cancel_after_frame=3, mp4_payload=_MP4_V2)
    legacy_client = _make_client(store, cfg_dir, legacy_runner, DEFAULT_RENDER_SPEEDUP_POLICY)
    dl_before = legacy_client.get(mp4_url)
    assert dl_before.status_code == 200 and dl_before.content == _MP4_V1

    # Even if a subsequent legacy export is cancelled mid-flight, v1 MP4 remains intact.
    assert (
        legacy_client.post(
            f"/api/projects/{project_id}/render",
            json={"preset": "1080p60", "resume": False},
        ).status_code
        == 202
    )
    cancelled = _wait_http_terminal(legacy_client, project_id)
    assert (cancelled["status"], cancelled["png_compression"]) == ("cancelled", 15)
    dl_after = legacy_client.get(mp4_url)
    assert dl_after.status_code == 200 and dl_after.content == _MP4_V1


def test_rollback_resumes_interrupted_speedup_frames_with_legacy_default_and_encode_only(
    tmp_path: Path,
) -> None:
    store, project_id = _create_project_with_custom_scene(tmp_path)
    cfg_dir = tmp_path / "config"
    fast_runner = _SpyRenderRunner(cancel_after_frame=4, mp4_payload=_MP4_V1)
    fast_client = _make_client(store, cfg_dir, fast_runner, _verified_1080p60_policy())

    assert (
        fast_client.post(
            f"/api/projects/{project_id}/render",
            json={"preset": "1080p60", "scene_source": "workbench", "resume": False},
        ).status_code
        == 202
    )
    cancelled = _wait_http_terminal(fast_client, project_id)
    assert (cancelled["status"], cancelled["png_compression"]) == ("cancelled", 10)
    frames_dir = store.resolve_asset_path(project_id, str(cancelled["frames_dir_relpath"]))
    manifest = load_render_manifest(frames_dir)
    assert manifest is not None and manifest.png_compression == 10
    assert manifest.png_compression_levels == [10]

    # Roll back to DEFAULT_RENDER_SPEEDUP_POLICY (legacy png=15) and omit png_compression.
    legacy_runner = _SpyRenderRunner(mp4_payload=_MP4_V2)
    legacy_client = _make_client(store, cfg_dir, legacy_runner, DEFAULT_RENDER_SPEEDUP_POLICY)
    assert (
        legacy_client.post(
            f"/api/projects/{project_id}/render",
            json={"preset": "1080p60", "resume": True},
        ).status_code
        == 202
    )
    resumed = _wait_http_terminal(legacy_client, project_id)
    assert (resumed["status"], resumed["png_compression"], resumed["skipped_frames"]) == (
        "completed",
        15,
        4,
    )
    assert legacy_runner.seen_compressions == [15]
    assert legacy_runner.rendered_indices[0] == 5
    resumed_manifest = load_render_manifest(frames_dir)
    assert resumed_manifest is not None
    assert resumed_manifest.png_compression is None
    assert resumed_manifest.png_compression_levels == [10, 15]
    dl_v2 = legacy_client.get(str(resumed["output_url"]))
    assert dl_v2.status_code == 200 and dl_v2.content == _MP4_V2

    # Legacy encode-only entry succeeds on the mixed-compression lossless PNG sequence.
    assert (
        legacy_client.post(
            f"/api/projects/{project_id}/steps/encode/rerun", json={"preset": "1080p60"}
        ).status_code
        == 202
    )
    assert _wait_http_terminal(legacy_client, project_id)["status"] == "completed"
    assert legacy_runner.encode_calls == 2


def test_legacy_cli_and_blender_driver_retain_single_frame_write_still_and_png_15() -> None:
    from hzloom.cli import build_parser
    from hzloom.models import PreviewRenderConfig

    parser = build_parser()
    args = parser.parse_args(["preview", "sample.wav"])
    cfg = PreviewRenderConfig(
        width=args.width, height=args.height, fps=args.fps, duration_sec=args.duration
    )
    assert cfg.png_compression == 15

    driver_src = (
        Path(__file__).resolve().parents[1] / "src" / "hzloom" / "blender_driver.py"
    ).read_text(encoding="utf-8")
    assert "bpy.ops.render.render(write_still=True)" in driver_src
    assert "bpy.ops.render.render(animation=True)" not in driver_src


def test_rollback_via_legacy_rerun_step_re_renders_when_inputs_change(tmp_path: Path) -> None:
    store, project_id = _create_project_with_custom_scene(tmp_path)
    cfg_dir = tmp_path / "config"
    fast_client = _make_client(
        store, cfg_dir, _SpyRenderRunner(cancel_after_frame=3), _verified_1080p60_policy()
    )
    assert (
        fast_client.post(
            f"/api/projects/{project_id}/render", json={"preset": "1080p60", "resume": False}
        ).status_code
        == 202
    )
    assert _wait_http_terminal(fast_client, project_id)["status"] == "cancelled"

    legacy_runner = _SpyRenderRunner(mp4_payload=_MP4_V2)
    legacy_client = _make_client(store, cfg_dir, legacy_runner, LEGACY_RENDER_SPEEDUP_POLICY)
    assert (
        legacy_client.patch(
            f"/api/projects/{project_id}",
            json={"track": {"title": "Changed Title After Rollback"}},
        ).status_code
        == 200
    )
    assert (
        legacy_client.post(
            f"/api/projects/{project_id}/steps/render/rerun",
            json={"preset": "1080p60", "resume": True},
        ).status_code
        == 202
    )
    completed = _wait_http_terminal(legacy_client, project_id)
    assert (completed["status"], completed["png_compression"], completed["skipped_frames"]) == (
        "completed",
        15,
        0,
    )
    assert legacy_runner.seen_compressions == [15]
    assert legacy_runner.rendered_indices[0] == 1
