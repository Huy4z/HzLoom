"""Verified frame resume planning and strict encode-only matching."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from hzloom.asset_leases import ResolvedProjectInputs
from hzloom.project_models import RenderPresetId, utc_now
from hzloom.project_store_contract import ProjectStore
from hzloom.render_artifacts import RENDER_PRESETS, read_legacy_render_fingerprint
from hzloom.render_manifest import (
    RenderEnvironmentSignature,
    RenderInputSignature,
    RenderJobManifest,
    audit_frame_sequence,
    build_render_input_signature,
    compute_manifest_fingerprint,
    describe_input_mismatch,
    ensure_bound_audio_snapshot,
    find_matching_render_manifest,
    find_render_manifest_by_job_id,
    iter_project_render_manifests,
    purge_invalid_and_partial_frames,
    resolve_manifest_compression_levels,
    resolve_verified_bound_audio,
    save_render_manifest,
)
from hzloom.render_models import FullRenderRequest
from hzloom.scene_source import ResolvedSceneBinding, resolve_requested_scene_source


class RenderResumeError(RuntimeError):
    """Structured 400/409 validation error for frame resume or encode-only mismatches."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 400,
        code: str = "render_resume_error",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.details = details or {}


@dataclass(frozen=True)
class ResolvedFramePlan:
    """Validated frames directory, manifest, and audio binding for a render/encode job."""

    preset: RenderPresetId
    width: int
    height: int
    fps: int
    duration_sec: float
    total_frames: int
    frames_relpath: str
    frames_dir: Path
    render_fingerprint: str
    audio_path: Path
    manifest: RenderJobManifest | None
    reused_existing: bool
    source_job_id: str | None = None


def _job_frames_relpath(preset: RenderPresetId, job_id: str) -> str:
    return f"render/frames_{preset}__{job_id}"


def _try_adopt_unmanifested_legacy_dir(
    store: ProjectStore,
    project_id: str,
    preset: RenderPresetId,
    total_frames: int,
    expected_size: tuple[int, int],
    legacy_fingerprint: str | None,
) -> tuple[str, Path] | None:
    legacy_relpath = f"render/frames_{preset}"
    legacy_dir = store.resolve_asset_path(project_id, legacy_relpath)
    if not legacy_dir.is_dir():
        return None
    if (legacy_dir / "render_manifest.json").is_file():
        return None
    token = read_legacy_render_fingerprint(legacy_dir)
    if token is None or legacy_fingerprint is None or token != legacy_fingerprint:
        return None
    audit = audit_frame_sequence(legacy_dir, total_frames, expected_size=expected_size)
    if audit.valid_frames == 0:
        return None
    return legacy_relpath, legacy_dir


def _select_render_frames_dir(
    store: ProjectStore,
    project_id: str,
    job_id: str,
    inputs: RenderInputSignature,
    fingerprint: str,
    resume: bool,
    legacy_fingerprint: str | None,
) -> tuple[str, Path, list[str], bool]:
    expected_size = (inputs.width, inputs.height)
    matched = (
        find_matching_render_manifest(store, project_id, fingerprint, expected_size=expected_size)
        if resume
        else None
    )
    if matched is not None:
        frames_dir, old_manifest, _audit = matched
        prev = list(dict.fromkeys([*old_manifest.previous_job_ids, old_manifest.job_id]))
        return old_manifest.frames_dir_relpath, frames_dir, prev, True
    adopted = (
        _try_adopt_unmanifested_legacy_dir(
            store,
            project_id,
            inputs.preset,
            inputs.total_frames,
            expected_size,
            legacy_fingerprint,
        )
        if resume
        else None
    )
    if adopted is not None:
        return adopted[0], adopted[1], [], True
    relpath = _job_frames_relpath(inputs.preset, job_id)
    return relpath, store.resolve_asset_path(project_id, relpath), [], False


