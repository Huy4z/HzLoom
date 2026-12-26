"""Pre-publication MP4 output verification (container, streams, duration, decodability)."""

from __future__ import annotations

import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from PIL import Image

from hzloom.ffmpeg_encoder import MediaValidationError, probe_media, validate_mp4_spec
from hzloom.process_control import (
    DEFAULT_STALL_TIMEOUT_SEC,
    DEFAULT_TERMINATE_GRACE_SEC,
    ProcessCancelledError,
    run_monitored_subprocess,
)


@dataclass(frozen=True)
class OutputVerificationResult:
    """Structured summary produced after verifying a staged MP4 before publication."""

    width: int
    height: int
    fps: float
    nb_video_frames: int
    duration_sec: float
    summary: str


class OutputVerifier(Protocol):
    """Boundary for verifying a staged MP4 file prior to publishing."""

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
    ) -> OutputVerificationResult: ...


def _check_mp4_container_header(mp4_path: Path) -> None:
    if not mp4_path.is_file():
        raise MediaValidationError(f"Staged MP4 output missing: {mp4_path}")
    size = mp4_path.stat().st_size
    if size < 16:
        raise MediaValidationError(f"Staged MP4 output too small ({size} bytes): {mp4_path}")
    with mp4_path.open("rb") as fh:
        header = fh.read(16)
    if len(header) < 12 or header[4:8] != b"ftyp":
        raise MediaValidationError(f"Staged MP4 output has invalid container header: {mp4_path}")


def _verify_decodable_sample_frames(
    mp4_path: Path,
    *,
    expected_size: tuple[int, int],
    duration_sec: float,
    cancel_event: threading.Event,
    stall_timeout_sec: float,
    terminate_grace_sec: float,
    on_process_started: Callable[[int], Callable[[], None] | None] | None = None,
) -> None:
    safe_dur = max(0.05, duration_sec)
    sample_ts = (
        [safe_dur * 0.1, safe_dur * 0.5, safe_dur * 0.9]
        if safe_dur >= 0.6
        else [min(safe_dur * 0.5, max(0.0, safe_dur - 0.02))]
    )
    with tempfile.TemporaryDirectory(prefix="hzloom_verify_mp4_") as tmpdir:
        for idx, ts in enumerate(sample_ts):
            if cancel_event.is_set():
                raise ProcessCancelledError("Output verification cancelled")
            out_png = Path(tmpdir) / f"sample_{idx}.png"
            cmd = [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-ss",
                f"{ts:.4f}",
                "-i",
                str(mp4_path),
                "-frames:v",
                "1",
                str(out_png),
            ]
            proc = run_monitored_subprocess(
                cmd,
                cancel_event=cancel_event,
                stall_timeout_sec=stall_timeout_sec,
                terminate_grace_sec=terminate_grace_sec,
                merge_stderr=True,
                on_process_started=on_process_started,
            )
            if proc.returncode != 0 or not out_png.is_file():
                raise MediaValidationError(
                    f"Decoded frame check failed at t={ts:.2f}s for {mp4_path}: {proc.stdout}"
                )
            with Image.open(out_png) as img:
                if img.size != expected_size:
                    raise MediaValidationError(
                        f"Decoded frame size {img.size} != expected {expected_size}"
                    )


class FfprobeOutputVerifier:
    """Real ffprobe + ffmpeg sample-decode verifier for production MP4 outputs."""

    def __init__(
        self,
        *,
        stall_timeout_sec: float = DEFAULT_STALL_TIMEOUT_SEC,
        terminate_grace_sec: float = DEFAULT_TERMINATE_GRACE_SEC,
    ) -> None:
        self._stall_timeout_sec = stall_timeout_sec
        self._terminate_grace_sec = terminate_grace_sec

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
        if cancel_event.is_set():
            raise ProcessCancelledError("Output verification cancelled before probe")
        _check_mp4_container_header(mp4_path)
        probe = probe_media(
            mp4_path,
            cancel_event=cancel_event,
            stall_timeout_sec=self._stall_timeout_sec,
            terminate_grace_sec=self._terminate_grace_sec,
            on_process_started=on_process_started,
        )
        if cancel_event.is_set():
            raise ProcessCancelledError("Output verification cancelled after probe")
        validate_mp4_spec(
            probe,
            expected_width=expected_width,
            expected_height=expected_height,
            expected_fps=expected_fps,
            expected_duration_sec=expected_duration_sec,
        )
        _verify_decodable_sample_frames(
            mp4_path,
            expected_size=(expected_width, expected_height),
            duration_sec=probe.video_duration_sec,
            cancel_event=cancel_event,
            stall_timeout_sec=self._stall_timeout_sec,
            terminate_grace_sec=self._terminate_grace_sec,
            on_process_started=on_process_started,
        )
        summary = (
            f"校验通过：{probe.width}x{probe.height} @ {probe.fps:g}fps，"
            f"{probe.nb_video_frames} 帧，时长 {probe.video_duration_sec:.2f}s，"
            f"{probe.video_codec}/{probe.audio_codec} BT.709"
        )
        return OutputVerificationResult(
            width=probe.width,
            height=probe.height,
            fps=probe.fps,
            nb_video_frames=probe.nb_video_frames,
            duration_sec=probe.video_duration_sec,
            summary=summary,
        )


class BasicContainerOutputVerifier:
    """Lightweight MP4 container verifier for synthetic test-double encoders."""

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
        del on_process_started
        if cancel_event.is_set():
            raise ProcessCancelledError("Output verification cancelled")
        _check_mp4_container_header(mp4_path)
        expected_frames = max(1, int(round(expected_duration_sec * expected_fps)))
        summary = (
            f"容器校验通过：{expected_width}x{expected_height} @ {expected_fps}fps，"
            f"约 {expected_frames} 帧"
        )
        return OutputVerificationResult(
            width=expected_width,
            height=expected_height,
            fps=float(expected_fps),
            nb_video_frames=expected_frames,
            duration_sec=expected_duration_sec,
            summary=summary,
        )
