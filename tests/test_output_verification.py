"""Tests for MP4 output verification before publication."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from hzloom.ffmpeg_encoder import MediaValidationError
from hzloom.output_verification import (
    BasicContainerOutputVerifier,
    FfprobeOutputVerifier,
)
from hzloom.process_control import ProcessCancelledError

MEDIA = Path(__file__).parent / "fixtures" / "reference-media"


def test_ffprobe_verifier_accepts_valid_reference_mp4() -> None:
    verifier = FfprobeOutputVerifier()
    result = verifier.verify_mp4(
        mp4_path=MEDIA / "anime-short.mp4",
        expected_width=640,
        expected_height=360,
        expected_fps=24,
        expected_duration_sec=1.0,
        cancel_event=threading.Event(),
    )
    assert result.width == 640
    assert result.height == 360
    assert result.nb_video_frames == 24
    assert "640x360" in result.summary


def test_ffprobe_verifier_rejects_corrupt_or_mismatched_mp4(tmp_path: Path) -> None:
    verifier = FfprobeOutputVerifier()
    corrupt = tmp_path / "corrupt.mp4"
    corrupt.write_bytes(b"\x00\x00\x00\x18ftypmp42not-real-stream-data")

    with pytest.raises((MediaValidationError, RuntimeError)):
        verifier.verify_mp4(
            mp4_path=corrupt,
            expected_width=640,
            expected_height=360,
            expected_fps=24,
            expected_duration_sec=1.0,
            cancel_event=threading.Event(),
        )

    with pytest.raises(MediaValidationError, match="resolution"):
        verifier.verify_mp4(
            mp4_path=MEDIA / "anime-short.mp4",
            expected_width=1920,
            expected_height=1080,
            expected_fps=24,
            expected_duration_sec=1.0,
            cancel_event=threading.Event(),
        )


def test_ffprobe_verifier_aborts_when_cancelled() -> None:
    verifier = FfprobeOutputVerifier()
    cancel = threading.Event()
    cancel.set()

    with pytest.raises(ProcessCancelledError):
        verifier.verify_mp4(
            mp4_path=MEDIA / "anime-short.mp4",
            expected_width=640,
            expected_height=360,
            expected_fps=24,
            expected_duration_sec=1.0,
            cancel_event=cancel,
        )


def test_basic_container_verifier_validates_ftyp_header(tmp_path: Path) -> None:
    verifier = BasicContainerOutputVerifier()
    valid = tmp_path / "ok.mp4"
    valid.write_bytes(b"\x00\x00\x00\x18ftypmp42payload")
    result = verifier.verify_mp4(
        mp4_path=valid,
        expected_width=1920,
        expected_height=1080,
        expected_fps=60,
        expected_duration_sec=2.0,
        cancel_event=threading.Event(),
    )
    assert result.width == 1920
    assert result.height == 1080

    bad = tmp_path / "bad.mp4"
    bad.write_bytes(b"not-an-mp4")
    with pytest.raises(MediaValidationError):
        verifier.verify_mp4(
            mp4_path=bad,
            expected_width=1920,
            expected_height=1080,
            expected_fps=60,
            expected_duration_sec=2.0,
            cancel_event=threading.Event(),
        )