def resolve_render_frames_plan(
    *,
    store: ProjectStore,
    project_id: str,
    job_id: str,
    inputs: RenderInputSignature,
    audio_path: Path,
    resume: bool,
    png_compression: int = 15,
    now_fn: Callable[[], datetime] = utc_now,
    legacy_fingerprint: str | None = None,
) -> ResolvedFramePlan:
    """Resolve frames directory and write/update its pinned RenderJobManifest for a full render."""
    fingerprint = compute_manifest_fingerprint(inputs)
    now = now_fn()
    frames_relpath, frames_dir, previous_ids, reused = _select_render_frames_dir(
        store, project_id, job_id, inputs, fingerprint, resume, legacy_fingerprint
    )
    frames_dir.mkdir(parents=True, exist_ok=True)
    purge_invalid_and_partial_frames(
        frames_dir, inputs.total_frames, expected_size=(inputs.width, inputs.height)
    )
    compression_levels = resolve_manifest_compression_levels(
        frames_dir,
        reuse_existing=reused,
        total_frames=inputs.total_frames,
        expected_size=(inputs.width, inputs.height),
        png_compression=png_compression,
    )
    bound_audio_name = ensure_bound_audio_snapshot(frames_dir, audio_path)
    manifest = RenderJobManifest(
        job_id=job_id,
        previous_job_ids=[pid for pid in previous_ids if pid != job_id],
        project_id=project_id,
        frames_dir_relpath=frames_relpath,
        render_fingerprint=fingerprint,
        inputs=inputs,
        png_compression=None,
        png_compression_levels=compression_levels,
        bound_audio_filename=bound_audio_name,
        status="in_progress",
        created_at=now,
        updated_at=now,
    )
    save_render_manifest(frames_dir, manifest)
    return ResolvedFramePlan(
        preset=inputs.preset,
        width=inputs.width,
        height=inputs.height,
        fps=inputs.fps,
        duration_sec=inputs.duration_sec,
        total_frames=inputs.total_frames,
        frames_relpath=frames_relpath,
        frames_dir=frames_dir,
        render_fingerprint=fingerprint,
        audio_path=frames_dir / bound_audio_name,
        manifest=manifest,
        reused_existing=reused,
    )


def _assert_complete_frames(
    frames_dir: Path,
    frames_relpath: str,
    total_frames: int,
    expected_size: tuple[int, int],
    *,
    job_id: str | None = None,
) -> None:
    audit = audit_frame_sequence(frames_dir, total_frames, expected_size=expected_size)
    if not audit.is_complete:
        detail = (
            f"Cannot re-encode: missing {audit.missing_frames} valid PNG frames in "
            f"{frames_relpath}（有效 {audit.valid_frames}/{audit.total_frames}，"
            f"损坏/不合规 {audit.invalid_frames}）"
        )
        raise RenderResumeError(
            detail,
            status_code=400,
            code="encode_frames_incomplete",
            details={
                "job_id": job_id,
                "frames_dir_relpath": frames_relpath,
                "total_frames": audit.total_frames,
                "valid_frames": audit.valid_frames,
                "missing_frames": audit.missing_frames,
                "invalid_frames": audit.invalid_frames,
            },
        )


def _check_source_job_params(
    source_job_id: str,
    mi: RenderInputSignature,
    *,
    explicit_fields: set[str],
    requested_preset: RenderPresetId,
    requested_width: int | None,
    requested_height: int | None,
    requested_fps: int | None,
    requested_use_custom_scene: bool | None = None,
) -> None:
    scene_mismatch = requested_use_custom_scene is not None and (
        requested_use_custom_scene != (mi.scene_source == "custom_scene")
    )
    if (
        ("preset" in explicit_fields and requested_preset != mi.preset)
        or (requested_width is not None and requested_width != mi.width)
        or (requested_height is not None and requested_height != mi.height)
        or (requested_fps is not None and requested_fps != mi.fps)
        or scene_mismatch
    ):
        raise RenderResumeError(
            f"历史任务 {source_job_id} 的参数为 {mi.preset} ({mi.width}x{mi.height}@{mi.fps}fps，"
            f"来源 {mi.scene_source})，与请求参数不匹配，已拒绝错误组合仅重编码",
            status_code=409,
            code="encode_job_parameter_mismatch",
            details={
                "source_job_id": source_job_id,
                "manifest_preset": mi.preset,
                "manifest_scene_source": mi.scene_source,
            },
        )


def _build_verified_manifest_encode_plan(
    *,
    store: ProjectStore,
    project_id: str,
    frames_dir: Path,
    manifest: RenderJobManifest,
    audio_error_message: str,
    audio_error_details: dict[str, Any],
) -> ResolvedFramePlan:
    mi = manifest.inputs
    _assert_complete_frames(
        frames_dir,
        manifest.frames_dir_relpath,
        mi.total_frames,
        (mi.width, mi.height),
        job_id=manifest.job_id,
    )
    bound_audio = resolve_verified_bound_audio(store, project_id, frames_dir, manifest)
    if bound_audio is None:
        raise RenderResumeError(
            audio_error_message,
            status_code=409,
            code="encode_audio_mismatch",
            details=audio_error_details,
        )
    return ResolvedFramePlan(
        preset=mi.preset,
        width=mi.width,
        height=mi.height,
        fps=mi.fps,
        duration_sec=mi.duration_sec,
        total_frames=mi.total_frames,
        frames_relpath=manifest.frames_dir_relpath,
        frames_dir=frames_dir,
        render_fingerprint=manifest.render_fingerprint,
        audio_path=bound_audio,
        manifest=manifest,
        reused_existing=True,
        source_job_id=manifest.job_id,
    )


