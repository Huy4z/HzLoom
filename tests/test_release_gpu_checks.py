"""Unit tests for actual NVIDIA GPU detection and probe validation without a GPU."""

from __future__ import annotations

import subprocess
from typing import Any

import pytest

from tools.release_acceptance.errors import ReleaseAcceptanceError
from tools.release_acceptance.gpu_identity import (
    parse_nvidia_smi_output,
    query_nvidia_gpu,
    validate_gpu_probe_payload,
)


def _completed(returncode: int, stdout: str, stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def _payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "blender_version": "5.1.2",
        "is_nvidia_discrete": True,
        "is_software_fallback": False,
        "gpu_renderer": "NVIDIA GeForce RTX 4090 Laptop GPU/PCIe/SSE2",
    }
    payload.update(overrides)
    return payload


def test_parse_nvidia_smi_output_accepts_any_nvidia_model_and_rejects_empty() -> None:
    parsed = parse_nvidia_smi_output(
        "NVIDIA GeForce RTX 4090 Laptop GPU, 550.54.14, 16384 MiB\n"
        "NVIDIA GeForce RTX 3050, 550.54.14, 8192 MiB\n"
    )
    assert parsed["name"] == "NVIDIA GeForce RTX 4090 Laptop GPU"
    assert parsed["driver_version"] == "550.54.14"
    assert parsed["memory_total"] == "16384 MiB"
    assert len(parsed["gpus"]) == 2
    with pytest.raises(ReleaseAcceptanceError, match="No NVIDIA GPU"):
        parse_nvidia_smi_output("\n")
    with pytest.raises(ReleaseAcceptanceError, match="Unparseable nvidia-smi"):
        parse_nvidia_smi_output("only-a-name\n")


def test_query_nvidia_gpu_fails_when_command_fails_or_returns_no_gpu() -> None:
    def _failing(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        return _completed(9, "", "NVIDIA-SMI has failed")

    def _empty(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        return _completed(0, "  \n")

    def _working(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        assert "nvidia-smi" in command
        return _completed(0, "NVIDIA RTX A6000, 560.1, 49152 MiB\n")

    def _missing(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("nvidia-smi not installed")

    with pytest.raises(ReleaseAcceptanceError, match="No NVIDIA GPU available"):
        query_nvidia_gpu(runner=_failing)
    with pytest.raises(ReleaseAcceptanceError, match="No NVIDIA GPU available"):
        query_nvidia_gpu(runner=_empty)
    with pytest.raises(ReleaseAcceptanceError, match="No NVIDIA GPU available"):
        query_nvidia_gpu(runner=_missing)
    assert query_nvidia_gpu(runner=_working)["name"] == "NVIDIA RTX A6000"


def test_gpu_probe_validation_accepts_any_nvidia_gpu_and_rejects_fallbacks() -> None:
    detected = parse_nvidia_smi_output("NVIDIA GeForce RTX 4090, 550.54.14, 16384 MiB\n")
    validated = validate_gpu_probe_payload(_payload(), detected)
    assert validated["gpu_renderer"].startswith("NVIDIA GeForce RTX 4090")
    assert validated["detected_gpu"]["name"] == "NVIDIA GeForce RTX 4090"

    with pytest.raises(ReleaseAcceptanceError, match="not 5.x"):
        validate_gpu_probe_payload(_payload(blender_version="4.5.0"), detected)
    with pytest.raises(ReleaseAcceptanceError, match="discrete NVIDIA"):
        validate_gpu_probe_payload(_payload(is_nvidia_discrete=False), detected)
    with pytest.raises(ReleaseAcceptanceError, match="discrete NVIDIA"):
        validate_gpu_probe_payload(_payload(is_software_fallback=True), detected)
    with pytest.raises(ReleaseAcceptanceError, match="not an NVIDIA GPU"):
        validate_gpu_probe_payload(_payload(gpu_renderer="llvmpipe (LLVM 18)"), detected)
    with pytest.raises(ReleaseAcceptanceError, match="No NVIDIA GPU identity"):
        validate_gpu_probe_payload(_payload(), {"name": ""})
