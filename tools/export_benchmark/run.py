"""Drive HzLoom's real export paths and capture timing outside the product code."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import wave
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from benchmark_versions import verify_versions, versions
from fixture import SOURCE
from instrument import install

from hzloom import ffmpeg_encoder, renderer
from hzloom.ffmpeg_encoder import probe_media, validate_mp4_spec, verify_mp4_decoded_frames
from hzloom.models import GpuProbeResult
from hzloom.project_models import RenderPresetId, RenderState
from hzloom.project_store import FilesystemProjectStore
from hzloom.render_service import FullRenderRequest, RenderService

REPO = Path(__file__).resolve().parents[2]
BENCHMARK_ENV = (
    "HZLOOM_BENCH_TRACE",
    "HZLOOM_BENCH_FRAMES",
    "HZLOOM_BENCH_NO_PNG",
    "HZLOOM_BENCH_VERIFY",
    "HZLOOM_BENCH_PNG_COMPRESSION",
)


def timed_subprocess(
    records: list[dict[str, Any]], command: list[str], **kwargs: Any
) -> subprocess.CompletedProcess[str]:
    start = time.perf_counter_ns()
    result = subprocess.run(command, **kwargs)
    records.append({"command": command, "started_ns": start, "ended_ns": time.perf_counter_ns()})
    return result


def save_capture(root: Path, kwargs: dict[str, Any]) -> None:
    def clone(value: Any) -> Any:
        if isinstance(value, str) and value.startswith(str(work) + "/"):
            return str(assets / Path(value).relative_to(work))
        if isinstance(value, list):
            return [clone(item) for item in value]
        if isinstance(value, dict):
            return {key: clone(item) for key, item in value.items()}
        return value

    payload = dict(kwargs["job_payload"])
    frames = Path(payload["output_dir"])
    (work,) = frames.parent.glob("hzloom_full_hud_*")
    assets = root / "job-assets"
    shutil.copytree(work, assets)
    (root / "job.json").write_text(json.dumps(clone(payload)))


def capture_blender(
    root: Path,
    capture_durations: list[int],
    original: Callable[..., GpuProbeResult],
    *args: Any,
    **kwargs: Any,
) -> GpuProbeResult:
    if not (root / "job.json").exists():
        started = time.perf_counter_ns()
        save_capture(root, kwargs)
        capture_durations.append(time.perf_counter_ns() - started)
    return original(*args, **kwargs)


def capture_stdout(
    path: Path, original: Callable[..., GpuProbeResult], stdout: str, *args: Any, **kwargs: Any
) -> GpuProbeResult:
    path.write_text(stdout)
    return original(stdout, *args, **kwargs)


def run_export(root: Path, run: Path, preset: RenderPresetId, encode_only: Path | None) -> None:
    fixture = root / "fixture"
    project_id = (fixture / "project-id").read_text()
    shutil.copytree(fixture / "projects", run / "projects")
    project = run / "projects" / project_id
    if encode_only:
        (project / "render").mkdir(exist_ok=True)
        shutil.copytree(
            encode_only.resolve(), project / "render" / f"frames_{preset}", copy_function=os.link
        )
    request = FullRenderRequest(preset=preset, resume=False, encode_only=bool(encode_only))
    state, record = time_export(root, run, project_id, request)
    verify_output(run, project, fixture / "signal.wav", state, record)


def time_export(
    root: Path, run: Path, project_id: str, request: FullRenderRequest
) -> tuple[RenderState, dict[str, Any]]:
    store = FilesystemProjectStore(run / "projects")
    service = RenderService(store=store)
    timings: list[dict[str, Any]] = []
    capture_durations: list[int] = []
    encoder = SimpleNamespace(
        run=lambda command, **kwargs: timed_subprocess(timings, command, **kwargs)
    )
    original_run = renderer._run_blender_job
    original_parse = renderer.parse_gpu_probe_stdout
    with (
        patch.object(
            renderer,
            "_run_blender_job",
            lambda *a, **kw: capture_blender(root, capture_durations, original_run, *a, **kw),
        ),
        patch.object(
            renderer,
            "parse_gpu_probe_stdout",
            lambda *a, **kw: capture_stdout(run / "blender.log", original_parse, *a, **kw),
        ),
        patch.object(ffmpeg_encoder, "subprocess", encoder),
    ):
        wall_started = time.time_ns()
        started = time.perf_counter_ns()
        service.start_render(
            project_id,
            request,
        )
        while True:
            state = service.get_render_status(project_id).render_state
            if state.status in {"completed", "failed", "cancelled"}:
                ended = time.perf_counter_ns()
                break
            time.sleep(0.05)
    record = {
        "wall_started_ns": wall_started,
        "started_ns": started,
        "ended_ns": ended,
        "subprocesses": timings,
        "fixture_capture_ns": sum(capture_durations),
    }
    (run / "timings.json").write_text(json.dumps(record, indent=2))
    if state.status != "completed":
        raise RuntimeError(state.error or state.status)
    return state, record


def verify_output(
    run: Path, project: Path, wav: Path, state: RenderState, record: dict[str, Any]
) -> None:
    output = project / f"output/final_{state.preset}.mp4"
    media = probe_media(output)
    size = (state.width, state.height)
    with wave.open(str(wav)) as audio:
        duration = audio.getnframes() / audio.getframerate()
    validate_mp4_spec(
        media,
        expected_width=size[0],
        expected_height=size[1],
        expected_fps=state.fps,
        expected_duration_sec=duration,
    )
    quality = verify_mp4_decoded_frames(output, expected_size=size, duration_sec=duration)
    frames = project / "render" / f"frames_{state.preset}"
    info = {
        **record,
        "quality": quality,
        "media": media.model_dump(mode="json"),
        "frames_dir": str(frames),
        "png_bytes": sum(p.stat().st_size for p in frames.glob("frame_*.png")),
    }
    (run / "export.json").write_text(json.dumps(info, indent=2))
    elapsed = (record["ended_ns"] - record["started_ns"]) / 1e9
    print(f"{run.name}: {elapsed:.2f}s, {state.completed_frames} frames", flush=True)


def diagnostic(root: Path, run: Path, output: Path, limit: int, no_png: bool) -> None:
    payload = json.loads((root / "job.json").read_text())
    total = max(1, round(payload["duration_sec"] * payload["config"]["fps"]))
    if not 1 <= limit <= total:
        raise ValueError(f"Requested {limit} diagnostic frames from a {total}-frame job")
    output.mkdir(exist_ok=True)
    if any(output.iterdir()):
        raise ValueError(f"Diagnostic output must be empty: {output}")
    payload["output_dir"] = str(output.resolve())
    payload["resume"] = False
    os.environ["HZLOOM_BENCH_FRAMES"] = str(limit)
    os.environ["HZLOOM_BENCH_NO_PNG"] = "1" if no_png else "0"
    log = renderer.parse_gpu_probe_stdout
    with patch.object(
        renderer,
        "parse_gpu_probe_stdout",
        lambda *a, **kw: capture_stdout(run / "blender.log", log, *a, **kw),
    ):
        renderer._run_blender_job(
            pack=renderer.load_template_pack("cyber-hud"),
            job_payload=payload,
            job_json_path=run / "job.json",
            timeout_sec=3600,
        )
    print(f"{run.name}: rendered {limit} frames", flush=True)


def setup_benchmark(root: Path, revision_name: str, duration: float, source: Path) -> None:
    root.mkdir(parents=True, exist_ok=False)
    tree = root / "tree"
    tree.mkdir()
    revision = subprocess.check_output(
        ["git", "rev-parse", "--verify", f"{revision_name}^{{commit}}"], cwd=REPO, text=True
    ).strip()
    archive = subprocess.check_output(["git", "archive", revision, "src", "templates"], cwd=REPO)
    subprocess.run(["tar", "-xf", "-", "-C", str(tree)], input=archive, check=True)
    install(tree / "src/hzloom/blender_driver.py")
    subprocess.run(
        [
            sys.executable,
            str(Path(__file__).with_name("fixture.py")),
            str(root / "fixture"),
            str(duration),
            str(source),
        ],
        env={**os.environ, "PYTHONPATH": str(tree / "src")},
        check=True,
    )
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    (root / "source.json").write_text(
        json.dumps(
            {
                "commit": revision,
                "versions": versions(REPO, tree, revision),
                "source": str(source),
                "source_sha256": digest,
            }
        )
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("action", choices=("setup", "export", "diagnostic"))
    parser.add_argument("--source", type=Path, default=SOURCE)
    parser.add_argument("--duration", type=float, default=20)
    parser.add_argument("--preset", default="1080p60")
    parser.add_argument("--name", default="run")
    parser.add_argument("--frames", type=int, default=360)
    parser.add_argument("--diagnostic-output", type=Path)
    parser.add_argument("--encode-only", type=Path)
    parser.add_argument("--no-png", action="store_true")
    parser.add_argument("--verify-render", action="store_true")
    parser.add_argument("--png-compression", type=int, choices=range(101), metavar="0..100")
    parser.add_argument("--revision", default="HEAD", help="Commit to benchmark during setup")
    args = parser.parse_args()
    for name in BENCHMARK_ENV:
        os.environ.pop(name, None)
    root = args.root.resolve()
    if args.action == "setup":
        setup_benchmark(root, args.revision, args.duration, args.source)
        return
    if not Path(renderer.__file__).is_relative_to(root / "tree"):
        raise RuntimeError("Set PYTHONPATH to the benchmark tree's src directory")
    verify_versions(REPO, root)
    if not args.name or Path(args.name).name != args.name or args.name in {".", ".."}:
        parser.error("--name must be a directory name inside the benchmark root")
    run = root / args.name
    if args.action == "diagnostic":
        if args.verify_render and not args.no_png:
            parser.error("--verify-render requires --no-png")
        if args.png_compression is not None and args.no_png:
            parser.error("--png-compression requires PNG output")
        out = args.diagnostic_output or run / "png"
        if out.exists() and (not out.is_dir() or any(out.iterdir())):
            parser.error("--diagnostic-output must be an empty directory")
    run.mkdir()
    os.environ["HZLOOM_BENCH_TRACE"] = str(run / "frames.json")
    if args.action == "export":
        run_export(root, run, args.preset, args.encode_only)
    else:
        if args.verify_render:
            os.environ["HZLOOM_BENCH_VERIFY"] = "1"
        if args.png_compression is not None:
            os.environ["HZLOOM_BENCH_PNG_COMPRESSION"] = str(args.png_compression)
        diagnostic(root, run, args.diagnostic_output or run / "png", args.frames, args.no_png)


if __name__ == "__main__":
    main()
