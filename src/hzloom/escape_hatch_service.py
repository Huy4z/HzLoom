"""Blender Escape Hatch service: export, detect manual edits, protect, open, and reassemble."""

from __future__ import annotations

import hashlib
import secrets
import shutil
import subprocess
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, Field

from hzloom.blender_env import build_nvidia_gpu_env, find_blender_executable
from hzloom.escape_hatch_queue import (
    ESCAPE_HATCH_HUD_RELPATH,
    SCENE_BLEND_RELPATH,
    EscapeHatchConflictError,
    run_queued_scene_assembly,
    scene_blend_relpath_for_project,
    swap_directory_from_staging,
)
from hzloom.gpu_queue import DEFAULT_SYNC_QUEUE_TIMEOUT_SEC, SharedGpuQueue
from hzloom.media_assets import MediaValidationError
from hzloom.models import AudioFeatures, PreviewRenderConfig
from hzloom.overlay import OverlayAssets, build_overlay_assets
from hzloom.process_control import DEFAULT_STALL_TIMEOUT_SEC, DEFAULT_TERMINATE_GRACE_SEC
from hzloom.project_models import EscapeHatchState, PipelineLogEntry, SongProject, utc_now
from hzloom.project_occupancy import is_process_alive
from hzloom.project_store import ProjectStore
from hzloom.renderer import export_scene_blend, load_template_pack
from hzloom.template_registry import TemplatePack
from hzloom.visual_components import VisualComponents

__all__ = [
    "ESCAPE_HATCH_HUD_RELPATH",
    "SCENE_BLEND_RELPATH",
    "BlenderEscapeHatchRunner",
    "BlenderLauncher",
    "EscapeHatchConflictError",
    "EscapeHatchExportRequest",
    "EscapeHatchOpenResponse",
    "EscapeHatchReassembleRequest",
    "EscapeHatchRunner",
    "EscapeHatchService",
    "EscapeHatchStatusResponse",
    "LocalBlenderLauncher",
    "TrackedBlenderLaunch",
    "compute_file_sha256",
    "scene_blend_relpath_for_project",
]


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


def _stage_overlay_assets(
    *,
    hud_dir: Path,
    features: AudioFeatures,
    config: PreviewRenderConfig,
    components: VisualComponents,
    pack: TemplatePack,
) -> OverlayAssets:
    hud_dir.parent.mkdir(parents=True, exist_ok=True)
    build_dir = hud_dir.parent / f".tmp_hud_build_{secrets.token_hex(4)}"
    try:
        built = build_overlay_assets(
            output_dir=build_dir,
            metadata=features.metadata,
            bpm=features.bpm,
            config=config,
            components=components,
            layout=pack.manifest.layout,
            custom_fonts=pack.resolved_fonts,
            custom_vectors=pack.resolved_vectors,
        )
        swap_directory_from_staging(build_dir, hud_dir)
    except Exception:
        shutil.rmtree(build_dir, ignore_errors=True)
        raise
    return OverlayAssets(
        backplate_png=hud_dir / "hud_backplate.png",
        foreground_png=hud_dir / "hud_foreground.png",
        cover_png=hud_dir / "cover_resolved.png",
        background_png=hud_dir / "background_resolved.png",
        timecode_pngs={sec: hud_dir / path.name for sec, path in built.timecode_pngs.items()},
    )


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


@dataclass(frozen=True)
class _EscapeExecHooks:
    cancel_event: threading.Event | None = None
    on_process_started: Callable[[int], Callable[[], None] | None] | None = None
    stall_timeout_sec: float = DEFAULT_STALL_TIMEOUT_SEC
    terminate_grace_sec: float = DEFAULT_TERMINATE_GRACE_SEC


