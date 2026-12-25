"""Summarize full export totals and paired frame timings without assuming additivity."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from statistics import median
from typing import Any, NamedTuple

NANOSECONDS = 1_000_000_000


class FrameTiming(NamedTuple):
    number: int
    started: int
    updated: int
    prepared: int
    rendered: int
    committed: int


def read_frames(trace: Path) -> list[FrameTiming]:
    rows = [FrameTiming(*values) for values in json.loads(trace.read_text())]
    if [row.number for row in rows] != list(range(1, len(rows) + 1)):
        raise ValueError(f"{trace}: missing or reordered frames")
    return rows


def frame_stats(trace: Path, warmup: int) -> dict[str, float | int]:
    rows = read_frames(trace)[warmup:]
    if not rows:
        raise ValueError(f"{trace}: no frames after warmup")
    durations = {
        "update": [row.updated - row.started for row in rows],
        "frame_set": [row.prepared - row.updated for row in rows],
        "blender_call": [row.rendered - row.prepared for row in rows],
        "rename": [row.committed - row.rendered for row in rows],
    }
    stats: dict[str, float | int] = {"frames": len(rows)}
    for name, elapsed in durations.items():
        stats[f"{name}_seconds"] = sum(elapsed) / NANOSECONDS
        stats[f"{name}_median_ms"] = median(elapsed) / 1e6
    frame_periods = sorted(
        end.started - start.started for start, end in zip(rows, rows[1:], strict=False)
    )
    if frame_periods:
        stats["frame_period_p50_ms"] = median(frame_periods) / 1e6
        stats["frame_period_p95_ms"] = frame_periods[math.ceil(len(frame_periods) * 0.95) - 1] / 1e6
    span = (rows[-1].committed - rows[0].started) / NANOSECONDS
    stats["frame_stage_seconds"] = span
    stats["frames_per_second"] = len(rows) / span
    return stats


def export_stats(run: Path) -> dict[str, Any]:
    record = json.loads((run / "export.json").read_text())
    processes = record["subprocesses"]
    encodes = [p for p in processes if Path(p["command"][0]).name == "ffmpeg"]
    if len(encodes) != 1:
        raise ValueError(f"{run}: expected exactly one FFmpeg subprocess")
    encode = encodes[0]
    started, ended = record["started_ns"], record["ended_ns"]
    result = {
        "wall_seconds": (ended - started) / NANOSECONDS,
        "ffmpeg_seconds": (encode["ended_ns"] - encode["started_ns"]) / NANOSECONDS,
        "after_ffmpeg_seconds": (ended - encode["ended_ns"]) / NANOSECONDS,
        "png_bytes": record["png_bytes"],
        "fixture_capture_seconds": (
            record["fixture_capture_ns"] / NANOSECONDS if "fixture_capture_ns" in record else None
        ),
        "media": record["media"],
        "quality": record["quality"],
    }
    trace = run / "frames.json"
    if trace.exists():
        rows = read_frames(trace)
        result.update(
            {
                "before_first_frame_seconds": (rows[0].started - started) / NANOSECONDS,
                "frames_to_ffmpeg_seconds": (encode["started_ns"] - rows[-1].committed)
                / NANOSECONDS,
                "all_frames": frame_stats(trace, warmup=0),
            }
        )
        if len(rows) > 60:
            result["steady_frames"] = frame_stats(trace, warmup=60)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    summary = {}
    for run in sorted(args.root.iterdir()):
        if (run / "export.json").is_file():
            summary[run.name] = export_stats(run)
        elif (run / "frames.json").is_file():
            trace = run / "frames.json"
            if len(read_frames(trace)) > 60:
                summary[run.name] = frame_stats(trace, warmup=60)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
