"""Render job input manifest, environment fingerprinting, and PNG frame integrity audit."""

from __future__ import annotations

import functools
import hashlib
import json
import os
import shutil
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, ValidationError, model_validator

from hzloom.atomic_io import atomic_write_text
from hzloom.blender_env import BlenderGpuError, find_blender_executable
from hzloom.project_models import RenderPresetId, SongProject, utc_now
from hzloom.project_store_contract import ProjectStore
from hzloom.render_artifacts import cleanup_partial_frames, is_valid_png_frame
from hzloom.scene_source import hash_directory_contents
from hzloom.template_registry import TemplatePackError, load_template_pack

RENDER_MANIFEST_FILENAME = "render_manifest.json"
BOUND_AUDIO_STEM = "bound_audio"

EnvSignatureFn = Callable[[], "RenderEnvironmentSignature | Mapping[str, str]"]


class RenderEnvironmentSignature(BaseModel):
    """Render engine and Blender environment signature affecting pixel output."""

    blender_version: str = "unknown"
    engine: str = "BLENDER_EEVEE"
    device: str = "NVIDIA_GPU"


class RenderInputSignature(BaseModel):
    """Exact pinned inputs and environment bound to a full-track render job."""

    preset: RenderPresetId
    width: int = Field(ge=320, le=3840)
    height: int = Field(ge=180, le=2160)
    fps: int = Field(ge=15, le=120)
    duration_sec: float = Field(gt=0.0)
    total_frames: int = Field(ge=1)
    template_id: str
    template_version: str = "unknown"
    template_manifest_sha256: str = "unknown"
    scene_source: Literal["workbench", "custom_scene"] = "workbench"
    custom_scene_relpath: str | None = None
    custom_scene_sha256: str = "none"
    bound_assets_sha256: str = "none"
    audio_relpath: str | None = None
    audio_filename: str | None = None
    audio_sha256: str
    audio_size: int = Field(default=0, ge=0)
    features_relpath: str | None = None
    features_sha256: str = "none"
    cover_relpath: str | None = None
    cover_sha256: str = "none"
    background_relpath: str | None = None
    background_sha256: str = "none"
    visual_components_sha256: str
    track_metadata_sha256: str
    render_env: RenderEnvironmentSignature = Field(default_factory=RenderEnvironmentSignature)


class RenderJobManifest(BaseModel):
    """Persisted per-job manifest stored inside the private render frames directory."""

    schema_version: str = "1.0"
    job_id: str
    previous_job_ids: list[str] = Field(default_factory=list)
    project_id: str
    frames_dir_relpath: str
    render_fingerprint: str
    inputs: RenderInputSignature
    png_compression: int | None = Field(default=15, ge=0, le=100)
    png_compression_levels: list[int] = Field(default_factory=list)
    bound_audio_filename: str | None = None
    status: str = "in_progress"
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def _sync_png_compression_provenance(self) -> RenderJobManifest:
        levels = sorted(set(self.png_compression_levels))
        if not levels and self.png_compression is not None:
            levels = [self.png_compression]
        if len(levels) == 1:
            self.png_compression = levels[0]
        elif len(levels) > 1:
            self.png_compression = None
        self.png_compression_levels = levels
        return self


@dataclass(frozen=True)
class FrameAuditResult:
    """Verified frame integrity summary for a single frames directory."""

    total_frames: int
    valid_frames: int
    invalid_frames: int
    missing_frames: int
    partial_files: int
    invalid_indices: tuple[int, ...] = ()

    @property
    def is_complete(self) -> bool:
        return self.total_frames > 0 and self.valid_frames == self.total_frames


def sha256_file(path: Path | None) -> str:
    """Compute full SHA-256 hex digest of a file, or 'none' if absent."""
    if path is None or not path.is_file():
        return "none"
    digest = hashlib.sha256()
    try:
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                digest.update(chunk)
    except OSError:
        return "none"
    return digest.hexdigest()


def _canonical_sha256(payload: object) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


