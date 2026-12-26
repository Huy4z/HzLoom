"""Staged, atomic asset upload and stale-safe audio analysis publishing."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from hzloom.asset_leases import (
    FileLeaseHandle,
    resolve_optional_existing_asset,
    staged_asset_relpath,
    staged_features_relpath,
)
from hzloom.audio import extract_cover_palette
from hzloom.media_assets import (
    MediaValidationError,
    apply_original_filename_metadata,
    downsample_curve,
    extract_embedded_cover_bytes,
    validate_audio_upload,
    validate_image_upload,
)
from hzloom.models import AudioFeatures
from hzloom.project_models import AudioOverview, SongProject, utc_now
from hzloom.project_mutations import (
    CoverStageMode,
    StagedPaletteUpdate,
    StagedUploadRefs,
    build_analyzed_upload_commit,
    build_assets_only_commit,
    merge_analysis_result,
)
from hzloom.project_occupancy import OccupancyHandle
from hzloom.project_store import AssetInUseError, ProjectStore, ProjectStoreError

AudioAnalyzer = Callable[..., AudioFeatures]
_ASSET_PUBLISHING_BLOCKING_KINDS = (
    "cache_cleanup",
    "render",
    "render_process",
    "preview_job",
    "preview_process",
    "scene_assembly",
    "scene_assembly_process",
    "blender_session",
)


def _acquire_publish_guard(
    store: ProjectStore, project_id: str, *, kind: str, holder: str
) -> OccupancyHandle:
    return store.acquire_guarded_project_occupancy(
        project_id,
        kind=kind,
        holder=holder,
        blocking_kinds=_ASSET_PUBLISHING_BLOCKING_KINDS,
    )


class AudioAnalysisError(RuntimeError):
    """Raised when audio probing or FFT analysis fails for an uploaded file."""


class AssetConflictError(RuntimeError):
    """Raised when a stale analysis or concurrent upload conflicts with newer assets."""


@dataclass(frozen=True)
class UploadedPayload:
    """In-memory file upload passed across the HTTP -> ProjectService boundary."""

    filename: str
    data: bytes


@dataclass(frozen=True)
class AssetPublishResult:
    """Outcome of publishing uploaded assets onto a SongProject."""

    project: SongProject
    should_auto_kickstart: bool


@dataclass(frozen=True)
class _ReplaceFlags:
    audio: bool
    cover: bool
    background: bool


@dataclass(frozen=True)
class _StagedUpload:
    refs: StagedUploadRefs
    audio_path: Path | None
    cover_path: Path | None
    created_relpaths: tuple[str, ...]


@dataclass
class _UploadContext:
    store: ProjectStore
    project_id: str
    snapshot: SongProject
    staged: _StagedUpload
    flags: _ReplaceFlags
    created: list[str]
    superseded: list[str] = field(default_factory=list)
    staged_leases: list[FileLeaseHandle] = field(default_factory=list)

    def protect_staged(self, relpath: str) -> None:
        self.created.append(relpath)
        self.staged_leases.append(
            self.store.acquire_file_lease(
                self.project_id, [relpath], holder="素材暂存提交", block_replace=False
            )
        )

    def release_staged_leases(self) -> None:
        while self.staged_leases:
            self.staged_leases.pop().release()


def build_audio_overview(features: AudioFeatures) -> AudioOverview:
    """Build compact UI audio overview from full AudioFeatures."""
    stems_available = [
        stem_name
        for stem_name in ("drums", "bass", "vocals", "other")
        if getattr(features.stems, stem_name) is not None
    ]
    return AudioOverview(
        bpm=features.bpm,
        duration_sec=features.metadata.duration_sec,
        fps=features.fps,
        num_frames=features.num_frames,
        bands_count=features.bands_count,
        climax=features.climax,
        loudness_curve=downsample_curve(features.loudness, max_points=180),
        bass_curve=downsample_curve(features.bass, max_points=180),
        cover_palette=list(features.cover_palette),
        beat_count=len(features.beat_times),
        stems_enabled=features.stems.enabled,
        stems_available=stems_available,
        analyzed_at=utc_now(),
    )


def _cleanup_uncommitted(store: ProjectStore, project_id: str, relpaths: list[str]) -> None:
    for relpath in relpaths:
        try:
            store.remove_asset(project_id, relpath)
        except (OSError, ProjectStoreError):
            continue


def _check_replace_leases(
    store: ProjectStore,
    project_id: str,
    project: SongProject,
    flags: _ReplaceFlags,
) -> None:
    targets: list[str] = []
    if flags.audio:
        for ref in (project.assets.audio_relpath, project.audio_features_relpath):
            if ref:
                targets.append(ref)
        if (
            not flags.cover
            and project.assets.cover_source == "embedded"
            and project.assets.cover_relpath
        ):
            targets.append(project.assets.cover_relpath)
    if flags.cover:
        for ref in (project.assets.cover_relpath, project.audio_features_relpath):
            if ref:
                targets.append(ref)
    if flags.background and project.assets.background_relpath:
        targets.append(project.assets.background_relpath)
    holder = store.blocking_lease_holder(project_id, targets)
    if holder is not None:
        raise AssetInUseError(f"素材正被「{holder}」使用，请等待任务完成后再替换")


def _stage_cover_asset(
    store: ProjectStore,
    project_id: str,
    snapshot: SongProject,
    *,
    cover: UploadedPayload | None,
    validated_cover: tuple[str, str] | None,
    audio_path: Path | None,
    created: list[str],
) -> tuple[str | None, str | None, Path | None, CoverStageMode]:
    if cover is not None and validated_cover is not None:
        name, ext = validated_cover
        rel = staged_asset_relpath("cover", ext)
        path = store.save_asset_bytes(project_id, rel, cover.data)
        created.append(rel)
        return name, rel, path, "uploaded"
    if audio_path is None or snapshot.assets.cover_source == "uploaded":
        return None, None, None, "keep"
    embedded = extract_embedded_cover_bytes(audio_path)
    if embedded is None:
        return None, None, None, "clear"
    emb_bytes, emb_ext = embedded
    rel = staged_asset_relpath("cover", emb_ext)
    path = store.save_asset_bytes(project_id, rel, emb_bytes)
    created.append(rel)
    return f"embedded_cover{emb_ext}", rel, path, "embedded"


def _stage_uploaded_files(
    store: ProjectStore,
    project_id: str,
    snapshot: SongProject,
    *,
    audio: UploadedPayload | None,
    cover: UploadedPayload | None,
    background: UploadedPayload | None,
) -> _StagedUpload:
    val_audio = validate_audio_upload(audio.filename, audio.data) if audio else None
    val_cover = validate_image_upload(cover.filename, cover.data) if cover else None
    val_bg = validate_image_upload(background.filename, background.data) if background else None

    created: list[str] = []
    audio_name = audio_rel = bg_name = bg_rel = None
    audio_path: Path | None = None
    try:
        if audio is not None and val_audio is not None:
            audio_name, audio_ext = val_audio
            audio_rel = staged_asset_relpath("audio", audio_ext)
            audio_path = store.save_asset_bytes(project_id, audio_rel, audio.data)
            created.append(audio_rel)
        cover_name, cover_rel, cover_path, cover_mode = _stage_cover_asset(
            store,
            project_id,
            snapshot,
            cover=cover,
            validated_cover=val_cover,
            audio_path=audio_path,
            created=created,
        )
        if background is not None and val_bg is not None:
            bg_name, bg_ext = val_bg
            bg_rel = staged_asset_relpath("background", bg_ext)
            store.save_asset_bytes(project_id, bg_rel, background.data)
            created.append(bg_rel)
    except Exception:
        _cleanup_uncommitted(store, project_id, created)
        raise

    refs = StagedUploadRefs(
        audio_filename=audio_name,
        audio_relpath=audio_rel,
        cover_filename=cover_name,
        cover_relpath=cover_rel,
        cover_mode=cover_mode,
        background_filename=bg_name,
        background_relpath=bg_rel,
    )
    return _StagedUpload(refs, audio_path, cover_path, tuple(created))


def _stage_cover_palette_update(ctx: _UploadContext) -> StagedPaletteUpdate | None:
    if ctx.staged.refs.audio_relpath is not None or ctx.staged.refs.cover_mode == "keep":
        return None
    if ctx.snapshot.audio_overview is None:
        return None
    palette = extract_cover_palette(ctx.staged.cover_path)
    features_rel: str | None = None
    if ctx.snapshot.audio_features_relpath:
        existing = ctx.store.load_audio_features(
            ctx.project_id, relpath=ctx.snapshot.audio_features_relpath
        )
        if existing is not None:
            new_rel = staged_features_relpath()
            ctx.store.save_audio_features(
                ctx.project_id,
                existing.model_copy(update={"cover_palette": palette}),
                relpath=new_rel,
            )
            ctx.protect_staged(new_rel)
            features_rel = new_rel
    return StagedPaletteUpdate(
        palette=palette,
        features_relpath=features_rel,
        base_audio_relpath=ctx.snapshot.assets.audio_relpath,
        base_features_relpath=ctx.snapshot.audio_features_relpath,
    )


def _mark_initial_analysis_failed(
    store: ProjectStore,
    project_id: str,
    expected_audio_relpath: str | None,
) -> None:
    def _apply(cur: SongProject) -> SongProject | None:
        if cur.assets.audio_relpath != expected_audio_relpath:
            return None
        if cur.audio_features_relpath is not None:
            return None
        return cur.model_copy(update={"steps": cur.steps.model_copy(update={"analyze": "failed"})})

    store.update(project_id, _apply, bump_edit_version=False)


def _commit_analyzed_upload(ctx: _UploadContext, analyzer: AudioAnalyzer) -> SongProject:
    assert ctx.staged.audio_path is not None
    cover_for_analysis = ctx.staged.cover_path
    if cover_for_analysis is None and ctx.snapshot.assets.cover_source == "uploaded":
        cover_for_analysis = resolve_optional_existing_asset(
            ctx.store, ctx.project_id, ctx.snapshot.assets.cover_relpath
        )
    try:
        raw = analyzer(ctx.staged.audio_path, cover_path=cover_for_analysis)
    except Exception as exc:
        ctx.release_staged_leases()
        _cleanup_uncommitted(ctx.store, ctx.project_id, ctx.created)
        ctx.created.clear()
        if ctx.snapshot.assets.audio_relpath is None:
            _mark_initial_analysis_failed(ctx.store, ctx.project_id, None)
        raise AudioAnalysisError(f"Audio analysis failed: {exc}") from exc

    original_name = ctx.staged.refs.audio_filename or ctx.staged.audio_path.name
    features = apply_original_filename_metadata(raw, ctx.staged.audio_path, original_name)
    features_rel = staged_features_relpath()
    ctx.store.save_audio_features(ctx.project_id, features, relpath=features_rel)
    ctx.protect_staged(features_rel)
    overview = build_audio_overview(features)

    def _apply(cur: SongProject) -> SongProject:
        _check_replace_leases(ctx.store, ctx.project_id, cur, ctx.flags)
        if cur.assets.audio_relpath != ctx.snapshot.assets.audio_relpath:
            raise AssetConflictError("音频素材在上传分析期间已被替换，已丢弃旧上传")
        return build_analyzed_upload_commit(
            cur,
            staged=ctx.staged.refs,
            features=features,
            features_relpath=features_rel,
            overview=overview,
            superseded=ctx.superseded,
        )

    return ctx.store.update(ctx.project_id, _apply, bump_edit_version=True)


def _commit_assets_without_analysis(ctx: _UploadContext) -> SongProject:
    palette_update = _stage_cover_palette_update(ctx)

    def _apply(cur: SongProject) -> SongProject:
        _check_replace_leases(ctx.store, ctx.project_id, cur, ctx.flags)
        if ctx.flags.audio and cur.assets.audio_relpath != ctx.snapshot.assets.audio_relpath:
            raise AssetConflictError("音频素材在上传期间已被替换，已丢弃旧上传")
        return build_assets_only_commit(
            cur, staged=ctx.staged.refs, palette_update=palette_update, superseded=ctx.superseded
        )

    return ctx.store.update(ctx.project_id, _apply, bump_edit_version=True)


def publish_uploaded_assets(
    store: ProjectStore,
    analyzer: AudioAnalyzer,
    project_id: str,
    *,
    audio: UploadedPayload | None = None,
    cover: UploadedPayload | None = None,
    background: UploadedPayload | None = None,
    auto_analyze: bool = True,
) -> AssetPublishResult:
    """Stage new assets/features first, commit references atomically, then defer old cleanup."""
    if audio is None and cover is None and background is None:
        raise MediaValidationError("At least one of audio, cover, or background must be sent")

    flags = _ReplaceFlags(audio is not None, cover is not None, background is not None)
    with _acquire_publish_guard(store, project_id, kind="asset_upload", holder="素材上传与分析"):
        snapshot, read_lease = store.snapshot_and_lease(
            project_id,
            lambda p: [
                ref for ref in (p.assets.cover_relpath, p.audio_features_relpath) if ref is not None
            ],
            holder="素材替换读取",
            block_replace=False,
        )
        ctx: _UploadContext | None = None
        try:
            _check_replace_leases(store, project_id, snapshot, flags)
            staged = _stage_uploaded_files(
                store, project_id, snapshot, audio=audio, cover=cover, background=background
            )
            ctx = _UploadContext(store, project_id, snapshot, staged, flags, [])
            for rel in staged.created_relpaths:
                ctx.protect_staged(rel)

            if staged.audio_path is not None and auto_analyze:
                saved = _commit_analyzed_upload(ctx, analyzer)
                should_kickstart = True
            else:
                saved = _commit_assets_without_analysis(ctx)
                should_kickstart = False
        except Exception:
            if ctx is not None:
                ctx.release_staged_leases()
                _cleanup_uncommitted(store, project_id, ctx.created)
            raise
        finally:
            if ctx is not None:
                ctx.release_staged_leases()
            read_lease.release()

    for old_rel in ctx.superseded:
        store.defer_asset_cleanup(project_id, old_rel)
    return AssetPublishResult(project=saved, should_auto_kickstart=should_kickstart)


def _run_and_stage_analysis(
    store: ProjectStore,
    analyzer: AudioAnalyzer,
    project_id: str,
    snapshot: SongProject,
    audio_relpath: str,
    *,
    fps: int,
    bands_count: int,
    climax_duration_sec: float,
) -> tuple[AudioFeatures, str, str | None]:
    audio_path = store.resolve_asset_path(project_id, audio_relpath)
    if not audio_path.is_file():
        raise MediaValidationError(f"Stored audio file is missing: {audio_relpath}")
    cover_path = resolve_optional_existing_asset(store, project_id, snapshot.assets.cover_relpath)
    try:
        raw_features = analyzer(
            audio_path,
            fps=fps,
            bands_count=bands_count,
            climax_duration_sec=climax_duration_sec,
            cover_path=cover_path,
        )
    except Exception as exc:
        _mark_initial_analysis_failed(store, project_id, audio_relpath)
        raise AudioAnalysisError(f"Audio analysis failed: {exc}") from exc

    latest, cover_lease = store.snapshot_and_lease(
        project_id,
        lambda p: [p.assets.cover_relpath] if p.assets.cover_relpath else (),
        holder="音频特征封面取色",
        block_replace=False,
    )
    try:
        if latest.assets.audio_relpath != audio_relpath:
            raise AssetConflictError("音频素材在分析期间已被替换，已丢弃过期分析结果")
        original_name = latest.assets.audio_filename or audio_path.name
        features = apply_original_filename_metadata(raw_features, audio_path, original_name)
        observed_cover = latest.assets.cover_relpath
        if observed_cover != snapshot.assets.cover_relpath:
            fresh_cover = resolve_optional_existing_asset(store, project_id, observed_cover)
            if fresh_cover is not None:
                features = features.model_copy(
                    update={"cover_palette": extract_cover_palette(fresh_cover)}
                )
    finally:
        cover_lease.release()

    features_relpath = staged_features_relpath()
    store.save_audio_features(project_id, features, relpath=features_relpath)
    return features, features_relpath, observed_cover


def _commit_staged_analysis(
    store: ProjectStore,
    project_id: str,
    *,
    snapshot: SongProject,
    audio_relpath: str,
    observed_cover: str | None,
    features: AudioFeatures,
    features_relpath: str,
    superseded: list[str],
) -> SongProject:
    overview = build_audio_overview(features)
    staged_lease = store.acquire_file_lease(
        project_id, [features_relpath], holder="音频特征暂存提交", block_replace=False
    )

    def _commit(cur: SongProject) -> SongProject:
        holder = store.blocking_lease_holder(
            project_id,
            [ref for ref in (cur.assets.audio_relpath, cur.audio_features_relpath) if ref],
        )
        if holder is not None:
            raise AssetInUseError(f"素材正被「{holder}」使用，请等待任务完成后再重新分析")
        if (
            cur.assets.audio_relpath != audio_relpath
            or cur.audio_features_relpath != snapshot.audio_features_relpath
            or cur.assets.cover_relpath != observed_cover
        ):
            raise AssetConflictError("工程素材或分析结果在分析期间已更新，已丢弃过期分析结果")
        if cur.audio_features_relpath and cur.audio_features_relpath != features_relpath:
            superseded.append(cur.audio_features_relpath)
        return merge_analysis_result(cur, features.metadata, overview, features_relpath)

    try:
        return store.update(project_id, _commit, bump_edit_version=False)
    except Exception:
        staged_lease.release()
        _cleanup_uncommitted(store, project_id, [features_relpath])
        raise
    finally:
        staged_lease.release()


def publish_audio_analysis(
    store: ProjectStore,
    analyzer: AudioAnalyzer,
    project_id: str,
    *,
    fps: int = 60,
    bands_count: int = 64,
    climax_duration_sec: float = 5.0,
) -> SongProject:
    """Analyze the current audio under a read lease and reject stale commits if inputs changed."""
    superseded: list[str] = []
    with _acquire_publish_guard(store, project_id, kind="audio_analysis", holder="音频特征分析"):
        snapshot, read_lease = store.snapshot_and_lease(
            project_id,
            lambda p: [ref for ref in (p.assets.audio_relpath, p.assets.cover_relpath) if ref],
            holder="音频特征分析",
            block_replace=False,
        )
        try:
            audio_relpath = snapshot.assets.audio_relpath
            if not audio_relpath:
                raise MediaValidationError("Upload an audio file before running audio analysis")
            active_holder = store.blocking_lease_holder(
                project_id,
                [ref for ref in (audio_relpath, snapshot.audio_features_relpath) if ref],
            )
            if active_holder is not None:
                raise AssetInUseError(
                    f"素材正被「{active_holder}」使用，请等待任务完成后再重新分析"
                )
            features, features_relpath, observed_cover = _run_and_stage_analysis(
                store,
                analyzer,
                project_id,
                snapshot,
                audio_relpath,
                fps=fps,
                bands_count=bands_count,
                climax_duration_sec=climax_duration_sec,
            )
            saved = _commit_staged_analysis(
                store,
                project_id,
                snapshot=snapshot,
                audio_relpath=audio_relpath,
                observed_cover=observed_cover,
                features=features,
                features_relpath=features_relpath,
                superseded=superseded,
            )
        finally:
            read_lease.release()

    for old_rel in superseded:
        store.defer_asset_cleanup(project_id, old_rel)
    return saved
