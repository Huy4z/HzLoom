"""Exercise the quality gate against Git's index instead of the working copy."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, capture_output=True, check=True)


def prepare(root: Path) -> Path:
    tools = root / "tools" / "development"
    tools.mkdir(parents=True)
    for name in ("quality.py", "python_budget.py"):
        shutil.copy(ROOT / "tools" / "development" / name, tools / name)
    (tools / "python-budget.json").write_text("{}\n")
    (root / "src").mkdir()
    git(root, "init", "-q")
    git(root, "add", ".")
    git(
        root,
        "-c",
        "user.name=Gate test",
        "-c",
        "user.email=gate@example.invalid",
        "commit",
        "-qm",
        "Freeze trusted gate files",
    )
    return root / "src" / "scene.py"


def check_index(root: Path) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "PATH": str(Path(sys.executable).parent) + os.pathsep + os.environ.get("PATH", ""),
        "HZLOOM_CHECK_BASE": "HEAD",
    }
    env.pop("HZLOOM_CHECK_TREE", None)
    env.pop("HZLOOM_CHECK_ROOT", None)
    return subprocess.run(
        [sys.executable, "tools/development/quality.py", "--staged"],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
    )


def test_staged_check_rejects_the_index_even_if_the_working_file_is_fixed(
    tmp_path: Path,
) -> None:
    path = prepare(tmp_path)
    path.write_text("# line\n" * 601)
    git(tmp_path, "add", "src/scene.py")
    path.write_text("staged = True\n")
    failed = check_index(tmp_path)
    assert failed.returncode != 0 and "actual 601, ceiling 600" in failed.stdout
    git(tmp_path, "add", "src/scene.py")
    path.write_text("# line\n" * 601)
    passed = check_index(tmp_path)
    assert passed.returncode == 0, (passed.stdout, passed.stderr)


def test_pre_commit_protects_main_and_preserves_staged_checks(tmp_path: Path) -> None:
    path = prepare(tmp_path)
    git(tmp_path, "branch", "-M", "main")
    git(tmp_path, "config", "core.hooksPath", str(ROOT / ".githooks"))
    git(tmp_path, "config", "user.name", "Gate test")
    git(tmp_path, "config", "user.email", "gate@example.invalid")

    def commit() -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "commit", "-qm", "Check branch guard"],
            cwd=tmp_path,
            env={
                **os.environ,
                "HZLOOM_CHECK_BASE": "HEAD",
                "PATH": str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"],
                "UV_CACHE_DIR": str(tmp_path / ".uv-cache"),
            },
            capture_output=True,
            text=True,
        )

    path.write_text("valid = True\n")
    git(tmp_path, "add", "src/scene.py")
    blocked = commit()
    assert blocked.returncode != 0
    assert "main" in blocked.stderr and "git switch -c" in blocked.stderr

    git(tmp_path, "switch", "-c", "feat/main")
    path.write_text("# line\n" * 601)
    git(tmp_path, "add", "src/scene.py")
    path.write_text("valid = True\n")
    invalid = commit()
    assert invalid.returncode != 0 and "actual 601, ceiling 600" in invalid.stderr, invalid.stderr

    git(tmp_path, "add", "src/scene.py")
    accepted = commit()
    assert accepted.returncode == 0, accepted.stderr
