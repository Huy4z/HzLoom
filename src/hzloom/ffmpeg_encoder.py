"""FFmpeg NVENC (BT.709) video encoder and ffprobe compliance verifier."""

from __future__ import annotations

import json
import tempfile
import threading
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path

import numpy as np
from PIL import Image

from hzloom.models import MediaProbeResult
from hzloom.process_control import (
    DEFAULT_STALL_TIMEOUT_SEC,
    DEFAULT_TERMINATE_GRACE_SEC,
    run_monitored_subprocess,
)


class MediaValidationError(ValueError):
    """Raised when an encoded MP4 does not satisfy technical delivery constraints."""


def _parse_fps(rate_str: str | None) -> float:
    if not rate_str or rate_str in {"0/0", "N/A"}:
        return 0.0
    try:
        return float(Fraction(rate_str))
    except (ValueError, ZeroDivisionError):
        return 0.0


def probe_media(
    media_path: str | Path,
    *,
    cancel_event: threading.Event | None = None,
    stall_timeout_sec: float | None = DEFAULT_STALL_TIMEOUT_SEC,
    terminate_grace_sec: float = DEFAULT_TERMINATE_GRACE_SEC,
    on_process_started: Callable[[int], Callable[[], None] | None] | None = None,
) -> MediaProbeResult:
    """Inspect a rendered MP4 via ffprobe and return structured video/audio/color metadata."""
    path = Path(media_path)
    if not path.is_file():
        raise FileNotFoundError(f"Media file not found: {path}")

    cmd = [
        "ffprobe",
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        "-count_frames",
        str(path),
    ]
    proc = run_monitored_subprocess(
        cmd,
        cancel_event=cancel_event,
        stall_timeout_sec=stall_timeout_sec,
        terminate_grace_sec=terminate_grace_sec,
        merge_stderr=False,
        on_process_started=on_process_started,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed for {path}: {proc.stderr or proc.stdout}")
    return _parse_probe_payload(path, proc.stdout)


def _parse_probe_payload(path: Path, raw_json: str) -> MediaProbeResult:
    data = json.loads(raw_json)
    streams = data.get("streams", [])
    fmt = data.get("format", {})

    v_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    if v_stream is None:
        raise MediaValidationError(f"No video stream found in {path}")
    a_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)

    v_dur = float(v_stream.get("duration") or fmt.get("duration") or 0.0)
    nb_frames_raw = v_stream.get("nb_read_frames") or v_stream.get("nb_frames") or "0"
    fps = _parse_fps(v_stream.get("avg_frame_rate")) or _parse_fps(v_stream.get("r_frame_rate"))

    a_codec: str | None = None
    a_sr: int | None = None
    a_ch: int | None = None
    a_dur: float | None = None
    sync_delta: float | None = None

    if a_stream is not None:
        a_codec = a_stream.get("codec_name")
        if a_stream.get("sample_rate"):
            a_sr = int(a_stream["sample_rate"])
        if a_stream.get("channels"):
            a_ch = int(a_stream["channels"])
        if a_stream.get("duration"):
            a_dur = float(a_stream["duration"])
            sync_delta = round(abs(v_dur - a_dur), 4)

    return MediaProbeResult(
        path=str(path),
        width=int(v_stream["width"]),
        height=int(v_stream["height"]),
        fps=round(fps, 3),
        video_codec=str(v_stream.get("codec_name", "")),
        pixel_format=str(v_stream.get("pix_fmt", "")),
        color_space=v_stream.get("color_space"),
        color_primaries=v_stream.get("color_primaries"),
        color_transfer=v_stream.get("color_transfer"),
        color_range=v_stream.get("color_range"),
        video_duration_sec=round(v_dur, 4),
        nb_video_frames=int(nb_frames_raw),
        audio_codec=a_codec,
        audio_sample_rate=a_sr,
        audio_channels=a_ch,
        audio_duration_sec=round(a_dur, 4) if a_dur is not None else None,
        av_sync_delta_sec=sync_delta,
    )


