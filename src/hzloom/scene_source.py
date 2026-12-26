"""Unified scene-source resolution, custom-scene driver binding, and pinned input verification."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from hzloom.escape_hatch_service import (
    ESCAPE_HATCH_HUD_RELPATH,
    SCENE_BLEND_RELPATH,
    EscapeHatchService,
    scene_blend_relpath_for_project,
)
from hzloom.media_assets import MediaValidationError
from hzloom.project_models import SongProject
from hzloom.project_store_contract import ProjectStore
from hzloom.visual_components import VisualComponents

SceneSource = Literal["workbench", "custom_scene"]

_PINNED_LABELS: dict[str, str] = {
    "audio": "原曲音频",
    "features": "音频特征文件",
    "cover": "封面图",
    "background": "背景图",
    "custom_scene_blend": "手改 Blender 场景（scene.blend）",
    "bound_hud_assets": "手改场景附属资源（escape_hatch/hud）",
}
_REQUIRED_BOUND_HUD_FILES = (
    "hud_backplate.png",
    "hud_foreground.png",
    "cover_resolved.png",
    "background_resolved.png",
)
_LEGACY_BOUND_HUD_RELPATH = "legacy-art"


class PinnedInputChangedError(RuntimeError):
    """Raised when queued pinned inputs or custom scene changed/disappeared before start."""


@dataclass(frozen=True)
class ResolvedSceneBinding:
    """Resolved scene source and effective template/components bound to that source."""

    scene_source: SceneSource
    custom_scene_blend: Path | None
    template_id: str
    components: VisualComponents
    bound_assets_dir: Path | None = None
    custom_scene_relpath: str | None = None

    @property
    def use_custom_scene(self) -> bool:
        return self.scene_source == "custom_scene"


def sha256_file_or_none(path: Path | None) -> str:
    """Compute SHA-256 hex digest of a file, or 'none' if absent/unreadable."""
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


def hash_directory_contents(directory: Path | None) -> str:
    """Compute deterministic SHA-256 over all files inside directory, or 'none' if absent."""
    if directory is None or directory.is_symlink() or not directory.is_dir():
        return "none"
    resolved_dir = directory.resolve()
    entries: list[tuple[str, str]] = []
    try:
        for child in sorted(directory.rglob("*")):
            if child.is_symlink():
                continue
            try:
                if not child.resolve().is_relative_to(resolved_dir):
                    continue
            except OSError:
                continue
            if child.is_file():
                rel = child.relative_to(directory).as_posix()
                entries.append((rel, sha256_file_or_none(child)))
    except OSError:
        return "none"
    if not entries:
        return "none"
    raw = json.dumps(entries, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def resolve_requested_scene_source(
    *,
    scene_source: SceneSource | None,
    use_custom_scene: bool | None,
) -> SceneSource | None:
    """Validate and normalize explicit scene_source and legacy use_custom_scene flags."""
    if scene_source is not None and use_custom_scene is not None:
        expected: SceneSource = "custom_scene" if use_custom_scene else "workbench"
        if scene_source != expected:
            raise MediaValidationError(
                f"参数冲突：scene_source={scene_source!r} 与 "
                f"use_custom_scene={use_custom_scene!r} 不一致"
            )
        return scene_source
    if scene_source is not None:
        return scene_source
    if use_custom_scene is True:
        return "custom_scene"
    if use_custom_scene is False:
        return "workbench"
    return None


def resolve_project_scene_binding(
    store: ProjectStore,
    project_id: str,
    *,
    scene_source: SceneSource | None = None,
    use_custom_scene: bool | None = None,
    missing_scene_msg: str = "尚未导出 scene.blend，无法基于手改工程执行渲染",
) -> tuple[SongProject, ResolvedSceneBinding]:
    """Resolve scene source and bound driver settings identically for preview and full export."""
    requested = resolve_requested_scene_source(
        scene_source=scene_source,
        use_custom_scene=use_custom_scene,
    )
    project, blend_path = EscapeHatchService(store).sync_custom_edit_state(project_id)
    eh = project.escape_hatch
    preferred = eh.is_custom_edited and eh.use_custom_scene_for_render
    use_custom = requested == "custom_scene" or (requested is None and preferred)
    relpath = scene_blend_relpath_for_project(project)
    if use_custom:
        if blend_path is None or not blend_path.is_file():
            raise MediaValidationError(
                f"{missing_scene_msg}（请重新导出 scene.blend，"
                '或显式使用 scene_source="workbench"）'
            )
        hud_dir = _resolve_bound_hud_dir(store, project_id, required=eh.exported_sha256 is not None)
        return project, ResolvedSceneBinding(
            scene_source="custom_scene",
            custom_scene_blend=blend_path,
            template_id=eh.bound_template_id or project.template_id,
            components=(
                eh.bound_visual_components.model_copy(deep=True)
                if eh.bound_visual_components is not None
                else project.visual_components.model_copy(deep=True)
            ),
            bound_assets_dir=hud_dir,
            custom_scene_relpath=relpath,
        )
    return project, ResolvedSceneBinding(
        scene_source="workbench",
        custom_scene_blend=None,
        template_id=project.template_id,
        components=project.visual_components.model_copy(deep=True),
        bound_assets_dir=None,
        custom_scene_relpath=None,
    )


def _has_timecode_asset(hud_dir: Path) -> bool:
    for entry in hud_dir.iterdir():
        if entry.is_symlink() or not entry.is_file():
            continue
        if entry.name == "timecode_blank.png" or (
            entry.name.startswith("timecode_") and entry.name.endswith(".png")
        ):
            return True
    return False


def _missing_bound_hud_assets(hud_dir: Path) -> list[str]:
    missing = [
        name
        for name in _REQUIRED_BOUND_HUD_FILES
        if (hud_dir / name).is_symlink() or not (hud_dir / name).is_file()
    ]
    if not _has_timecode_asset(hud_dir):
        missing.append("timecode_*.png")
    return missing


def _bound_hud_candidates(store: ProjectStore, project_id: str) -> list[Path]:
    candidates: list[Path] = []
    for relpath in (ESCAPE_HATCH_HUD_RELPATH, _LEGACY_BOUND_HUD_RELPATH):
        candidate = store.resolve_asset_path(project_id, relpath)
        if candidate.is_dir() and not candidate.is_symlink():
            candidates.append(candidate)
    return candidates


def _resolve_bound_hud_dir(store: ProjectStore, project_id: str, *, required: bool) -> Path | None:
    candidates = _bound_hud_candidates(store, project_id)
    for candidate in candidates:
        if not _missing_bound_hud_assets(candidate):
            return candidate
    if not candidates:
        if not required:
            return None
        raise MediaValidationError(
            "手改场景缺少绑定的附属资源目录 escape_hatch/hud；"
            '请重新导出或装配 scene.blend 补齐资源，或显式改用 scene_source="workbench"。'
        )
    missing = _missing_bound_hud_assets(candidates[0])
    if missing:
        raise MediaValidationError(
            f"手改场景缺少绑定的附属资源（escape_hatch/hud：{', '.join(missing)}）；"
            '请重新导出或装配 scene.blend 补齐资源，或显式改用 scene_source="workbench"。'
        )
    return candidates[0]


def custom_scene_relpath_for_binding(binding: ResolvedSceneBinding) -> str | None:
    """Return the tracked scene relpath when binding targets custom_scene, else None."""
    if not binding.use_custom_scene:
        return None
    return binding.custom_scene_relpath or SCENE_BLEND_RELPATH


def collect_pinned_input_hashes(
    *,
    scene_source: SceneSource,
    audio_path: Path,
    features_path: Path | None,
    cover_path: Path | None,
    background_path: Path | None,
    custom_scene_blend: Path | None,
    bound_assets_dir: Path | None,
) -> dict[str, str]:
    """Collect content hashes for all inputs pinned to a queued preview or render job."""
    hashes: dict[str, str] = {"audio": sha256_file_or_none(audio_path)}
    if features_path is not None:
        hashes["features"] = sha256_file_or_none(features_path)
    if scene_source == "custom_scene":
        hashes["custom_scene_blend"] = sha256_file_or_none(custom_scene_blend)
        hashes["bound_hud_assets"] = hash_directory_contents(bound_assets_dir)
    else:
        hashes["cover"] = sha256_file_or_none(cover_path)
        hashes["background"] = sha256_file_or_none(background_path)
    return hashes


def verify_pinned_input_hashes(
    expected: dict[str, str],
    current: dict[str, str],
    *,
    operation_label: str,
) -> None:
    """Verify queued pinned inputs have not changed or disappeared before execution starts."""
    changed: list[str] = []
    missing: list[str] = []
    for key, exp_val in expected.items():
        cur_val = current.get(key, "none")
        if cur_val == exp_val:
            continue
        label = _PINNED_LABELS.get(key, key)
        if exp_val != "none" and cur_val == "none":
            missing.append(label)
        else:
            changed.append(label)
    if not changed and not missing:
        return
    parts: list[str] = []
    if missing:
        parts.append(f"已缺失：{', '.join(missing)}")
    if changed:
        parts.append(f"已变更：{', '.join(changed)}")
    detail = "；".join(parts)
    raise PinnedInputChangedError(
        f"排队期间原固定输入发生变动且无法取得原版本（{detail}），请重新提交{operation_label}"
    )
