"""Check the local tools needed for setup and CPU checks."""

import shutil
import subprocess
import sys


def check() -> None:
    required = ("uv", "node", "npm", "ffmpeg", "ffprobe")
    missing = [command for command in required if not shutil.which(command)]
    if missing:
        raise SystemExit("setup: missing " + ", ".join(missing) + "; see README")
    if sys.version_info < (3, 12):  # noqa: UP036 - bootstrap runs on system Python
        raise SystemExit("setup: Python 3.12 or later is required")
    node = subprocess.check_output(["node", "--version"], text=True).strip()
    if int(node.lstrip("v").split(".")[0]) < 20:
        raise SystemExit(f"setup: Node 20 or later is required (found {node})")
    encoders = subprocess.check_output(["ffmpeg", "-hide_banner", "-encoders"], text=True)
    if "libmp3lame" not in encoders:
        raise SystemExit("setup: install an FFmpeg build with libmp3lame for CPU media checks")


if __name__ == "__main__":
    check()