class BlenderEscapeHatchRunner:
    """Real Ubuntu Blender 5.x runner that assembles and saves a standalone scene.blend."""

    requires_live_hud_dir = True

    def __init__(self, templates_root: str | Path | None = None) -> None:
        self._tls = threading.local()
        self._templates_root = templates_root

    @contextmanager
    def execution_context(
        self,
        *,
        cancel_event: threading.Event | None = None,
        on_process_started: Callable[[int], Callable[[], None] | None] | None = None,
        stall_timeout_sec: float = DEFAULT_STALL_TIMEOUT_SEC,
        terminate_grace_sec: float = DEFAULT_TERMINATE_GRACE_SEC,
    ) -> Iterator[None]:
        prev = getattr(self._tls, "hooks", None)
        self._tls.hooks = _EscapeExecHooks(
            cancel_event=cancel_event,
            on_process_started=on_process_started,
            stall_timeout_sec=stall_timeout_sec,
            terminate_grace_sec=terminate_grace_sec,
        )
        try:
            yield
        finally:
            self._tls.hooks = prev

    def _current_hooks(self) -> _EscapeExecHooks:
        hooks = getattr(self._tls, "hooks", None)
        return hooks if isinstance(hooks, _EscapeExecHooks) else _EscapeExecHooks()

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
        hooks = self._current_hooks()
        pack = load_template_pack(template_id, templates_root=self._templates_root)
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
        hud_assets = _stage_overlay_assets(
            hud_dir=hud_dir,
            features=features,
            config=cfg,
            components=components,
            pack=pack,
        )
        export_scene_blend(
            features=features,
            audio_features_json=audio_features_path,
            hud_assets=hud_assets,
            output_blend=output_blend,
            config=cfg,
            components=components,
            preview_time_sec=preview_time_sec,
            cancel_event=hooks.cancel_event,
            stall_timeout_sec=hooks.stall_timeout_sec,
            terminate_grace_sec=hooks.terminate_grace_sec,
            on_process_started=hooks.on_process_started,
            templates_root=self._templates_root,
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


def _pid_alive_check(pid: int) -> Callable[[], bool]:
    def _check() -> bool:
        return is_process_alive(pid)

    return _check


def _build_detected_state(
    project: SongProject, *, relpath: str, mtime_ns: int, current_sha: str
) -> tuple[EscapeHatchState, bool] | None:
    eh = project.escape_hatch
    is_modified = eh.is_custom_edited or (
        eh.exported_sha256 is not None and current_sha != eh.exported_sha256
    )
    needs_binding = eh.bound_visual_components is None or eh.bound_template_id is None
    changed = (
        eh.scene_blend_relpath != relpath
        or is_modified != eh.is_custom_edited
        or eh.last_detected_sha256 != current_sha
        or eh.last_detected_mtime_ns != mtime_ns
        or needs_binding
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
            "bound_template_id": eh.bound_template_id or project.template_id,
            "bound_visual_components": (
                eh.bound_visual_components
                if eh.bound_visual_components is not None
                else project.visual_components.model_copy(deep=True)
            ),
        }
    )
    return next_eh, newly_detected


class EscapeHatchService:
    """Coordinates scene.blend export, manual-edit detection, protection, and reassembly."""

    def __init__(
        self,
        store: ProjectStore,
        *,
        runner: EscapeHatchRunner | None = None,
        launcher: BlenderLauncher | None = None,
        gpu_queue: SharedGpuQueue | None = None,
        sync_queue_timeout_sec: float = DEFAULT_SYNC_QUEUE_TIMEOUT_SEC,
        now_fn: Callable[[], datetime] | None = None,
        templates_root: str | Path | None = None,
    ) -> None:
        self._store = store
        self._runner: EscapeHatchRunner = runner or BlenderEscapeHatchRunner(
            templates_root=templates_root
        )
        self._launcher: BlenderLauncher = launcher or LocalBlenderLauncher()
        self._now_fn: Callable[[], datetime] = now_fn or utc_now
        self._gpu_queue: SharedGpuQueue = gpu_queue or SharedGpuQueue(now_fn=self._now_fn)
        self._sync_queue_timeout_sec = sync_queue_timeout_sec

    def _guard_not_custom_edited(self, project_id: str) -> None:
        synced, existing_blend = self.sync_custom_edit_state(project_id)
        if existing_blend is not None and synced.escape_hatch.is_custom_edited:
            raise EscapeHatchConflictError(
                "当前 scene.blend 已手工精修并受保护，拒绝静默覆盖；"
                "如需放弃手改，请显式确认“按 Web 参数重新装配”。"
            )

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
            project, relpath=relpath, mtime_ns=mtime_ns, current_sha=current_sha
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
        if not force_reassemble:
            self._guard_not_custom_edited(project_id)
        saved, output_blend = run_queued_scene_assembly(
            store=self._store,
            runner=self._runner,
            gpu_queue=self._gpu_queue,
            project_id=project_id,
            force_reassemble=force_reassemble,
            sync_queue_timeout_sec=self._sync_queue_timeout_sec,
            guard_custom_edit=self._guard_not_custom_edited,
            now_fn=self._now_fn,
        )
        action_label = "按 Web 参数重新装配" if force_reassemble else "导出独立 Blender 工程"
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
        with self._store.acquire_guarded_project_occupancy(
            project_id,
            kind="blender_launch",
            holder="启动本地 Blender",
            blocking_kinds=("cache_cleanup",),
        ):
            project, blend_path = self.sync_custom_edit_state(project_id)
            if blend_path is None or not blend_path.is_file():
                raise MediaValidationError("尚未导出 scene.blend，请先一键导出独立 Blender 工程")
            scene_relpath = scene_blend_relpath_for_project(project)
            launch_fn = getattr(self._launcher, "launch_session", None)
            if callable(launch_fn):
                launch = launch_fn(blend_path)
                msg = launch.message
                lease_alive = launch.is_alive
                if lease_alive is None and launch.pid is not None:
                    lease_alive = _pid_alive_check(launch.pid)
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
                if lease_alive is not None:
                    self._store.acquire_file_lease(
                        project_id,
                        [scene_relpath],
                        holder="Blender 本地编辑会话",
                        block_replace=True,
                        is_alive=lease_alive,
                    )
            else:
                msg = self._launcher.open_blend(blend_path)
        return EscapeHatchOpenResponse(
            project_id=project_id,
            opened=True,
            scene_blend_abspath=str(blend_path.resolve()),
            message=msg,
        )
