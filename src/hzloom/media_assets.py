"""Audio/image upload validation, embedded cover extraction, and curve downsampling."""

from __future__ import annotations

import base64
import io
import mimetypes
from pathlib import Path

import mutagen
import numpy as np
from mutagen.flac import Picture
from PIL import Image, UnidentifiedImageError

from hzloom.models import AudioFeatures

SUPPORTED_AUDIO_EXTENSIONS: frozenset[str] = frozenset({".wav", ".mp3", ".flac", ".m4a", ".ogg"})
SUPPORTED_IMAGE_EXTENSIONS: frozenset[str] = frozenset({".png", ".jpg", ".jpeg", ".webp"})

_MIME_TO_EXT = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
}

_FORMAT_TO_EXT = {
    "PNG": ".png",
    "JPEG": ".jpg",
    "WEBP": ".webp",
}


class MediaValidationError(ValueError):
    """Raised when an uploaded audio or image asset fails format or integrity validation."""


def sanitize_original_filename(filename: str | None, fallback: str) -> str:
    """Return a clean basename stripped of any client directory components."""
    raw = (filename or "").replace("\\", "/").split("/")[-1].strip()
    return raw or fallback


def validate_audio_upload(filename: str | None, data: bytes) -> tuple[str, str]:
    """Validate audio upload extension and non-empty payload; return (clean_name, ext)."""
    clean_name = sanitize_original_filename(filename, "audio.wav")
    ext = Path(clean_name).suffix.lower()
    if ext not in SUPPORTED_AUDIO_EXTENSIONS:
        allowed = ", ".join(sorted(SUPPORTED_AUDIO_EXTENSIONS))
        raise MediaValidationError(
            f"Unsupported audio format {ext or '(none)'!r}; allowed: {allowed}"
        )
    if not data:
        raise MediaValidationError("Uploaded audio file is empty")
    return clean_name, ext


def validate_image_upload(filename: str | None, data: bytes) -> tuple[str, str]:
    """Validate image upload extension and Pillow format; return (clean_name, canonical_ext)."""
    clean_name = sanitize_original_filename(filename, "image.png")
    ext = Path(clean_name).suffix.lower()
    if ext not in SUPPORTED_IMAGE_EXTENSIONS:
        allowed = ", ".join(sorted(SUPPORTED_IMAGE_EXTENSIONS))
        raise MediaValidationError(
            f"Unsupported image format {ext or '(none)'!r}; allowed: {allowed}"
        )
    if not data:
        raise MediaValidationError("Uploaded image file is empty")
    try:
        with Image.open(io.BytesIO(data)) as img:
            fmt = (img.format or "").upper()
            img.verify()
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise MediaValidationError(f"Invalid or corrupted image file: {clean_name}") from exc
    canonical_ext = _FORMAT_TO_EXT.get(fmt)
    if canonical_ext is None:
        raise MediaValidationError(
            f"Unsupported decoded image format {fmt or '(unknown)'!r}; allowed: PNG, JPEG, WEBP"
        )
    return clean_name, canonical_ext


def guess_media_type(path: Path) -> str:
    """Return an HTTP Content-Type for a stored audio or image file."""
    guessed, _ = mimetypes.guess_type(str(path))
    if guessed:
        return guessed
    ext = path.suffix.lower()
    if ext == ".flac":
        return "audio/flac"
    if ext == ".webp":
        return "image/webp"
    return "application/octet-stream"


def parse_filename_artist_title(filename: str) -> tuple[str, str]:
    """Derive (artist, title) from a source audio filename when tags are absent."""
    stem = Path(sanitize_original_filename(filename, "Untitled")).stem
    for sep in (" - ", " — ", " – "):
        if sep in stem:
            left, right = stem.split(sep, maxsplit=1)
            artist = left.strip() or "Unknown Artist"
            title = right.strip() or stem.strip() or "Untitled"
            return artist, title
    return "Unknown Artist", stem.strip() or "Untitled"


def _extract_tag_text(tags: object, keys: tuple[str, ...]) -> str | None:
    for key in keys:
        try:
            value = tags.get(key)  # type: ignore[attr-defined]
        except Exception:
            value = None
        if not value:
            continue
        if isinstance(value, (list, tuple)):
            raw = str(value[0]).strip()
        elif hasattr(value, "text") and value.text:
            raw = str(value.text[0]).strip()
        else:
            raw = str(value).strip()
        if raw:
            return raw
    return None


