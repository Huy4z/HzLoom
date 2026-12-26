"""Real GPU checks for CLI GPU probe, legacy templates, previous baseline, and pixel parity."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from tools.release_acceptance.capture import (
    capture_image_metrics,
    capture_preview_png,
    download_render_output,
    verify_media_artifact,
)
from tools.release_acceptance.clean_env import (
    launch_api_server,
    run_logged,
    venv_env,
)
from tools.release_acceptance.errors import ReleaseAcceptanceError
from tools.release_acceptance.gpu_rendering import (
    assert_gpu_idle,
    complete_render,
    project_audio_path,
    project_duration,
    render_payload,
    wait_for_gpu_idle,
)
from tools.release_acceptance.http_client import expect_json, get_bytes, request_json
from tools.release_acceptance.release_inputs import copy_legacy_fixtures, sha256_file
from tools.release_acceptance.reporting import CheckRecorder
from tools.release_acceptance.workspace import ReleaseWorkspace


def check_gpu_cli_probe(ws: ReleaseWorkspace) -> dict[str, Any]:
    """Run installed `hzloom gpu-check` and require RTX 4060 Blender 5.x without fallback."""
    assert_gpu_idle("gpu-check CLI")
    run = run_logged(
        [str(ws.new_venv["hzloom_bin"]), "gpu-check"],
        cwd=ws.new_package_dir,
        env=venv_env(ws.new_venv),
        log_path=ws.logs_dir / "cli-gpu-check.log",
        timeout=120,
    )
    payload = json.loads(run["stdout"])
    if not payload.get("blender_version", "").startswith("5."):
        raise ReleaseAcceptanceError(f"Blender version not 5.x: {payload}")
    if not payload.get("is_nvidia_discrete") or payload.get("is_software_fallback"):
        raise ReleaseAcceptanceError(f"GPU probe failed discrete NVIDIA check: {payload}")
    if "RTX 4060" not in payload.get("gpu_renderer", "").upper():
        raise ReleaseAcceptanceError(f"GPU renderer is not RTX 4060: {payload}")
    output_path = ws.probes_dir / "cli-gpu-check.json"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return {
        "metrics": {"gpu_probe": payload, "log": run["log"]},
        "artifacts": [run["log"], str(output_path)],
    }


def _render_and_verify_template(
    ws: ReleaseWorkspace,
    *,
    project_id: str,
    template_id: str,
) -> dict[str, Any]:
    duration = project_duration(ws, project_id)
    result = complete_render(
        ws,
        project_id=project_id,
        payload=render_payload(resume=True),
        name=template_id,
    )
    state = result["state"]
    mp4_path = ws.media_dir / template_id / "final.mp4"
    download = download_render_output(ws, name=template_id, state=state, dest_path=mp4_path)
    media = verify_media_artifact(
        ws,
        name=template_id,
        mp4_path=mp4_path,
        source_audio=project_audio_path(ws, project_id),
        width=640,
        height=360,
        fps=24,
        duration=duration,
        screenshot_dir=ws.keyframes_dir / template_id,
    )
    preview = capture_preview_png(
        ws,
        name=f"{template_id}-preview",
        project_id=project_id,
        payload={"frame_time_sec": 0.0, "width": 640, "height": 360, "use_custom_scene": False},
        dest_path=ws.keyframes_dir / template_id / "preview_t0.000.png",
    )
    image = capture_image_metrics(
        ws,
        name=f"{template_id}-preview-image",
        image_path=Path(preview["path"]),
    )
    if image["std_rgb"] <= 5.0:
        raise ReleaseAcceptanceError(f"Template preview looks blank: {image}")
    return {
        "metrics": {
            "template_id": template_id,
            "project_id": project_id,
            "render_state": state,
            "download": download,
            "media": media,
            "preview_png": preview,
            "preview_image_metrics": image,
        },
        "artifacts": [
            *media["artifacts"],
            preview["path"],
            str(image["evidence"]["output"]),
        ],
    }


def check_template_cyber_hud(ws: ReleaseWorkspace) -> dict[str, Any]:
    """Render legacy cyber-hud project on real RTX 4060 and extract keyframes/metrics."""
    assert_gpu_idle("cyber-hud template")
    return _render_and_verify_template(ws, project_id="legacy-analyzed", template_id="cyber-hud")


def check_template_anime_ambient(ws: ReleaseWorkspace) -> dict[str, Any]:
    """Render legacy anime-ambient project on real RTX 4060 and extract keyframes/metrics."""
    assert_gpu_idle("anime-ambient template")
    return _render_and_verify_template(
        ws, project_id="legacy-archived", template_id="anime-ambient"
    )


def _previous_server_preview(
    base_url: str,
    *,
    project_id: str,
    use_custom_scene: bool,
    dest: Path,
) -> dict[str, Any]:
    response = expect_json(
        request_json(
            "POST",
            f"{base_url}/api/projects/{project_id}/preview/frame",
            payload={
                "frame_time_sec": 0.0,
                "width": 640,
                "height": 360,
                "use_custom_scene": use_custom_scene,
            },
            timeout=180.0,
        ),
        200,
        context=f"previous preview {project_id}",
    )
    url = str(response.get("url", ""))
    download = get_bytes(f"{base_url}{url}", timeout=120.0)
    if download.status != 200 or not download.body.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ReleaseAcceptanceError(f"Previous release preview download failed for {project_id}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(download.body)
    return {
        "path": str(dest),
        "sha256": sha256_file(dest),
        "size_bytes": dest.stat().st_size,
        "url": url,
    }


def check_previous_baseline_previews(ws: ReleaseWorkspace) -> dict[str, Any]:
    """Launch previous 0aef9fe release cleanly and render single-frame visual baselines."""
    assert_gpu_idle("previous release baseline previews")
    baseline_root = ws.data_dir / "previous-baseline"
    copy = copy_legacy_fixtures(ws.legacy_fixtures_source, baseline_root / "projects")
    server = launch_api_server(
        ws.previous_venv,
        ws.previous_package_dir,
        projects_dir=baseline_root / "projects",
        config_dir=baseline_root / "config",
        log_path=ws.logs_dir / "previous-baseline-server.log",
        timeout_sec=30.0,
    )
    results: dict[str, Any] = {}
    try:
        expect_json(
            ws.http("GET", "/api/health", base_url=server.base_url),
            200,
            "previous health",
        )
        cases = [
            ("cyber-hud", "legacy-analyzed", False),
            ("anime-ambient", "legacy-archived", False),
            ("manual-scene", "legacy-manual-scene", True),
        ]
        for key, project_id, use_custom in cases:
            dest = ws.keyframes_dir / "previous_baseline" / f"{key}.png"
            results[key] = _previous_server_preview(
                server.base_url,
                project_id=project_id,
                use_custom_scene=use_custom,
                dest=dest,
            )
    finally:
        stopped = server.stop(grace_sec=10.0)
    if stopped["returncode"] not in (0, -15):
        raise ReleaseAcceptanceError(f"Previous baseline server exit code {stopped['returncode']}")
    wait_for_gpu_idle("previous baseline previews")
    return {
        "metrics": {
            "baseline_packages": copy["project_ids"],
            "previews": results,
            "server_exit": stopped,
        },
        "artifacts": [
            *[item["path"] for item in results.values()],
            str(ws.logs_dir / "previous-baseline-server.log"),
        ],
    }


def _visual_diff(
    ws: ReleaseWorkspace,
    *,
    project_file: Path,
    baseline: Path,
    candidate: Path,
    name: str,
) -> dict[str, Any]:
    return ws.probe(
        "visual-diff",
        [
            "--project-json",
            str(project_file),
            "--baseline",
            str(baseline),
            "--candidate",
            str(candidate),
        ],
        name=name,
    )


def _visual_parity_cases(ws: ReleaseWorkspace) -> list[tuple[str, str, Path]]:
    return [
        (
            "cyber-hud",
            "legacy-analyzed",
            ws.keyframes_dir / "cyber-hud" / "preview_t0.000.png",
        ),
        (
            "anime-ambient",
            "legacy-archived",
            ws.keyframes_dir / "anime-ambient" / "preview_t0.000.png",
        ),
        (
            "manual-scene",
            "legacy-manual-scene",
            ws.keyframes_dir / "manual-scene" / "preview_t0.000.png",
        ),
    ]


def check_visual_parity(ws: ReleaseWorkspace) -> dict[str, Any]:
    """Compare previews against previous 0aef9fe and full-export frames via visual_diff."""
    results: dict[str, Any] = {}
    artifacts: list[str] = []
    for key, project_id, candidate in _visual_parity_cases(ws):
        baseline = ws.keyframes_dir / "previous_baseline" / f"{key}.png"
        project_file = ws.legacy_fixtures_source / "cases" / project_id / "project.json"
        for path in (baseline, candidate):
            if not path.is_file():
                raise ReleaseAcceptanceError(f"Visual parity input missing: {path}")
        report = _visual_diff(
            ws,
            project_file=project_file,
            baseline=baseline,
            candidate=candidate,
            name=f"visual-parity-{key}",
        )
        if not report.get("passed"):
            raise ReleaseAcceptanceError(f"Visual parity failed for {key}: {report}")
        full_frame = (
            ws.project_path(project_id, _frames_relpath(ws, project_id)) / "frame_00001.png"
        )
        consistency = _visual_diff(
            ws,
            project_file=project_file,
            baseline=full_frame,
            candidate=candidate,
            name=f"preview-full-consistency-{key}",
        )
        if not consistency.get("passed"):
            raise ReleaseAcceptanceError(
                f"Single-frame preview/full-export consistency failed for {key}: {consistency}"
            )
        results[key] = {"previous_release_parity": report, "preview_full_consistency": consistency}
        artifacts.extend(
            [
                str(baseline),
                str(candidate),
                str(full_frame),
                str(ws.probes_dir / f"visual-parity-{key}.json"),
                str(ws.probes_dir / f"preview-full-consistency-{key}.json"),
            ]
        )
    return {"metrics": {"parity": results}, "artifacts": artifacts}


def _frames_relpath(ws: ReleaseWorkspace, project_id: str) -> str:
    from tools.release_acceptance.gpu_rendering import project_json

    project = project_json(ws, project_id)
    relpath = project.get("render_state", {}).get("frames_dir_relpath")
    if not relpath:
        raise ReleaseAcceptanceError(f"Project {project_id} has no completed frames directory")
    return str(relpath)


def run_template_gpu_checks(ws: ReleaseWorkspace, recorder: CheckRecorder) -> None:
    """Run GPU CLI probe, both legacy templates, and previous-release baseline previews."""
    checks = [
        ("gpu_cli_probe", lambda: check_gpu_cli_probe(ws)),
        ("template_cyber_hud_gpu", lambda: check_template_cyber_hud(ws)),
        ("template_anime_ambient_gpu", lambda: check_template_anime_ambient(ws)),
        ("previous_release_baseline_previews", lambda: check_previous_baseline_previews(ws)),
    ]
    for name, check in checks:
        recorder.run(name, check)


def run_visual_parity_gpu_check(ws: ReleaseWorkspace, recorder: CheckRecorder) -> None:
    """Run visual parity once new template and manual-scene previews exist."""
    recorder.run("visual_parity_previous_release", lambda: check_visual_parity(ws))
