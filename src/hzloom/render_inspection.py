"""Live resumability and recoverable older-job inspection for full-track renders."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from hzloom.asset_leases import resolve_optional_existing_asset
from hzloom.escape_hatch_service import ESCAPE_HATCH_HUD_RELPATH
from hzloom.project_models import (
    RecoverableRenderJob,
    RenderPresetId,
    RenderRecoveryStatus,
    SongProject,
)
from hzloom.project_store_contract import ProjectStore
from hzloom.render_artifacts import (
    RENDER_PRESETS,
    compute_render_fingerprint,
    read_legacy_render_fingerprint,
)
from hzloom.render_manifest import (
    FrameAuditResult,
    RenderEnvironmentSignature,
    RenderInputSignature,
    RenderJobManifest,
    audit_frame_sequence,
    build_render_input_signature,
    compute_manifest_fingerprint,
    describe_input_mismatch,
    iter_project_render_manifests,
    resolve_verified_bound_audio,
)


@dataclass(frozen=True)
class ResumabilityInspection:
    """Computed resumability and recoverable-job summary for a project's RenderState."""

    recovery_status: RenderRecoveryStatus
    can_resume: bool
    can_encode_only: bool
    valid_frames: int
    missing_frames: int
    invalid_frames: int
    resume_reason: str | None
    recoverable_jobs: list[RecoverableRenderJob]


def _build_current_signature(
    store: ProjectStore,
    project: SongProject,
    *,
    preset: RenderPresetId,
    width: int,
    height: int,
    fps: int,
    total_frames: int,
    duration_sec: float,
    render_env: RenderEnvironmentSignature,
    templates_root: str | Path | None = None,
) -> RenderInputSignature | None:
    if not project.assets.audio_relpath:
        return None
    audio_path = resolve_optional_existing_asset(
        store, project.project_id, project.assets.audio_relpath
    )
    if audio_path is None:
        return None
    eh = project.escape_hatch
    custom_blend = (
        resolve_optional_existing_asset(store, project.project_id, eh.scene_blend_relpath)
        if eh.is_custom_edited and eh.use_custom_scene_for_render and eh.scene_blend_relpath
        else None
    )
    bound_hud = (
        store.resolve_asset_path(project.project_id, ESCAPE_HATCH_HUD_RELPATH)
        if custom_blend is not None
        else None
    )
    return build_render_input_signature(
        preset=preset,
        width=width,
        height=height,
        fps=fps,
        duration_sec=duration_sec,
        total_frames=total_frames,
        project=project,
        audio_path=audio_path,
        features_path=resolve_optional_existing_asset(
            store, project.project_id, project.audio_features_relpath
        ),
        cover_path=resolve_optional_existing_asset(
            store, project.project_id, project.assets.cover_relpath
        ),
        background_path=resolve_optional_existing_asset(
            store, project.project_id, project.assets.effective_background_relpath
        ),
        custom_scene_blend=custom_blend,
        render_env=render_env,
        templates_root=templates_root,
        bound_assets_dir=bound_hud if bound_hud is not None and bound_hud.is_dir() else None,
    )


def _format_job_reason(
    matches: bool, can_encode_only: bool, audit: FrameAuditResult, mismatches: list[str]
) -> str:
    if matches and can_encode_only:
        return f"帧已齐全（{audit.valid_frames}/{audit.total_frames} 帧），可直接仅重编码"
    if matches and audit.valid_frames > 0:
        return (
            f"可续渲，已有效落盘 {audit.valid_frames}/{audit.total_frames} 帧，"
            f"缺 {audit.missing_frames} 帧"
        )
    if matches:
        if audit.invalid_frames > 0:
            return (
                f"已落盘帧全部损坏或不合规（{audit.invalid_frames} 帧），无有效帧可续渲，需重新渲染"
            )
        return "尚无有效已落盘帧，需从头重新渲染"
    joined = "；".join(mismatches)
    if can_encode_only:
        return f"输入已变更（{joined}）；可显式指定该历史任务并用其原绑定音频仅重编码"
    return f"输入已变更（{joined}），且帧不完整"


