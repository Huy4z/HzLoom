"""Blender Escape Hatch service: export, detect manual edits, protect, open, and reassemble."""

from __future__ import annotations

import hashlib
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, Field

from hzloom.asset_leases import ResolvedProjectInputs, acquire_analyzed_project_inputs
from hzloom.blender_env import build_nvidia_gpu_env, find_blender_executable
from hzloom.media_assets import MediaValidationError
from hzloom.models import AudioFeatures, PreviewRenderConfig
from hzloom.overlay import build_overlay_assets
from hzloom.project_models import EscapeHatchState, PipelineLogEntry, SongProject, utc_now
from hzloom.project_store import AssetInUseError, ProjectStore
from hzloom.renderer import export_scene_blend, load_template_pack
from hzloom.visual_components import VisualComponents

SCENE_BLEND_RELPATH = "scene.blend"
ESCAPE_HATCH_HUD_RELPATH = "escape_hatch/hud"


class EscapeHatchConflictError(RuntimeError):
    """Raised when an operation would overwrite a manually edited scene.blend."""


class EscapeHatchStatusResponse(BaseModel):
    """Public status of a project's BlenderEscapeHatch."""

    project_id: str
    exists: bool = False
    scene_blend_relpath: str | None = None
    scene_blend_abspath: str | None = None
    is_custom_edited: bool = False
    use_custom_scene_for_render: bool = False
    exported_sha256: str | None = None
    exported_at: datetime | None = None
    last_detected_sha256: str | None = None
    last_detected_at: datetime | None = None
    message: str = ""


class EscapeHatchExportRequest(BaseModel):
    """Optional parameters for exporting scene.blend."""

    force_reassemble: bool = False


class EscapeHatchReassembleRequest(BaseModel):
    """Explicit confirmation payload to discard manual edits and reassemble from Web params."""

    confirm: bool = Field(default=False)


class EscapeHatchOpenResponse(BaseModel):
    """Result of launching or locating scene.blend in local Blender GUI."""

    project_id: str
    opened: bool
    scene_blend_abspath: str
    message: str


