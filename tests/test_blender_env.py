"""Tests for Blender 5.x discovery and explicit NVIDIA RTX 4060 GPU verification seam."""

from __future__ import annotations

import pytest

from hzloom.blender_env import (
    BlenderGpuError,
    build_nvidia_gpu_env,
    find_blender_executable,
    probe_blender_gpu,
    validate_gpu_probe,
)
from hzloom.models import GpuProbeResult


def test_build_nvidia_gpu_env_locks_discrete_gpu_and_preserves_base_env() -> None:
    base = {"PATH": "/usr/bin", "HOME": "/home/tester"}
    env = build_nvidia_gpu_env(base_env=base)

    assert env["HOME"] == "/home/tester"
    assert env["__NV_PRIME_RENDER_OFFLOAD"] == "1"
    assert env["__GLX_VENDOR_LIBRARY_NAME"] == "nvidia"
    assert env["__EGL_VENDOR_LIBRARY_FILENAMES"].endswith("10_nvidia.json")
    assert env["VK_DRIVER_FILES"].endswith("nvidia_icd.json")
    assert env["CUDA_VISIBLE_DEVICES"] == "0"


def test_validate_gpu_probe_rejects_software_and_igpu_fallbacks() -> None:
    igpu = GpuProbeResult(
        blender_path="/usr/bin/blender",
        blender_version="5.1.2",
        gpu_backend="OPENGL",
        gpu_renderer="AMD Radeon Graphics (radeonsi, raphael_mendocino)",
        gpu_vendor="AMD",
        is_nvidia_discrete=False,
        is_software_fallback=False,
    )
    with pytest.raises(BlenderGpuError, match="NVIDIA"):
        validate_gpu_probe(igpu)

    sw = GpuProbeResult(
        blender_path="/usr/bin/blender",
        blender_version="5.1.2",
        gpu_backend="OPENGL",
        gpu_renderer="llvmpipe (LLVM 19.1.0, 256 bits)",
        gpu_vendor="Mesa",
        is_nvidia_discrete=False,
        is_software_fallback=True,
    )
    with pytest.raises(BlenderGpuError, match="software"):
        validate_gpu_probe(sw)


def test_validate_gpu_probe_rejects_non_blender_5() -> None:
    old_blender = GpuProbeResult(
        blender_path="/usr/bin/blender",
        blender_version="4.3.2",
        gpu_backend="OPENGL",
        gpu_renderer="NVIDIA GeForce RTX 4060 Laptop GPU/PCIe/SSE2",
        gpu_vendor="NVIDIA Corporation",
        is_nvidia_discrete=True,
        is_software_fallback=False,
    )
    with pytest.raises(BlenderGpuError, match="Blender 5"):
        validate_gpu_probe(old_blender)


def test_find_blender_executable_fails_loudly_on_invalid_explicit_override() -> None:
    with pytest.raises(BlenderGpuError, match="not valid"):
        find_blender_executable(explicit_path="/nonexistent/path/to/blender")


@pytest.mark.gpu
def test_real_blender_5x_runs_headless_on_rtx_4060() -> None:
    blender_path = find_blender_executable()
    result = probe_blender_gpu(blender_path=blender_path)

    assert result.blender_version.startswith("5.")
    assert result.is_nvidia_discrete is True
    assert result.is_software_fallback is False
    assert "NVIDIA" in result.gpu_renderer.upper()
    assert "RTX 4060" in result.gpu_renderer.upper()
