"""Command-line entry point for HzLoom 2.0 Milestone 1 tools."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from hzloom.blender_env import probe_blender_gpu
from hzloom.models import PreviewRenderConfig
from hzloom.pipeline import run_preview_pipeline


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hzloom",
        description="HzLoom 2.0 — Blender 5.x GPU music visualization pipeline",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_gpu = sub.add_parser("gpu-check", help="Verify Blender 5.x headless NVIDIA GPU rendering")
    p_gpu.add_argument("--blender", default=None, help="Explicit path to blender executable")
    p_gpu.add_argument("--backend", default="opengl", choices=["opengl", "vulkan"])

    p_prev = sub.add_parser("preview", help="Render single-frame PNG and audio-synced preview MP4")
    p_prev.add_argument("audio", help="Path to local audio file (MP3/WAV/FLAC)")
    p_prev.add_argument("--output-dir", default="output/preview", help="Output directory")
    p_prev.add_argument("--width", type=int, default=1920)
    p_prev.add_argument("--height", type=int, default=1080)
    p_prev.add_argument("--fps", type=int, default=60)
    p_prev.add_argument("--duration", type=float, default=5.0)
    p_prev.add_argument("--start", type=float, default=None, help="Override start seconds")
    p_prev.add_argument("--samples", type=int, default=16, help="EEVEE TAA render samples")
    p_prev.add_argument("--cover", default=None, help="Optional cover image path")
    p_prev.add_argument("--background", default=None, help="Optional background image path")
    p_prev.add_argument("--accent", default="#FF2244", help="Accent hex color")
    p_prev.add_argument("--secondary", default="#38E4FF", help="Secondary hex color")
    p_prev.add_argument("--genre", default=None, help="Optional override genre label")
    p_prev.add_argument("--resume", action="store_true", help="Skip already rendered PNG frames")
    p_prev.add_argument("--rebuild-template", action="store_true", help="Rebuild master.blend")
    p_prev.add_argument("--blender", default=None, help="Explicit path to blender executable")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "gpu-check":
        gpu_res = probe_blender_gpu(blender_path=args.blender, gpu_backend=args.backend)
        print(gpu_res.model_dump_json(indent=2))
        return 0

    if args.command == "preview":
        cfg = PreviewRenderConfig(
            width=args.width,
            height=args.height,
            fps=args.fps,
            start_sec=args.start,
            duration_sec=args.duration,
            eevee_samples=args.samples,
            cover_path=args.cover,
            background_path=args.background,
            accent_color=args.accent,
            secondary_color=args.secondary,
            genre_label=args.genre,
        )
        run_res = run_preview_pipeline(
            audio_path=Path(args.audio),
            output_dir=Path(args.output_dir),
            config=cfg,
            skip_existing_frames=args.resume,
            rebuild_template=args.rebuild_template,
            blender_path=args.blender,
        )
        print(run_res.model_dump_json(indent=2))
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