def validate_mp4_spec(
    probe: MediaProbeResult,
    *,
    expected_width: int,
    expected_height: int,
    expected_fps: int,
    expected_duration_sec: float,
    max_duration_delta: float = 0.15,
    max_av_sync_delta: float = 0.12,
) -> MediaProbeResult:
    """Assert that a probed MP4 matches H.264, BT.709 VUI, frame count, fps, and A/V sync."""
    if probe.video_codec != "h264":
        raise MediaValidationError(f"Expected h264 video codec, got {probe.video_codec!r}")
    if probe.pixel_format != "yuv420p":
        raise MediaValidationError(f"Expected yuv420p pixel format, got {probe.pixel_format!r}")
    if (probe.width, probe.height) != (expected_width, expected_height):
        raise MediaValidationError(
            f"Expected resolution {expected_width}x{expected_height}, "
            f"got {probe.width}x{probe.height}"
        )
    if abs(probe.fps - float(expected_fps)) > 0.1:
        raise MediaValidationError(f"Expected fps {expected_fps}, got {probe.fps}")

    expected_frames = max(1, int(round(expected_duration_sec * expected_fps)))
    if abs(probe.nb_video_frames - expected_frames) > 2:
        raise MediaValidationError(
            f"Expected ~{expected_frames} video frames, got {probe.nb_video_frames}"
        )

    for field_name, actual, expected in (
        ("color_space", probe.color_space, "bt709"),
        ("color_primaries", probe.color_primaries, "bt709"),
        ("color_transfer", probe.color_transfer, "bt709"),
        ("color_range", probe.color_range, "tv"),
    ):
        if actual != expected:
            raise MediaValidationError(
                f"Expected BT.709 VUI {field_name}={expected!r}, got {actual!r}"
            )

    if abs(probe.video_duration_sec - expected_duration_sec) > max_duration_delta:
        raise MediaValidationError(
            f"Expected video duration ~{expected_duration_sec}s, got {probe.video_duration_sec}s"
        )
    if probe.audio_codec != "aac":
        raise MediaValidationError(f"Expected synced aac audio stream, got {probe.audio_codec!r}")
    if probe.av_sync_delta_sec is None or probe.av_sync_delta_sec > max_av_sync_delta:
        raise MediaValidationError(
            f"Audio/video duration mismatch exceeds {max_av_sync_delta}s: "
            f"video={probe.video_duration_sec}s audio={probe.audio_duration_sec}s "
            f"(delta={probe.av_sync_delta_sec}s)"
        )
    return probe


def verify_mp4_decoded_frames(
    mp4_path: str | Path,
    *,
    expected_size: tuple[int, int],
    duration_sec: float,
    cancel_event: threading.Event | None = None,
    stall_timeout_sec: float | None = DEFAULT_STALL_TIMEOUT_SEC,
    terminate_grace_sec: float = DEFAULT_TERMINATE_GRACE_SEC,
    on_process_started: Callable[[int], Callable[[], None] | None] | None = None,
) -> dict[str, float]:
    """Decode start/mid/end frames from an MP4 and verify non-blank content and live motion."""
    path = Path(mp4_path)
    safe_dur = max(0.05, duration_sec)
    if safe_dur >= 0.6:
        sample_ts = [safe_dur * 0.1, safe_dur * 0.5, safe_dur * 0.9]
    else:
        sample_ts = [min(safe_dur * 0.5, max(0.0, safe_dur - 0.02))]

    decoded_arrays: list[np.ndarray] = []
    lumas: list[float] = []
    with tempfile.TemporaryDirectory(prefix="hzloom_mp4_check_") as tmpdir:
        for idx, ts in enumerate(sample_ts):
            check_png = Path(tmpdir) / f"decoded_{idx}.png"
            rgb, luma = _decode_and_check_frame(
                path,
                ts=ts,
                check_png=check_png,
                expected_size=expected_size,
                cancel_event=cancel_event,
                stall_timeout_sec=stall_timeout_sec,
                terminate_grace_sec=terminate_grace_sec,
                on_process_started=on_process_started,
            )
            decoded_arrays.append(rgb)
            lumas.append(luma)

    min_motion = 0.0
    if len(decoded_arrays) >= 2:
        diffs = [
            float(np.mean(np.abs(decoded_arrays[i + 1] - decoded_arrays[i])))
            for i in range(len(decoded_arrays) - 1)
        ]
        min_motion = min(diffs)
        if max(diffs) < 1.0:
            raise MediaValidationError(f"Decoded MP4 appears frozen across frames (diffs={diffs})")

    return {
        "min_luma": round(min(lumas), 2),
        "max_luma": round(max(lumas), 2),
        "min_frame_diff": round(min_motion, 2),
    }


