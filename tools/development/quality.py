"""Check changed source and protect the recorded Python ceilings."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import tarfile
from pathlib import Path
from tempfile import TemporaryDirectory

from python_budget import Finding, inspect_source, is_python, regressions

ROOT = Path(os.environ.get("HZLOOM_CHECK_ROOT", str(Path(__file__).resolve().parents[2])))
BUDGET = "tools/development/python-budget.json"
WEB_SUFFIXES = {".ts", ".tsx", ".js", ".jsx", ".css", ".html", ".json"}


def git(*args: str, check: bool = True) -> str:
    result = subprocess.run(["git", *args], cwd=ROOT, text=True, capture_output=True, check=check)
    return result.stdout if result.returncode == 0 else ""


def paths(output: str) -> set[str]:
    return set(output.split("\0")) - {""}


def trusted_ref() -> str:
    requested = os.environ.get("HZLOOM_CHECK_BASE")
    if requested:
        return git("merge-base", "HEAD", requested).strip()
    base = git("merge-base", "HEAD", "origin/main", check=False).strip()
    if not base:
        raise ValueError("no trusted base; set HZLOOM_CHECK_BASE to the verified target commit")
    return base


def all_findings(root: Path, names: set[str]) -> list[Finding]:
    return [
        item
        for name in sorted(names)
        if is_python(name) and (root / name).is_file() and not (root / name).is_symlink()
        for item in inspect_source(name, (root / name).read_text(encoding="utf-8"))
    ]


def measured_limits(ref: str) -> dict[str, int]:
    limits: dict[str, int] = {}
    for name in paths(git("ls-tree", "-rz", "--name-only", ref)):
        if is_python(name):
            for finding in inspect_source(name, git("show", f"{ref}:{name}")):
                limits[finding.key] = max(limits.get(finding.key, 0), finding.actual)
    return limits


def check_budget(root: Path, names: set[str], base: str) -> bool:
    configured: dict[str, int] = json.loads((root / BUDGET).read_text())
    recorded = git("show", f"{base}:{BUDGET}", check=False)
    trusted: dict[str, int] = json.loads(recorded) if recorded else measured_limits(base)
    raised = [key for key, value in configured.items() if value > trusted.get(key, 0)]
    for key in raised:
        print(f"{BUDGET}: cannot increase or add an allowance: {key}", flush=True)

    # Compare the old code too. A file that shrank cannot grow back to its original ceiling.
    old = measured_limits(base) if recorded else trusted
    ceilings = {
        key: min(value, trusted[key], old[key])
        for key, value in configured.items()
        if key in trusted and key in old
    }
    failed = regressions(all_findings(root, names), ceilings)
    for finding, ceiling in failed:
        subject = f" ({finding.name})" if finding.name else ""
        print(
            f"{finding.path}:{finding.line}: {finding.rule}{subject}: "
            f"actual {finding.actual}, ceiling {ceiling}",
            flush=True,
        )
    return not raised and not failed


def is_web(path: str) -> bool:
    return path.startswith("web/") and (
        Path(path).suffix in WEB_SUFFIXES and path != "web/package-lock.json"
    )


def check_format(root: Path, names: set[str], write: bool) -> bool:
    python = sorted(p for p in names if is_python(p) and (root / p).is_file())
    web = sorted(p for p in names if is_web(p) and (root / p).is_file())
    okay = True
    for name in python:
        lines = len((root / name).read_text().splitlines())
        if 400 <= lines <= 600:
            print(f"{name}: warning: {lines} lines; split by responsibility before 600.")
    if python:
        flags = [] if write else ["--check"]
        okay &= subprocess.run(["ruff", "format", *flags, *python], cwd=root).returncode == 0
    if web:
        prettier = ROOT / "web/node_modules/.bin/prettier"
        if not prettier.is_file():
            print("Web format check requires the locked dependencies; run make setup.")
            return False
        flag = "--write" if write else "--check"
        okay &= subprocess.run([str(prettier), flag, *web], cwd=root).returncode == 0
    return okay


def check_source(root: Path, names: set[str], changed: set[str], base: str, write: bool) -> bool:
    if write:
        return check_format(root, changed, write=True)
    filenames = sorted(p for p in changed if is_python(p) and (root / p).is_file())
    lint = not filenames or subprocess.run(["ruff", "check", *filenames], cwd=root).returncode == 0
    formatted = check_format(root, changed, write=False)
    return check_budget(root, names, base) and lint and formatted


def staged_check(base: str) -> bool:
    tree = os.environ.get("HZLOOM_CHECK_TREE") or git("write-tree").strip()
    names = paths(git("ls-tree", "-rz", "--name-only", tree))
    changed = paths(git("diff", "--name-only", "--diff-filter=ACMR", "-z", "HEAD", tree))
    if not changed:
        return True
    with TemporaryDirectory(prefix="hzloom-staged-") as directory:
        root = Path(directory)
        archive = root / "staged.tar"
        with archive.open("wb") as output:
            subprocess.run(["git", "archive", tree], cwd=ROOT, stdout=output, check=True)
        with tarfile.open(archive) as bundle:
            bundle.extractall(root, filter="data")
        return check_source(root, names, changed, base, False)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--staged", action="store_true")
    mode.add_argument("--write", action="store_true")
    args = parser.parse_args()
    base = trusted_ref()
    if args.staged:
        return int(not staged_check(base))
    tracked = paths(git("ls-files", "-z"))
    untracked = paths(git("ls-files", "-z", "--others", "--exclude-standard"))
    changed = paths(git("diff", "--name-only", "--diff-filter=ACMR", "-z", base)) | untracked
    return int(not check_source(ROOT, tracked | untracked, changed, base, args.write))


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, SyntaxError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"quality check: {exc}; fix the error and re-run make lint") from None
