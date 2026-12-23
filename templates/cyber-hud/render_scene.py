"""Thin compatibility entrypoint delegating Cyber HUD renders to universal blender_driver.py."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path


def main() -> None:
    driver_path = Path(__file__).resolve().parents[2] / "src" / "hzloom" / "blender_driver.py"
    spec = importlib.util.spec_from_file_location("hzloom_blender_driver", driver_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load universal Blender driver at {driver_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    module.main()


if __name__ == "__main__":
    main()
