"""Clean-env release acceptance orchestration over a live isolated release server."""

from __future__ import annotations

from typing import Any

from tools.release_acceptance.clean_env import launch_api_server
from tools.release_acceptance.errors import ReleaseAcceptanceError
from tools.release_acceptance.gpu_custom_scene_checks import run_custom_scene_gpu_checks
from tools.release_acceptance.gpu_flow_checks import run_flow_gpu_checks
from tools.release_acceptance.gpu_rendering import (
    assert_gpu_idle,
    wait_for_gpu_idle,
)
from tools.release_acceptance.gpu_template_checks import (
    run_template_gpu_checks,
    run_visual_parity_gpu_check,
)
from tools.release_acceptance.release_inputs import (
    copy_legacy_fixtures,
    copy_reference_fixtures,
)
from tools.release_acceptance.reporting import CheckRecorder
from tools.release_acceptance.software_checks import run_software_checks
from tools.release_acceptance.workspace import ReleaseWorkspace


def prepare_acceptance_inputs(ws: ReleaseWorkspace) -> dict[str, Any]:
    """Copy legacy projects and reference media into isolated artifact data dirs."""
    legacy = copy_legacy_fixtures(ws.legacy_fixtures_source, ws.projects_dir)
    reference_dir = ws.artifacts_dir / "inputs" / "reference-media"
    reference = copy_reference_fixtures(ws.reference_media_source, reference_dir)
    ws.extra["reference_media_dir"] = str(reference_dir)
    generated = ws.data_dir / "generated"
    generated.mkdir(parents=True, exist_ok=True)
    return {
        "metrics": {
            "legacy_projects": legacy["project_ids"],
            "legacy_manifest_sha256": legacy["source_manifest_sha256"],
            "reference_manifest_sha256": reference["manifest_sha256"],
        },
        "artifacts": [legacy["projects_dir"], reference["dest_dir"]],
    }


def _launch_acceptance_server(ws: ReleaseWorkspace) -> dict[str, Any]:
    server = launch_api_server(
        ws.new_venv,
        ws.new_package_dir,
        projects_dir=ws.projects_dir,
        config_dir=ws.config_dir,
        log_path=ws.logs_dir / "acceptance-server.log",
        timeout_sec=30.0,
    )
    ws.server = server
    return {
        "metrics": {"base_url": server.base_url, "port": server.port},
        "artifacts": [str(server.log_path)],
    }


def _stop_acceptance_server(ws: ReleaseWorkspace) -> dict[str, Any]:
    server = ws.server
    if server is None:
        return {"returncode": None, "log": None}
    ws.server = None
    stopped = server.stop(grace_sec=10.0)
    ws.extra["acceptance_server_stop"] = stopped
    if stopped["returncode"] not in (0, -15):
        raise ReleaseAcceptanceError(
            f"Acceptance server exited with {stopped['returncode']}: {stopped['log']}"
        )
    return stopped


def run_acceptance_phase(
    ws: ReleaseWorkspace,
    recorder: CheckRecorder,
    *,
    gpu: bool,
) -> None:
    """Run clean-env software checks and (when enabled) real GPU acceptance checks."""
    recorder.run("prepare_isolated_inputs", lambda: prepare_acceptance_inputs(ws))
    recorder.run("launch_clean_release_server", lambda: _launch_acceptance_server(ws))
    failed = False
    try:
        run_software_checks(ws, recorder)
        if gpu:
            idle_before = assert_gpu_idle("acceptance GPU phase")
            ws.extra["gpu_idle_before_acceptance"] = idle_before
            run_template_gpu_checks(ws, recorder)
            run_custom_scene_gpu_checks(ws, recorder)
            run_visual_parity_gpu_check(ws, recorder)
            run_flow_gpu_checks(ws, recorder)
            ws.extra["gpu_idle_after_acceptance"] = wait_for_gpu_idle("acceptance GPU phase")
        run_fixture_integrity_check(ws, recorder)
    except Exception:
        failed = True
        raise
    finally:
        try:
            stopped = _stop_acceptance_server(ws)
        except Exception:
            if not failed:
                raise
            stopped = ws.extra.get("acceptance_server_stop", {})
        if not failed and stopped.get("returncode") in (0, -15):
            recorder.record(
                "acceptance_server_shutdown",
                status="passed",
                metrics=stopped,
                artifacts=[str(stopped.get("log"))] if stopped.get("log") else [],
            )


def run_fixture_integrity_check(ws: ReleaseWorkspace, recorder: CheckRecorder) -> None:
    """Verify source fixture manifests remain unchanged after acceptance."""
    from tools.release_acceptance.software_checks import check_source_fixtures_unchanged

    recorder.run("source_fixtures_unchanged", lambda: check_source_fixtures_unchanged(ws))
