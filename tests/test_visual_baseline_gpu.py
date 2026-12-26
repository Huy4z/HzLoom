"""Real RTX 4060 GPU visual parity tests comparing HEAD against frozen 329f6f3 baseline."""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import sys
import tarfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf
from PIL import Image, ImageDraw

from hzloom.audio import analyze_audio
from hzloom.models import AudioFeatures, PreviewRenderConfig
from hzloom.overlay import build_overlay_assets
from hzloom.renderer import load_template_pack, render_single_frame
from hzloom.visual_components import VisualComponents, resolve_visual_components
from hzloom.visual_diff import (
    FrameComparisonReport,
    compare_frame_pngs,
    regions_for_visual_components,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
LEGACY_MANUAL_DIR = Path(__file__).parent / "fixtures" / "legacy" / "cases" / "legacy-manual-scene"
BASELINE_COMMIT = "329f6f3"


@dataclass(frozen=True)
class ParityCase:
    name: str
    template_id: str
    title: str
    artist: str
    cover_path: Path | None
    background_path: Path | None
    overrides: dict[str, Any] | None
    frame_time_sec: float = 1.02


def _write_deterministic_assets(root: Path) -> tuple[Path, Path, Path]:
    wav_path = root / "parity_signal.wav"
    sr, dur = 44100, 2.5
    t = np.arange(int(sr * dur), dtype=np.float64) / sr
    kick = 0.78 * np.exp(-(t % 0.5) * 16.0) * np.sin(2.0 * math.pi * 58.0 * t)
    lead = 0.28 * np.sin(2.0 * math.pi * 660.0 * t) + 0.18 * np.sin(2.0 * math.pi * 3800.0 * t)
    sig = np.clip(kick + lead, -0.95, 0.95).astype(np.float32)
    sf.write(str(wav_path), np.stack([sig, sig], axis=-1), sr, subtype="PCM_16")

    cover_path = root / "fixed_cover.png"
    cov = Image.new("RGB", (512, 512), (24, 34, 68))
    cdraw = ImageDraw.Draw(cov)
    cdraw.rectangle([40, 40, 472, 472], outline=(240, 120, 80), width=14)
    cdraw.ellipse([128, 128, 384, 384], fill=(56, 180, 230))
    cov.save(cover_path, format="PNG")

    bg_path = root / "fixed_artwork.png"
    bg = Image.new("RGB", (640, 360), (14, 24, 52))
    bdraw = ImageDraw.Draw(bg)
    for x in range(0, 640, 40):
        bdraw.line([(x, 0), (x, 360)], fill=(36, 68, 118), width=3)
    bdraw.ellipse([220, 80, 420, 280], fill=(70, 130, 210))
    bg.save(bg_path, format="PNG")
    return wav_path, cover_path, bg_path


def _extract_baseline_tree(dest: Path) -> Path:
    archive = dest / "baseline.tar"
    dest.mkdir(parents=True, exist_ok=True)
    with archive.open("wb") as fh:
        subprocess.run(
            ["git", "archive", BASELINE_COMMIT, "src/hzloom", "templates"],
            cwd=REPO_ROOT,
            stdout=fh,
            check=True,
        )
    out = dest / "tree"
    out.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive) as tar:
        tar.extractall(out, filter="data")
    return out


_BASELINE_RUNNER_CODE = r"""
import json, sys
from pathlib import Path
from hzloom.models import AudioFeatures, PreviewRenderConfig
from hzloom.overlay import build_overlay_assets
from hzloom.renderer import load_template_pack, render_single_frame
from hzloom.visual_components import resolve_visual_components

spec = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
features = AudioFeatures.model_validate_json(
    Path(spec["features_json"]).read_text(encoding="utf-8")
)
cfg = PreviewRenderConfig(
    template_id=spec["template_id"],
    width=640,
    height=360,
    fps=30,
    start_sec=0.0,
    duration_sec=2.0,
    eevee_samples=4,
    cover_path=spec["cover_path"],
    background_path=spec["background_path"],
)
tpl_root = Path(spec["templates_root"])
pack = load_template_pack(spec["template_id"], templates_root=tpl_root)
vc = resolve_visual_components(pack.manifest, overrides=spec["overrides"], preview_config=cfg)
out_dir = Path(spec["out_dir"])
assets = build_overlay_assets(
    output_dir=out_dir / "hud",
    metadata=features.metadata,
    bpm=features.bpm,
    config=cfg,
    components=vc,
    layout=pack.manifest.layout,
    custom_fonts=pack.resolved_fonts,
    custom_vectors=pack.resolved_vectors,
)
custom_blend = Path(spec["custom_scene_blend"]) if spec.get("custom_scene_blend") else None
render_single_frame(
    features=features,
    audio_features_json=Path(spec["features_json"]),
    hud_assets=assets,
    output_png=Path(spec["out_png"]),
    config=cfg,
    components=vc,
    frame_time_sec=float(spec["frame_time_sec"]),
    custom_scene_blend=custom_blend,
    templates_root=tpl_root,
)
"""