@functools.lru_cache(maxsize=4)
def _detect_blender_version_cached() -> str:
    try:
        blender_bin = find_blender_executable()
        proc = subprocess.run(
            [blender_bin, "--version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (BlenderGpuError, OSError, subprocess.SubprocessError):
        return "unknown"
    first_line = (proc.stdout or "").splitlines()[0].strip() if proc.stdout else ""
    return first_line or "unknown"


def resolve_render_env_signature(
    *,
    is_real_blender: bool,
    env_signature_fn: EnvSignatureFn | None = None,
) -> RenderEnvironmentSignature:
    """Resolve current render environment signature, honoring injectable test overrides."""
    if env_signature_fn is not None:
        raw = env_signature_fn()
        if isinstance(raw, RenderEnvironmentSignature):
            return raw
        return RenderEnvironmentSignature.model_validate(dict(raw))
    if is_real_blender:
        return RenderEnvironmentSignature(
            blender_version=_detect_blender_version_cached(),
            engine="BLENDER_EEVEE",
            device="NVIDIA_GPU",
        )
    return RenderEnvironmentSignature(
        blender_version="injected-runner",
        engine="BLENDER_EEVEE",
        device="injected-gpu",
    )


def _template_manifest_signature(
    template_id: str, templates_root: str | Path | None = None
) -> tuple[str, str]:
    try:
        pack = load_template_pack(template_id, templates_root=templates_root)
    except (FileNotFoundError, TemplatePackError, OSError):
        return "unknown", "unknown"
    manifest_file = pack.root_dir / "manifest.json"
    return pack.manifest.version, sha256_file(manifest_file)


def _resolve_signature_scene_fields(
    project: SongProject, *, is_custom: bool
) -> tuple[Literal["workbench", "custom_scene"], str, str, str]:
    eh = project.escape_hatch
    source: Literal["workbench", "custom_scene"] = "custom_scene" if is_custom else "workbench"
    template_id = (
        (eh.bound_template_id or project.template_id) if is_custom else project.template_id
    )
    components = (
        eh.bound_visual_components
        if is_custom and eh.bound_visual_components is not None
        else project.visual_components
    )
    comp_hash = _canonical_sha256(components.model_dump(mode="json"))
    track = project.track
    track_hash = (
        "bound_in_scene"
        if is_custom
        else _canonical_sha256({"title": track.title, "artist": track.artist, "genre": track.genre})
    )
    return source, template_id, comp_hash, track_hash


def build_render_input_signature(
    *,
    preset: RenderPresetId,
    width: int,
    height: int,
    fps: int,
    duration_sec: float,
    total_frames: int,
    project: SongProject,
    audio_path: Path,
    features_path: Path | None,
    cover_path: Path | None,
    background_path: Path | None,
    custom_scene_blend: Path | None,
    render_env: RenderEnvironmentSignature,
    templates_root: str | Path | None = None,
    bound_assets_dir: Path | None = None,
) -> RenderInputSignature:
    """Build a complete, pinned RenderInputSignature for frame fingerprinting."""
    is_custom = custom_scene_blend is not None
    scene_source, effective_template, comp_hash, track_hash = _resolve_signature_scene_fields(
        project, is_custom=is_custom
    )
    tpl_ver, tpl_hash = _template_manifest_signature(
        effective_template, templates_root=templates_root
    )
    return RenderInputSignature(
        preset=preset,
        width=width,
        height=height,
        fps=fps,
        duration_sec=round(float(duration_sec), 6),
        total_frames=total_frames,
        template_id=effective_template,
        template_version=tpl_ver,
        template_manifest_sha256=tpl_hash,
        scene_source=scene_source,
        custom_scene_relpath=(project.escape_hatch.scene_blend_relpath if is_custom else None),
        custom_scene_sha256=sha256_file(custom_scene_blend),
        bound_assets_sha256=hash_directory_contents(bound_assets_dir) if is_custom else "none",
        audio_relpath=project.assets.audio_relpath,
        audio_filename=project.assets.audio_filename or audio_path.name,
        audio_sha256=sha256_file(audio_path),
        audio_size=audio_path.stat().st_size if audio_path.is_file() else 0,
        features_relpath=project.audio_features_relpath,
        features_sha256=sha256_file(features_path),
        cover_relpath=None if is_custom else project.assets.cover_relpath,
        cover_sha256="none" if is_custom else sha256_file(cover_path),
        background_relpath=None if is_custom else project.assets.effective_background_relpath,
        background_sha256="none" if is_custom else sha256_file(background_path),
        visual_components_sha256=comp_hash,
        track_metadata_sha256=track_hash,
        render_env=render_env,
    )


def compute_manifest_fingerprint(inputs: RenderInputSignature) -> str:
    """Compute a deterministic fingerprint over all frame-affecting pinned inputs."""
    payload = inputs.model_dump(
        mode="json",
        exclude={
            "audio_relpath",
            "audio_filename",
            "features_relpath",
            "cover_relpath",
            "background_relpath",
            "custom_scene_relpath",
        },
    )
    return _canonical_sha256(payload)


def describe_input_mismatch(
    stored: RenderInputSignature, current: RenderInputSignature
) -> list[str]:
    """Return human-readable incompatibility reasons between stored and current render inputs."""
    reasons: list[str] = []
    if (
        stored.audio_sha256 != current.audio_sha256
        or stored.audio_size != current.audio_size
        or stored.features_sha256 != current.features_sha256
    ):
        reasons.append("音频文件或音频分析结果已变更")
    if (
        stored.template_id != current.template_id
        or stored.template_version != current.template_version
        or stored.template_manifest_sha256 != current.template_manifest_sha256
    ):
        reasons.append("模板或模板清单已变更")
    if (
        stored.scene_source != current.scene_source
        or stored.custom_scene_sha256 != current.custom_scene_sha256
        or stored.bound_assets_sha256 != current.bound_assets_sha256
    ):
        reasons.append("画面来源或手改 Blender 场景已变更")
    if (
        stored.preset,
        stored.width,
        stored.height,
        stored.fps,
        stored.total_frames,
        stored.duration_sec,
    ) != (
        current.preset,
        current.width,
        current.height,
        current.fps,
        current.total_frames,
        current.duration_sec,
    ):
        reasons.append("输出档位、分辨率、帧率或时长已变更")
    if (
        stored.cover_sha256 != current.cover_sha256
        or stored.background_sha256 != current.background_sha256
    ):
        reasons.append("封面或背景素材已变更")
    if (
        stored.visual_components_sha256 != current.visual_components_sha256
        or stored.track_metadata_sha256 != current.track_metadata_sha256
    ):
        reasons.append("视觉组件或曲目文字设置已变更")
    if stored.render_env != current.render_env:
        reasons.append("渲染环境（Blender/引擎/设备）已变更")
    return reasons


def audit_frame_sequence(
    frames_dir: Path,
    total_frames: int,
    *,
    expected_size: tuple[int, int] | None = None,
) -> FrameAuditResult:
    """Inspect frames 1..total_frames, separating valid, invalid/corrupt, and missing frames."""
    if total_frames <= 0 or not frames_dir.is_dir():
        return FrameAuditResult(
            total_frames=max(0, total_frames),
            valid_frames=0,
            invalid_frames=0,
            missing_frames=max(0, total_frames),
            partial_files=0,
        )
    valid = 0
    invalid_indices: list[int] = []
    for idx in range(1, total_frames + 1):
        frame_path = frames_dir / f"frame_{idx:05d}.png"
        if not frame_path.exists():
            continue
        if is_valid_png_frame(frame_path, expected_size=expected_size):
            valid += 1
        else:
            invalid_indices.append(idx)
    partial_files = sum(
        1
        for entry in frames_dir.iterdir()
        if entry.is_file() and entry.name.endswith((".part.png", ".part.tga"))
    )
    return FrameAuditResult(
        total_frames=total_frames,
        valid_frames=valid,
        invalid_frames=len(invalid_indices),
        missing_frames=max(0, total_frames - valid),
        partial_files=partial_files,
        invalid_indices=tuple(invalid_indices),
    )


def purge_invalid_and_partial_frames(
    frames_dir: Path,
    total_frames: int,
    *,
    expected_size: tuple[int, int] | None = None,
) -> FrameAuditResult:
    """Delete leftover partial files and invalid/wrong-size PNGs before resume rendering."""
    cleanup_partial_frames(frames_dir)
    audit = audit_frame_sequence(frames_dir, total_frames, expected_size=expected_size)
    for idx in audit.invalid_indices:
        (frames_dir / f"frame_{idx:05d}.png").unlink(missing_ok=True)
    return audit


def ensure_bound_audio_snapshot(frames_dir: Path, audio_path: Path) -> str:
    """Bind an immutable copied audio snapshot inside frames_dir for render and encode."""
    frames_dir.mkdir(parents=True, exist_ok=True)
    suffix = audio_path.suffix.lower() or ".wav"
    filename = f"{BOUND_AUDIO_STEM}{suffix}"
    dest = frames_dir / filename
    expected_sha = sha256_file(audio_path)
    if dest.is_file() and sha256_file(dest) == expected_sha:
        return filename
    dest.unlink(missing_ok=True)
    tmp_dest = frames_dir / f".tmp_{filename}"
    try:
        shutil.copy2(audio_path, tmp_dest)
        os.replace(tmp_dest, dest)
        return filename
    finally:
        tmp_dest.unlink(missing_ok=True)


def resolve_verified_bound_audio(
    store: ProjectStore,
    project_id: str,
    frames_dir: Path,
    manifest: RenderJobManifest,
) -> Path | None:
    """Return the verified audio file whose SHA-256 matches manifest.inputs.audio_sha256."""
    expected_sha = manifest.inputs.audio_sha256
    if manifest.bound_audio_filename:
        candidate = frames_dir / manifest.bound_audio_filename
        if candidate.is_file() and sha256_file(candidate) == expected_sha:
            return candidate
    if manifest.inputs.audio_relpath:
        try:
            fallback = store.resolve_asset_path(project_id, manifest.inputs.audio_relpath)
        except Exception:
            fallback = None
        if fallback is not None and fallback.is_file() and sha256_file(fallback) == expected_sha:
            return fallback
    return None


def save_render_manifest(frames_dir: Path, manifest: RenderJobManifest) -> Path:
    """Atomically write render_manifest.json and legacy .render_fingerprint."""
    frames_dir.mkdir(parents=True, exist_ok=True)
    path = frames_dir / RENDER_MANIFEST_FILENAME
    atomic_write_text(path, manifest.model_dump_json(indent=2))
    atomic_write_text(frames_dir / ".render_fingerprint", manifest.render_fingerprint)
    return path


def load_render_manifest(frames_dir: Path) -> RenderJobManifest | None:
    """Load and validate render_manifest.json if present and well-formed."""
    path = frames_dir / RENDER_MANIFEST_FILENAME
    if not path.is_file():
        return None
    try:
        return RenderJobManifest.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValidationError):
        return None


def update_manifest_status(
    frames_dir: Path,
    status: str,
    *,
    now_fn: Callable[[], datetime] = utc_now,
) -> None:
    """Update status and updated_at on an existing render_manifest.json if present."""
    manifest = load_render_manifest(frames_dir)
    if manifest is None:
        return
    updated = manifest.model_copy(update={"status": status, "updated_at": now_fn()})
    save_render_manifest(frames_dir, updated)


def resolve_manifest_compression_levels(
    frames_dir: Path,
    *,
    reuse_existing: bool,
    total_frames: int,
    expected_size: tuple[int, int],
    png_compression: int,
) -> list[int]:
    """Compute truthful distinct PNG compression levels for reused and newly rendered frames."""
    if not reuse_existing:
        return [png_compression]
    audit = audit_frame_sequence(frames_dir, total_frames, expected_size=expected_size)
    old_manifest = load_render_manifest(frames_dir)
    if old_manifest is None:
        old_levels = [15]
    else:
        old_levels = list(old_manifest.png_compression_levels)
        if not old_levels and old_manifest.png_compression is not None:
            old_levels = [old_manifest.png_compression]
    levels = set(old_levels)
    if audit.valid_frames < total_frames:
        levels.add(png_compression)
    return sorted(levels) or [png_compression]


def iter_project_render_manifests(
    store: ProjectStore, project_id: str
) -> list[tuple[Path, RenderJobManifest]]:
    """Return all valid persisted (frames_dir, RenderJobManifest) pairs newest-first."""
    render_root = store.resolve_asset_path(project_id, "render")
    if not render_root.is_dir():
        return []
    found: list[tuple[Path, RenderJobManifest]] = []
    for child in render_root.iterdir():
        if not child.is_dir() or not child.name.startswith("frames_"):
            continue
        manifest = load_render_manifest(child)
        if manifest is not None:
            found.append((child, manifest))
    found.sort(key=lambda item: item[1].updated_at, reverse=True)
    return found


def find_matching_render_manifest(
    store: ProjectStore,
    project_id: str,
    fingerprint: str,
    *,
    expected_size: tuple[int, int],
) -> tuple[Path, RenderJobManifest, FrameAuditResult] | None:
    """Find the best matching persisted manifest for fingerprint with most valid frames."""
    best: tuple[int, Path, RenderJobManifest, FrameAuditResult] | None = None
    for frames_dir, manifest in iter_project_render_manifests(store, project_id):
        if manifest.render_fingerprint != fingerprint:
            continue
        audit = audit_frame_sequence(
            frames_dir, manifest.inputs.total_frames, expected_size=expected_size
        )
        if best is None or audit.valid_frames > best[0]:
            best = (audit.valid_frames, frames_dir, manifest, audit)
    if best is None:
        return None
    return best[1], best[2], best[3]


def find_render_manifest_by_job_id(
    store: ProjectStore, project_id: str, source_job_id: str
) -> tuple[Path, RenderJobManifest] | None:
    """Find a persisted manifest by current or previous job id."""
    for frames_dir, manifest in iter_project_render_manifests(store, project_id):
        if manifest.job_id == source_job_id or source_job_id in manifest.previous_job_ids:
            return frames_dir, manifest
    return None