def _resolve_explicit_source_job_encode(
    *,
    store: ProjectStore,
    project_id: str,
    source_job_id: str,
    explicit_fields: set[str],
    requested_preset: RenderPresetId,
    requested_width: int | None,
    requested_height: int | None,
    requested_fps: int | None,
    requested_use_custom_scene: bool | None = None,
) -> ResolvedFramePlan:
    found = find_render_manifest_by_job_id(store, project_id, source_job_id)
    if found is None:
        raise RenderResumeError(
            f"找不到可验证的历史渲染任务 {source_job_id}，无法仅重编码",
            status_code=400,
            code="encode_source_job_not_found",
            details={"source_job_id": source_job_id},
        )
    frames_dir, manifest = found
    _check_source_job_params(
        source_job_id,
        manifest.inputs,
        explicit_fields=explicit_fields,
        requested_preset=requested_preset,
        requested_width=requested_width,
        requested_height=requested_height,
        requested_fps=requested_fps,
        requested_use_custom_scene=requested_use_custom_scene,
    )
    return _build_verified_manifest_encode_plan(
        store=store,
        project_id=project_id,
        frames_dir=frames_dir,
        manifest=manifest,
        audio_error_message=f"历史任务 {source_job_id} 绑定的原音频已缺失或校验失败，无法仅重编码",
        audio_error_details={"source_job_id": source_job_id},
    )


def _complete_older_job_ids(
    store: ProjectStore, project_id: str, manifests: list[tuple[Path, RenderJobManifest]]
) -> list[str]:
    result: list[str] = []
    for fdir, manifest in manifests:
        mi = manifest.inputs
        audit = audit_frame_sequence(fdir, mi.total_frames, expected_size=(mi.width, mi.height))
        if audit.is_complete and resolve_verified_bound_audio(store, project_id, fdir, manifest):
            result.append(manifest.job_id)
    return result


def _resolve_matching_current_encode(
    store: ProjectStore,
    project_id: str,
    inputs: RenderInputSignature,
    fingerprint: str,
    frames_dir: Path,
    manifest: RenderJobManifest,
) -> ResolvedFramePlan:
    _assert_complete_frames(
        frames_dir,
        manifest.frames_dir_relpath,
        inputs.total_frames,
        (inputs.width, inputs.height),
        job_id=manifest.job_id,
    )
    bound_audio = resolve_verified_bound_audio(store, project_id, frames_dir, manifest)
    if bound_audio is None:
        raise RenderResumeError(
            "该渲染任务绑定的音频校验失败，无法仅重编码",
            status_code=409,
            code="encode_audio_mismatch",
            details={"job_id": manifest.job_id},
        )
    return ResolvedFramePlan(
        preset=inputs.preset,
        width=inputs.width,
        height=inputs.height,
        fps=inputs.fps,
        duration_sec=inputs.duration_sec,
        total_frames=inputs.total_frames,
        frames_relpath=manifest.frames_dir_relpath,
        frames_dir=frames_dir,
        render_fingerprint=fingerprint,
        audio_path=bound_audio,
        manifest=manifest,
        reused_existing=True,
        source_job_id=manifest.job_id,
    )


def _resolve_unmatched_encode(
    store: ProjectStore,
    project_id: str,
    inputs: RenderInputSignature,
    fingerprint: str,
    audio_path: Path,
    legacy_fingerprint: str | None,
) -> ResolvedFramePlan:
    manifests = iter_project_render_manifests(store, project_id)
    if manifests:
        _dir, latest_manifest = manifests[0]
        reasons = describe_input_mismatch(latest_manifest.inputs, inputs)
        reason_text = "；".join(reasons) if reasons else "输入指纹不一致"
        available = _complete_older_job_ids(store, project_id, manifests)
        joined_ids = ", ".join(available[:3])
        hint = (
            f"；可显式指定完整历史任务 source_job_id（{joined_ids}）使用原绑定音频仅重编码"
            if available
            else ""
        )
        raise RenderResumeError(
            f"当前工程输入与已落盘帧不匹配（{reason_text}），拒绝混用帧仅重编码{hint}",
            status_code=409,
            code="encode_input_mismatch",
            details={"reasons": reasons, "available_source_job_ids": available},
        )
    legacy_relpath = f"render/frames_{inputs.preset}"
    legacy_dir = store.resolve_asset_path(project_id, legacy_relpath)
    _assert_complete_frames(
        legacy_dir, legacy_relpath, inputs.total_frames, (inputs.width, inputs.height)
    )
    token = read_legacy_render_fingerprint(legacy_dir)
    if token is None or legacy_fingerprint is None or token != legacy_fingerprint:
        raise RenderResumeError(
            "旧版帧目录缺少输入清单且输入指纹缺失或不匹配，请重新渲染后再编码",
            status_code=409,
            code="encode_legacy_unverified",
            details={"frames_dir_relpath": legacy_relpath},
        )
    bound_name = ensure_bound_audio_snapshot(legacy_dir, audio_path)
    return ResolvedFramePlan(
        preset=inputs.preset,
        width=inputs.width,
        height=inputs.height,
        fps=inputs.fps,
        duration_sec=inputs.duration_sec,
        total_frames=inputs.total_frames,
        frames_relpath=legacy_relpath,
        frames_dir=legacy_dir,
        render_fingerprint=fingerprint,
        audio_path=legacy_dir / bound_name,
        manifest=None,
        reused_existing=True,
    )


