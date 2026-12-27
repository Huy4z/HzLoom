"""Provenance of isolated benchmark workspaces."""

import hashlib
import json
import subprocess
from pathlib import Path


def versions(repo: Path, tree: Path, render_sha: str) -> dict[str, str]:
    """Bind instrumented sources and each tool group to its last committed change."""

    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()

    folder = "tools/export_benchmark"
    if git("status", "--porcelain", "-uall", "--", f"{folder}/*.py"):
        raise RuntimeError("Commit benchmark tool changes before setup or collection")
    evaluator = [f"{folder}/adoption_gate.py", f"{folder}/adoption_gate_report.py"]
    excluded = [f":(exclude){path}" for path in evaluator]
    collector_sha = git("log", "-1", "--format=%H", "HEAD", "--", f"{folder}/*.py", *excluded)
    evaluator_sha = git("log", "-1", "--format=%H", "HEAD", "--", *evaluator)
    if not collector_sha or not evaluator_sha:
        raise RuntimeError("Missing benchmark tool history")
    digest = hashlib.sha256()
    for path in sorted(tree.rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts:
            digest.update(str(path.relative_to(tree)).encode() + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return dict(
        render_sha=render_sha,
        collector_sha=collector_sha,
        evaluator_sha=evaluator_sha,
        tree_sha256=digest.hexdigest(),
    )


def verify_versions(repo: Path, root: Path) -> dict[str, str]:
    source = json.loads((root / "source.json").read_text())
    current = versions(repo, root / "tree", source["commit"])
    if source.get("versions") != current:
        raise RuntimeError("Benchmark versions missing or changed. Run setup in a fresh root")
    return current