def _decode_and_check_frame(
    path: Path,
    *,
    ts: float,
    check_png: Path,
    expected_size: tuple[int, int],
    cancel_event: threading.Event | None,
    stall_timeout_sec: float | None,
    terminate_grace_sec: float,
    on_process_started: Callable[[int], Callable[[], None] | None] | None,
) -> tuple[np.ndarray, float]:
    cmd = [
        "ffmpeg",
        "-y",
        "-v",
        "error",
        "-ss",
        f"{ts:.4f}",
        "-i",
        str(path),
        "-frames:v",
        "1",
        str(check_png),
    ]
    proc = run_monitored_subprocess(
        cmd,
        cancel_event=cancel_event,
        stall_timeout_sec=stall_timeout_sec,
        terminate_grace_sec=terminate_grace_sec,
        merge_stderr=True,
        on_process_started=on_process_started,
    )
    if proc.returncode != 0 or not check_png.is_file():
        raise MediaValidationError(
            f"Failed to decode check frame at t={ts:.2f}s from {path}: {proc.stderr or proc.stdout}"
        )
    with Image.open(check_png) as img:
        if img.size != expected_size:
            raise MediaValidationError(
                f"Decoded MP4 frame size {img.size} != expected {expected_size}"
            )
        rgb = np.asarray(img.convert("RGB"), dtype=np.float32)
    luma = float(np.mean(0.299 * rgb[:, :, 0] + 0.587 * rgb[:, :, 1] + 0.114 * rgb[:, :, 2]))
    std_rgb = float(np.std(rgb))
    max_rgb = float(np.max(rgb))
    if luma < 8.0 or std_rgb < 14.0 or max_rgb < 120.0:
        raise MediaValidationError(
            f"Decoded MP4 frame at t={ts:.2f}s looks blank/black: "
            f"luma={luma:.2f}, std={std_rgb:.2f}, max={max_rgb:.1f}"
        )
    return rgb, luma


def make_ffmpeg_progress_parser(
    on_progress: Callable[[int, float], None] | None = None,
) -> Callable[[str], bool]:
    """Build a line parser for FFmpeg `-progress pipe:1` that reports substantive advances."""
    state = {"frame": -1, "out_time_us": -1, "total_size": -1}

    def _on_line(line: str) -> bool:
        stripped = line.strip()
        if "=" not in stripped:
            return False
        key, raw_val = stripped.split("=", 1)
        if key == "progress":
            return raw_val == "end"
        if key not in state:
            return False
        try:
            val = int(raw_val)
        except ValueError:
            return False
        if val <= state[key]:
            return False
        state[key] = val
        if on_progress is not None:
            frame = max(0, state["frame"])
            sec = max(0.0, state["out_time_us"] / 1_000_000.0) if state["out_time_us"] >= 0 else 0.0
            on_progress(frame, sec)
        return True

    return _on_line


_NVENC_VF_CHAIN = (
    "scale=out_color_matrix=bt709:out_range=tv,"
    "format=yuv420p,"
    "setparams=colorspace=bt709:color_primaries=bt709:color_trc=bt709:range=tv"
)
_NVENC_VIDEO_FLAGS: tuple[str, ...] = (
    "-c:v",
    "h264_nvenc",
    "-preset",
    "p5",
    "-tune",
    "hq",
    "-profile:v",
    "high",
    "-level:v",
    "auto",
    "-rc",
    "vbr",
)
_NVENC_QUALITY_FLAGS: tuple[str, ...] = (
    "-b:v",
    "0",
    "-maxrate",
    "24M",
    "-bufsize",
    "48M",
    "-spatial-aq",
    "1",
    "-temporal-aq",
    "1",
)
_NVENC_COLOR_AUDIO_FLAGS: tuple[str, ...] = (
    "-color_primaries",
    "bt709",
    "-color_trc",
    "bt709",
    "-colorspace",
    "bt709",
    "-color_range",
    "tv",
    "-c:a",
    "aac",
    "-b:a",
    "320k",
    "-ar",
    "48000",
    "-ac",
    "2",
    "-shortest",
    "-movflags",
    "+faststart",
)


