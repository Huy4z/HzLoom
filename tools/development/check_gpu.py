"""Run the real GPU suite only on a workstation explicitly reserved for it."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path
from xml.etree import ElementTree


def main() -> None:
    if os.environ.get("HZLOOM_GPU_IDLE") != "1":
        raise SystemExit(
            "check-gpu: reserve an idle NVIDIA GPU first, then run "
            "HZLOOM_GPU_IDLE=1 make check-gpu; no GPU probe was started"
        )
    subprocess.run(["hzloom", "gpu-check"], check=True)
    with tempfile.TemporaryDirectory(prefix="hzloom-gpu-check-") as directory:
        report = Path(directory) / "results.xml"
        subprocess.run(
            [sys.executable, "-m", "pytest", "-m", "gpu", "--junitxml", str(report)],
            check=True,
        )
        cases = ElementTree.parse(report).findall(".//testcase")
        if not cases or any(case.find("skipped") is not None for case in cases):
            raise SystemExit("check-gpu: no GPU tests ran or at least one was skipped")


if __name__ == "__main__":
    main()
