"""Blender 5.x discovery and explicit NVIDIA discrete GPU enforcement."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from collections.abc import Mapping
from pathlib import Path

from hzloom.models import GpuProbeResult

SOFTWARE_RENDERER_MARKERS = ("llvmpipe", "softpipe", "swiftshader", "swrast", "mesa offscreen")
NVIDIA_EGL_VENDOR_FILE = "/usr/share/glvnd/egl_vendor.d/10_nvidia.json"
NVIDIA_VULKAN_ICD_FILE = "/usr/share/vulkan/icd.d/nvidia_icd.json"
PROBE_MARKER = "__HZLOOM_GPU_PROBE__="


class BlenderGpuError(RuntimeError):
    """Raised when Blender 5.x or discrete NVIDIA GPU execution cannot be verified."""


def build_nvidia_gpu_env(base_env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return process environment locking headless Blender rendering onto the NVIDIA dGPU."""
    env = dict(os.environ if base_env is None else base_env)

    local_bin = str(Path.home() / ".local" / "bin")
    existing_path = env.get("PATH", "")
    if local_bin not in existing_path.split(os.pathsep):
        env["PATH"] = f"{local_bin}{os.pathsep}{existing_path}" if existing_path else local_bin

    env["__NV_PRIME_RENDER_OFFLOAD"] = "1"
    env["__GLX_VENDOR_LIBRARY_NAME"] = "nvidia"
    env["__EGL_VENDOR_LIBRARY_FILENAMES"] = NVIDIA_EGL_VENDOR_FILE
    env["VK_DRIVER_FILES"] = NVIDIA_VULKAN_ICD_FILE
    env.setdefault("CUDA_VISIBLE_DEVICES", "0")
    return env


def _require_executable(candidate: str, source_label: str) -> str:
    path = Path(candidate).expanduser()
    if path.is_file() and os.access(path, os.X_OK):
        return str(path.resolve())
    raise BlenderGpuError(
        f"Configured Blender executable ({source_label}) is not valid: {candidate}"
    )


def find_blender_executable(explicit_path: str | None = None) -> str:
    """Locate Blender 5.x; fail immediately if an explicit override or env path is invalid."""
    if explicit_path is not None:
        return _require_executable(explicit_path, "--blender")

    env_blender = os.environ.get("HZLOOM_BLENDER_BIN")
    if env_blender:
        return _require_executable(env_blender, "HZLOOM_BLENDER_BIN")

    candidates: list[str] = []
    local_bin = Path.home() / ".local" / "bin" / "blender"
    if local_bin.exists():
        candidates.append(str(local_bin))

    which_blender = shutil.which("blender")
    if which_blender:
        candidates.append(which_blender)

    for candidate in candidates:
        path = Path(candidate).expanduser()
        if path.is_file() and os.access(path, os.X_OK):
            return str(path.resolve())

    raise BlenderGpuError(
        "Blender executable not found. Install Blender 5.x or set HZLOOM_BLENDER_BIN."
    )


def validate_gpu_probe(result: GpuProbeResult) -> GpuProbeResult:
    """Validate that Blender 5.x executed on an NVIDIA discrete GPU without software fallback."""
    if not result.blender_version.startswith("5."):
        raise BlenderGpuError(
            f"Expected Blender 5.x, found {result.blender_version!r} at {result.blender_path}"
        )
    if result.is_software_fallback:
        raise BlenderGpuError(f"Blender fell back to software rendering: {result.gpu_renderer!r}")
    if not result.is_nvidia_discrete:
        raise BlenderGpuError(
            f"Blender did not run on NVIDIA discrete GPU (vendor={result.gpu_vendor!r}, "
            f"renderer={result.gpu_renderer!r})"
        )
    return result


def parse_gpu_probe_stdout(
    stdout: str,
    blender_path: str,
    *,
    marker: str = PROBE_MARKER,
) -> GpuProbeResult:
    """Parse and validate a Blender headless GPU diagnostic payload from stdout."""
    payload: dict[str, str] | None = None
    for line in stdout.splitlines():
        if marker in line:
            raw_json = line.split(marker, maxsplit=1)[1].strip()
            payload = json.loads(raw_json)
            break

    if payload is None:
        raise BlenderGpuError(
            f"Blender did not emit GPU diagnostic payload ({marker}).\nSTDOUT:\n{stdout[-1500:]}"
        )

    renderer_lower = payload["gpu_renderer"].lower()
    vendor_lower = payload["gpu_vendor"].lower()
    is_software = any(m in renderer_lower for m in SOFTWARE_RENDERER_MARKERS)
    is_nvidia = (
        ("nvidia" in renderer_lower or "nvidia" in vendor_lower)
        and not is_software
        and "amd" not in renderer_lower
        and "radeon" not in renderer_lower
    )

    result = GpuProbeResult(
        blender_path=blender_path,
        blender_version=payload["blender_version"],
        gpu_backend=payload["gpu_backend"],
        gpu_renderer=payload["gpu_renderer"],
        gpu_vendor=payload["gpu_vendor"],
        is_nvidia_discrete=is_nvidia,
        is_software_fallback=is_software,
    )
    return validate_gpu_probe(result)


def probe_blender_gpu(
    blender_path: str | None = None,
    gpu_backend: str = "opengl",
    timeout_sec: int = 60,
) -> GpuProbeResult:
    """Execute a minimal headless EEVEE render in Blender 5.x and verify the active GPU."""
    resolved_blender = find_blender_executable(blender_path)
    env = build_nvidia_gpu_env()

    with tempfile.TemporaryDirectory(prefix="hzloom_gpu_probe_") as tmpdir:
        out_png = str(Path(tmpdir) / "probe.png")
        expr = (
            "import bpy, gpu, json; "
            "s = bpy.context.scene; "
            "s.render.engine = 'BLENDER_EEVEE'; "
            "s.render.resolution_x = 64; "
            "s.render.resolution_y = 64; "
            "s.eevee.taa_render_samples = 1; "
            f"s.render.filepath = {out_png!r}; "
            "bpy.ops.render.render(write_still=True); "
            "payload = {"
            "'blender_version': bpy.app.version_string, "
            "'gpu_backend': str(gpu.platform.backend_type_get()), "
            "'gpu_renderer': str(gpu.platform.renderer_get()), "
            "'gpu_vendor': str(gpu.platform.vendor_get())"
            "}; "
            f"print({PROBE_MARKER!r} + json.dumps(payload))"
        )

        cmd = [
            resolved_blender,
            "--background",
            "--factory-startup",
            "--python-exit-code",
            "1",
            "--gpu-backend",
            gpu_backend,
            "--python-expr",
            expr,
        ]
        proc = subprocess.run(
            cmd,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
        if proc.returncode != 0:
            raise BlenderGpuError(
                f"Blender GPU probe exited with code {proc.returncode}:\n"
                f"{proc.stderr or proc.stdout}"
            )

    return parse_gpu_probe_stdout(proc.stdout, resolved_blender, marker=PROBE_MARKER)
