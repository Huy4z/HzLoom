"""Full-track MP4 render service routed through SharedGpuQueue with real cancellation."""

from __future__ import annotations

import secrets
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from hzloom.asset_leases import ResolvedProjectInputs, acquire_analyzed_project_inputs
from hzloom.blender_render_runner import BlenderFullRenderRunner as BlenderFullRenderRunner
from hzloom.blender_render_runner import FullRenderRunner as FullRenderRunner
from hzloom.blender_render_runner import resolve_output_verifier
from hzloom.gpu_queue import GpuTaskKind, SharedGpuQueue
from hzloom.output_verification import OutputVerifier
from hzloom.process_control import DEFAULT_STALL_TIMEOUT_SEC, DEFAULT_TERMINATE_GRACE_SEC
from hzloom.project_models import (
    PipelineLogEntry,
    RenderState,
    SongProject,
    utc_now,
)
from hzloom.project_occupancy import OccupancyHandle, has_live_tracked_process_kind
from hzloom.project_store import ProjectStore
from hzloom.published_artifacts import open_published_output
from hzloom.render_artifacts import (
    RENDER_PRESETS as RENDER_PRESETS,
)
from hzloom.render_artifacts import (
    compute_render_fingerprint as compute_render_fingerprint,
)
from hzloom.render_artifacts import (
    is_valid_png_frame as is_valid_png_frame,
)
from hzloom.render_manifest import (
    EnvSignatureFn,
    RenderEnvironmentSignature,
    resolve_render_env_signature,
    update_manifest_status,
)
from hzloom.render_models import FullRenderRequest as FullRenderRequest
from hzloom.render_models import RenderConflictError as RenderConflictError
from hzloom.render_models import RenderJobResponse as RenderJobResponse
from hzloom.render_models import RerunStepName as RerunStepName
from hzloom.render_models import StepRerunRequest as StepRerunRequest
from hzloom.render_models import StepRerunResponse as StepRerunResponse
from hzloom.render_queue_runner import (
    RenderExecutionConfig,
    RenderJobPlan,
    execute_render_plan,
)
from hzloom.render_recovery import (
    enrich_idle_render_state,
    reconcile_render_startup,
)
from hzloom.render_resume import ResolvedFramePlan, resolve_request_frame_plan
from hzloom.render_speedup_policy import (
    DEFAULT_RENDER_SPEEDUP_POLICY,
    RenderSpeedupPolicy,
    ResolvedRenderSpeedup,
)
from hzloom.render_state_store import (
    enrich_render_state_with_queue,
    update_render_project,
)
from hzloom.scene_source import (
    ResolvedSceneBinding,
    SceneSource,
    collect_pinned_input_hashes,
    custom_scene_relpath_for_binding,
    resolve_project_scene_binding,
)


def acquire_render_occupancy(
    store: ProjectStore,
    project_id: str,
    *,
    kind: str,
    holder: str,
    holder_fn: Callable[[], str],
) -> OccupancyHandle:
    """Acquire render occupancy while excluding concurrent cache cleanup."""
    guarded = getattr(store, "acquire_guarded_project_occupancy", None)
    if callable(guarded):
        result: OccupancyHandle = guarded(
            project_id,
            kind=kind,
            holder=holder,
            holder_fn=holder_fn,
            blocking_kinds=("cache_cleanup",),
        )
        return result
    return store.acquire_project_occupancy(
        project_id, kind=kind, holder=holder, holder_fn=holder_fn
    )


def _was_inflight(state: RenderState) -> bool:
    return state.status in {"rendering_frames", "encoding"} or state.phase in {
        "preparing",
        "rendering_frames",
        "encoding",
        "verifying",
        "cancelling",
    }


