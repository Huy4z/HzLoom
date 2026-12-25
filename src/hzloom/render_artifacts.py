"""Render preset definitions, PNG frame integrity validation, and input fingerprinting."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from hzloom.media_assets import MediaValidationError
from hzloom.project_models import RenderPresetId, SongProject

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PNG_IEND_TRAILER = b"\x00\x00\x00\x00IEND\xaeB`\x82"

RENDER_PRESETS: dict[RenderPresetId, tuple[int, int, int, str]] = {
    "1080p60": (1920, 1080, 60, "1080p 60fps（标准高刷 16:9）"),
    "1080p30": (1920, 1080, 30, "1080p 30fps（快速档 16:9）"),
    "2k60": (2560, 1440, 60, "2K 60fps（高清 16:9）"),
    "2k30": (2560, 1440, 30, "2K 30fps（高清 16:9）"),
    "4k60": (3840, 2160, 60, "4K 60fps（超清 16:9）"),
    "4k30": (3840, 2160, 30, "4K 30fps（超清 16:9）"),
}


def is_valid_png_frame(path: Path, *, expected_size: tuple[int, int] | None = None) -> bool:
    """Return True if path is a complete, decodable PNG matching optional expected resolution."""
    if not path.is_file():
        return False
    try:
        if path.stat().st_size < 64:
            return False
        with path.open("rb") as fh:
            if fh.read(8) != _PNG_SIGNATURE:
                return False
            fh.seek(-12, 2)
            if fh.read(12) != _PNG_IEND_TRAILER:
                return False
        with Image.open(path) as img:
            if img.format != "PNG":
                return False
            width, height = img.size
            if width <= 0 or height <= 0:
                return False
            if expected_size is not None and (width, height) != expected_size:
                return False
            img.verify()
        return True
    except (OSError, SyntaxError, ValueError, RuntimeError, UnidentifiedImageError):
        return False


def cleanup_partial_frames(frames_dir: Path) -> list[str]:
    """Remove leftover half-written *.part.png and temp files from a frames directory."""
    if not frames_dir.is_dir():
        return []
    removed: list[str] = []
    for entry in frames_dir.iterdir():
        if not entry.is_file():
            continue
        if entry.name.endswith(".part.png") or entry.name.startswith(".tmp_"):
            try:
                entry.unlink(missing_ok=True)
                removed.append(entry.name)
            except OSError:
                continue
    return removed


def validate_encode_only_frames(
    frames_dir: Path,
    frames_relpath: str,
    total_frames: int,
    *,
    expected_size: tuple[int, int] | None = None,
) -> None:
    """Ensure all expected PNG frames exist and pass integrity checks before encode-only."""
    missing = [
        i
        for i in range(1, total_frames + 1)
        if not is_valid_png_frame(frames_dir / f"frame_{i:05d}.png", expected_size=expected_size)
    ]
    if missing:
        raise MediaValidationError(
            f"Cannot re-encode: missing {len(missing)} valid PNG frames in {frames_relpath}"
        )


def _file_content_fingerprint(path: Path | None) -> str:
    if path is None or not path.is_file():
        return "none"
    stat = path.stat()
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return f"{path.name}:{stat.st_size}:{stat.st_mtime_ns}:{digest.hexdigest()[:16]}"


def compute_render_fingerprint(
    *,
    preset: RenderPresetId,
    width: int,
    height: int,
    fps: int,
    project: SongProject,
    audio_path: Path,
    cover_path: Path | None,
    background_path: Path | None,
    custom_scene_blend: Path | None,
) -> str:
    """Compute a deterministic fingerprint of all inputs affecting rendered PNG frames."""
    payload = {
        "preset": preset,
        "width": width,
        "height": height,
        "fps": fps,
        "template_id": project.template_id,
        "visual_components": project.visual_components.model_dump(mode="json"),
        "track": {
            "title": project.track.title,
            "artist": project.track.artist,
            "genre": project.track.genre,
        },
        "assets": {
            "audio": _file_content_fingerprint(audio_path),
            "cover": _file_content_fingerprint(cover_path),
            "background": _file_content_fingerprint(background_path),
            "custom_scene_blend": _file_content_fingerprint(custom_scene_blend),
        },
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]
