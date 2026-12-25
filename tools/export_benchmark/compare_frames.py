"""Compare output pixels for the same frame indices in two benchmark directories."""

import argparse
import json
from pathlib import Path

import numpy as np
from PIL import Image


def compare(left: Path, right: Path, indices: list[int]) -> list[dict[str, float | int]]:
    comparisons: list[dict[str, float | int]] = []
    for index in indices:
        name = f"frame_{index:05d}.png"
        with Image.open(left / name) as image, Image.open(right / name) as other:
            if image.size != other.size:
                raise ValueError(f"{name}: frame dimensions differ")
            pixels = np.asarray(image.convert("RGB"), dtype=np.int16)
            samples = np.asarray(other.convert("RGB"), dtype=np.int16)
            difference = np.abs(pixels - samples)
        comparisons.append(
            {
                "frame": index,
                "mean_channel_delta_255": float(difference.mean()),
                "p99_channel_delta_255": int(np.quantile(difference, 0.99)),
                "changed_pixel_fraction": float(np.any(difference, axis=2).mean()),
            }
        )
    return comparisons


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("left", type=Path)
    parser.add_argument("right", type=Path)
    parser.add_argument("indices", type=int, nargs="+")
    args = parser.parse_args()
    print(json.dumps(compare(args.left, args.right, args.indices), indent=2))


if __name__ == "__main__":
    main()