def _summarize_manifest_job(
    store: ProjectStore,
    project: SongProject,
    frames_dir: Path,
    manifest: RenderJobManifest,
    render_env: RenderEnvironmentSignature,
    templates_root: str | Path | None,
) -> RecoverableRenderJob:
    mi = manifest.inputs
    audit = audit_frame_sequence(frames_dir, mi.total_frames, expected_size=(mi.width, mi.height))
    bound_audio = resolve_verified_bound_audio(store, project.project_id, frames_dir, manifest)
    current_sig = _build_current_signature(
        store,
        project,
        preset=mi.preset,
        width=mi.width,
        height=mi.height,
        fps=mi.fps,
        total_frames=mi.total_frames,
        duration_sec=mi.duration_sec,
        render_env=render_env,
        templates_root=templates_root,
    )
    mismatches = (
        describe_input_mismatch(mi, current_sig)
        if current_sig is not None
        else ["当前工程缺少可用音频素材"]
    )
    if (
        current_sig is not None
        and not mismatches
        and compute_manifest_fingerprint(current_sig) != manifest.render_fingerprint
    ):
        mismatches = ["帧清单输入指纹与当前输入不一致"]
    matches = current_sig is not None and not mismatches
    can_encode_only = audit.is_complete and bound_audio is not None
    return RecoverableRenderJob(
        job_id=manifest.job_id,
        preset=mi.preset,
        width=mi.width,
        height=mi.height,
        fps=mi.fps,
        total_frames=audit.total_frames,
        valid_frames=audit.valid_frames,
        missing_frames=audit.missing_frames,
        invalid_frames=audit.invalid_frames,
        frames_dir_relpath=manifest.frames_dir_relpath,
        template_id=mi.template_id,
        scene_source=mi.scene_source,
        audio_filename=mi.audio_filename,
        audio_sha256=mi.audio_sha256[:16],
        matches_current_inputs=matches,
        can_resume=matches and audit.valid_frames > 0 and not audit.is_complete,
        can_encode_only=can_encode_only,
        reason=_format_job_reason(matches, can_encode_only, audit, mismatches),
        updated_at=manifest.updated_at,
    )


def _build_legacy_fingerprint(
    store: ProjectStore,
    project: SongProject,
    *,
    preset: RenderPresetId,
    width: int,
    height: int,
    fps: int,
) -> str | None:
    if not project.assets.audio_relpath:
        return None
    audio_path = resolve_optional_existing_asset(
        store, project.project_id, project.assets.audio_relpath
    )
    if audio_path is None:
        return None
    eh = project.escape_hatch
    custom_blend = (
        resolve_optional_existing_asset(store, project.project_id, eh.scene_blend_relpath)
        if eh.is_custom_edited and eh.use_custom_scene_for_render and eh.scene_blend_relpath
        else None
    )
    return compute_render_fingerprint(
        preset=preset,
        width=width,
        height=height,
        fps=fps,
        project=project,
        audio_path=audio_path,
        cover_path=resolve_optional_existing_asset(
            store, project.project_id, project.assets.cover_relpath
        ),
        background_path=resolve_optional_existing_asset(
            store, project.project_id, project.assets.effective_background_relpath
        ),
        custom_scene_blend=custom_blend,
    )


