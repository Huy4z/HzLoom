"""Blender 5.x EEVEE + FFmpeg NVENC FullRenderRunner implementation and verifier factory."""

from __future__ import annotations

import shutil
import tempfile
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from hzloom.ffmpeg_encoder import encode_frames_nvenc
from hzloom.models import AudioFeatures, PreviewRenderConfig
from hzloom.output_verification import (
    BasicContainerOutputVerifier,
    FfprobeOutputVerifier,
    OutputVerifier,
)
from hzloom.overlay import OverlayAssets, build_overlay_assets
from hzloom.process_control import DEFAULT_STALL_TIMEOUT_SEC, DEFAULT_TERMINATE_GRACE_SEC
from hzloom.render_speedup_policy import LEGACY_EXECUTION_MODE, RenderExecutionMode
from hzloom.renderer import load_template_pack, render_frame_sequence
from hzloom.timeline_mapping import DEFAULT_PNG_COMPRESSION
from hzloom.visual_components import VisualComponents


class FullRenderRunner(Protocol):
    """External boundary for full-track frame rendering and NVENC MP4 encoding."""

    def render_frames(
        self,
        *,
        project_id: str,
        template_id: str,
        components: VisualComponents,
        audio_path: Path,
        audio_features_path: Path,
        cover_path: Path | None,
        background_path: Path | None,
        frames_dir: Path,
        width: int,
        height: int,
        fps: int,
        duration_sec: float,
        resume: bool,
        cancel_event: threading.Event,
        on_progress: Callable[[int, int, int], None],
        custom_scene_blend: Path | None = None,
    ) -> tuple[int, int]: ...

    def encode_mp4(
        self,
        *,
        frames_dir: Path,
        audio_path: Path,
        output_mp4: Path,
        fps: int,
        duration_sec: float,
        cancel_event: threading.Event,
    ) -> None: ...


@dataclass(frozen=True)
class _RunnerExecHooks:
    stall_timeout_sec: float = DEFAULT_STALL_TIMEOUT_SEC
    terminate_grace_sec: float = DEFAULT_TERMINATE_GRACE_SEC
    on_process_started: Callable[[int], Callable[[], None] | None] | None = None
    on_encode_progress: Callable[[int, float], None] | None = None
    png_compression: int = DEFAULT_PNG_COMPRESSION
    execution_mode: RenderExecutionMode = LEGACY_EXECUTION_MODE


