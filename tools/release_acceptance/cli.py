"""Command-line entry point for building, validating, and running release acceptance."""

from __future__ import annotations

import argparse
import json
import platform
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from tools.release_acceptance.acceptance import run_acceptance_phase
from tools.release_acceptance.clean_env import (
    ensure_clean_directory,
    install_clean_package,
    is_broad_system_path,
    is_protected_repo_path,
    stage_probe_script,
    validate_artifacts_root,
)
from tools.release_acceptance.errors import ReleaseAcceptanceError
from tools.release_acceptance.gpu_rendering import wait_for_gpu_idle
from tools.release_acceptance.package_builder import (
    ReleasePackageError,
    archive_release_package,
    build_release_package,
    resolve_revision_sha,
    sha256_file,
    validate_release_package,
)
from tools.release_acceptance.release_inputs import verify_fixture_manifest
from tools.release_acceptance.reporting import (
    CheckRecorder,
    artifact_entry,
    artifact_tree,
    relativize_paths,
    write_json_report,
    write_markdown_summary,
)
from tools.release_acceptance.rollback_drill import run_rollback_drill
from tools.release_acceptance.workspace import ReleaseWorkspace


def _tool_version(command: list[str]) -> str:
    try:
        proc = subprocess.run(command, capture_output=True, text=True, check=False)
    except OSError:
        return "unavailable"
    lines = (proc.stdout or proc.stderr).strip().splitlines()
    return lines[0] if lines else "unknown"


def collect_environment() -> dict[str, Any]:
    """Capture OS, Python, Blender, FFmpeg, Node, and GPU versions for the report."""
    try:
        gpu = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,driver_version,memory.total", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            check=False,
        )
        gpu_text = gpu.stdout.strip() if gpu.returncode == 0 else "unavailable"
    except OSError:
        gpu_text = "unavailable"
    return {
        "platform": platform.platform(),
        "machine": platform.machine(),
        "python": _tool_version(["python3", "--version"]),
        "uv": _tool_version(["uv", "--version"]),
        "node": _tool_version(["node", "--version"]),
        "npm": _tool_version(["npm", "--version"]),
        "blender": _tool_version(["blender", "--version"]),
        "ffmpeg": _tool_version(["ffmpeg", "-version"]),
        "gpu": gpu_text,
    }


def _relative(path: str | Path, repo_root: Path) -> str:
    resolved = Path(path).resolve()
    try:
        return resolved.relative_to(repo_root.resolve()).as_posix()
    except ValueError:
        return resolved.as_posix()


def _package_report(
    built: dict[str, Any],
    archive: dict[str, Any],
    *,
    repo_root: Path,
) -> dict[str, Any]:
    package_dir = Path(built["package_dir"])
    manifest = built["manifest"]
    return {
        "revision": manifest["revision"],
        "version": manifest["version"],
        "package_dir": _relative(package_dir, repo_root),
        "manifest": artifact_entry(package_dir / "release-manifest.json", repo_root=repo_root),
        "wheel": manifest["wheel"],
        "archive": {
            "path": _relative(archive["path"], repo_root),
            "sha256": archive["sha256"],
            "size_bytes": archive["size_bytes"],
            "file_count": archive["file_count"],
        },
        "frontend_checks": manifest.get("frontend_checks", {}),
    }


def _build_and_preserve(
    repo_root: Path,
    *,
    revision: str,
    artifacts: Path,
    logs: Path,
    label: str,
) -> dict[str, Any]:
    package_dir = artifacts / "packages" / label
    built = build_release_package(
        repo_root,
        revision,
        package_dir,
        logs_dir=logs,
        label=label,
    )
    short = built["manifest"]["revision"]["short_sha"]
    archive_path = artifacts / "archives" / f"hzloom-{label}-{short}.tar.gz"
    archive = archive_release_package(package_dir, archive_path)
    return {"built": built, "archive": archive, "package_dir": str(package_dir)}


def _archive_metadata(
    package_dir: Path, archive_path: Path, manifest: dict[str, Any]
) -> dict[str, Any]:
    if not archive_path.is_file():
        return archive_release_package(package_dir, archive_path)
    return {
        "path": str(archive_path),
        "package_dir": str(package_dir.resolve()),
        "sha256": sha256_file(archive_path),
        "size_bytes": archive_path.stat().st_size,
        "file_count": len(manifest.get("files", {})) + 1,
    }