def _inspect_legacy_frames_fallback(
    store: ProjectStore, project: SongProject
) -> ResumabilityInspection:
    rs = project.render_state
    if not rs.frames_dir_relpath:
        return ResumabilityInspection("none", False, False, 0, 0, 0, None, [])
    try:
        frames_dir = store.resolve_asset_path(project.project_id, rs.frames_dir_relpath)
    except Exception:
        return ResumabilityInspection("none", False, False, 0, 0, 0, None, [])
    if not frames_dir.is_dir():
        return ResumabilityInspection("none", False, False, 0, rs.total_frames, 0, None, [])
    total = rs.total_frames
    expected_size = (rs.width, rs.height)
    fps = rs.fps
    if total <= 0:
        preset_w, preset_h, preset_fps, _ = RENDER_PRESETS[rs.preset]
        dur = (
            project.audio_overview.duration_sec
            if project.audio_overview is not None
            else (project.track.duration_sec or 0.0)
        )
        total = max(0, int(round(dur * preset_fps))) if dur > 0 else 0
        expected_size = (preset_w, preset_h)
        fps = preset_fps
    audit = audit_frame_sequence(frames_dir, total, expected_size=expected_size)
    if not _legacy_frames_verified(
        store,
        project,
        frames_dir,
        preset=rs.preset,
        width=expected_size[0],
        height=expected_size[1],
        fps=fps,
    ):
        return ResumabilityInspection(
            "not_resumable",
            False,
            False,
            audit.valid_frames,
            audit.missing_frames,
            audit.invalid_frames,
            "旧版帧目录缺少可验证输入指纹或输入已变更，需重新渲染",
            [],
        )
    can_encode = audit.is_complete and project.assets.audio_relpath is not None
    can_res = audit.valid_frames > 0 and not audit.is_complete
    status: RenderRecoveryStatus = (
        "encode_ready" if can_encode else ("resumable" if can_res else "none")
    )
    return ResumabilityInspection(
        status,
        can_res,
        can_encode,
        audit.valid_frames,
        audit.missing_frames,
        audit.invalid_frames,
        None,
        [],
    )


def _legacy_frames_verified(
    store: ProjectStore,
    project: SongProject,
    frames_dir: Path,
    *,
    preset: RenderPresetId,
    width: int,
    height: int,
    fps: int,
) -> bool:
    token = read_legacy_render_fingerprint(frames_dir)
    if token is None:
        return False
    legacy_fp = _build_legacy_fingerprint(
        store, project, preset=preset, width=width, height=height, fps=fps
    )
    return legacy_fp is not None and token == legacy_fp


def inspect_project_resumability(
    store: ProjectStore,
    project: SongProject,
    *,
    render_env: RenderEnvironmentSignature,
    templates_root: str | Path | None = None,
) -> ResumabilityInspection:
    """Inspect all persisted jobs for project and compute current resumability status."""
    manifests = iter_project_render_manifests(store, project.project_id)
    if not manifests:
        return _inspect_legacy_frames_fallback(store, project)

    jobs = [
        _summarize_manifest_job(store, project, fdir, manifest, render_env, templates_root)
        for fdir, manifest in manifests
    ]
    rs = project.render_state
    useful_matching = [j for j in jobs if j.matches_current_inputs and j.valid_frames > 0]
    primary = next(
        (j for j in jobs if rs.job_id and j.job_id == rs.job_id),
        next((j for j in jobs if j.matches_current_inputs), jobs[0]),
    )
    target = (
        next((j for j in useful_matching if rs.job_id and j.job_id == rs.job_id), None)
        or (max(useful_matching, key=lambda j: j.valid_frames) if useful_matching else None)
        or primary
    )
    if target.matches_current_inputs and target.can_encode_only:
        return ResumabilityInspection(
            "encode_ready",
            False,
            True,
            target.valid_frames,
            target.missing_frames,
            target.invalid_frames,
            target.reason,
            jobs,
        )
    if target.matches_current_inputs and target.can_resume:
        return ResumabilityInspection(
            "resumable",
            True,
            False,
            target.valid_frames,
            target.missing_frames,
            target.invalid_frames,
            target.reason,
            jobs,
        )
    return ResumabilityInspection(
        "not_resumable",
        False,
        False,
        target.valid_frames,
        target.missing_frames,
        target.invalid_frames,
        target.reason,
        jobs,
    )