def compute_file_sha256(path: Path) -> str:
    """Compute SHA-256 hex digest of a file in streaming chunks."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class EscapeHatchRunner(Protocol):
    """External boundary for exporting a standalone assembled scene.blend."""

    def export_scene(
        self,
        *,
        project_id: str,
        template_id: str,
        components: VisualComponents,
        audio_path: Path,
        audio_features_path: Path,
        cover_path: Path | None,
        background_path: Path | None,
        output_blend: Path,
        hud_dir: Path,
        preview_time_sec: float,
    ) -> None: ...


@dataclass(frozen=True)
class TrackedBlenderLaunch:
    """Result of launching a tracked local Blender GUI session."""

    message: str
    pid: int | None = None
    is_alive: Callable[[], bool] | None = None


class BlenderLauncher(Protocol):
    """External boundary for launching local Blender GUI on scene.blend."""

    def open_blend(self, blend_path: Path) -> str: ...


class BlenderEscapeHatchRunner:
    """Real Ubuntu Blender 5.x runner that assembles and saves a standalone scene.blend."""

    def export_scene(
        self,
        *,
        project_id: str,
        template_id: str,
        components: VisualComponents,
        audio_path: Path,
        audio_features_path: Path,
        cover_path: Path | None,
        background_path: Path | None,
        output_blend: Path,
        hud_dir: Path,
        preview_time_sec: float,
    ) -> None:
        del project_id, audio_path
        pack = load_template_pack(template_id)
        features = AudioFeatures.model_validate_json(
            audio_features_path.read_text(encoding="utf-8")
        )
        width, height = pack.manifest.default_resolution
        cfg = PreviewRenderConfig(
            template_id=template_id,
            width=width,
            height=height,
            fps=pack.manifest.default_fps,
            start_sec=max(0.0, preview_time_sec),
            duration_sec=1.0,
            cover_path=str(cover_path) if cover_path else None,
            background_path=str(background_path) if background_path else None,
        )
        hud_dir.mkdir(parents=True, exist_ok=True)
        hud_assets = build_overlay_assets(
            output_dir=hud_dir,
            metadata=features.metadata,
            bpm=features.bpm,
            config=cfg,
            components=components,
            layout=pack.manifest.layout,
            custom_fonts=pack.resolved_fonts,
            custom_vectors=pack.resolved_vectors,
        )
        export_scene_blend(
            features=features,
            audio_features_json=audio_features_path,
            hud_assets=hud_assets,
            output_blend=output_blend,
            config=cfg,
            components=components,
            preview_time_sec=preview_time_sec,
        )


class LocalBlenderLauncher:
    """Launch local Blender GUI detached on the exported scene.blend."""

    def launch_session(self, blend_path: Path) -> TrackedBlenderLaunch:
        blender_exe = find_blender_executable()
        env = build_nvidia_gpu_env()
        proc = subprocess.Popen(
            [blender_exe, str(blend_path.resolve())],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return TrackedBlenderLaunch(
            message=f"已在本地 Blender 中打开 {blend_path.name}",
            pid=proc.pid,
            is_alive=lambda: proc.poll() is None,
        )

    def open_blend(self, blend_path: Path) -> str:
        return self.launch_session(blend_path).message


def _stat_and_hash_scene(blend_path: Path) -> tuple[int, str] | None:
    try:
        return blend_path.stat().st_mtime_ns, compute_file_sha256(blend_path)
    except FileNotFoundError:
        return None


def _build_detected_state(
    eh: EscapeHatchState, *, relpath: str, mtime_ns: int, current_sha: str
) -> tuple[EscapeHatchState, bool] | None:
    is_modified = eh.is_custom_edited or (
        eh.exported_sha256 is not None and current_sha != eh.exported_sha256
    )
    changed = (
        eh.scene_blend_relpath != relpath
        or is_modified != eh.is_custom_edited
        or eh.last_detected_sha256 != current_sha
        or eh.last_detected_mtime_ns != mtime_ns
    )
    if not changed:
        return None
    newly_detected = is_modified and not eh.is_custom_edited
    next_eh = eh.model_copy(
        update={
            "scene_blend_relpath": relpath,
            "is_custom_edited": is_modified,
            "use_custom_scene_for_render": True
            if newly_detected
            else eh.use_custom_scene_for_render,
            "last_detected_sha256": current_sha,
            "last_detected_mtime_ns": mtime_ns,
            "last_detected_at": utc_now(),
        }
    )
    return next_eh, newly_detected


def _build_exported_state(output_blend: Path) -> EscapeHatchState:
    stat = output_blend.stat()
    sha = compute_file_sha256(output_blend)
    now = utc_now()
    return EscapeHatchState(
        scene_blend_relpath=SCENE_BLEND_RELPATH,
        is_custom_edited=False,
        exported_sha256=sha,
        exported_mtime_ns=stat.st_mtime_ns,
        exported_size_bytes=stat.st_size,
        exported_at=now,
        last_detected_sha256=sha,
        last_detected_mtime_ns=stat.st_mtime_ns,
        last_detected_at=now,
        use_custom_scene_for_render=False,
    )


class EscapeHatchService:
    """Coordinates scene.blend export, manual-edit detection, protection, and reassembly."""

    def __init__(
        self,
        store: ProjectStore,
        *,
        runner: EscapeHatchRunner | None = None,
        launcher: BlenderLauncher | None = None,
    ) -> None:
        self._store = store
        self._runner: EscapeHatchRunner = runner or BlenderEscapeHatchRunner()
        self._launcher: BlenderLauncher = launcher or LocalBlenderLauncher()

    def _acquire_inputs(self, project_id: str) -> tuple[ResolvedProjectInputs, float]:
        inputs = acquire_analyzed_project_inputs(
            self._store,
            project_id,
            holder="Blender 场景装配",
            audio_missing_msg="请先上传音频文件后再导出 Blender 工程",
            features_missing_msg="请先完成音频特征分析后再导出 Blender 工程",
            files_missing_msg="音频或特征分析文件缺失，无法导出 Blender 工程",
            custom_scene_relpath=SCENE_BLEND_RELPATH,
        )
        project = inputs.project
        preview_time = (
            project.audio_overview.climax.start_sec
            + project.audio_overview.climax.duration_sec * 0.45
            if project.audio_overview is not None
            else (project.track.duration_sec or 10.0) * 0.5
        )
        return inputs, float(preview_time)

    def sync_custom_edit_state(self, project_id: str) -> tuple[SongProject, Path | None]:
        """Inspect scene.blend on disk and persist custom-edited flag if modified."""
        project = self._store.get(project_id)
        eh = project.escape_hatch
        relpath = eh.scene_blend_relpath or SCENE_BLEND_RELPATH
        blend_path = self._store.resolve_asset_path(project_id, relpath)
        if not blend_path.is_file():
            return project, None

        measured = _stat_and_hash_scene(blend_path)
        if measured is None:
            self._store.get(project_id)
            return project, None
        mtime_ns, current_sha = measured
        detected = _build_detected_state(
            eh, relpath=relpath, mtime_ns=mtime_ns, current_sha=current_sha
        )
        if detected is None:
            return project, blend_path
        next_eh, newly_detected = detected
        detected_log = (
            PipelineLogEntry(
                step="escape_hatch",
                level="info",
                message="检测到本地 Blender 手工精修保存，已开启保护模式并默认使用手改工程渲染",
            )
            if newly_detected
            else None
        )
        saved = self._store.update(
            project_id,
            lambda latest: latest.model_copy(
                update={
                    "escape_hatch": next_eh,
                    "pipeline_logs": (
                        [*latest.pipeline_logs, detected_log][-80:]
                        if detected_log is not None
                        else latest.pipeline_logs
                    ),
                }
            ),
            bump_edit_version=False,
        )
        return saved, blend_path

    def _to_status_response(
        self,
        project: SongProject,
        blend_path: Path | None,
        *,
        message: str = "",
    ) -> EscapeHatchStatusResponse:
        eh = project.escape_hatch
        exists = blend_path is not None and blend_path.is_file()
        return EscapeHatchStatusResponse(
            project_id=project.project_id,
            exists=exists,
            scene_blend_relpath=eh.scene_blend_relpath if exists else None,
            scene_blend_abspath=str(blend_path.resolve()) if exists and blend_path else None,
            is_custom_edited=eh.is_custom_edited if exists else False,
            use_custom_scene_for_render=eh.use_custom_scene_for_render if exists else False,
            exported_sha256=eh.exported_sha256,
            exported_at=eh.exported_at,
            last_detected_sha256=eh.last_detected_sha256,
            last_detected_at=eh.last_detected_at,
            message=message,
        )

    def get_status(self, project_id: str) -> EscapeHatchStatusResponse:
        project, blend_path = self.sync_custom_edit_state(project_id)
        if blend_path is None:
            msg = "尚未导出独立 Blender 工程"
        elif project.escape_hatch.is_custom_edited:
            msg = "已检测到手工精修，工程受保护不会被 Web 参数静默覆盖"
        else:
            msg = "独立 Blender 工程已就绪，与当前 Web 参数同步"
        return self._to_status_response(project, blend_path, message=msg)

    def export_scene(
        self,
        project_id: str,
        *,
        force_reassemble: bool = False,
    ) -> EscapeHatchStatusResponse:
        synced, existing_blend = self.sync_custom_edit_state(project_id)
        if (
            existing_blend is not None
            and synced.escape_hatch.is_custom_edited
            and not force_reassemble
        ):
            raise EscapeHatchConflictError(
                "当前 scene.blend 已手工精修并受保护，拒绝静默覆盖；"
                "如需放弃手改，请显式确认“按 Web 参数重新装配”。"
            )

        active_scene_holder = self._store.blocking_lease_holder(project_id, [SCENE_BLEND_RELPATH])
        if active_scene_holder is not None:
            raise AssetInUseError(
                f"scene.blend 正被「{active_scene_holder}」使用，请等待任务完成后再覆盖"
            )

        inputs, preview_time = self._acquire_inputs(project_id)
        output_blend = self._store.resolve_asset_path(project_id, SCENE_BLEND_RELPATH)
        hud_dir = self._store.resolve_asset_path(project_id, ESCAPE_HATCH_HUD_RELPATH)
        with inputs.lease:
            self._runner.export_scene(
                project_id=project_id,
                template_id=inputs.project.template_id,
                components=inputs.project.visual_components,
                audio_path=inputs.audio_path,
                audio_features_path=inputs.features_path,
                cover_path=inputs.cover_path,
                background_path=inputs.background_path,
                output_blend=output_blend,
                hud_dir=hud_dir,
                preview_time_sec=preview_time,
            )
        if not output_blend.is_file():
            raise RuntimeError(f"Blender export did not produce {output_blend}")
        next_eh = _build_exported_state(output_blend)
        action_label = "按 Web 参数重新装配" if force_reassemble else "导出独立 Blender 工程"
        entry = PipelineLogEntry(
            step="escape_hatch",
            level="info",
            message=f"已完成{action_label}：{SCENE_BLEND_RELPATH}",
        )
        saved = self._store.update(
            project_id,
            lambda latest: latest.model_copy(
                update={
                    "escape_hatch": next_eh,
                    "pipeline_logs": [*latest.pipeline_logs, entry][-80:],
                }
            ),
            bump_edit_version=False,
        )
        return self._to_status_response(
            saved,
            output_blend,
            message=f"已完成{action_label}",
        )

    def reassemble_scene(self, project_id: str, *, confirm: bool) -> EscapeHatchStatusResponse:
        if not confirm:
            raise MediaValidationError(
                "重新装配将覆盖手改的 scene.blend，请先显式确认（confirm=true）"
            )
        return self.export_scene(project_id, force_reassemble=True)

    def open_in_blender(self, project_id: str) -> EscapeHatchOpenResponse:
        with self._store.acquire_project_occupancy(
            project_id, kind="blender_launch", holder="启动本地 Blender"
        ):
            _, blend_path = self.sync_custom_edit_state(project_id)
            if blend_path is None or not blend_path.is_file():
                raise MediaValidationError("尚未导出 scene.blend，请先一键导出独立 Blender 工程")
            launch_fn = getattr(self._launcher, "launch_session", None)
            if callable(launch_fn):
                launch = launch_fn(blend_path)
                msg = launch.message
                if launch.pid is not None:
                    self._store.register_tracked_process(
                        project_id,
                        pid=launch.pid,
                        kind="blender_session",
                        holder="Blender 本地编辑会话",
                        is_alive_override=launch.is_alive,
                    )
                elif launch.is_alive is not None:
                    self._store.acquire_project_occupancy(
                        project_id,
                        kind="blender_session",
                        holder="Blender 本地编辑会话",
                        is_alive=launch.is_alive,
                    )
            else:
                msg = self._launcher.open_blend(blend_path)
        return EscapeHatchOpenResponse(
            project_id=project_id,
            opened=True,
            scene_blend_abspath=str(blend_path.resolve()),
            message=msg,
        )
