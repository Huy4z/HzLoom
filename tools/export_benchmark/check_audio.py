"""Check that three regions of the MP4 keep the benchmark source audio timing."""

import argparse
import json
import subprocess
from pathlib import Path

import numpy as np
from numpy.typing import NDArray
from scipy.signal import correlate

SAMPLE_RATE = 8_000


def decode_audio(path: Path) -> NDArray[np.float32]:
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
            str(SAMPLE_RATE),
            "-f",
            "f32le",
            "-",
        ]
    )
    return np.frombuffer(raw, dtype="<f4")


def compare_audio(
    source: NDArray[np.float32], output: NDArray[np.float32], positions: list[float]
) -> list[dict[str, float]]:
    results: list[dict[str, float]] = []
    quarter_second = SAMPLE_RATE // 4
    max_offset = round(0.12 * SAMPLE_RATE)
    for seconds in positions:
        center = round(seconds * SAMPLE_RATE)
        start, end = center - quarter_second, center + quarter_second
        if start < max_offset or end > len(source) or end + max_offset > len(output):
            raise ValueError(f"Not enough audio around {seconds}s")
        clip = source[start:end]
        window = output[start - max_offset : end + max_offset]
        best = int(np.argmax(correlate(window, clip, mode="valid")))
        match = window[best : best + len(clip)]
        norm = float(np.linalg.norm(clip) * np.linalg.norm(match))
        if not norm:
            raise ValueError(f"Silence at {seconds}s cannot be aligned")
        offset = (best - max_offset) * 1000 / SAMPLE_RATE
        similarity = float(np.dot(clip, match)) / norm
        results.append({"time_sec": seconds, "audio_offset_ms": offset, "similarity": similarity})
        if abs(offset) > 1000 / 60 or similarity <= 0.9:
            raise ValueError(f"Audio alignment failed: {results[-1]}")
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("video", type=Path)
    parser.add_argument("--positions", type=float, nargs="+", default=[2, 10, 18])
    args = parser.parse_args()
    result = compare_audio(decode_audio(args.source), decode_audio(args.video), args.positions)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
