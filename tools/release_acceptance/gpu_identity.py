"""Detect and validate the actual NVIDIA GPU instead of assuming a specific model."""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from typing import Any

from tools.release_acceptance.errors import ReleaseAcceptanceError

_NVIDIA_SMI_QUERY = [
    "nvidia-smi",
    "--query-gpu=name,driver_version,memory.total",
    "--format=csv,noheader",
]
CommandRunner = Callable[..., Any]


def parse_nvidia_smi_output(text: str) -> dict[str, Any]:
    """Parse nvidia-smi CSV rows into recorded GPU identity metadata, failing when empty."""
    rows = [line.strip() for line in text.splitlines() if line.strip()]
    if not rows:
        raise ReleaseAcceptanceError("No NVIDIA GPU detected by nvidia-smi")
    gpus: list[dict[str, str]] = []
    for line in rows:
        parts = [part.strip() for part in line.split(",")]
        name = parts[0] if parts else ""
        if len(parts) < 3 or not name:
            raise ReleaseAcceptanceError(f"Unparseable nvidia-smi output row: {line!r}")
        gpus.append({"name": name, "driver_version": parts[1], "memory_total": parts[2]})
    primary = gpus[0]
    return {
        "name": primary["name"],
        "driver_version": primary["driver_version"],
        "memory_total": primary["memory_total"],
        "gpus": gpus,
    }


def query_nvidia_gpu(*, runner: CommandRunner = subprocess.run) -> dict[str, Any]:
    """Query nvidia-smi for the local GPU and fail closed when unavailable."""
    try:
        proc = runner(_NVIDIA_SMI_QUERY, capture_output=True, text=True, check=False)
    except OSError as exc:
        raise ReleaseAcceptanceError(f"No NVIDIA GPU available: {exc}") from exc
    output = (getattr(proc, "stdout", "") or "").strip()
    if proc.returncode != 0 or not output:
        detail = (getattr(proc, "stderr", "") or output or "nvidia-smi failed").strip()
        raise ReleaseAcceptanceError(f"No NVIDIA GPU available: {detail}")
    return parse_nvidia_smi_output(output)


def validate_gpu_probe_payload(
    payload: dict[str, Any], detected_gpu: dict[str, Any]
) -> dict[str, Any]:
    """Validate CLI GPU probe output against detected hardware without model assumptions."""
    blender_version = str(payload.get("blender_version", ""))
    renderer = str(payload.get("gpu_renderer", ""))
    vendor = str(payload.get("gpu_vendor", ""))
    gpu_name = str(detected_gpu.get("name", ""))
    if not blender_version.startswith("5."):
        raise ReleaseAcceptanceError(f"Blender version not 5.x: {payload}")
    if not payload.get("is_nvidia_discrete") or payload.get("is_software_fallback"):
        raise ReleaseAcceptanceError(f"GPU probe failed discrete NVIDIA check: {payload}")
    if not gpu_name:
        raise ReleaseAcceptanceError("No NVIDIA GPU identity detected for GPU probe validation")
    if "NVIDIA" not in f"{renderer} {vendor}".upper():
        raise ReleaseAcceptanceError(f"GPU renderer is not an NVIDIA GPU: {payload}")
    return {
        "detected_gpu": detected_gpu,
        "gpu_renderer": renderer,
        "blender_version": blender_version,
    }