class RenderService:
    """Coordinates full-track rendering and encode-only jobs on the shared single-GPU queue."""

    def __init__(
        self,
        store: ProjectStore,
        *,
        runner: FullRenderRunner | None = None,
        gpu_queue: SharedGpuQueue | None = None,
        output_verifier: OutputVerifier | None = None,
        stall_timeout_sec: float = DEFAULT_STALL_TIMEOUT_SEC,
        terminate_grace_sec: float = DEFAULT_TERMINATE_GRACE_SEC,
        now_fn: Callable[[], datetime] | None = None,
        templates_root: str | Path | None = None,
        env_signature_fn: EnvSignatureFn | None = None,
        speedup_policy: RenderSpeedupPolicy | None = None,
    ) -> None:
        self._store = store
        self._runner: FullRenderRunner = runner or BlenderFullRenderRunner(
            templates_root=templates_root
        )
        self._now_fn: Callable[[], datetime] = now_fn or utc_now
        self._gpu_queue: SharedGpuQueue = gpu_queue or SharedGpuQueue(now_fn=self._now_fn)
        self._templates_root = templates_root
        self._env_signature_fn = env_signature_fn
        self._speedup_policy: RenderSpeedupPolicy = speedup_policy or DEFAULT_RENDER_SPEEDUP_POLICY
        self._config = RenderExecutionConfig(
            stall_timeout_sec=stall_timeout_sec,
            terminate_grace_sec=terminate_grace_sec,
        )
        self._verifier: OutputVerifier = resolve_output_verifier(
            self._runner,
            output_verifier,
            stall_timeout_sec=stall_timeout_sec,
            terminate_grace_sec=terminate_grace_sec,
        )
        self._lock = threading.Lock()
        self._active_jobs: dict[str, RenderJobPlan] = {}
        self._starting_projects: set[str] = set()
        self.reconcile_startup()

    @contextmanager
    def _reserve_start_slot(self, project_id: str) -> Iterator[None]:
        with self._lock:
            existing = self._active_jobs.get(project_id)
            if existing is not None:
                raise RenderConflictError(
                    f"A render job ({existing.job_id}) is already running for {project_id}"
                )
            if project_id in self._starting_projects:
                raise RenderConflictError(f"A render job is already starting for {project_id}")
            self._starting_projects.add(project_id)
        try:
            yield
        finally:
            with self._lock:
                self._starting_projects.discard(project_id)

    def _current_env_signature(self) -> RenderEnvironmentSignature:
        return resolve_render_env_signature(
            is_real_blender=isinstance(self._runner, BlenderFullRenderRunner),
            env_signature_fn=self._env_signature_fn,
        )

    def reconcile_startup(self) -> dict[str, str]:
        """Reconcile persisted queued/in-flight jobs against live processes without auto-rerun."""
        return reconcile_render_startup(
            self._store,
            render_env=self._current_env_signature(),
            templates_root=self._templates_root,
            now_fn=self._now_fn,
        )

    def _has_live_external_render(self, project_id: str) -> bool:
        try:
            project_dir = self._store.resolve_asset_path(project_id, "project.json").parent
        except Exception:
            return False
        return has_live_tracked_process_kind(project_dir, "render_process")

    def enrich_project(self, project: SongProject) -> SongProject:
        """Return project with live queue position or resumability metadata attached."""
        enriched_state = self._enrich_state(project)
        updated = project.model_copy(update={"render_state": enriched_state})
        if _was_inflight(project.render_state) and (
            enriched_state.phase == "interrupted"
            or enriched_state.status != project.render_state.status
        ):
            latest = self._store.get(project.project_id)
            updated = updated.model_copy(
                update={"steps": latest.steps, "pipeline_logs": latest.pipeline_logs}
            )
        return updated

    def _enrich_state(self, project: SongProject) -> RenderState:
        with self._lock:
            is_tracked_active = project.project_id in self._active_jobs
            if not is_tracked_active and (
                _was_inflight(project.render_state) or project.render_state.status == "queued"
            ):
                project = self._store.get(project.project_id)
        job_id = project.render_state.job_id
        snap = self._gpu_queue.get_snapshot(job_id) if job_id else None
        enriched = enrich_render_state_with_queue(project.render_state, snap, now_fn=self._now_fn)
        if is_tracked_active:
            return enriched
        return enrich_idle_render_state(
            self._store,
            project.model_copy(update={"render_state": enriched}),
            render_env=self._current_env_signature(),
            templates_root=self._templates_root,
            now_fn=self._now_fn,
        )

    @property
    def gpu_queue(self) -> SharedGpuQueue:
        return self._gpu_queue

    @property
    def speedup_policy(self) -> RenderSpeedupPolicy:
        return self._speedup_policy

    def _acquire_render_inputs(
        self,
        project_id: str,
        job_id: str,
        custom_scene_relpath: str | None,
        stop_event: threading.Event,
    ) -> tuple[ResolvedProjectInputs, float, OccupancyHandle]:
        occupancy = acquire_render_occupancy(
            self._store,
            project_id,
            kind="render",
            holder=f"全片渲染任务 {job_id}",
            holder_fn=lambda: (
                f"全片渲染取消中（任务 {job_id} 等待进程退出）"
                if stop_event.is_set()
                else f"全片渲染任务 {job_id}"
            ),
        )
        try:
            inputs = acquire_analyzed_project_inputs(
                self._store,
                project_id,
                holder=f"全片渲染任务 {job_id}",
                audio_missing_msg="Upload an audio file before starting full render",
                features_missing_msg="Run audio analysis before starting full render",
                files_missing_msg="Required audio or analysis file is missing on disk",
                custom_scene_relpath=custom_scene_relpath,
            )
        except Exception:
            occupancy.release()
            raise
        project = inputs.project
        duration_sec = (
            project.audio_overview.duration_sec
            if project.audio_overview is not None
            else (project.track.duration_sec or 5.0)
        )
        return inputs, float(duration_sec), occupancy

    def _build_response(self, project: SongProject) -> RenderJobResponse:
        state = self._enrich_state(project)
        steps = project.steps
        logs = project.pipeline_logs
        if _was_inflight(project.render_state) and (
            state.phase == "interrupted" or state.status != project.render_state.status
        ):
            latest = self._store.get(project.project_id)
            steps = latest.steps
            logs = latest.pipeline_logs
        return RenderJobResponse(
            project_id=project.project_id,
            render_state=state,
            steps=steps,
            pipeline_logs=logs,
        )

    def _resolve_scene_binding(
        self, project_id: str, request: FullRenderRequest
    ) -> ResolvedSceneBinding:
        _, binding = resolve_project_scene_binding(
            self._store,
            project_id,
            scene_source=request.scene_source,
            use_custom_scene=request.use_custom_scene,
            missing_scene_msg="尚未导出 scene.blend，无法基于手改工程渲染 MP4",
        )
        return binding

    def _release_plan_resources_locked(self, plan: RenderJobPlan) -> None:
        try:
            active = self._active_jobs.get(plan.project_id)
            if active is not None and active.job_id == plan.job_id:
                self._active_jobs.pop(plan.project_id, None)
        finally:
            try:
                plan.lease.release()
            finally:
                plan.occupancy.release()

    def _release_plan(self, plan: RenderJobPlan) -> None:
        try:
            if not plan.started_execution.is_set():
                self._cancel_queued_plan(plan)
        finally:
            with self._lock:
                self._release_plan_resources_locked(plan)

    def _cancel_queued_plan(self, plan: RenderJobPlan) -> None:
        if not plan.encode_only:
            update_manifest_status(plan.frames_dir, "cancelled", now_fn=self._now_fn)
        now = self._now_fn()
        queued_at = plan.initial_state.queued_at or now
        wait_sec = round(max(0.0, (now - queued_at).total_seconds()), 3)
        cancelled_state = plan.initial_state.model_copy(
            update={
                "status": "cancelled",
                "phase": "cancelled",
                "queue_position": None,
                "ahead_count": 0,
                "queue_wait_sec": wait_sec,
                "execution_elapsed_sec": 0.0,
                "stage_message": "排队中的渲染任务已取消",
                "finished_at": now,
            }
        )
        update_render_project(
            self._store,
            self._lock,
            plan.project_id,
            expected_job_id=plan.job_id,
            render_state=cancelled_state,
            render_step="pending",
            log_level="warning",
            log_message="排队中的渲染任务已取消，未占用显卡执行",
            after_locked=lambda: self._release_plan_resources_locked(plan),
        )

    def _build_initial_state(
        self,
        *,
        job_id: str,
        request: FullRenderRequest,
        resolved: ResolvedFramePlan,
        project: SongProject,
        scene_source: SceneSource,
        png_compression: int,
    ) -> RenderState:
        now = self._now_fn()
        return RenderState(
            job_id=job_id,
            status="queued",
            phase="queued",
            preset=resolved.preset,
            scene_source=scene_source,
            width=resolved.width,
            height=resolved.height,
            fps=resolved.fps,
            png_compression=png_compression,
            total_frames=resolved.total_frames,
            completed_frames=resolved.total_frames if request.encode_only else 0,
            skipped_frames=resolved.total_frames if request.encode_only else 0,
            progress_pct=85.0 if request.encode_only else 0.0,
            stage_message=(
                "排队中，等待重新封装 MP4..." if request.encode_only else "排队中，等待显卡队列..."
            ),
            error=None,
            output_relpath=project.render_state.output_relpath,
            output_url=project.render_state.output_url,
            frames_dir_relpath=resolved.frames_relpath,
            resumed=request.encode_only,
            queued_at=now,
            started_at=now,
            finished_at=None,
        )

    def _resolve_frame_plan(
        self,
        project_id: str,
        job_id: str,
        request: FullRenderRequest,
        inputs: ResolvedProjectInputs,
        duration_sec: float,
        binding: ResolvedSceneBinding,
    ) -> tuple[ResolvedFramePlan, ResolvedRenderSpeedup]:
        preset_w, preset_h, preset_fps, _ = RENDER_PRESETS[request.preset]
        width = request.width or preset_w
        height = request.height or preset_h
        fps = request.fps or preset_fps
        speedup = self._speedup_policy.resolve_for_request(
            request,
            width=width,
            height=height,
            fps=fps,
            scene_source=binding.scene_source,
        )
        legacy_fingerprint = compute_render_fingerprint(
            preset=request.preset,
            width=width,
            height=height,
            fps=fps,
            project=inputs.project,
            audio_path=inputs.audio_path,
            cover_path=inputs.cover_path,
            background_path=inputs.background_path,
            custom_scene_blend=binding.custom_scene_blend,
        )
        plan = resolve_request_frame_plan(
            store=self._store,
            project_id=project_id,
            job_id=job_id,
            request=request,
            inputs=inputs,
            duration_sec=duration_sec,
            binding=binding,
            render_env=self._current_env_signature(),
            png_compression=speedup.png_compression,
            templates_root=self._templates_root,
            now_fn=self._now_fn,
            legacy_fingerprint=legacy_fingerprint,
        )
        return plan, speedup

    def _pin_render_inputs(
        self,
        binding: ResolvedSceneBinding,
        inputs: ResolvedProjectInputs,
        audio_path: Path,
    ) -> dict[str, str]:
        return collect_pinned_input_hashes(
            scene_source=binding.scene_source,
            audio_path=audio_path,
            features_path=inputs.features_path,
            cover_path=inputs.cover_path,
            background_path=inputs.background_path,
            custom_scene_blend=binding.custom_scene_blend,
            bound_assets_dir=binding.bound_assets_dir,
        )

    def _build_plan(
        self,
        project_id: str,
        job_id: str,
        request: FullRenderRequest,
        binding: ResolvedSceneBinding,
        inputs: ResolvedProjectInputs,
        duration_sec: float,
        occupancy: OccupancyHandle,
        stop_event: threading.Event,
    ) -> RenderJobPlan:
        resolved, speedup = self._resolve_frame_plan(
            project_id, job_id, request, inputs, duration_sec, binding
        )
        effective_source: SceneSource = (
            resolved.manifest.inputs.scene_source
            if request.encode_only and resolved.manifest is not None
            else binding.scene_source
        )
        output_filename = f"final_{resolved.preset}.mp4"
        output_relpath = f"output/{output_filename}"
        initial_state = self._build_initial_state(
            job_id=job_id,
            request=request,
            resolved=resolved,
            project=inputs.project,
            scene_source=effective_source,
            png_compression=speedup.png_compression,
        )
        return RenderJobPlan(
            project_id=project_id,
            job_id=job_id,
            template_id=binding.template_id,
            components=binding.components,
            audio_path=resolved.audio_path,
            features_path=inputs.features_path,
            cover_path=None if binding.use_custom_scene else inputs.cover_path,
            bg_path=None if binding.use_custom_scene else inputs.background_path,
            frames_dir=resolved.frames_dir,
            render_fingerprint=resolved.render_fingerprint,
            output_mp4=self._store.resolve_asset_path(project_id, output_relpath),
            output_relpath=output_relpath,
            output_filename=output_filename,
            initial_state=initial_state,
            duration_sec=resolved.duration_sec,
            resume=request.resume,
            encode_only=request.encode_only,
            custom_scene_blend=binding.custom_scene_blend,
            lease=inputs.lease,
            occupancy=occupancy,
            png_compression=speedup.png_compression,
            execution_mode=speedup.execution_mode,
            scene_source=binding.scene_source,
            bound_assets_dir=binding.bound_assets_dir,
            pinned_input_hashes=self._pin_render_inputs(binding, inputs, resolved.audio_path),
            stop_event=stop_event,
        )

    def start_render(
        self,
        project_id: str,
        req: FullRenderRequest | None = None,
    ) -> RenderJobResponse:
        request = req or FullRenderRequest()
        if self._has_live_external_render(project_id):
            raise RenderConflictError(
                f"A previous render subprocess is still running for {project_id}"
            )
        with self._reserve_start_slot(project_id):
            return self._start_render_reserved(project_id, request)

    def _enqueue_plan(
        self,
        project_id: str,
        request: FullRenderRequest,
        plan: RenderJobPlan,
        custom_scene_blend: Path | None,
    ) -> SongProject:
        mode_label = "仅重编码 MP4" if request.encode_only else f"全片渲染 {request.preset}"
        if custom_scene_blend is not None and not request.encode_only:
            mode_label += "（基于手改 scene.blend）"
        start_entry = PipelineLogEntry(
            step="render",
            level="info",
            message=(
                f"已加入共享显卡队列：{mode_label}"
                f"（{plan.initial_state.width}x{plan.initial_state.height}"
                f" @ {plan.initial_state.fps}fps，共 {plan.initial_state.total_frames} 帧）"
            ),
        )
        with self._lock:
            saved = self._store.update(
                project_id,
                lambda latest: latest.model_copy(
                    update={
                        "render_state": plan.initial_state,
                        "steps": latest.steps.model_copy(update={"render": "running"}),
                        "pipeline_logs": [*latest.pipeline_logs, start_entry][-80:],
                    }
                ),
                bump_edit_version=False,
            )
            self._active_jobs[project_id] = plan
        kind: GpuTaskKind = "encode_only" if request.encode_only else "full_render"
        try:
            self._gpu_queue.submit(
                project_id,
                kind,
                lambda q_cancel: execute_render_plan(
                    plan=plan,
                    store=self._store,
                    lock=self._lock,
                    gpu_queue=self._gpu_queue,
                    runner=self._runner,
                    verifier=self._verifier,
                    config=self._config,
                    now_fn=self._now_fn,
                    queue_cancel_event=q_cancel,
                    on_terminal_locked=lambda: self._release_plan_resources_locked(plan),
                ),
                on_release=lambda: self._release_plan(plan),
                task_id=plan.job_id,
            )
        except Exception:
            with self._lock:
                self._active_jobs.pop(project_id, None)
            raise
        return saved

    def _start_render_reserved(
        self,
        project_id: str,
        request: FullRenderRequest,
    ) -> RenderJobResponse:
        job_id = f"render-{secrets.token_hex(4)}"
        stop_event = threading.Event()
        binding = self._resolve_scene_binding(project_id, request)
        inputs, duration_sec, occupancy = self._acquire_render_inputs(
            project_id, job_id, custom_scene_relpath_for_binding(binding), stop_event
        )
        enqueued = False
        saved: SongProject | None = None
        try:
            plan = self._build_plan(
                project_id,
                job_id,
                request,
                binding,
                inputs,
                duration_sec,
                occupancy,
                stop_event,
            )
            saved = self._enqueue_plan(project_id, request, plan, binding.custom_scene_blend)
            enqueued = True
        finally:
            if not enqueued:
                try:
                    inputs.lease.release()
                finally:
                    occupancy.release()
        assert saved is not None
        return self._build_response(saved)

    def get_render_status(self, project_id: str) -> RenderJobResponse:
        project = self._store.get(project_id)
        return self._build_response(project)

    def cancel_render(self, project_id: str, *, job_id: str | None = None) -> RenderJobResponse:
        with self._lock:
            active = self._active_jobs.get(project_id)
        if active is None or (job_id is not None and active.job_id != job_id):
            return self.get_render_status(project_id)

        snap = self._gpu_queue.cancel_task(active.job_id)
        if snap is not None and snap.status == "cancelling":
            active.stop_event.set()
            now = self._now_fn()

            def _mark_cancelling(latest: SongProject) -> SongProject:
                rs = latest.render_state
                if rs.job_id != active.job_id or rs.status in {"completed", "cancelled", "failed"}:
                    return latest
                return latest.model_copy(
                    update={
                        "render_state": rs.model_copy(
                            update={
                                "phase": "cancelling",
                                "cancel_requested_at": now,
                                "stage_message": "正在停止渲染任务，等待子进程退出...",
                            }
                        )
                    }
                )

            with self._lock:
                self._store.update(project_id, _mark_cancelling, bump_edit_version=False)
        return self.get_render_status(project_id)

    def resolve_output_file(self, project_id: str, filename: str) -> tuple[Path, str]:
        media = open_published_output(self._store, project_id, filename)
        try:
            return media.path, media.media_type
        finally:
            media.lease.release()
