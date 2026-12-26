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

from hzloom.project_models import RenderState  # noqa: E402
from hzloom.project_store import FilesystemProjectStore  # noqa: E402
from hzloom.render_models import FullRenderRequest  # noqa: E402
from hzloom.render_service import RenderService  # noqa: E402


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


def _run_v1_protection_step(
    out_dir: Path,
    *,
    png_compression: int,
    duration_sec: float,
    cancel_at_frames: int,
    source: Path,
) -> dict[str, Any]:
    fixture_dir = out_dir / "v1_protect_fixture"
    project_id = build_fixture(fixture_dir, duration_sec, source)
    service = RenderService(store=FilesystemProjectStore(fixture_dir / "projects"))
    output_mp4 = fixture_dir / "projects" / project_id / "output" / "final_1080p60.mp4"
    v1_sha = _render_baseline_v1(service, project_id, output_mp4)
    service.start_render(
        project_id,
        FullRenderRequest(preset="1080p60", resume=False, png_compression=png_compression),
    )
    cancelled = _wait_and_cancel(service, project_id, cancel_at_frames=cancel_at_frames)
    if cancelled.status != "cancelled":
        raise RuntimeError(f"v1 protection cancel failed: {cancelled.status}")
    preserved = hashlib.sha256(output_mp4.read_bytes()).hexdigest() == v1_sha
    if not preserved:
        raise RuntimeError("Previous published MP4 changed after cancelled export")
    return {
        "previous_mp4_preserved_on_cancel": preserved,
        "cancelled_frames_completed": cancelled.completed_frames,
    }


def _run_partial_cancel_and_resume(
    service: RenderService,
    project_id: str,
    output_mp4: Path,
    wav: Path,
    *,
    start_compression: int,
    resume_compression: int,
    cancel_at_frames: int,
    actual_dur: float,
    positions: list[float],
) -> tuple[RenderState, RenderState, dict[str, Any]]:
    service.start_render(
        project_id,
        FullRenderRequest(preset="1080p60", resume=False, png_compression=start_compression),
    )
    cancelled = _wait_and_cancel(service, project_id, cancel_at_frames=cancel_at_frames)
    if cancelled.status != "cancelled":
        raise RuntimeError(f"Expected cancelled status, got {cancelled.status}")
    service.start_render(
        project_id,
        FullRenderRequest(preset="1080p60", resume=True, png_compression=resume_compression),
    )
    resumed = _wait_terminal(service, project_id)
    if resumed.status != "completed" or not (
        cancel_at_frames <= resumed.skipped_frames < resumed.total_frames
    ):
        raise RuntimeError(
            f"Partial resume did not skip expected subset: status={resumed.status}, "
            f"skipped={resumed.skipped_frames}/{resumed.total_frames}"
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
    return cancelled, resumed, media


def _run_encode_only_step(
    service: RenderService,
    project_id: str,
    output_mp4: Path,
    wav: Path,
    *,
    png_compression: int,
    actual_dur: float,
    positions: list[float],
) -> tuple[RenderState, float, dict[str, Any]]:
    enc_start = time.perf_counter()
    service.start_render(
        project_id,
        FullRenderRequest(preset="1080p60", encode_only=True, png_compression=png_compression),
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
    png_compression: int,
    actual_dur: float,
    v1_preserved: bool,
    cancelled: RenderState,
    resumed: RenderState,
    resumed_media: dict[str, Any],
    encoded: RenderState,
    enc_elapsed: float,
    encode_only_media: dict[str, Any],
    rb_completed: RenderState,
) -> dict[str, Any]:
    return {
        "png_compression": png_compression,
        "duration_sec": round(actual_dur, 4),
        "total_frames": resumed.total_frames,
        "previous_mp4_preserved_on_cancel": v1_preserved,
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
    png_compression: int,
    duration_sec: float,
    cancel_at_frames: int,
    source: Path,
) -> RenderState:
    p2_dir = out_dir / "rollback_fixture"
    p2_id = build_fixture(p2_dir, duration_sec, source)
    p2_wav = p2_dir / "signal.wav"
    actual_dur = _wav_duration(p2_wav)
    p2_svc = RenderService(store=FilesystemProjectStore(p2_dir / "projects"))
    p2_mp4 = p2_dir / "projects" / p2_id / "output" / "final_1080p60.mp4"
    _, rb_completed, _ = _run_partial_cancel_and_resume(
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
    return rb_completed


def _run_partial_and_encode_fixture(
    out_dir: Path,
    *,
    png_compression: int,
    duration_sec: float,
    cancel_at_frames: int,
    source: Path,
) -> tuple[float, RenderState, RenderState, dict[str, Any], RenderState, float, dict[str, Any]]:
    p1_dir = out_dir / "partial_resume_fixture"
    p1_id = build_fixture(p1_dir, duration_sec, source)
    p1_wav = p1_dir / "signal.wav"
    actual_dur = _wav_duration(p1_wav)
    positions = _verify_positions(actual_dur)
    p1_svc = RenderService(store=FilesystemProjectStore(p1_dir / "projects"))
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
    png_compression: int,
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
    rb_completed = _run_rollback_fixture(
        out_dir,
        png_compression=png_compression,
        duration_sec=duration_sec,
        cancel_at_frames=cancel_at_frames,
        source=source,
    )
    result = _format_lifecycle_summary(
        png_compression=png_compression,
        actual_dur=actual_dur,
        v1_preserved=bool(v1_info["previous_mp4_preserved_on_cancel"]),
        cancelled=cancelled,
        resumed=resumed,
        resumed_media=resumed_media,
        encoded=encoded,
        enc_elapsed=enc_elapsed,
        encode_only_media=encode_only_media,
        rb_completed=rb_completed,
    )
    (out_dir / "lifecycle_results.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result


def check_git_commit(repo_root: Path, revision: str) -> str:
    return subprocess.check_output(
        ["git", "rev-parse", "--verify", f"{revision}^{{commit}}"], cwd=repo_root, text=True
    ).strip()