def _render_with_baseline_329f6f3(
    baseline_tree: Path,
    *,
    spec: dict[str, Any],
    spec_path: Path,
) -> Path:
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    env = dict(os.environ)
    env["PYTHONPATH"] = str((baseline_tree / "src").resolve())
    proc = subprocess.run(
        [sys.executable, "-c", _BASELINE_RUNNER_CODE, str(spec_path)],
        cwd=baseline_tree,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"329f6f3 render failed:\n{proc.stderr}\n{proc.stdout}"
    return Path(spec["out_png"])


def _render_head_case(
    case: ParityCase,
    base_features: AudioFeatures,
    out_dir: Path,
) -> tuple[Path, VisualComponents]:
    out_dir.mkdir(parents=True, exist_ok=True)
    meta = base_features.metadata.model_copy(update={"title": case.title, "artist": case.artist})
    features = base_features.model_copy(update={"metadata": meta})
    feat_json = out_dir / "audio_features.json"
    feat_json.write_text(features.model_dump_json(), encoding="utf-8")
    cfg = PreviewRenderConfig(
        template_id=case.template_id,
        width=640,
        height=360,
        fps=30,
        start_sec=0.0,
        duration_sec=2.0,
        eevee_samples=4,
        cover_path=str(case.cover_path) if case.cover_path else None,
        background_path=str(case.background_path) if case.background_path else None,
    )
    pack = load_template_pack(case.template_id)
    vc = resolve_visual_components(pack.manifest, overrides=case.overrides, preview_config=cfg)
    assets = build_overlay_assets(
        output_dir=out_dir / "hud",
        metadata=features.metadata,
        bpm=features.bpm,
        config=cfg,
        components=vc,
        layout=pack.manifest.layout,
        custom_fonts=pack.resolved_fonts,
        custom_vectors=pack.resolved_vectors,
    )
    out_png, gpu = render_single_frame(
        features=features,
        audio_features_json=feat_json,
        hud_assets=assets,
        output_png=out_dir / "head.png",
        config=cfg,
        components=vc,
        frame_time_sec=case.frame_time_sec,
    )
    assert gpu.is_nvidia_discrete is True and gpu.is_software_fallback is False
    return out_png, vc


def _build_parity_cases(cover_path: Path, bg_path: Path) -> list[ParityCase]:
    return [
        ParityCase(
            name="cyber_en_default",
            template_id="cyber-hud",
            title="A Place Of Our Own",
            artist="Peppsen",
            cover_path=cover_path,
            background_path=None,
            overrides=None,
        ),
        ParityCase(
            name="cyber_zh_nocov_custom",
            template_id="cyber-hud",
            title="夜空星河 Night Sky",
            artist="星尘乐团",
            cover_path=None,
            background_path=None,
            overrides={
                "cover": {"shape": "circle", "show_border": True, "glow_enabled": True},
                "spectrum": {"style": "bars", "primary_color": "#22DDAA"},
            },
        ),
        ParityCase(
            name="anime_en_default",
            template_id="anime-ambient",
            title="Mercury Lamp",
            artist="Shiki",
            cover_path=None,
            background_path=bg_path,
            overrides=None,
        ),
        ParityCase(
            name="anime_zh_custom",
            template_id="anime-ambient",
            title="星屑圆舞曲",
            artist="青空乐团",
            cover_path=cover_path,
            background_path=bg_path,
            overrides={
                "cover": {"shape": "square", "show_border": True, "glow_enabled": True},
                "spectrum": {"style": "radial", "primary_color": "#FF9944"},
                "text_overlay": {"show_progress": True},
            },
        ),
    ]


def _run_case_comparison(
    case: ParityCase,
    baseline_tree: Path,
    base_features: AudioFeatures,
    root: Path,
) -> FrameComparisonReport:
    head_dir = root / "head" / case.name
    base_dir = root / "base" / case.name
    head_png, vc = _render_head_case(case, base_features, head_dir)
    base_png = _render_with_baseline_329f6f3(
        baseline_tree,
        spec={
            "template_id": case.template_id,
            "features_json": str((head_dir / "audio_features.json").resolve()),
            "cover_path": str(case.cover_path) if case.cover_path else None,
            "background_path": str(case.background_path) if case.background_path else None,
            "overrides": case.overrides,
            "frame_time_sec": case.frame_time_sec,
            "out_dir": str(base_dir.resolve()),
            "out_png": str((base_dir / "baseline.png").resolve()),
            "templates_root": str((baseline_tree / "templates").resolve()),
        },
        spec_path=root / f"spec_{case.name}.json",
    )
    return compare_frame_pngs(base_png, head_png, regions=regions_for_visual_components(vc))


def _run_manual_scene_comparison(
    baseline_tree: Path,
    root: Path,
) -> FrameComparisonReport:
    manual_copy = root / "legacy-manual-scene"
    shutil.copytree(LEGACY_MANUAL_DIR, manual_copy)
    feat_json = manual_copy / "audio_features.json"
    features = AudioFeatures.model_validate_json(feat_json.read_text(encoding="utf-8"))
    cfg = PreviewRenderConfig(
        template_id="cyber-hud",
        width=640,
        height=360,
        fps=30,
        start_sec=0.0,
        duration_sec=1.0,
        eevee_samples=4,
        cover_path=str(manual_copy / "inputs" / "cover.png"),
    )
    pack = load_template_pack("cyber-hud")
    vc = resolve_visual_components(pack.manifest, preview_config=cfg)
    head_dir, base_dir = root / "head" / "manual_scene", root / "base" / "manual_scene"
    assets = build_overlay_assets(
        output_dir=head_dir / "hud",
        metadata=features.metadata,
        bpm=features.bpm,
        config=cfg,
        components=vc,
        layout=pack.manifest.layout,
    )
    head_png, _ = render_single_frame(
        features=features,
        audio_features_json=feat_json,
        hud_assets=assets,
        output_png=head_dir / "head.png",
        config=cfg,
        components=vc,
        frame_time_sec=0.45,
        custom_scene_blend=manual_copy / "scene.blend",
    )
    base_png = _render_with_baseline_329f6f3(
        baseline_tree,
        spec={
            "template_id": "cyber-hud",
            "features_json": str(feat_json.resolve()),
            "cover_path": str((manual_copy / "inputs" / "cover.png").resolve()),
            "background_path": None,
            "overrides": None,
            "frame_time_sec": 0.45,
            "custom_scene_blend": str((manual_copy / "scene.blend").resolve()),
            "out_dir": str(base_dir.resolve()),
            "out_png": str((base_dir / "baseline.png").resolve()),
            "templates_root": str((baseline_tree / "templates").resolve()),
        },
        spec_path=root / "spec_manual_scene.json",
    )
    return compare_frame_pngs(base_png, head_png, regions=regions_for_visual_components(vc))


@pytest.mark.gpu
def test_legacy_templates_and_manual_scene_match_329f6f3_baseline_on_rtx_4060(
    tmp_path: Path,
) -> None:
    wav_path, cover_path, bg_path = _write_deterministic_assets(tmp_path)
    base_features = analyze_audio(wav_path, fps=30, bands_count=64, climax_duration_sec=1.5)
    baseline_tree = _extract_baseline_tree(tmp_path / "baseline_329f6f3")

    for case in _build_parity_cases(cover_path, bg_path):
        report = _run_case_comparison(case, baseline_tree, base_features, tmp_path)
        print(f"\n[{case.name}]\n{report.format_summary()}")
        assert report.passed, f"Visual parity failed for {case.name}:\n{report.format_summary()}"

    manual_report = _run_manual_scene_comparison(baseline_tree, tmp_path)
    print(f"\n[legacy_manual_scene]\n{manual_report.format_summary()}")
    assert manual_report.passed, f"Manual scene parity failed:\n{manual_report.format_summary()}"
