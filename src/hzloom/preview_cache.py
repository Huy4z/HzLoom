"""Deterministic content-hash cache key computation for TruePreview artifacts."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Literal

from hzloom.project_models import SongProject
from hzloom.visual_components import VisualComponents

PreviewKind = Literal["frame", "clip"]
PreviewSceneSource = Literal["workbench", "custom_scene"]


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
    scene_source: PreviewSceneSource = "workbench",
    effective_template_id: str | None = None,
    effective_components: VisualComponents | None = None,
    features_path: Path | None = None,
    bound_assets_sha256: str = "none",
) -> str:
    """Compute a deterministic 16-char content hash for preview cache lookup."""
    template_id = effective_template_id or project.template_id
    components = effective_components or project.visual_components
    if scene_source == "custom_scene":
        payload: dict[str, object] = {
            "kind": kind,
            "scene_source": "custom_scene",
            "template_id": template_id,
            "bound_components": components.model_dump(mode="json"),
            "assets": {
                "audio": file_fingerprint(audio_path),
                "features": file_fingerprint(features_path),
                "bound_hud_assets": bound_assets_sha256,
            },
            "params": params,
        }
    else:
        payload = {
            "kind": kind,
            "template_id": template_id,
            "visual_components": components.model_dump(mode="json"),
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
