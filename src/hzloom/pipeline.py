"""End-to-end TruePreview pipeline: Audio -> 2D Overlay -> Blender 5.x GPU -> FFmpeg NVENC."""

from __future__ import annotations

import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from hzloom.audio import analyze_audio
from hzloom.ffmpeg_encoder import (
    encode_frames_nvenc,
    validate_mp4_spec,
    verify_mp4_decoded_frames,
)
from hzloom.models import PreviewRenderConfig, TruePreviewResult
from hzloom.overlay import build_overlay_assets
from hzloom.renderer import (
    load_template_pack,
    render_frame_sequence,
    render_single_frame,
)
from hzloom.visual_components import VisualComponents, resolve_visual_components


def run_preview_pipeline(
    *,
    audio_path: str | Path,
    output_dir: str | Path,
    config: PreviewRenderConfig | None = None,
    components: VisualComponents | Mapping[str, Any] | None = None,
    rebuild_template: bool = False,
    blender_path: str | None = None,
    templates_root: str | Path | None = None,
) -> TruePreviewResult:
    """Run the full local audio -> Blender 5.x GPU -> FFmpeg NVENC TruePreview pipeline."""
    cfg = (config or PreviewRenderConfig()).model_copy(deep=True)
    audio_file = Path(audio_path)
    out_root = Path(output_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    timings: dict[str, float] = {}

    pack = load_template_pack(cfg.template_id, templates_root=templates_root)
    resolved_components = resolve_visual_components(
        pack.manifest, overrides=components, preview_config=cfg
    )

    # 1. Fast frame-aligned FFT audio analysis & climax detection
    t0 = time.perf_counter()
    features = analyze_audio(
        audio_file,
        fps=cfg.fps,
        bands_count=64,
        climax_duration_sec=cfg.duration_sec,
        cover_path=cfg.cover_path,
    )
    feat_json = out_root / "audio_features.json"
    feat_json.write_text(features.model_dump_json(), encoding="utf-8")
    timings["audio_analysis"] = round(time.perf_counter() - t0, 3)

    start_sec = cfg.start_sec if cfg.start_sec is not None else features.climax.start_sec
    if start_sec >= features.metadata.duration_sec:
        raise ValueError(
            f"Preview start_sec ({start_sec:.2f}s) must be less than track duration "
            f"({features.metadata.duration_sec:.2f}s)"
        )
    remaining_sec = features.metadata.duration_sec - start_sec
    effective_dur = min(cfg.duration_sec, remaining_sec)
    if effective_dur < 0.2:
        raise ValueError(
            f"Remaining audio after start_sec ({remaining_sec:.2f}s) is too short to preview"
        )
    cfg.start_sec = round(start_sec, 3)
    cfg.duration_sec = round(effective_dur, 3)

    # 2. 2x-supersampled transparent 2D overlay layers & cover/backdrop assets
    t1 = time.perf_counter()
    overlay_assets = build_overlay_assets(
        output_dir=out_root / "hud",
        metadata=features.metadata,
        bpm=features.bpm,
        config=cfg,
        components=resolved_components,
        layout=pack.manifest.layout,
        custom_fonts=pack.resolved_fonts,
        custom_vectors=pack.resolved_vectors,
    )
    timings["hud_generation"] = round(time.perf_counter() - t1, 3)

    # 3. Single-frame quick preview at peak transient inside preview window + save scene.blend
    t2 = time.perf_counter()
    sf = max(0, min(features.num_frames - 1, int(round(start_sec * features.fps))))
    ef = max(sf + 1, min(features.num_frames, sf + int(round(effective_dur * features.fps))))
    best_rel = max(
        range(ef - sf),
        key=lambda i: features.onset_strength[sf + i] + 0.6 * features.sub_bass[sf + i],
    )
    peak_time = (sf + best_rel) / float(features.fps)

    scene_blend = out_root / "scene.blend"
    preview_png = out_root / "preview_frame.png"
    render_single_frame(
        features=features,
        audio_features_json=feat_json,
        hud_assets=overlay_assets,
        output_png=preview_png,
        config=cfg,
        components=resolved_components,
        frame_time_sec=peak_time,
        save_scene_blend=scene_blend,
        rebuild_template=rebuild_template,
        blender_path=blender_path,
        templates_root=templates_root,
    )
    timings["single_frame_render"] = round(time.perf_counter() - t2, 3)

    # 4. Full clip PNG frame sequence on NVIDIA RTX 4060 via Blender 5.x EEVEE
    t3 = time.perf_counter()
    frames_dir = out_root / "frames"
    _, gpu_clip = render_frame_sequence(
        features=features,
        audio_features_json=feat_json,
        hud_assets=overlay_assets,
        frames_dir=frames_dir,
        config=cfg,
        components=resolved_components,
        save_scene_blend=None,
        rebuild_template=False,
        blender_path=blender_path,
        templates_root=templates_root,
    )
    timings["clip_frames_render"] = round(time.perf_counter() - t3, 3)

    # 5. FFmpeg NVENC H.264 + BT.709 VUI + synced AAC source audio clip
    t4 = time.perf_counter()
    preview_mp4 = out_root / "preview.mp4"
    media_probe = encode_frames_nvenc(
        frames_dir=frames_dir,
        audio_path=audio_file,
        output_mp4=preview_mp4,
        fps=cfg.fps,
        start_sec=start_sec,
        duration_sec=effective_dur,
    )
    validate_mp4_spec(
        media_probe,
        expected_width=cfg.width,
        expected_height=cfg.height,
        expected_fps=cfg.fps,
        expected_duration_sec=effective_dur,
    )
    verify_mp4_decoded_frames(
        preview_mp4,
        expected_size=(cfg.width, cfg.height),
        duration_sec=effective_dur,
    )
    timings["nvenc_encode_and_verify"] = round(time.perf_counter() - t4, 3)
    timings["total"] = round(sum(timings.values()), 3)

    result = TruePreviewResult(
        output_dir=str(out_root.resolve()),
        audio_features_json=str(feat_json.resolve()),
        scene_blend=str(scene_blend.resolve()),
        preview_frame_png=str(preview_png.resolve()),
        preview_mp4=str(preview_mp4.resolve()),
        gpu=gpu_clip,
        media=media_probe,
        climax_start_sec=round(start_sec, 3),
        climax_end_sec=round(start_sec + effective_dur, 3),
        bpm=features.bpm,
        timings_sec=timings,
    )
    (out_root / "report.json").write_text(result.model_dump_json(indent=2), encoding="utf-8")
    return result
