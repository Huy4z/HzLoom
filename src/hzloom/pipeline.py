"""End-to-end Milestone 1 preview pipeline: Audio -> HUD -> Blender 5.x GPU -> FFmpeg NVENC."""

from __future__ import annotations

import subprocess
import tempfile
import time
from pathlib import Path

from pydantic import BaseModel

from hzloom.audio import analyze_audio
from hzloom.ffmpeg_encoder import encode_frames_nvenc, validate_mp4_spec
from hzloom.hud import build_cyber_hud_assets
from hzloom.models import GpuProbeResult, MediaProbeResult, PreviewRenderConfig
from hzloom.renderer import render_frame_sequence, render_single_frame, verify_frame_not_blank


class PrototypeRunResult(BaseModel):
    """Structured output manifest for a complete HzLoom preview render run."""

    output_dir: str
    audio_features_json: str
    scene_blend: str
    preview_frame_png: str
    preview_mp4: str
    gpu: GpuProbeResult
    media: MediaProbeResult
    climax_start_sec: float
    climax_end_sec: float
    bpm: float
    timings_sec: dict[str, float]


def verify_mp4_decoded_frame(mp4_path: Path, expected_size: tuple[int, int]) -> dict[str, float]:
    """Extract a frame from the encoded MP4 via ffmpeg and verify it is not black or corrupt."""
    with tempfile.TemporaryDirectory(prefix="hzloom_mp4_check_") as tmpdir:
        check_png = Path(tmpdir) / "decoded.png"
        cmd = [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-ss",
            "0.4",
            "-i",
            str(mp4_path),
            "-frames:v",
            "1",
            str(check_png),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0 or not check_png.is_file():
            raise RuntimeError(
                f"Failed to decode check frame from {mp4_path}: {proc.stderr or proc.stdout}"
            )
        return verify_frame_not_blank(check_png, expected_size)


def run_preview_pipeline(
    *,
    audio_path: str | Path,
    output_dir: str | Path,
    config: PreviewRenderConfig | None = None,
    skip_existing_frames: bool = False,
    rebuild_template: bool = False,
    blender_path: str | None = None,
) -> PrototypeRunResult:
    """Run the full local audio -> Blender 5.x GPU -> FFmpeg NVENC preview pipeline."""
    cfg = (config or PreviewRenderConfig()).model_copy(deep=True)
    audio_file = Path(audio_path)
    out_root = Path(output_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    timings: dict[str, float] = {}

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
    effective_dur = min(cfg.duration_sec, max(0.25, features.metadata.duration_sec - start_sec))
    cfg.start_sec = round(start_sec, 3)
    cfg.duration_sec = round(effective_dur, 3)

    # 2. 2x-supersampled transparent 2D Cyber HUD layers & cover/backdrop assets
    t1 = time.perf_counter()
    hud_assets = build_cyber_hud_assets(
        output_dir=out_root / "hud",
        metadata=features.metadata,
        bpm=features.bpm,
        config=cfg,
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
    _, gpu_single = render_single_frame(
        features=features,
        audio_features_json=feat_json,
        hud_assets=hud_assets,
        output_png=preview_png,
        config=cfg,
        frame_time_sec=peak_time,
        save_scene_blend=scene_blend,
        rebuild_template=rebuild_template,
        blender_path=blender_path,
    )
    timings["single_frame_render"] = round(time.perf_counter() - t2, 3)

    # 4. Full clip PNG frame sequence on NVIDIA RTX 4060 via Blender 5.x EEVEE
    t3 = time.perf_counter()
    frames_dir = out_root / "frames"
    _, gpu_clip = render_frame_sequence(
        features=features,
        audio_features_json=feat_json,
        hud_assets=hud_assets,
        frames_dir=frames_dir,
        config=cfg,
        save_scene_blend=None,
        skip_existing=skip_existing_frames,
        rebuild_template=False,
        blender_path=blender_path,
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
    verify_mp4_decoded_frame(preview_mp4, (cfg.width, cfg.height))
    timings["nvenc_encode_and_verify"] = round(time.perf_counter() - t4, 3)
    timings["total"] = round(sum(timings.values()), 3)

    result = PrototypeRunResult(
        output_dir=str(out_root.resolve()),
        audio_features_json=str(feat_json.resolve()),
        scene_blend=str(scene_blend.resolve()),
        preview_frame_png=str(preview_png.resolve()),
        preview_mp4=str(preview_mp4.resolve()),
        gpu=gpu_clip or gpu_single,
        media=media_probe,
        climax_start_sec=round(start_sec, 3),
        climax_end_sec=round(start_sec + effective_dur, 3),
        bpm=features.bpm,
        timings_sec=timings,
    )
    (out_root / "report.json").write_text(result.model_dump_json(indent=2), encoding="utf-8")
    return result
