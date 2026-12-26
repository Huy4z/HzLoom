"""Tests for per-condition PNG benchmark warmups, lifecycle checks, and probe metadata."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from hzloom.project_models import RenderState


def _load_tool_module(name: str, filename: str) -> ModuleType:
    tool_path = Path(__file__).resolve().parents[1] / "tools" / "export_benchmark" / filename
    spec = importlib.util.spec_from_file_location(name, tool_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_full_condition_warmups_run_for_baseline_and_candidate(tmp_path: Path) -> None:
    experiment = _load_tool_module("hzloom_test_png_experiment", "png_experiment.py")
    full_root = tmp_path / "full"
    full_root.mkdir()
    calls: list[tuple[Path, dict[str, Any]]] = []

    def _fake_runner(root: Path, run_dir: Path, **kwargs: Any) -> None:
        del root
        run_dir.mkdir(parents=True)
        calls.append((run_dir, kwargs))

    counts = experiment.run_full_condition_warmups(
        tmp_path, full_root, candidate=5, enabled=True, runner=_fake_runner
    )
    assert counts == {"png15": 1, "png5": 1}
    assert [kw["png_compression"] for _, kw in calls] == [15, 5]
    assert all(kw["condition"] == "warmup" and kw["pair_index"] == 0 for _, kw in calls)
    assert {path.name for path, _ in calls} == {"warmup_png15", "warmup_png5"}

    again = experiment.run_full_condition_warmups(
        tmp_path, full_root, candidate=5, enabled=True, runner=_fake_runner
    )
    assert again == counts
    assert len(calls) == 2

    disabled_root = tmp_path / "disabled"
    disabled_root.mkdir()
    disabled = experiment.run_full_condition_warmups(
        tmp_path, disabled_root, candidate=5, enabled=False, runner=_fake_runner
    )
    assert disabled == {"png15": 0, "png5": 0}


def test_screen_condition_warmups_cover_every_level(tmp_path: Path) -> None:
    window = _load_tool_module("hzloom_test_png_window_runner", "png_window_runner.py")
    screen_root = tmp_path / "screening"
    screen_root.mkdir()
    calls: list[tuple[Path, dict[str, Any]]] = []

    def _fake_runner(root: Path, run_dir: Path, **kwargs: Any) -> None:
        del root
        run_dir.mkdir(parents=True)
        calls.append((run_dir, kwargs))

    counts = window.run_screen_condition_warmups(
        tmp_path, screen_root, levels=[15, 10, 5, 0], warmup_frames=60, runner=_fake_runner
    )
    assert counts == {"png15": 1, "png10": 1, "png5": 1, "png0": 1}
    assert [kw["png_compression"] for _, kw in calls] == [15, 10, 5, 0]
    assert all(kw["frames"] == 60 and kw["warmup"] == 0 for _, kw in calls)
    assert all(kw["batch_mode"] is False and kw["condition"] == "warmup" for _, kw in calls)


def test_batch_diagnostic_warmups_cover_both_modes(tmp_path: Path) -> None:
    window = _load_tool_module("hzloom_test_png_window_runner", "png_window_runner.py")
    batch_root = tmp_path / "batch"
    batch_root.mkdir()
    calls: list[dict[str, Any]] = []

    def _fake_runner(root: Path, run_dir: Path, **kwargs: Any) -> None:
        del root
        run_dir.mkdir(parents=True)
        calls.append(kwargs)

    counts = window.run_batch_condition_warmups(
        tmp_path,
        batch_root,
        png_compression=15,
        warmup_frames=60,
        runner=_fake_runner,
    )
    assert counts == {"single_frame": 1, "batch_anim": 1}
    assert [kw["batch_mode"] for kw in calls] == [False, True]
    assert all(kw["png_compression"] == 15 and kw["condition"] == "warmup" for kw in calls)


def test_lifecycle_resume_requires_exact_cancelled_frame_skip() -> None:
    lifecycle = _load_tool_module("hzloom_test_png_lifecycle", "png_lifecycle.py")
    lifecycle.validate_resume_skipped_frames(
        total_frames=180,
        cancelled_completed_frames=41,
        skipped_frames=41,
        cancel_at_frames=40,
    )
    for skipped in (40, 42, 0, 180):
        with pytest.raises(RuntimeError):
            lifecycle.validate_resume_skipped_frames(
                total_frames=180,
                cancelled_completed_frames=41,
                skipped_frames=skipped,
                cancel_at_frames=40,
            )
    with pytest.raises(RuntimeError):
        lifecycle.validate_resume_skipped_frames(
            total_frames=180,
            cancelled_completed_frames=39,
            skipped_frames=39,
            cancel_at_frames=40,
        )


def test_lifecycle_summary_records_cancel_and_failure_preservation() -> None:
    lifecycle = _load_tool_module("hzloom_test_png_lifecycle", "png_lifecycle.py")
    cancelled = RenderState(status="cancelled", total_frames=180, completed_frames=41)
    resumed = RenderState(
        status="completed", total_frames=180, completed_frames=180, skipped_frames=41
    )
    media = {"audio_max_offset_ms": 0.0}
    summary = lifecycle._format_lifecycle_summary(
        png_compression=5,
        actual_dur=3.0,
        v1_preserved=True,
        v1_failure_preserved=True,
        cancelled=cancelled,
        resumed=resumed,
        resumed_media=media,
        encoded=resumed,
        enc_elapsed=1.0,
        encode_only_media=media,
        rb_completed=resumed.model_copy(update={"png_compression": 15}),
    )
    assert summary["previous_mp4_preserved_on_cancel"] is True
    assert summary["previous_mp4_preserved_on_failure"] is True
    assert summary["resume_stage"]["skipped_frames"] == 41


def test_storage_df_reads_df_once_and_parses_data_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    probe = _load_tool_module("hzloom_test_experiment_probe", "experiment_probe.py")
    calls: list[list[str]] = []

    def _fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(list(cmd))
        stdout = "Filesystem Type Size Used Avail Use% Mounted on\n/dev/sda1 ext4 1G 1 0 100% /\n"
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(probe.subprocess, "run", _fake_run)
    line = probe._read_storage_df(tmp_path)
    assert line == "/dev/sda1 ext4 1G 1 0 100% /"
    assert len(calls) == 1
    assert calls[0][:2] == ["df", "-T"]
