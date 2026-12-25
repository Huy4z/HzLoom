"""Deterministic content-hash cache key computation for TruePreview artifacts."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Literal

from hzloom.project_models import SongProject

PreviewKind = Literal["frame", "clip"]


def file_fingerprint(path: Path | None) -> str:
    """Compute a fast stat fingerprint for a preview input file."""
    if path is None or not path.is_file():
        return "none"
    stat = path.stat()
    return f"{path.name}:{stat.st_size}:{stat.st_mtime_ns}"


def compute_preview_cache_key(
    *,
    kind: PreviewKind,
    project: SongProject,
    audio_path: Path,
    cover_path: Path | None,
    background_path: Path | None,
    params: dict[str, object],
) -> str:
    """Compute a deterministic 16-char content hash for preview cache lookup."""
    payload = {
        "kind": kind,
        "template_id": project.template_id,
        "visual_components": project.visual_components.model_dump(mode="json"),
        "track": {
            "title": project.track.title,
            "artist": project.track.artist,
            "genre": project.track.genre,
        },
        "assets": {
            "audio": file_fingerprint(audio_path),
            "cover": file_fingerprint(cover_path),
            "background": file_fingerprint(background_path),
        },
        "params": params,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
