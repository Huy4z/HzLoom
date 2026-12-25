"""Staged, atomic asset upload and stale-safe audio analysis publishing."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from hzloom.asset_leases import (
    AssetConflictError,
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
    StagedPaletteUpdate,
    StagedUploadRefs,
    build_analyzed_upload_commit,
    build_assets_only_commit,
    merge_analysis_result,
)
from hzloom.project_store import AssetInUseError, ProjectStore, ProjectStoreError

AudioAnalyzer = Callable[..., AudioFeatures]


class AudioAnalysisError(RuntimeError):
    """Raised when audio probing or FFT analysis fails for an uploaded file."""


@dataclass(frozen=True)
class UploadedPayload:
    """In-memory file upload passed across the HTTP -> ProjectService boundary."""

    filename: str
    data: bytes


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
        if project.assets.audio_relpath:
            targets.append(project.assets.audio_relpath)
        if project.audio_features_relpath:
            targets.append(project.audio_features_relpath)
        if (
            not flags.cover
            and project.assets.cover_source == "embedded"
            and project.assets.cover_relpath
        ):
            targets.append(project.assets.cover_relpath)
    if flags.cover and project.assets.cover_relpath:
        targets.append(project.assets.cover_relpath)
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
) -> tuple[str | None, str | None, Path | None, str]:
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


def _effective_cover_for_staged_analysis(
    store: ProjectStore,
    project_id: str,
    snapshot: SongProject,
    staged: _StagedUpload,
) -> Path | None:
    if staged.cover_path is not None:
        return staged.cover_path
    if snapshot.assets.cover_source == "uploaded" and snapshot.assets.cover_relpath:
        candidate = store.resolve_asset_path(project_id, snapshot.assets.cover_relpath)
        if candidate.is_file():
            return candidate
    return None


def _stage_cover_palette_update(
    store: ProjectStore,
    project_id: str,
    snapshot: SongProject,
    staged: _StagedUpload,
    created: list[str],
) -> StagedPaletteUpdate | None:
    if staged.refs.audio_relpath is not None or staged.refs.cover_mode == "keep":
        return None
    if snapshot.audio_overview is None:
        return None
    palette = extract_cover_palette(staged.cover_path)
    features_rel: str | None = None
    if snapshot.audio_features_relpath:
        existing = store.load_audio_features(project_id, relpath=snapshot.audio_features_relpath)
        if existing is not None:
            new_rel = staged_features_relpath()
            store.save_audio_features(
                project_id,
                existing.model_copy(update={"cover_palette": palette}),
                relpath=new_rel,
            )
            created.append(new_rel)
            features_rel = new_rel
    return StagedPaletteUpdate(
        palette=palette,
        features_relpath=features_rel,
        base_audio_relpath=snapshot.assets.audio_relpath,
        base_features_relpath=snapshot.audio_features_relpath,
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


def _commit_analyzed_upload(
    store: ProjectStore,
    analyzer: AudioAnalyzer,
    project_id: str,
    snapshot: SongProject,
    staged: _StagedUpload,
    flags: _ReplaceFlags,
    created: list[str],
    superseded: list[str],
) -> SongProject:
    assert staged.audio_path is not None
    cover_for_analysis = _effective_cover_for_staged_analysis(store, project_id, snapshot, staged)
    try:
        raw = analyzer(staged.audio_path, cover_path=cover_for_analysis)
    except Exception as exc:
        _cleanup_uncommitted(store, project_id, created)
        created.clear()
        if snapshot.assets.audio_relpath is None:
            _mark_initial_analysis_failed(store, project_id, None)
        raise AudioAnalysisError(f"Audio analysis failed: {exc}") from exc

    original_name = staged.refs.audio_filename or staged.audio_path.name
    features = apply_original_filename_metadata(raw, staged.audio_path, original_name)
    features_rel = staged_features_relpath()
    store.save_audio_features(project_id, features, relpath=features_rel)
    created.append(features_rel)
    overview = build_audio_overview(features)

    def _apply(cur: SongProject) -> SongProject:
        _check_replace_leases(store, project_id, cur, flags)
        if cur.assets.audio_relpath != snapshot.assets.audio_relpath:
            raise AssetConflictError("音频素材在上传分析期间已被替换，已丢弃旧上传")
        return build_analyzed_upload_commit(
            cur,
            staged=staged.refs,
            features=features,
            features_relpath=features_rel,
            overview=overview,
            superseded=superseded,
        )

    return store.update(project_id, _apply, bump_edit_version=True)


def _commit_assets_without_analysis(
    store: ProjectStore,
    project_id: str,
    snapshot: SongProject,
    staged: _StagedUpload,
    flags: _ReplaceFlags,
    created: list[str],
    superseded: list[str],
) -> SongProject:
    palette_update = _stage_cover_palette_update(store, project_id, snapshot, staged, created)

    def _apply(cur: SongProject) -> SongProject:
        _check_replace_leases(store, project_id, cur, flags)
        if flags.audio and cur.assets.audio_relpath != snapshot.assets.audio_relpath:
            raise AssetConflictError("音频素材在上传期间已被替换，已丢弃旧上传")
        return build_assets_only_commit(
            cur, staged=staged.refs, palette_update=palette_update, superseded=superseded
        )

    return store.update(project_id, _apply, bump_edit_version=True)


def publish_uploaded_assets(
    store: ProjectStore,
    analyzer: AudioAnalyzer,
    project_id: str,
    *,
    audio: UploadedPayload | None = None,
    cover: UploadedPayload | None = None,
    background: UploadedPayload | None = None,
    auto_analyze: bool = True,
) -> tuple[SongProject, bool]:
    """Stage new assets/features first, commit references atomically, then defer old cleanup."""
    if audio is None and cover is None and background is None:
        raise MediaValidationError("At least one of audio, cover, or background must be sent")

    snapshot = store.get(project_id)
    flags = _ReplaceFlags(audio is not None, cover is not None, background is not None)
    _check_replace_leases(store, project_id, snapshot, flags)
    staged = _stage_uploaded_files(
        store, project_id, snapshot, audio=audio, cover=cover, background=background
    )
    created = list(staged.created_relpaths)
    superseded: list[str] = []

    try:
        if staged.audio_path is not None and auto_analyze:
            saved = _commit_analyzed_upload(
                store, analyzer, project_id, snapshot, staged, flags, created, superseded
            )
            should_kickstart = True
        else:
            saved = _commit_assets_without_analysis(
                store, project_id, snapshot, staged, flags, created, superseded
            )
            should_kickstart = False
    except Exception:
        _cleanup_uncommitted(store, project_id, created)
        raise

    for old_rel in superseded:
        store.defer_asset_cleanup(project_id, old_rel)
    return saved, should_kickstart


def _resolve_existing_optional(
    store: ProjectStore, project_id: str, relpath: str | None
) -> Path | None:
    if not relpath:
        return None
    candidate = store.resolve_asset_path(project_id, relpath)
    return candidate if candidate.is_file() else None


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
) -> tuple[AudioFeatures, str]:
    audio_path = store.resolve_asset_path(project_id, audio_relpath)
    if not audio_path.is_file():
        raise MediaValidationError(f"Stored audio file is missing: {audio_relpath}")
    cover_path = _resolve_existing_optional(store, project_id, snapshot.assets.cover_relpath)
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

    latest = store.get(project_id)
    if latest.assets.audio_relpath != audio_relpath:
        raise AssetConflictError("音频素材在分析期间已被替换，已丢弃过期分析结果")

    original_name = latest.assets.audio_filename or audio_path.name
    features = apply_original_filename_metadata(raw_features, audio_path, original_name)
    if latest.assets.cover_relpath != snapshot.assets.cover_relpath:
        fresh_cover = _resolve_existing_optional(store, project_id, latest.assets.cover_relpath)
        if fresh_cover is not None:
            features = features.model_copy(
                update={"cover_palette": extract_cover_palette(fresh_cover)}
            )

    features_relpath = staged_features_relpath()
    store.save_audio_features(project_id, features, relpath=features_relpath)
    return features, features_relpath


def publish_audio_analysis(
    store: ProjectStore,
    analyzer: AudioAnalyzer,
    project_id: str,
    *,
    fps: int = 60,
    bands_count: int = 64,
    climax_duration_sec: float = 5.0,
) -> SongProject:
    """Analyze the current audio under a read lease and reject stale commits if audio changed."""
    snapshot = store.get(project_id)
    audio_relpath = snapshot.assets.audio_relpath
    if not audio_relpath:
        raise MediaValidationError("Upload an audio file before running audio analysis")

    leased_paths = [p for p in (audio_relpath, snapshot.assets.cover_relpath) if p]
    superseded: list[str] = []
    with store.acquire_file_lease(
        project_id, leased_paths, holder="音频特征分析", block_replace=False
    ):
        features, features_relpath = _run_and_stage_analysis(
            store,
            analyzer,
            project_id,
            snapshot,
            audio_relpath,
            fps=fps,
            bands_count=bands_count,
            climax_duration_sec=climax_duration_sec,
        )
        overview = build_audio_overview(features)
        meta = features.metadata

        def _commit(cur: SongProject) -> SongProject:
            if cur.assets.audio_relpath != audio_relpath:
                raise AssetConflictError("音频素材在分析期间已被替换，已丢弃过期分析结果")
            if cur.audio_features_relpath and cur.audio_features_relpath != features_relpath:
                superseded.append(cur.audio_features_relpath)
            return merge_analysis_result(cur, meta, overview, features_relpath)

        try:
            saved = store.update(project_id, _commit, bump_edit_version=False)
        except Exception:
            _cleanup_uncommitted(store, project_id, [features_relpath])
            raise

    for old_rel in superseded:
        store.defer_asset_cleanup(project_id, old_rel)
    return saved