def resolve_encode_only_plan(
    *,
    store: ProjectStore,
    project_id: str,
    inputs: RenderInputSignature,
    audio_path: Path,
    source_job_id: str | None,
    explicit_fields: set[str],
    requested_preset: RenderPresetId,
    requested_width: int | None,
    requested_height: int | None,
    requested_fps: int | None,
    requested_use_custom_scene: bool | None = None,
    legacy_fingerprint: str | None = None,
) -> ResolvedFramePlan:
    """Strictly validate frame completeness and audio binding for encode-only jobs."""
    if source_job_id:
        return _resolve_explicit_source_job_encode(
            store=store,
            project_id=project_id,
            source_job_id=source_job_id,
            explicit_fields=explicit_fields,
            requested_preset=requested_preset,
            requested_width=requested_width,
            requested_height=requested_height,
            requested_fps=requested_fps,
            requested_use_custom_scene=requested_use_custom_scene,
        )
    fingerprint = compute_manifest_fingerprint(inputs)
    matched = find_matching_render_manifest(
        store, project_id, fingerprint, expected_size=(inputs.width, inputs.height)
    )
    if matched is not None:
        return _resolve_matching_current_encode(
            store, project_id, inputs, fingerprint, matched[0], matched[1]
        )
    return _resolve_unmatched_encode(
        store, project_id, inputs, fingerprint, audio_path, legacy_fingerprint
    )


def _build_request_signature(
    *,
    request: FullRenderRequest,
    inputs: ResolvedProjectInputs,
    duration_sec: float,
    binding: ResolvedSceneBinding,
    render_env: RenderEnvironmentSignature,
    templates_root: str | Path | None,
) -> RenderInputSignature:
    preset_w, preset_h, preset_fps, _ = RENDER_PRESETS[request.preset]
    width = request.width or preset_w
    height = request.height or preset_h
    fps = request.fps or preset_fps
    total_frames = max(1, int(round(duration_sec * fps)))
    return build_render_input_signature(
        preset=request.preset,
        width=width,
        height=height,
        fps=fps,
        duration_sec=duration_sec,
        total_frames=total_frames,
        project=inputs.project,
        audio_path=inputs.audio_path,
        features_path=inputs.features_path,
        cover_path=inputs.cover_path,
        background_path=inputs.background_path,
        custom_scene_blend=binding.custom_scene_blend,
        render_env=render_env,
        templates_root=templates_root,
        bound_assets_dir=binding.bound_assets_dir,
    )


def resolve_request_frame_plan(
    *,
    store: ProjectStore,
    project_id: str,
    job_id: str,
    request: FullRenderRequest,
    inputs: ResolvedProjectInputs,
    duration_sec: float,
    binding: ResolvedSceneBinding,
    render_env: RenderEnvironmentSignature,
    png_compression: int,
    templates_root: str | Path | None = None,
    now_fn: Callable[[], datetime] = utc_now,
    legacy_fingerprint: str | None = None,
) -> ResolvedFramePlan:
    """Resolve dimensions, pinned signature, and frame/encode plan for a render request."""
    sig = _build_request_signature(
        request=request,
        inputs=inputs,
        duration_sec=duration_sec,
        binding=binding,
        render_env=render_env,
        templates_root=templates_root,
    )
    if request.encode_only:
        explicit_src = resolve_requested_scene_source(
            scene_source=request.scene_source,
            use_custom_scene=request.use_custom_scene,
        )
        requested_custom = None if explicit_src is None else (explicit_src == "custom_scene")
        return resolve_encode_only_plan(
            store=store,
            project_id=project_id,
            inputs=sig,
            audio_path=inputs.audio_path,
            source_job_id=request.source_job_id,
            explicit_fields=set(request.model_fields_set),
            requested_preset=request.preset,
            requested_width=request.width,
            requested_height=request.height,
            requested_fps=request.fps,
            requested_use_custom_scene=requested_custom,
            legacy_fingerprint=legacy_fingerprint,
        )
    return resolve_render_frames_plan(
        store=store,
        project_id=project_id,
        job_id=job_id,
        inputs=sig,
        audio_path=inputs.audio_path,
        resume=request.resume,
        png_compression=png_compression,
        now_fn=now_fn,
        legacy_fingerprint=legacy_fingerprint,
    )
