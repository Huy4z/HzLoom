"""Real-GPU lifecycle verification (cancel, resume, encode-only, rollback) for PNG candidates."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import time
import wave
from pathlib import Path
from typing import Any

_BENCH_DIR = str(Path(__file__).resolve().parent)
if _BENCH_DIR not in sys.path:
    sys.path.insert(0, _BENCH_DIR)

from experiment_probe import verify_mp4_and_audio  # noqa: E402
from fixture import SOURCE, build_fixture  # noqa: E402

from hzloom.ffmpeg_encoder import MediaValidationError  # noqa: E402
from hzloom.output_verification import FfprobeOutputVerifier  # noqa: E402
from hzloom.project_models import RenderState  # noqa: E402
from hzloom.project_store import FilesystemProjectStore  # noqa: E402
from hzloom.render_models import FullRenderRequest  # noqa: E402
from hzloom.render_service import RenderService  # noqa: E402
from hzloom.render_speedup_policy import RenderSpeedupPolicy  # noqa: E402


def _policy(level: int | None) -> RenderSpeedupPolicy:
    return RenderSpeedupPolicy(
        allow_benchmark_overrides=True,
        benchmark_execution_mode="async_png" if level is None else "single_frame_write_still",
    )


def _request(level: int | None, *, resume: bool) -> FullRenderRequest:
    # Omitting compression selects the policy. An explicit 15 rolls back to legacy.
    if level is None:
        return FullRenderRequest(preset="1080p60", resume=resume)
    return FullRenderRequest(preset="1080p60", resume=resume, png_compression=level)


class _FailOnceOutputVerifier:
    """Delegate real ffprobe verification, optionally failing one export on demand."""

    def __init__(self) -> None:
        self._inner = FfprobeOutputVerifier()
        self.fail_next = False

    def verify_mp4(self, **kwargs: Any) -> Any:
        result = self._inner.verify_mp4(**kwargs)
        if self.fail_next:
            self.fail_next = False
            raise MediaValidationError("Simulated output verification failure for protection check")
        return result


def _wait_terminal(
    service: RenderService, project_id: str, timeout_sec: float = 900.0
) -> RenderState:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        state = service.get_render_status(project_id).render_state
        if state.status in {"completed", "cancelled", "failed"}:
            return state
        time.sleep(0.1)
    raise TimeoutError(f"Render job timed out after {timeout_sec}s")


def _wait_and_cancel(
    service: RenderService,
    project_id: str,
    *,
    cancel_at_frames: int,
    timeout_sec: float = 600.0,
) -> RenderState:
    deadline = time.monotonic() + timeout_sec
    cancel_sent = False
    while time.monotonic() < deadline:
        state = service.get_render_status(project_id).render_state
        if state.status in {"completed", "cancelled", "failed"}:
            return state
        if not cancel_sent and state.completed_frames >= cancel_at_frames:
            service.cancel_render(project_id)
            cancel_sent = True
        time.sleep(0.1)
    raise TimeoutError("Timed out waiting for cancel target")


def _wav_duration(wav: Path) -> float:
    with wave.open(str(wav)) as fh:
        return fh.getnframes() / fh.getframerate()


def _verify_positions(duration_sec: float) -> list[float]:
    if duration_sec >= 4.0:
        return [1.0, round(duration_sec * 0.5, 2), round(duration_sec - 1.0, 2)]
    return [round(duration_sec * 0.5, 2)]


def validate_resume_skipped_frames(
    *,
    total_frames: int,
    cancelled_completed_frames: int,
    skipped_frames: int,
    cancel_at_frames: int,
) -> None:
    """Assert resume skipped exactly the cancelled frames and rendered the remainder."""
    if cancelled_completed_frames < cancel_at_frames:
        raise RuntimeError(
            f"Cancel stopped at {cancelled_completed_frames} frames, "
            f"before target {cancel_at_frames}"
        )
    if skipped_frames != cancelled_completed_frames:
        raise RuntimeError(
            "Resume must skip exactly the cancelled valid frames: "
            f"skipped={skipped_frames}, cancelled={cancelled_completed_frames}"
        )
    if not 0 < skipped_frames < total_frames:
        raise RuntimeError(
            f"Resume skipped invalid frame count: skipped={skipped_frames}/{total_frames}"
        )


def _run_v1_protection_step(
    out_dir: Path,
    *,
    png_compression: int | None,
    duration_sec: float,
    cancel_at_frames: int,
    source: Path,
) -> dict[str, Any]:
    fixture_dir = out_dir / "v1_protect_fixture"
    project_id = build_fixture(fixture_dir, duration_sec, source)
    verifier = _FailOnceOutputVerifier()
    service = RenderService(
        store=FilesystemProjectStore(fixture_dir / "projects"),
        output_verifier=verifier,
        speedup_policy=_policy(png_compression),
    )
    output_mp4 = fixture_dir / "projects" / project_id / "output" / "final_1080p60.mp4"
    v1_sha = _render_baseline_v1(service, project_id, output_mp4)
    service.start_render(
        project_id,
        _request(png_compression, resume=False),
    )
    cancelled = _wait_and_cancel(service, project_id, cancel_at_frames=cancel_at_frames)
    if cancelled.status != "cancelled":
        raise RuntimeError(f"v1 protection cancel failed: {cancelled.status}")
    _observed_mode(output_mp4, png_compression)
    preserved = hashlib.sha256(output_mp4.read_bytes()).hexdigest() == v1_sha
    if not preserved:
        raise RuntimeError("Previous published MP4 changed after cancelled export")
    verifier.fail_next = True
    service.start_render(
        project_id,
        _request(png_compression, resume=False),
    )
    failed = _wait_terminal(service, project_id)
    if failed.status != "failed":
        raise RuntimeError(f"Expected failed export, got {failed.status}")
    _observed_mode(output_mp4, png_compression)
    failure_preserved = hashlib.sha256(output_mp4.read_bytes()).hexdigest() == v1_sha
    if not failure_preserved:
        raise RuntimeError("Previous published MP4 changed after failed export")
    return {
        "previous_mp4_preserved_on_cancel": preserved,
        "previous_mp4_preserved_on_failure": failure_preserved,
        "cancelled_frames_completed": cancelled.completed_frames,
        "failed_status": failed.status,
    }


def _observed_mode(output_mp4: Path, level: int | None) -> str:
    job = output_mp4.parents[1] / "render" / "render_job_clip.json"
    mode = json.loads(job.read_text()).get("execution_mode", "single_frame_write_still")
    if mode != _policy(level).benchmark_execution_mode:
        raise RuntimeError(f"Unexpected lifecycle render mode: {mode}")
    return mode


def _run_partial_cancel_and_resume(
    service: RenderService,
    project_id: str,
    output_mp4: Path,
    wav: Path,
    *,
    start_compression: int | None,
    resume_compression: int | None,
    cancel_at_frames: int,
    actual_dur: float,
    positions: list[float],
) -> tuple[RenderState, RenderState, dict[str, Any]]:
    service.start_render(
        project_id,
        _request(start_compression, resume=False),
    )
    cancelled = _wait_and_cancel(service, project_id, cancel_at_frames=cancel_at_frames)
    if cancelled.status != "cancelled":
        raise RuntimeError(f"Expected cancelled status, got {cancelled.status}")
    cancelled_mode = _observed_mode(output_mp4, start_compression)
    service.start_render(
        project_id,
        _request(resume_compression, resume=True),
    )
    resumed = _wait_terminal(service, project_id)
    if resumed.status != "completed":
        raise RuntimeError(f"Partial resume failed: status={resumed.status}")
    validate_resume_skipped_frames(
        total_frames=resumed.total_frames,
        cancelled_completed_frames=cancelled.completed_frames,
        skipped_frames=resumed.skipped_frames,
        cancel_at_frames=cancel_at_frames,
    )
    media = verify_mp4_and_audio(
        output_mp4,
        wav,
        width=resumed.width,
        height=resumed.height,
        fps=resumed.fps,
        duration_sec=actual_dur,
        audio_positions=positions,
    )
    media["cancel_execution_mode"] = cancelled_mode
    media["resume_execution_mode"] = _observed_mode(output_mp4, resume_compression)
    return cancelled, resumed, media


def _run_encode_only_step(
    service: RenderService,
    project_id: str,
    output_mp4: Path,
    wav: Path,
    *,
    png_compression: int | None,
    actual_dur: float,
    positions: list[float],
) -> tuple[RenderState, float, dict[str, Any]]:
    enc_start = time.perf_counter()
    service.start_render(
        project_id,
        FullRenderRequest(
            preset="1080p60",
            encode_only=True,
            png_compression=15 if png_compression is None else png_compression,
        ),
    )
    encoded = _wait_terminal(service, project_id)
    enc_elapsed = round(time.perf_counter() - enc_start, 4)
    if encoded.status != "completed":
        raise RuntimeError(f"Encode-only failed: {encoded.error}")
    media = verify_mp4_and_audio(
        output_mp4,
        wav,
        width=encoded.width,
        height=encoded.height,
        fps=encoded.fps,
        duration_sec=actual_dur,
        audio_positions=positions,
    )
    return encoded, enc_elapsed, media


def _format_lifecycle_summary(
    *,
    actual_dur: float,
    v1_preserved: bool,
    v1_failure_preserved: bool,
    cancelled: RenderState,
    resumed: RenderState,
    resumed_media: dict[str, Any],
    encoded: RenderState,
    enc_elapsed: float,
    encode_only_media: dict[str, Any],
    rb_completed: RenderState,
    png_compression: int,
    rollback_media: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "png_compression": png_compression,
        "execution_mode": resumed_media.get("cancel_execution_mode"),
        "rollback_execution_mode": (rollback_media or {}).get("resume_execution_mode"),
        "duration_sec": round(actual_dur, 4),
        "total_frames": resumed.total_frames,
        "previous_mp4_preserved_on_cancel": v1_preserved,
        "previous_mp4_preserved_on_failure": v1_failure_preserved,
        "cancel_stage": {
            "status": cancelled.status,
            "completed_frames": cancelled.completed_frames,
            "png_compression": cancelled.png_compression,
        },
        "resume_stage": {
            "status": resumed.status,
            "completed_frames": resumed.completed_frames,
            "skipped_frames": resumed.skipped_frames,
            "png_compression": resumed.png_compression,
            "media_check": resumed_media,
        },
        "encode_only_stage": {
            "status": encoded.status,
            "elapsed_sec": enc_elapsed,
            "media_check": encode_only_media,
        },
        "rollback_resume_to_15": {
            "status": rb_completed.status,
            "media_check": rollback_media,
            "skipped_frames": rb_completed.skipped_frames,
            "png_compression": rb_completed.png_compression,
        },
    }


def _render_baseline_v1(service: RenderService, project_id: str, output_mp4: Path) -> str:
    service.start_render(
        project_id, FullRenderRequest(preset="1080p60", resume=False, png_compression=15)
    )
    v1_state = _wait_terminal(service, project_id)
    if v1_state.status != "completed":
        raise RuntimeError(f"v1 baseline render failed: {v1_state.error}")
    return hashlib.sha256(output_mp4.read_bytes()).hexdigest()


def _run_rollback_fixture(
    out_dir: Path,
    *,
    png_compression: int | None,
    duration_sec: float,
    cancel_at_frames: int,
    source: Path,
) -> tuple[RenderState, dict[str, Any]]:
    p2_dir = out_dir / "rollback_fixture"
    p2_id = build_fixture(p2_dir, duration_sec, source)
    p2_wav = p2_dir / "signal.wav"
    actual_dur = _wav_duration(p2_wav)
    p2_svc = RenderService(
        store=FilesystemProjectStore(p2_dir / "projects"),
        speedup_policy=_policy(png_compression),
    )
    p2_mp4 = p2_dir / "projects" / p2_id / "output" / "final_1080p60.mp4"
    _, rb_completed, media = _run_partial_cancel_and_resume(
        p2_svc,
        p2_id,
        p2_mp4,
        p2_wav,
        start_compression=png_compression,
        resume_compression=15,
        cancel_at_frames=cancel_at_frames,
        actual_dur=actual_dur,
        positions=_verify_positions(actual_dur),
    )
    return rb_completed, media


def _run_partial_and_encode_fixture(
    out_dir: Path,
    *,
    png_compression: int | None,
    duration_sec: float,
    cancel_at_frames: int,
    source: Path,
) -> tuple[float, RenderState, RenderState, dict[str, Any], RenderState, float, dict[str, Any]]:
    p1_dir = out_dir / "partial_resume_fixture"
    p1_id = build_fixture(p1_dir, duration_sec, source)
    p1_wav = p1_dir / "signal.wav"
    actual_dur = _wav_duration(p1_wav)
    positions = _verify_positions(actual_dur)
    p1_svc = RenderService(
        store=FilesystemProjectStore(p1_dir / "projects"),
        speedup_policy=_policy(png_compression),
    )
    p1_mp4 = p1_dir / "projects" / p1_id / "output" / "final_1080p60.mp4"
    cancelled, resumed, resumed_media = _run_partial_cancel_and_resume(
        p1_svc,
        p1_id,
        p1_mp4,
        p1_wav,
        start_compression=png_compression,
        resume_compression=png_compression,
        cancel_at_frames=cancel_at_frames,
        actual_dur=actual_dur,
        positions=positions,
    )
    encoded, enc_elapsed, encode_only_media = _run_encode_only_step(
        p1_svc,
        p1_id,
        p1_mp4,
        p1_wav,
        png_compression=png_compression,
        actual_dur=actual_dur,
        positions=positions,
    )
    return actual_dur, cancelled, resumed, resumed_media, encoded, enc_elapsed, encode_only_media


def run_lifecycle_verification(
    out_dir: Path,
    *,
    png_compression: int | None,
    duration_sec: float = 4.0,
    cancel_at_frames: int = 40,
    source: Path = SOURCE,
) -> dict[str, Any]:
    """Verify baseline protection, real cancel+resume, encode-only, and rollback resume."""
    out_dir.mkdir(parents=True, exist_ok=True)
    v1_info = _run_v1_protection_step(
        out_dir,
        png_compression=png_compression,
        duration_sec=duration_sec,
        cancel_at_frames=cancel_at_frames,
        source=source,
    )
    actual_dur, cancelled, resumed, resumed_media, encoded, enc_elapsed, encode_only_media = (
        _run_partial_and_encode_fixture(
            out_dir,
            png_compression=png_compression,
            duration_sec=duration_sec,
            cancel_at_frames=cancel_at_frames,
            source=source,
        )
    )
    rb_completed, rollback_media = _run_rollback_fixture(
        out_dir,
        png_compression=png_compression,
        duration_sec=duration_sec,
        cancel_at_frames=cancel_at_frames,
        source=source,
    )
    result = _format_lifecycle_summary(
        png_compression=cancelled.png_compression,
        actual_dur=actual_dur,
        v1_preserved=bool(v1_info["previous_mp4_preserved_on_cancel"]),
        v1_failure_preserved=bool(v1_info["previous_mp4_preserved_on_failure"]),
        cancelled=cancelled,
        resumed=resumed,
        resumed_media=resumed_media,
        encoded=encoded,
        enc_elapsed=enc_elapsed,
        encode_only_media=encode_only_media,
        rb_completed=rb_completed,
        rollback_media=rollback_media,
    )
    (out_dir / "lifecycle_results.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result


def check_git_commit(repo_root: Path, revision: str) -> str:
    return subprocess.check_output(
        ["git", "rev-parse", "--verify", f"{revision}^{{commit}}"], cwd=repo_root, text=True
    ).strip()
