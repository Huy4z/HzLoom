"""Staged probe executed by clean-venv Python outside the source tree."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


def _verify_import(_args: argparse.Namespace) -> dict[str, Any]:
    import importlib.metadata

    import hzloom

    return {
        "python": sys.executable,
        "hzloom_file": str(Path(hzloom.__file__).resolve()),
        "hzloom_version": getattr(hzloom, "__version__", None),
        "distribution_version": importlib.metadata.version("hzloom"),
        "sys_path": [str(Path(item).resolve()) for item in sys.path if item],
    }


def _visual_diff(args: argparse.Namespace) -> dict[str, Any]:
    from hzloom.project_models import SongProject
    from hzloom.visual_diff import compare_frame_pngs, regions_for_visual_components

    project = SongProject.model_validate_json(Path(args.project_json).read_text(encoding="utf-8"))
    report = compare_frame_pngs(
        args.baseline,
        args.candidate,
        regions=regions_for_visual_components(project.visual_components),
    )
    return {
        "passed": report.passed,
        "baseline_path": str(report.baseline_path),
        "candidate_path": str(report.candidate_path),
        "full_frame": _region_dict(report.full_frame),
        "regions": {name: _region_dict(metric) for name, metric in report.regions.items()},
    }


def _region_dict(metric: Any) -> dict[str, Any]:
    return {
        "name": metric.name,
        "mean_channel_diff": metric.mean_channel_diff,
        "mean_channel_diff_255": metric.mean_channel_diff_255,
        "outlier_pixel_ratio": metric.outlier_pixel_ratio,
        "max_channel_diff": metric.max_channel_diff,
        "max_channel_diff_255": metric.max_channel_diff_255,
        "passed": metric.passed,
    }


def _media_check(args: argparse.Namespace) -> dict[str, Any]:
    from hzloom.ffmpeg_encoder import (
        probe_media,
        validate_mp4_spec,
        verify_mp4_decoded_frames,
    )

    result = probe_media(args.media)
    validate_mp4_spec(
        result,
        expected_width=args.expected_width,
        expected_height=args.expected_height,
        expected_fps=args.expected_fps,
        expected_duration_sec=args.expected_duration,
    )
    decoded = verify_mp4_decoded_frames(
        args.media,
        expected_size=(args.expected_width, args.expected_height),
        duration_sec=args.expected_duration,
    )
    return {"media": result.model_dump(mode="json"), "decoded": decoded, "passed": True}


def _audio_align(args: argparse.Namespace) -> dict[str, Any]:
    import numpy as np
    from scipy.signal import correlate

    source = _decode_audio(Path(args.source), args.sample_rate)
    output = _decode_audio(Path(args.video), args.sample_rate)
    results: list[dict[str, Any]] = []
    half = round(args.window_sec * args.sample_rate / 2)
    max_offset = round(args.max_offset_sec * args.sample_rate)
    for seconds in args.positions:
        center = round(seconds * args.sample_rate)
        clip = source[center - half : center + half]
        window = output[center - half - max_offset : center + half + max_offset]
        numerators = correlate(window, clip, mode="valid")
        window_energy = correlate(window * window, np.ones(len(clip)), mode="valid")
        denominators = float(np.linalg.norm(clip)) * np.sqrt(np.maximum(window_energy, 0.0))
        normalized = np.divide(
            numerators,
            denominators,
            out=np.zeros_like(numerators),
            where=denominators > 1e-12,
        )
        best = int(np.argmax(normalized))
        similarity = float(normalized[best])
        offset_ms = (best - max_offset) * 1000.0 / args.sample_rate
        results.append(
            {
                "time_sec": seconds,
                "audio_offset_ms": round(offset_ms, 3),
                "similarity": round(similarity, 6),
            }
        )
    return {"positions": results}


def _decode_audio(path: Path, sample_rate: int) -> Any:
    import subprocess

    import numpy as np

    raw = subprocess.check_output(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(sample_rate),
            "-f",
            "f32le",
            "-",
        ]
    )
    return np.frombuffer(raw, dtype="<f4")


def _legacy_model_check(args: argparse.Namespace) -> dict[str, Any]:
    from hzloom.project_models import SongProject

    project = SongProject.model_validate_json(Path(args.project_json).read_text(encoding="utf-8"))
    return {
        "project_id": project.project_id,
        "name": project.name,
        "template_id": project.template_id,
        "status": project.status,
        "edit_version": project.edit_version,
        "notes_version": project.notes_version,
        "uses_default_music_icon": project.assets.uses_default_music_icon,
    }


def _image_metrics(args: argparse.Namespace) -> dict[str, Any]:
    import numpy as np
    from PIL import Image

    with Image.open(args.image) as image:
        rgb = np.asarray(image.convert("RGB"), dtype=np.float32)
    height, width, _ = rgb.shape
    red, green, blue = rgb[:, :, 0], rgb[:, :, 1], rgb[:, :, 2]
    green_mask = (green > 140.0) & (green > red + 50.0) & (green > blue + 50.0)
    count = int(np.count_nonzero(green_mask))
    centroid_x = float(np.mean(np.nonzero(green_mask)[1]) / width) if count else None
    centroid_y = float(np.mean(np.nonzero(green_mask)[0]) / height) if count else None
    center = rgb[height // 3 : (2 * height) // 3, width // 3 : (2 * width) // 3]
    center_means = [round(float(np.mean(center[:, :, idx])), 2) for idx in range(3)]
    center_green = bool(
        center_means[1] > 140.0
        and center_means[1] > center_means[0] + 50.0
        and center_means[1] > center_means[2] + 50.0
    )
    return {
        "width": width,
        "height": height,
        "mean_rgb": [round(float(np.mean(rgb[:, :, idx])), 2) for idx in range(3)],
        "std_rgb": round(float(np.std(rgb)), 3),
        "max_rgb": round(float(np.max(rgb)), 2),
        "center_mean_rgb": center_means,
        "green_dominant": count >= 20,
        "center_green_dominant": center_green,
        "green_pixel_count": count,
        "green_pixel_ratio": round(count / float(width * height), 6),
        "green_centroid_x": round(centroid_x, 4) if centroid_x is not None else None,
        "green_centroid_y": round(centroid_y, 4) if centroid_y is not None else None,
        "sha256": __import__("hashlib").sha256(Path(args.image).read_bytes()).hexdigest(),
    }


def _add_output(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    parser.add_argument("--output", required=True, type=Path)
    return parser


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    _add_output(sub.add_parser("verify-import"))
    legacy = _add_output(sub.add_parser("legacy-model-check"))
    legacy.add_argument("--project-json", required=True)
    diff = _add_output(sub.add_parser("visual-diff"))
    diff.add_argument("--project-json", required=True)
    diff.add_argument("--baseline", required=True)
    diff.add_argument("--candidate", required=True)
    media = _add_output(sub.add_parser("media-check"))
    media.add_argument("--media", required=True)
    media.add_argument("--expected-width", required=True, type=int)
    media.add_argument("--expected-height", required=True, type=int)
    media.add_argument("--expected-fps", required=True, type=int)
    media.add_argument("--expected-duration", required=True, type=float)
    align = _add_output(sub.add_parser("audio-align"))
    align.add_argument("--source", required=True)
    align.add_argument("--video", required=True)
    align.add_argument("--positions", required=True, nargs="+", type=float)
    align.add_argument("--window-sec", type=float, default=0.2)
    align.add_argument("--max-offset-sec", type=float, default=0.08)
    align.add_argument("--sample-rate", type=int, default=8000)
    image = _add_output(sub.add_parser("image-metrics"))
    image.add_argument("--image", required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    handlers = {
        "verify-import": _verify_import,
        "legacy-model-check": _legacy_model_check,
        "visual-diff": _visual_diff,
        "media-check": _media_check,
        "audio-align": _audio_align,
        "image-metrics": _image_metrics,
    }
    payload = handlers[args.command](args)
    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    Path(args.output).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