def apply_original_filename_metadata(
    features: AudioFeatures,
    audio_path: Path,
    original_filename: str,
) -> AudioFeatures:
    """Restore original uploaded filename fallback metadata when stored as `inputs/audio.<ext>`."""
    clean_name = sanitize_original_filename(original_filename, audio_path.name)
    meta = features.metadata
    if meta.metadata_source == "tags":
        updated_meta = meta.model_copy(update={"source_filename": clean_name})
        return features.model_copy(update={"metadata": updated_meta})

    tag_title: str | None = None
    tag_artist: str | None = None
    try:
        mfile = mutagen.File(str(audio_path))
    except Exception:
        mfile = None
    if mfile is not None and getattr(mfile, "tags", None):
        tags = mfile.tags
        tag_title = _extract_tag_text(tags, ("TIT2", "title", "\xa9nam"))
        tag_artist = _extract_tag_text(tags, ("TPE1", "artist", "\xa9ART"))

    fallback_artist, fallback_title = parse_filename_artist_title(clean_name)
    updated_meta = meta.model_copy(
        update={
            "title": tag_title or fallback_title,
            "artist": tag_artist or fallback_artist,
            "source_filename": clean_name,
        }
    )
    return features.model_copy(update={"metadata": updated_meta})


def _validate_extracted_cover(
    raw_bytes: bytes, mime_hint: str | None = None
) -> tuple[bytes, str] | None:
    if not raw_bytes:
        return None
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            fmt = (img.format or "").upper()
            img.verify()
    except (UnidentifiedImageError, OSError, ValueError):
        return None
    ext = _FORMAT_TO_EXT.get(fmt)
    if ext is None:
        ext = _MIME_TO_EXT.get((mime_hint or "").lower())
    if ext is None:
        return None
    return raw_bytes, ext


def extract_embedded_cover_bytes(audio_path: Path) -> tuple[bytes, str] | None:
    """Extract embedded cover art bytes and file extension from MP3/FLAC/M4A/OGG if present."""
    try:
        mfile = mutagen.File(str(audio_path))
    except Exception:
        return None
    if mfile is None:
        return None

    # 1. FLAC pictures (prefer Front Cover type == 3)
    pictures = getattr(mfile, "pictures", None)
    if pictures:
        ordered_pics = sorted(
            pictures, key=lambda p: 0 if getattr(p, "type", None) == 3 else 1
        )
        for pic in ordered_pics:
            result = _validate_extracted_cover(
                getattr(pic, "data", b""), getattr(pic, "mime", None)
            )
            if result is not None:
                return result

    tags = getattr(mfile, "tags", None)
    if not tags:
        return None

    # 2. ID3 APIC frames (MP3, prefer Front Cover type == 3)
    try:
        apic_frames = [
            tags.get(key) for key in list(tags.keys()) if str(key).startswith("APIC")
        ]
        apic_frames.sort(key=lambda f: 0 if getattr(f, "type", None) == 3 else 1)
        for frame in apic_frames:
            data = getattr(frame, "data", None)
            mime = getattr(frame, "mime", None)
            if isinstance(data, bytes):
                result = _validate_extracted_cover(data, mime)
                if result is not None:
                    return result
    except Exception:
        pass

    # 3. MP4 / M4A `covr` atom
    try:
        covr = tags.get("covr")
        if covr and isinstance(covr, list):
            for entry in covr:
                result = _validate_extracted_cover(bytes(entry))
                if result is not None:
                    return result
    except Exception:
        pass

    # 4. Vorbis / Ogg `METADATA_BLOCK_PICTURE`
    try:
        raw_blocks = tags.get("METADATA_BLOCK_PICTURE") or tags.get("metadata_block_picture")
        if raw_blocks and isinstance(raw_blocks, list):
            for block in raw_blocks:
                decoded = base64.b64decode(block)
                pic = Picture(decoded)
                result = _validate_extracted_cover(pic.data, pic.mime)
                if result is not None:
                    return result
    except Exception:
        pass

    return None


def downsample_curve(values: list[float], max_points: int = 180) -> list[float]:
    """Downsample a frame-rate scalar envelope to <= `max_points` preserving energy peaks."""
    if not values:
        return []
    arr = np.asarray(values, dtype=np.float32)
    if arr.size <= max_points:
        return [round(float(v), 4) for v in np.clip(arr, 0.0, 1.0)]

    edges = np.linspace(0, arr.size, max_points + 1, dtype=np.int64)
    out: list[float] = []
    for idx in range(max_points):
        lo, hi = int(edges[idx]), max(int(edges[idx]) + 1, int(edges[idx + 1]))
        chunk = arr[lo:hi]
        # Blend mean + peak so dynamic drops remain legible in the workbench waveform view.
        val = 0.65 * float(np.mean(chunk)) + 0.35 * float(np.max(chunk))
        out.append(round(min(1.0, max(0.0, val)), 4))
    return out
