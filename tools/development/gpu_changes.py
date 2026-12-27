"""Classify both sides of PR path changes, including renames and deletions."""

import re
import subprocess
import sys

RENDER_PATH = re.compile(
    r"^(templates/|src/hzloom/(?:blender[^/]*|renderer|render_[^/]+|preview_[^/]+|"
    r"escape_hatch_[^/]+|ffmpeg_encoder|overlay(?:_[^/]+)?|hud|visual_components|"
    r"template_[^/]+|audio|pipeline|async_png|gpu_queue|process_control|"
    r"output_verification|scene_source|timeline_mapping)(?:/|\.py$)|"
    r"uv\.lock$|pyproject\.toml$|\.python-version$)"
)


def requires_gpu(base: str, head: str = "HEAD") -> bool:
    def git(*args: str) -> bytes:
        return subprocess.check_output(["git", *args])

    changed = git("diff", "--no-renames", "--name-only", "-z", f"{base}...{head}")
    for raw in changed.split(b"\0"):
        if raw == b".python-version" and not git("ls-tree", base, "--", ".python-version"):
            if git("show", f"{head}:.python-version").strip() == b"3.14.4":
                continue
        if RENDER_PATH.match(raw.decode("utf-8", "surrogateescape")):
            return True
    return False


if __name__ == "__main__":
    print("required=" + str(requires_gpu(sys.argv[1])).lower())
