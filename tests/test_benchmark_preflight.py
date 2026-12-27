"""Exercise the benchmark CLI without reserving a GPU."""

import importlib
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest


@pytest.fixture
def bench(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools/export_benchmark"))
    return importlib.import_module("png_experiment")


def test_protocol_rejects_collapsed_modes(
    bench: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench.check_protocol(0)
    bench.check_protocol(5)
    with pytest.raises(ValueError, match="distinct"):
        bench.check_protocol(15)
    probe = importlib.import_module("benchmark_preflight")
    stale = Mock(
        return_value=SimpleNamespace(verdict="adopt", paired_deltas_sec=[0] * 3, to_dict=lambda: {})
    )
    monkeypatch.setattr(probe, "evaluate_benchmark_data", stale)
    with pytest.raises(RuntimeError, match="async_png"):
        bench.check_protocol(15, asynchronous=True)
    runs = stale.call_args.args[0]["step_b_full_standard_export"]["runs"]
    assert {r["metrics"]["condition"] for r in runs} == {"png15", "async_png"}
    assert {r["metrics"]["png_compression"] for r in runs} == {15}


def test_preflight_exits_before_collection(
    bench: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(sys, "argv", ["bench", str(tmp_path), "full", "--preflight"])
    monkeypatch.setattr(bench.renderer, "__file__", str(tmp_path / "tree/src/hzloom/renderer.py"))
    monkeypatch.setattr(bench, "verify_versions", lambda *_: {"render_sha": "abc"})
    monkeypatch.setattr(bench, "_wav_duration", lambda _: 20)
    hardware = Mock(return_value={"nvenc": "h264_nvenc"})
    monkeypatch.setattr(bench, "check_hardware", hardware)
    bench.main()
    hardware.assert_called_once_with(tmp_path, 8, 20)
    assert json.loads(capsys.readouterr().out)["candidate"] == "png5"
    assert not list(tmp_path.iterdir())


def test_probes_fail_closed(
    bench: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    probe = importlib.import_module("benchmark_preflight")
    disk = SimpleNamespace(free=1)
    monkeypatch.setattr(probe.shutil, "disk_usage", lambda _: disk)
    gpu = Mock(side_effect=RuntimeError("Blender GPU"))
    monkeypatch.setattr(probe, "probe_blender_gpu", gpu)
    with pytest.raises(RuntimeError, match="disk"):
        bench.check_hardware(tmp_path, 8, 20)
    gpu.assert_not_called()
    disk.free = 24 * 1024**3
    with pytest.raises(RuntimeError, match="Blender GPU"):
        bench.check_hardware(tmp_path, 8, 20)
    gpu.side_effect = None
    encoder = Mock(side_effect=subprocess.CalledProcessError(1, "ffmpeg"))
    monkeypatch.setattr(probe.subprocess, "run", encoder)
    with pytest.raises(subprocess.CalledProcessError):
        bench.check_hardware(tmp_path, 8, 20)
    assert "h264_nvenc" in encoder.call_args.args[0]
    assert encoder.call_args.kwargs["check"]


def test_workspace_binds_three_versions(bench: ModuleType, tmp_path: Path) -> None:
    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    def commit(path: Path, content: str) -> str:
        path.write_text(content)
        git("add", str(path))
        git("-c", "user.email=test@example.org", "-c", "user.name=test", "commit", "-m", "test")
        return git("rev-parse", "HEAD")

    git("init")
    tree = tmp_path / "tree"
    tree.mkdir()
    render = commit(tree / "renderer.py", "original")
    folder = tmp_path / "tools/export_benchmark"
    folder.mkdir(parents=True)
    collector = commit(folder / "png_experiment.py", "collect")
    gate = folder / "adoption_gate.py"
    evaluator = commit(gate, "evaluate")
    binding = bench.versions(tmp_path, tree, render)
    assert binding["render_sha"] == render
    assert binding["collector_sha"] == collector
    assert binding["evaluator_sha"] == evaluator
    (tmp_path / "source.json").write_text(json.dumps(dict(commit=render, versions=binding)))
    assert bench.verify_versions(tmp_path, tmp_path) == binding
    (tree / "renderer.py").write_text("changed")
    with pytest.raises(RuntimeError, match="versions"):
        bench.verify_versions(tmp_path, tmp_path)
    (tree / "renderer.py").write_text("original")
    gate.write_text("dirty")
    with pytest.raises(RuntimeError, match="Commit"):
        bench.verify_versions(tmp_path, tmp_path)
    commit(gate, "new evaluator")
    with pytest.raises(RuntimeError, match="versions"):
        bench.verify_versions(tmp_path, tmp_path)
