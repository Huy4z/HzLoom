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
    if directory is None or not directory.is_dir():
        return "none"
    entries: list[tuple[str, str]] = []
    try:
        for child in sorted(directory.rglob("*")):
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
    use_custom = requested == "custom_scene" or (
        requested is None
        and project.escape_hatch.is_custom_edited
        and project.escape_hatch.use_custom_scene_for_render
        and blend_path is not None
        and blend_path.is_file()
    )
    if use_custom:
        if blend_path is None or not blend_path.is_file():
            raise MediaValidationError(missing_scene_msg)
        eh = project.escape_hatch
        hud_dir = store.resolve_asset_path(project_id, ESCAPE_HATCH_HUD_RELPATH)
        return project, ResolvedSceneBinding(
            scene_source="custom_scene",
            custom_scene_blend=blend_path,
            template_id=eh.bound_template_id or project.template_id,
            components=(
                eh.bound_visual_components.model_copy(deep=True)
                if eh.bound_visual_components is not None
                else project.visual_components.model_copy(deep=True)
            ),
            bound_assets_dir=hud_dir if hud_dir.is_dir() else None,
        )
    return project, ResolvedSceneBinding(
        scene_source="workbench",
        custom_scene_blend=None,
        template_id=project.template_id,
        components=project.visual_components.model_copy(deep=True),
        bound_assets_dir=None,
    )


def custom_scene_relpath_for_binding(binding: ResolvedSceneBinding) -> str | None:
    """Return SCENE_BLEND_RELPATH when binding targets custom_scene, else None."""
    return SCENE_BLEND_RELPATH if binding.use_custom_scene else None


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