def _preserved_previous_package(
    repo_root: Path,
    *,
    revision: str,
    artifacts: Path,
    logs: Path,
) -> dict[str, Any]:
    expected_sha = resolve_revision_sha(repo_root, revision)
    package_dir = artifacts / "packages" / "previous"
    if not package_dir.exists():
        result = _build_and_preserve(
            repo_root, revision=revision, artifacts=artifacts, logs=logs, label="previous"
        )
        result["reused"] = False
        return result
    if not package_dir.is_dir():
        raise ReleaseAcceptanceError(
            f"Preserved previous package is not a directory: {package_dir}"
        )
    try:
        manifest = validate_release_package(package_dir)
    except ReleasePackageError as exc:
        raise ReleaseAcceptanceError(
            f"Preserved previous package failed validation: {exc}"
        ) from exc
    actual_sha = str(manifest.get("revision", {}).get("sha", ""))
    if actual_sha != expected_sha:
        raise ReleaseAcceptanceError(
            f"Preserved previous package {package_dir} is revision {actual_sha or 'unknown'}, "
            f"expected {expected_sha} ({revision}); refusing to delete preserved release package"
        )
    short = str(manifest["revision"].get("short_sha") or expected_sha[:7])
    archive_path = artifacts / "archives" / f"hzloom-previous-{short}.tar.gz"
    archive = _archive_metadata(package_dir, archive_path, manifest)
    return {
        "built": {"package_dir": str(package_dir), "manifest": manifest},
        "archive": archive,
        "package_dir": str(package_dir),
        "reused": True,
    }


def _workspace(
    repo_root: Path,
    artifacts: Path,
    new_build: dict[str, Any],
    previous_build: dict[str, Any],
    *,
    python: str,
) -> ReleaseWorkspace:
    logs = artifacts / "logs"
    new_venv = install_clean_package(
        new_build["package_dir"],
        artifacts_root=artifacts,
        logs_dir=logs,
        label="new",
        python=python,
    )["venv"]
    previous_venv = install_clean_package(
        previous_build["package_dir"],
        artifacts_root=artifacts,
        logs_dir=logs,
        label="previous",
        python=python,
    )["venv"]
    probe = stage_probe_script(Path(__file__).with_name("staged_probe.py"), artifacts / "staging")
    return ReleaseWorkspace(
        repo_root=repo_root,
        artifacts_dir=artifacts,
        logs_dir=logs,
        probes_dir=artifacts / "probes",
        keyframes_dir=artifacts / "keyframes",
        media_dir=artifacts / "media",
        scripts_dir=artifacts / "scripts",
        data_dir=artifacts / "data" / "acceptance",
        probe_script=probe,
        new_package=new_build["built"],
        previous_package=previous_build["built"],
        new_venv=new_venv,
        previous_venv=previous_venv,
        legacy_fixtures_source=repo_root / "tests" / "fixtures" / "legacy",
        reference_media_source=repo_root / "tests" / "fixtures" / "reference-media",
        gpu=True,
    )


def _artifacts_section(ws: ReleaseWorkspace) -> dict[str, Any]:
    return {
        "root": _relative(ws.artifacts_dir, ws.repo_root),
        "keyframes": artifact_tree(ws.keyframes_dir, repo_root=ws.repo_root),
        "media": artifact_tree(ws.media_dir, repo_root=ws.repo_root),
        "gpu": artifact_tree(ws.artifacts_dir / "gpu", repo_root=ws.repo_root),
        "logs": artifact_tree(ws.logs_dir, repo_root=ws.repo_root),
        "probes": artifact_tree(ws.probes_dir, repo_root=ws.repo_root),
    }


def _init_artifacts(args: argparse.Namespace, repo_root: Path) -> tuple[Path, Path]:
    artifacts = Path(args.artifacts_dir)
    if not artifacts.is_absolute():
        artifacts = repo_root / artifacts
    artifacts = validate_artifacts_root(artifacts, repo_root)
    artifacts.mkdir(parents=True, exist_ok=True)
    for name in (
        "logs",
        "probes",
        "keyframes",
        "media",
        "scripts",
        "data",
        "clean-env",
        "staging",
        "inputs",
        "reports",
        "gpu",
    ):
        ensure_clean_directory(artifacts / name, artifacts, repo_root=repo_root)
    ensure_clean_directory(artifacts / "packages" / "new", artifacts, repo_root=repo_root)
    (artifacts / "archives").mkdir(parents=True, exist_ok=True)
    return artifacts, artifacts / "logs"