class BlenderFullRenderRunner:
    """Real Ubuntu Blender 5.x RTX 4060 EEVEE + FFmpeg NVENC full-track runner."""

    def __init__(self, templates_root: str | Path | None = None) -> None:
        self._tls = threading.local()
        self._templates_root = templates_root

    @contextmanager
    def execution_context(
        self,
        *,
        stall_timeout_sec: float = DEFAULT_STALL_TIMEOUT_SEC,
        terminate_grace_sec: float = DEFAULT_TERMINATE_GRACE_SEC,
        on_process_started: Callable[[int], Callable[[], None] | None] | None = None,
        on_encode_progress: Callable[[int, float], None] | None = None,
        png_compression: int = DEFAULT_PNG_COMPRESSION,
        execution_mode: RenderExecutionMode = LEGACY_EXECUTION_MODE,
    ) -> Iterator[None]:
        prev = getattr(self._tls, "hooks", None)
        self._tls.hooks = _RunnerExecHooks(
            stall_timeout_sec=stall_timeout_sec,
            terminate_grace_sec=terminate_grace_sec,
            on_process_started=on_process_started,
            on_encode_progress=on_encode_progress,
            execution_mode=execution_mode,
            png_compression=png_compression,
        )
        try:
            yield
        finally:
            self._tls.hooks = prev

    def _current_hooks(self) -> _RunnerExecHooks:
        hooks = getattr(self._tls, "hooks", None)
        return hooks if isinstance(hooks, _RunnerExecHooks) else _RunnerExecHooks()

    def _prepare_overlay(
        self,
        *,
        work_dir: Path,
        template_id: str,
        audio_features_path: Path,
        cfg: PreviewRenderConfig,
        components: VisualComponents,
    ) -> tuple[AudioFeatures, OverlayAssets]:
        pack = load_template_pack(template_id, templates_root=self._templates_root)
        features = AudioFeatures.model_validate_json(
            audio_features_path.read_text(encoding="utf-8")
        )
        hud_assets = build_overlay_assets(
            output_dir=work_dir / "hud",
            metadata=features.metadata,
            bpm=features.bpm,
            config=cfg,
            components=components,
            layout=pack.manifest.layout,
            custom_fonts=pack.resolved_fonts,
            custom_vectors=pack.resolved_vectors,
        )
        return features, hud_assets

    def _build_render_config(
        self,
        *,
        template_id: str,
        width: int,
        height: int,
        fps: int,
        duration_sec: float,
        cover_path: Path | None,
        background_path: Path | None,
        png_compression: int = DEFAULT_PNG_COMPRESSION,
    ) -> PreviewRenderConfig:
        return PreviewRenderConfig(
            template_id=template_id,
            width=width,
            height=height,
            fps=fps,
            start_sec=0.0,
            duration_sec=duration_sec,
            png_compression=png_compression,
            cover_path=str(cover_path) if cover_path else None,
            background_path=str(background_path) if background_path else None,
        )

    def _execute_sequence_in_workdir(
        self,
        *,
        work_dir: Path,
        template_id: str,
        components: VisualComponents,
        audio_features_path: Path,
        cfg: PreviewRenderConfig,
        frames_dir: Path,
        resume: bool,
        cancel_event: threading.Event,
        on_progress: Callable[[int, int, int], None],
        custom_scene_blend: Path | None,
    ) -> tuple[int, int]:
        hooks = self._current_hooks()
        counts = [0, 0]

        def _capture(completed: int, total: int, skipped: int) -> None:
            counts[0], counts[1] = completed, skipped
            on_progress(completed, total, skipped)

        features, hud_assets = self._prepare_overlay(
            work_dir=work_dir,
            template_id=template_id,
            audio_features_path=audio_features_path,
            cfg=cfg,
            components=components,
        )
        frames, _ = render_frame_sequence(
            features=features,
            audio_features_json=audio_features_path,
            hud_assets=hud_assets,
            frames_dir=frames_dir,
            config=cfg,
            components=components,
            custom_scene_blend=custom_scene_blend,
            resume=resume,
            cancel_event=cancel_event,
            on_progress=_capture,
            execution_mode=hooks.execution_mode,
            stall_timeout_sec=hooks.stall_timeout_sec,
            terminate_grace_sec=hooks.terminate_grace_sec,
            on_process_started=hooks.on_process_started,
            templates_root=self._templates_root,
        )
        total = len(frames)
        if counts[0] < total:
            counts[0] = total
            on_progress(total, total, counts[1])
        return counts[0], counts[1]

    def render_frames(
        self,
        *,
        project_id: str,
        template_id: str,
        components: VisualComponents,
        audio_path: Path,
        audio_features_path: Path,
        cover_path: Path | None,
        background_path: Path | None,
        frames_dir: Path,
        width: int,
        height: int,
        fps: int,
        duration_sec: float,
        resume: bool,
        cancel_event: threading.Event,
        on_progress: Callable[[int, int, int], None],
        custom_scene_blend: Path | None = None,
        png_compression: int | None = None,
    ) -> tuple[int, int]:
        del project_id, audio_path
        effective_compression = (
            self._current_hooks().png_compression if png_compression is None else png_compression
        )
        cfg = self._build_render_config(
            template_id=template_id,
            width=width,
            height=height,
            fps=fps,
            duration_sec=duration_sec,
            cover_path=cover_path,
            background_path=background_path,
            png_compression=effective_compression,
        )
        frames_dir.mkdir(parents=True, exist_ok=True)
        work_dir = Path(tempfile.mkdtemp(prefix="hzloom_full_hud_", dir=str(frames_dir.parent)))
        try:
            return self._execute_sequence_in_workdir(
                work_dir=work_dir,
                template_id=template_id,
                components=components,
                audio_features_path=audio_features_path,
                cfg=cfg,
                frames_dir=frames_dir,
                resume=resume,
                cancel_event=cancel_event,
                on_progress=on_progress,
                custom_scene_blend=custom_scene_blend,
            )
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

    def encode_mp4(
        self,
        *,
        frames_dir: Path,
        audio_path: Path,
        output_mp4: Path,
        fps: int,
        duration_sec: float,
        cancel_event: threading.Event,
    ) -> None:
        if cancel_event.is_set():
            raise InterruptedError("Render cancelled before encoding")
        hooks = self._current_hooks()
        encode_frames_nvenc(
            frames_dir=frames_dir,
            audio_path=audio_path,
            output_mp4=output_mp4,
            fps=fps,
            start_sec=0.0,
            duration_sec=duration_sec,
            cancel_event=cancel_event,
            stall_timeout_sec=hooks.stall_timeout_sec,
            terminate_grace_sec=hooks.terminate_grace_sec,
            on_progress=hooks.on_encode_progress,
            on_process_started=hooks.on_process_started,
        )


def resolve_output_verifier(
    runner: FullRenderRunner,
    explicit: OutputVerifier | None,
    *,
    stall_timeout_sec: float,
    terminate_grace_sec: float,
) -> OutputVerifier:
    """Choose explicit verifier, real FfprobeOutputVerifier for Blender, or basic stub verifier."""
    if explicit is not None:
        return explicit
    if isinstance(runner, BlenderFullRenderRunner):
        return FfprobeOutputVerifier(
            stall_timeout_sec=stall_timeout_sec,
            terminate_grace_sec=terminate_grace_sec,
        )
    return BasicContainerOutputVerifier()
