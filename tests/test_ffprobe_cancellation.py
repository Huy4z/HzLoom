"""Cancellation and stall-timeout tests for monitored ffprobe/ffmpeg execution."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest

from hzloom.ffmpeg_encoder import encode_frames_nvenc, probe_media
from hzloom.output_verification import FfprobeOutputVerifier
from hzloom.process_control import (
    ProcessCancelledError,
    ProcessStallTimeoutError,
)
from hzloom.project_occupancy import is_process_alive

MEDIA = Path(__file__).parent / "fixtures" / "reference-media" / "anime-short.mp4"


def _install_fake_binary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, pid_file: Path
) -> None:
    binary = tmp_path / name
    binary.write_text(
        "#!/usr/bin/env python3\n"
        "import os, pathlib, time\n"
        f"pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid()), encoding='utf-8')\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    binary.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ.get('PATH', '')}")


def _wait_pid_file(pid_file: Path) -> int:
    deadline = time.monotonic() + 3.0
    while not pid_file.is_file() and time.monotonic() < deadline:
        time.sleep(0.01)
    return int(pid_file.read_text(encoding="utf-8").strip())


def test_probe_media_cancel_terminates_ffprobe_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid_file = tmp_path / "ffprobe.pid"
    _install_fake_binary(tmp_path, monkeypatch, "ffprobe", pid_file)
    cancel = threading.Event()

    def _trigger() -> None:
        _wait_pid_file(pid_file)
        cancel.set()

    thread = threading.Thread(target=_trigger, daemon=True)
    thread.start()
    try:
        with pytest.raises(ProcessCancelledError):
            probe_media(MEDIA, cancel_event=cancel, stall_timeout_sec=10.0, terminate_grace_sec=0.2)
    finally:
        thread.join(timeout=2.0)
    assert not is_process_alive(_wait_pid_file(pid_file))


def test_probe_media_stall_timeout_terminates_silent_ffprobe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid_file = tmp_path / "ffprobe.pid"
    _install_fake_binary(tmp_path, monkeypatch, "ffprobe", pid_file)
    started: list[int] = []

    with pytest.raises(ProcessStallTimeoutError):
        probe_media(
            MEDIA,
            stall_timeout_sec=0.2,
            terminate_grace_sec=0.2,
            on_process_started=lambda pid: started.append(pid),
        )
    assert len(started) == 1
    assert not is_process_alive(started[0])


def test_ffprobe_verifier_cancel_during_probe_terminates_ffprobe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid_file = tmp_path / "ffprobe.pid"
    _install_fake_binary(tmp_path, monkeypatch, "ffprobe", pid_file)
    cancel = threading.Event()
    verifier = FfprobeOutputVerifier(stall_timeout_sec=10.0, terminate_grace_sec=0.2)

    def _trigger() -> None:
        _wait_pid_file(pid_file)
        cancel.set()

    thread = threading.Thread(target=_trigger, daemon=True)
    thread.start()
    try:
        with pytest.raises(ProcessCancelledError):
            verifier.verify_mp4(
                mp4_path=MEDIA,
                expected_width=640,
                expected_height=360,
                expected_fps=24,
                expected_duration_sec=1.0,
                cancel_event=cancel,
            )
    finally:
        thread.join(timeout=2.0)
    assert not is_process_alive(_wait_pid_file(pid_file))


def test_encode_frames_nvenc_cancel_and_stall_terminate_ffmpeg(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    frames_dir = tmp_path / "frames"
    frames_dir.mkdir()
    (frames_dir / "frame_00001.png").write_bytes(b"png")
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"wav")
    pid_file = tmp_path / "ffmpeg.pid"
    _install_fake_binary(tmp_path, monkeypatch, "ffmpeg", pid_file)

    pre_cancelled = threading.Event()
    pre_cancelled.set()
    with pytest.raises(ProcessCancelledError):
        encode_frames_nvenc(
            frames_dir=frames_dir,
            audio_path=audio,
            output_mp4=tmp_path / "out.mp4",
            cancel_event=pre_cancelled,
        )
    assert not pid_file.exists()

    started: list[int] = []
    with pytest.raises(ProcessStallTimeoutError):
        encode_frames_nvenc(
            frames_dir=frames_dir,
            audio_path=audio,
            output_mp4=tmp_path / "out_stall.mp4",
            stall_timeout_sec=0.2,
            terminate_grace_sec=0.2,
            on_process_started=lambda pid: started.append(pid),
        )
    assert len(started) == 1
    assert not is_process_alive(started[0])
    assert not (tmp_path / "out_stall.tmp.mp4").exists()
    assert not (tmp_path / "out_stall.mp4").exists()