def _execute_pipeline(
    args: argparse.Namespace,
    repo_root: Path,
    artifacts: Path,
    logs: Path,
    recorder: CheckRecorder,
    rollback: CheckRecorder,
    state: dict[str, Any],
) -> None:
    new_build = _build_and_preserve(
        repo_root,
        revision=args.new_revision,
        artifacts=artifacts,
        logs=logs,
        label="new",
    )
    state["new_build"] = new_build
    previous_build = _preserved_previous_package(
        repo_root,
        revision=args.previous_revision,
        artifacts=artifacts,
        logs=logs,
    )
    state["previous_build"] = previous_build
    ws = _workspace(repo_root, artifacts, new_build, previous_build, python=args.python)
    ws.gpu = not args.skip_gpu
    state["ws"] = ws
    run_acceptance_phase(ws, recorder, gpu=not args.skip_gpu)
    rollback_report: dict[str, Any] = {
        "verdict": "not_run",
        "checks": rollback.checks,
        "summary": rollback.summary(),
    }
    if not args.skip_gpu:
        rollback_report = run_rollback_drill(ws, rollback)
        rollback_report["summary"] = rollback.summary()
        verify_fixture_manifest(ws.legacy_fixtures_source)
        wait_for_gpu_idle("release acceptance end")
        if rollback_report["verdict"] != "passed":
            raise ReleaseAcceptanceError("Rollback drill did not pass; release blocked")
        state["status"] = "passed"
    else:
        state["status"] = "software_only"
    state["rollback"] = rollback_report


def _run_command(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo_root).resolve()
    artifacts, logs = _init_artifacts(args, repo_root)
    recorder = CheckRecorder("acceptance")
    rollback = CheckRecorder("rollback")
    state: dict[str, Any] = {
        "status": "failed",
        "error": None,
        "rollback": {
            "verdict": "not_run",
            "checks": rollback.checks,
            "summary": rollback.summary(),
        },
    }
    try:
        _execute_pipeline(args, repo_root, artifacts, logs, recorder, rollback, state)
    except Exception as exc:
        state["error"] = f"{type(exc).__name__}: {exc}"
        state["status"] = "failed"
        state["rollback"] = {
            "verdict": "failed" if rollback.checks else "not_run",
            "checks": rollback.checks,
            "summary": rollback.summary(),
        }
    report = _assemble_report(
        ws=state.get("ws"),
        repo_root=repo_root,
        artifacts=artifacts,
        recorder=recorder,
        rollback=state["rollback"],
        status=state["status"],
        error=state["error"],
        skip_gpu=args.skip_gpu,
        new_build=state.get("new_build"),
        previous_build=state.get("previous_build"),
    )
    _write_reports(report, artifacts, args)
    print(
        json.dumps(
            {
                "status": state["status"],
                "error": state["error"],
                "report": report["artifacts"]["root"],
            }
        )
    )
    return _exit_code(state["status"])


def _exit_code(status: str) -> int:
    """Return 0 only for a fully passed release; software_only is an incomplete gate."""
    if status == "passed":
        return 0
    if status == "software_only":
        return 2
    return 1


def _assemble_report(
    *,
    ws: ReleaseWorkspace | None,
    repo_root: Path,
    artifacts: Path,
    recorder: CheckRecorder,
    rollback: dict[str, Any],
    status: str,
    error: str | None,
    skip_gpu: bool,
    new_build: dict[str, Any] | None,
    previous_build: dict[str, Any] | None,
) -> dict[str, Any]:
    report: dict[str, Any] = {
        "schema_version": 1,
        "issue": 51,
        "spec": 34,
        "status": status,
        "release_passed": status == "passed",
        "release_gate": (
            "passed"
            if status == "passed"
            else "incomplete"
            if status == "software_only"
            else "failed"
        ),
        "generated_at": datetime.now(UTC).isoformat(),
        "environment": collect_environment(),
        "artifact_root": _relative(artifacts, repo_root),
        "software_only": skip_gpu,
        "acceptance": {
            "checks": recorder.checks,
            "summary": recorder.summary(),
        },
        "rollback_drill": {
            **rollback,
            "gate": "release_blocking",
        },
        "error": error,
    }
    if ws is not None:
        report["release"] = {
            "new": _package_report(new_build["built"], new_build["archive"], repo_root=repo_root)
            if new_build
            else {},
            "previous": _package_report(
                previous_build["built"], previous_build["archive"], repo_root=repo_root
            )
            if previous_build
            else {},
        }
        report["artifacts"] = _artifacts_section(ws)
        report["environment"]["clean_env_import"] = ws.extra.get("import_provenance")
    else:
        report["release"] = {}
        report["artifacts"] = {"root": _relative(artifacts, repo_root)}
    return relativize_paths(report, repo_root)


