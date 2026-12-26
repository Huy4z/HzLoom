"""Structured check recording, artifact checksums, and JSON/Markdown report writing."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from tools.release_acceptance.errors import ReleaseAcceptanceError
from tools.release_acceptance.package_builder import sha256_file


class CheckRecorder:
    """Record fail-closed check results for a release gate phase."""

    def __init__(self, phase: str) -> None:
        self.phase = phase
        self.checks: list[dict[str, Any]] = []

    def record(
        self,
        name: str,
        *,
        status: str,
        duration_sec: float = 0.0,
        metrics: dict[str, Any] | None = None,
        artifacts: list[str] | None = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        """Append one structured check result and return it."""
        entry: dict[str, Any] = {
            "name": name,
            "status": status,
            "duration_sec": round(duration_sec, 3),
            "metrics": metrics or {},
            "artifacts": artifacts or [],
            "error": error,
        }
        self.checks.append(entry)
        return entry

    def run(self, name: str, fn: Callable[[], dict[str, Any] | None]) -> dict[str, Any]:
        """Execute one check; record failure and raise ReleaseAcceptanceError when it fails."""
        started = time.monotonic()
        try:
            outcome = fn() or {}
        except Exception as exc:
            self.record(
                name,
                status="failed",
                duration_sec=time.monotonic() - started,
                error=f"{type(exc).__name__}: {exc}",
            )
            raise ReleaseAcceptanceError(f"{self.phase} check failed: {name}: {exc}") from exc
        return self.record(
            name,
            status="passed",
            duration_sec=time.monotonic() - started,
            metrics=outcome.get("metrics", {}),
            artifacts=outcome.get("artifacts", []),
        )

    def summary(self) -> dict[str, int]:
        """Return total/passed/failed counts for recorded checks."""
        passed = sum(1 for item in self.checks if item["status"] == "passed")
        return {
            "total": len(self.checks),
            "passed": passed,
            "failed": len(self.checks) - passed,
        }


def artifact_entry(path: str | Path, *, repo_root: str | Path) -> dict[str, Any]:
    """Return a path/checksum/size descriptor for an artifact file."""
    target = Path(path)
    root = Path(repo_root).resolve()
    resolved = target.resolve() if target.exists() else target
    display = resolved.as_posix()
    if resolved.is_absolute():
        try:
            display = resolved.relative_to(root).as_posix()
        except ValueError:
            display = resolved.as_posix()
    if not target.is_file():
        return {"path": display, "exists": False}
    return {
        "path": display,
        "exists": True,
        "size_bytes": target.stat().st_size,
        "sha256": sha256_file(target),
    }


def artifact_tree(root: str | Path, *, repo_root: str | Path) -> list[dict[str, Any]]:
    """Return checksum entries for every file under an artifact directory."""
    directory = Path(root)
    if not directory.is_dir():
        return []
    return [
        artifact_entry(path, repo_root=repo_root)
        for path in sorted(directory.rglob("*"))
        if path.is_file()
    ]


def relativize_paths(value: Any, repo_root: str | Path) -> Any:
    """Recursively rewrite strings under repo_root to repo-relative paths."""
    prefix = Path(repo_root).resolve().as_posix().rstrip("/") + "/"
    if isinstance(value, dict):
        return {key: relativize_paths(item, repo_root) for key, item in value.items()}
    if isinstance(value, list):
        return [relativize_paths(item, repo_root) for item in value]
    if isinstance(value, str) and value.startswith(prefix):
        return value[len(prefix) :]
    return value


def write_json_report(path: str | Path, report: dict[str, Any]) -> Path:
    """Write a structured JSON report with stable formatting."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(report, indent=2, sort_keys=False, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return target


def _markdown_lines(report: dict[str, Any]) -> list[str]:
    status = report.get("status", "unknown")
    gate = report.get("release_gate", "passed" if status == "passed" else "not_passed")
    revision = report.get("release", {}).get("new", {}).get("revision", {})
    checks = report.get("acceptance", {}).get("checks", [])
    rollback = report.get("rollback_drill", {})
    lines = [
        "# HzLoom Release Acceptance Report",
        "",
        f"Status: **{status}**",
        f"Release gate: **{str(gate).upper()}**",
        "",
        f"- Verified revision: `{revision.get('sha', 'unknown')}`",
        f"- Acceptance checks: {len(checks)}",
        f"- Rollback drill verdict: `{rollback.get('verdict', 'unknown')}`",
    ]
    if report.get("software_only"):
        lines.append(
            "- Software-only run: GPU/rollback gates skipped; NOT a passed release gate (exit 2)."
        )
    lines.extend(
        [
            "",
            "## Acceptance checks",
            "",
            "| Check | Status | Duration (s) | Error |",
            "| :--- | :---: | ---: | :--- |",
        ]
    )
    for item in checks:
        error = (item.get("error") or "").replace("|", "\\|").replace("\n", " ")
        lines.append(
            f"| `{item.get('name')}` | {item.get('status')} | "
            f"{item.get('duration_sec', 0)} | {error} |"
        )
    lines.extend(["", "## Rollback drill", ""])
    for item in rollback.get("checks", []):
        lines.append(
            f"- `{item.get('name')}`: {item.get('status')} ({item.get('duration_sec', 0)}s)"
        )
    lines.append("")
    return lines


def write_markdown_summary(path: str | Path, report: dict[str, Any]) -> Path:
    """Write a concise human-readable Markdown summary of a release report."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(_markdown_lines(report)), encoding="utf-8")
    return target