def _build_nvenc_cmd(
    *,
    frames_root: Path,
    audio_file: Path,
    tmp_out: Path,
    fps: int,
    start_sec: float,
    duration_sec: float,
    frame_pattern: str,
    cq: int,
) -> list[str]:
    return [
        "ffmpeg",
        "-y",
        "-v",
        "error",
        "-nostats",
        "-progress",
        "pipe:1",
        "-framerate",
        str(fps),
        "-i",
        str(frames_root / frame_pattern),
        "-ss",
        f"{start_sec:.6f}",
        "-t",
        f"{duration_sec:.6f}",
        "-i",
        str(audio_file),
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-vf",
        _NVENC_VF_CHAIN,
        *_NVENC_VIDEO_FLAGS,
        "-cq",
        str(cq),
        *_NVENC_QUALITY_FLAGS,
        "-g",
        str(fps * 2),
        "-bf",
        "2",
        "-fps_mode",
        "cfr",
        "-r",
        str(fps),
        "-video_track_timescale",
        str(fps * 1000),
        *_NVENC_COLOR_AUDIO_FLAGS,
        str(tmp_out),
    ]


def encode_frames_nvenc(
    *,
    frames_dir: str | Path,
    audio_path: str | Path,
    output_mp4: str | Path,
    fps: int = 60,
    start_sec: float = 0.0,
    duration_sec: float = 5.0,
    frame_pattern: str = "frame_%05d.png",
    cq: int = 18,
    cancel_event: threading.Event | None = None,
    stall_timeout_sec: float | None = DEFAULT_STALL_TIMEOUT_SEC,
    terminate_grace_sec: float = DEFAULT_TERMINATE_GRACE_SEC,
    on_progress: Callable[[int, float], None] | None = None,
    on_process_started: Callable[[int], Callable[[], None] | None] | None = None,
) -> MediaProbeResult:
    """Encode PNG frame sequence + source audio clip slice into a BT.709 H.264 NVENC MP4."""
    frames_root = Path(frames_dir)
    audio_file = Path(audio_path)
    out_file = Path(output_mp4)
    if not frames_root.is_dir():
        raise FileNotFoundError(f"Frames directory not found: {frames_root}")
    if not audio_file.is_file():
        raise FileNotFoundError(f"Audio file not found: {audio_file}")

    out_file.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = out_file.with_suffix(".tmp.mp4")
    cmd = _build_nvenc_cmd(
        frames_root=frames_root,
        audio_file=audio_file,
        tmp_out=tmp_out,
        fps=fps,
        start_sec=start_sec,
        duration_sec=duration_sec,
        frame_pattern=frame_pattern,
        cq=cq,
    )
    try:
        proc = run_monitored_subprocess(
            cmd,
            cancel_event=cancel_event,
            stall_timeout_sec=stall_timeout_sec,
            terminate_grace_sec=terminate_grace_sec,
            merge_stderr=False,
            on_output_line=make_ffmpeg_progress_parser(on_progress),
            on_process_started=on_process_started,
        )
    except Exception:
        tmp_out.unlink(missing_ok=True)
        raise

    if proc.returncode != 0 or not tmp_out.is_file():
        tmp_out.unlink(missing_ok=True)
        raise RuntimeError(
            f"FFmpeg NVENC encode failed (rc={proc.returncode}):\n{proc.stderr or proc.stdout}"
        )

    tmp_out.replace(out_file)
    return probe_media(
        out_file,
        cancel_event=cancel_event,
        stall_timeout_sec=stall_timeout_sec,
        terminate_grace_sec=terminate_grace_sec,
        on_process_started=on_process_started,
    )
