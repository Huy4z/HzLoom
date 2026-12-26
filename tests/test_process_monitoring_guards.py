"""Regression tests for monitored process cleanup, overall timeout, and release guards."""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path
from typing import cast

import pytest

from hzloom.process_control import (
    ProcessTimeoutError,
    run_monitored_subprocess,
)
from hzloom.project_occupancy import is_process_alive


def test_on_process_started_failure_terminates_spawned_process() -> None:
    started_pids: list[int] = []

    def _raising_callback(pid: int) -> None:
        started_pids.append(pid)
        raise RuntimeError("tracking failed")

    with pytest.raises(RuntimeError, match="tracking failed"):
        run_monitored_subprocess(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            stall_timeout_sec=10.0,
            terminate_grace_sec=0.5,
            on_process_started=_raising_callback,
        )

    assert len(started_pids) == 1
    assert not is_process_alive(started_pids[0])


def test_monitored_overall_timeout_kills_subprocess_even_with_progress() -> None:
    script = (
        "import time\n"
        "for i in range(200):\n"
        "    print(f'PROGRESS:{i}', flush=True)\n"
        "    time.sleep(0.02)\n"
    )
    started_pids: list[int] = []

    def _record(pid: int) -> None:
        started_pids.append(pid)

    with pytest.raises(ProcessTimeoutError):
        run_monitored_subprocess(
            [sys.executable, "-c", script],
            stall_timeout_sec=5.0,
            timeout_sec=0.2,
            terminate_grace_sec=0.2,
            on_output_line=lambda line: line.startswith("PROGRESS:"),
            on_process_started=_record,
        )

    assert len(started_pids) == 1
    assert not is_process_alive(started_pids[0])


def test_release_callback_exception_is_guarded_during_cleanup() -> None:
    def _broken_release(pid: int) -> Callable[[], None]:
        del pid

        def _release() -> None:
            raise RuntimeError("release failure")

        return _release

    result = run_monitored_subprocess(
        [sys.executable, "-c", "print('done')"],
        stall_timeout_sec=5.0,
        terminate_grace_sec=0.2,
        on_process_started=_broken_release,
    )
    assert result.returncode == 0
    assert "done" in result.stdout


def test_blender_renderer_honors_timeout_sec_on_monitored_path(tmp_path: Path) -> None:
    from hzloom.renderer import _run_blender_job, load_template_pack

    fake_blender = tmp_path / "slow_blender.py"
    fake_blender.write_text(
        "#!/usr/bin/env python3\nimport time\ntime.sleep(30)\n",
        encoding="utf-8",
    )
    fake_blender.chmod(0o755)
    custom_blend = tmp_path / "scene.blend"
    custom_blend.write_bytes(b"BLENDER-test")
    started_pids: list[int] = []

    def _record(pid: int) -> None:
        started_pids.append(pid)

    with pytest.raises(ProcessTimeoutError):
        _run_blender_job(
            pack=load_template_pack("cyber-hud"),
            job_payload={"mode": "clip"},
            job_json_path=tmp_path / "job.json",
            custom_scene_blend=custom_blend,
            blender_path=str(fake_blender),
            timeout_sec=cast(int, 0.2),
            stall_timeout_sec=5.0,
            terminate_grace_sec=0.2,
            on_process_started=_record,
        )

    assert len(started_pids) == 1
    assert not is_process_alive(started_pids[0])
