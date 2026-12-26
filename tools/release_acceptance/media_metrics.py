"""ffprobe media summaries and deterministic keyframe extraction helpers."""

from __future__ import annotations

import json
import subprocess
from fractions import Fraction
from pathlib import Path
from typing import Any

from tools.release_acceptance.errors import ReleaseAcceptanceError
from tools.release_acceptance.package_builder import sha256_file


def _parse_fps(rate: str | None) -> float:
    if not rate or rate in {"0/0", "N/A"}:
        return 0.0
    try:
        return float(Fraction(rate))
    except (ValueError, ZeroDivisionError):
        return 0.0


def _first_stream(raw: dict[str, Any], kind: str) -> dict[str, Any]:
    for stream in raw.get("streams", []):
        if stream.get("codec_type") == kind:
            return stream
    return {}


def _optional_float(value: Any) -> float | None:
    return round(float(value), 4) if value not in (None, "") else None


def _optional_int(value: Any) -> int | None:
    return int(value) if value not in (None, "") else None


def summarize_probe(raw: dict[str, Any]) -> dict[str, Any]:
    """Summarize raw ffprobe JSON into duration, fps, streams, and A/V sync metrics."""
    video = _first_stream(raw, "video")
    if not video:
        raise ReleaseAcceptanceError("ffprobe failed: no video stream found")
    audio = _first_stream(raw, "audio")
    fmt = raw.get("format", {})
    video_duration = _optional_float(video.get("duration") or fmt.get("duration"))
    audio_duration = _optional_float(audio.get("duration"))
    sync_delta = None
    if video_duration is not None and audio_duration is not None:
        sync_delta = round(abs(video_duration - audio_duration), 4)
    fps = _parse_fps(video.get("avg_frame_rate")) or _parse_fps(video.get("r_frame_rate"))
    frame_count = video.get("nb_read_frames") or video.get("nb_frames") or "0"
    return {
        "width": int(video["width"]),
        "height": int(video["height"]),
        "fps": round(fps, 3),
        "duration_sec": _optional_float(fmt.get("duration")) or video_duration,
        "video_duration_sec": video_duration,
        "audio_duration_sec": audio_duration,
        "av_sync_delta_sec": sync_delta,
        "nb_video_frames": int(frame_count),
        "video_codec": str(video.get("codec_name", "")),
        "pixel_format": str(video.get("pix_fmt", "")),
        "color_space": video.get("color_space"),
        "color_primaries": video.get("color_primaries"),
        "color_transfer": video.get("color_transfer"),
        "color_range": video.get("color_range"),
        "audio_codec": audio.get("codec_name"),
        "audio_sample_rate": _optional_int(audio.get("sample_rate")),
        "audio_channels": _optional_int(audio.get("channels")),
    }


def _run_ffprobe(media_path: Path) -> dict[str, Any]:
    command = [
        "ffprobe",
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        "-count_frames",
        str(media_path),
    ]
    proc = subprocess.run(command, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise ReleaseAcceptanceError(f"ffprobe failed for {media_path}: {proc.stderr}")
    try:
        return json.loads(proc.stdout)
    except ValueError as exc:
        raise ReleaseAcceptanceError(f"ffprobe returned invalid JSON: {exc}") from exc


def _write_json(path: Path | None, payload: dict[str, Any]) -> None:
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def probe_metrics(
    media_path: str | Path,
    *,
    raw_json_path: str | Path | None = None,
    metrics_path: str | Path | None = None,
) -> dict[str, Any]:
    """Probe a media file via ffprobe and optionally persist raw and summary JSON."""
    path = Path(media_path)
    if not path.is_file():
        raise ReleaseAcceptanceError(f"ffprobe failed: media file missing: {path}")
    raw = _run_ffprobe(path)
    _write_json(Path(raw_json_path) if raw_json_path is not None else None, raw)
    summary = summarize_probe(raw)
    _write_json(Path(metrics_path) if metrics_path is not None else None, summary)
    return summary


def extract_keyframe(
    mp4_path: str | Path,
    time_sec: float,
    out_png: str | Path,
) -> dict[str, Any]:
    """Extract one deterministic PNG frame at time_sec from an MP4 via ffmpeg."""
    source = Path(mp4_path)
    target = Path(out_png)
    target.parent.mkdir(parents=True, exist_ok=True)
    command = [
        "ffmpeg",
        "-y",
        "-v",
        "error",
        "-ss",
        f"{time_sec:.4f}",
        "-threads",
        "1",
        "-i",
        str(source),
        "-frames:v",
        "1",
        "-threads",
        "1",
        str(target),
    ]
    proc = subprocess.run(command, capture_output=True, text=True, check=False, timeout=60)
    if proc.returncode != 0 or not target.is_file():
        raise ReleaseAcceptanceError(
            f"ffmpeg keyframe extraction failed at {time_sec:.3f}s from {source}: "
            f"{proc.stderr or proc.stdout}"
        )
    return {
        "path": str(target),
        "time_sec": round(time_sec, 4),
        "sha256": sha256_file(target),
        "size_bytes": target.stat().st_size,
    }


def _keyframe_times(duration_sec: float) -> list[tuple[str, float]]:
    if duration_sec >= 0.6:
        return [
            ("start", round(duration_sec * 0.1, 4)),
            ("mid", round(duration_sec * 0.5, 4)),
            ("end", round(duration_sec * 0.9, 4)),
        ]
    return [("mid", round(duration_sec * 0.5, 4))]


def extract_keyframes(
    mp4_path: str | Path,
    duration_sec: float,
    out_dir: str | Path,
) -> list[dict[str, Any]]:
    """Extract start/mid/end keyframes into out_dir with checksums."""
    target_dir = Path(out_dir)
    frames: list[dict[str, Any]] = []
    for label, time_sec in _keyframe_times(duration_sec):
        frame = extract_keyframe(mp4_path, time_sec, target_dir / f"{label}.png")
        frame["label"] = label
        frames.append(frame)
    return frames