def _resolve_report_target(raw: str, repo_root: Path, *, allow_docs: bool) -> Path:
    target = Path(raw)
    if not target.is_absolute():
        target = repo_root / target
    resolved = target.resolve()
    docs = (repo_root / "docs").resolve()
    if not allow_docs and (resolved == docs or resolved.is_relative_to(docs)):
        raise ReleaseAcceptanceError(
            f"Refusing to write generated report under docs/ ({target}); target "
            ".scratch/.../generated-report.md instead or pass --allow-docs-report"
        )
    return resolved


def _write_reports(
    report: dict[str, Any],
    artifacts: Path,
    args: argparse.Namespace,
) -> None:
    reports_dir = artifacts / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    write_json_report(reports_dir / "report.json", report)
    write_markdown_summary(reports_dir / "report.md", report)
    repo_root = Path(args.repo_root).resolve()
    allow_docs = bool(getattr(args, "allow_docs_report", False))
    if args.report_json:
        target = _resolve_report_target(args.report_json, repo_root, allow_docs=allow_docs)
        write_json_report(target, report)
    if args.report_markdown:
        target = _resolve_report_target(args.report_markdown, repo_root, allow_docs=allow_docs)
        write_markdown_summary(target, report)


def _safe_build_output(output: Path, repo_root: Path) -> tuple[Path, Path]:
    resolved = output.resolve()
    repo = repo_root.resolve()
    if is_protected_repo_path(resolved, repo):
        raise ReleaseAcceptanceError(f"Refusing unsafe release output directory: {output}")
    if resolved.is_relative_to(repo):
        allowed = repo / ".scratch"
        if not resolved.is_relative_to(allowed) or resolved == allowed:
            raise ReleaseAcceptanceError(
                f"Release output inside repository must live under .scratch/: {output}"
            )
        return resolved, allowed
    if is_broad_system_path(resolved):
        raise ReleaseAcceptanceError(f"Refusing broad system path as release output: {output}")
    return resolved, resolved.parent


def _build_command(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo_root).resolve()
    output, allowed_root = _safe_build_output(Path(args.output_dir), repo_root)
    ensure_clean_directory(output, allowed_root, repo_root=repo_root)
    result = build_release_package(
        repo_root,
        args.revision,
        output,
        logs_dir=Path(args.logs_dir).resolve() if args.logs_dir else None,
        label=args.label,
    )
    if args.archive_path:
        result["archive"] = archive_release_package(output, Path(args.archive_path).resolve())
    print(json.dumps(result, indent=2))
    return 0


def _validate_command(args: argparse.Namespace) -> int:
    try:
        manifest = validate_release_package(Path(args.package_dir).resolve())
    except ReleasePackageError as exc:
        print(f"validate-package failed: {exc}", file=sys.stderr)
        return 1
    print(
        json.dumps(
            {"valid": True, "revision": manifest["revision"], "version": manifest["version"]}
        )
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="release-acceptance", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="Build packages, run clean-env acceptance and rollback drill")
    run.add_argument("--repo-root", default=".")
    run.add_argument("--new-revision", default="HEAD", help="Release commit to verify")
    run.add_argument(
        "--previous-revision",
        default="b11b9bb",
        help="Previous runnable release (default b11b9bb: origin/main with #35-#38)",
    )
    run.add_argument("--artifacts-dir", default=".scratch/release-acceptance-51")
    run.add_argument(
        "--report-json",
        default=None,
        help="Optional JSON report path; prefer .scratch/... (never defaults to committed docs)",
    )
    run.add_argument(
        "--report-markdown",
        default=None,
        help="Optional Markdown report path; prefer .scratch/.../generated-report.md",
    )
    run.add_argument("--python", default="python3.14")
    run.add_argument(
        "--skip-gpu",
        action="store_true",
        help="Run software checks only; exits 2 and never passes the release gate",
    )
    run.add_argument("--allow-docs-report", action="store_true", help=argparse.SUPPRESS)
    build = sub.add_parser("build-package", help="Build one clean release package")
    build.add_argument("--repo-root", default=".")
    build.add_argument(
        "--revision", default="HEAD", help="Committed git revision (WORKTREE rejected)"
    )
    build.add_argument(
        "--output-dir", required=True, help="Empty output dir under .scratch/ or outside repo"
    )
    build.add_argument("--logs-dir", default=None)
    build.add_argument("--label", default="release")
    build.add_argument("--archive-path", default=None)
    validate = sub.add_parser("validate-package", help="Fail-closed validate a release package")
    validate.add_argument("--package-dir", required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "run":
            return _run_command(args)
        if args.command == "build-package":
            return _build_command(args)
        if args.command == "validate-package":
            return _validate_command(args)
    except (ReleasePackageError, ReleaseAcceptanceError) as exc:
        print(f"release-acceptance failed: {exc}", file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
