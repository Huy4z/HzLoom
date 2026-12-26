"""Fixture integrity checks, isolated fixture copies, and deterministic synthetic audio."""

from __future__ import annotations

import hashlib
import json
import math
import shutil
import struct
import wave
from pathlib import Path
from typing import Any

from tools.release_acceptance.errors import ReleaseAcceptanceError


def sha256_file(path: Path) -> str:
    """Return SHA-256 hex digest for a file."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _tree_hashes(root: Path, *, exclude: set[str] | None = None) -> dict[str, str]:
    excluded = exclude or set()
    return {
        path.relative_to(root).as_posix(): sha256_file(path)
        for path in sorted(root.rglob("*"))
        if path.is_file() and path.relative_to(root).as_posix() not in excluded
    }


def verify_fixture_manifest(fixture_root: str | Path) -> dict[str, Any]:
    """Verify legacy fixture files against MANIFEST.json and reject any drift."""
    root = Path(fixture_root)
    manifest_path = root / "MANIFEST.json"
    if not manifest_path.is_file():
        raise ReleaseAcceptanceError(f"Fixture manifest missing: {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    recorded = manifest.get("files")
    if not isinstance(recorded, dict):
        raise ReleaseAcceptanceError("Fixture manifest missing files map")
    cases_root = root / "cases"
    actual = (
        {f"cases/{rel}": digest for rel, digest in _tree_hashes(cases_root).items()}
        if cases_root.is_dir()
        else {}
    )
    if actual != recorded:
        changed = sorted(key for key in set(actual) & set(recorded) if actual[key] != recorded[key])
        raise ReleaseAcceptanceError(
            f"fixture checksum mismatch under {cases_root}: "
            f"missing={sorted(set(recorded) - set(actual))[:5]}, "
            f"unexpected={sorted(set(actual) - set(recorded))[:5]}, "
            f"changed={changed[:5]}"
        )
    return manifest


def verify_reference_manifest(reference_root: str | Path) -> dict[str, str]:
    """Verify retained reference-media files against their MANIFEST.json."""
    root = Path(reference_root)
    manifest_path = root / "MANIFEST.json"
    if not manifest_path.is_file():
        raise ReleaseAcceptanceError(f"Reference media manifest missing: {manifest_path}")
    recorded = json.loads(manifest_path.read_text(encoding="utf-8"))
    actual = _tree_hashes(root, exclude={"MANIFEST.json"})
    if actual != recorded:
        raise ReleaseAcceptanceError(
            f"reference media manifest mismatch: expected {sorted(recorded)}, got {sorted(actual)}"
        )
    return {str(key): str(value) for key, value in recorded.items()}


def copy_legacy_fixtures(
    source_root: str | Path,
    dest_projects_dir: str | Path,
    *,
    project_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Verify and copy legacy project fixtures into an isolated projects directory."""
    source = Path(source_root)
    manifest = verify_fixture_manifest(source)
    cases = source / "cases"
    selected = project_ids or [str(item) for item in manifest.get("project_ids", [])]
    dest = Path(dest_projects_dir)
    dest.mkdir(parents=True, exist_ok=True)
    for project_id in selected:
        target = dest / project_id
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(cases / project_id, target)
    return {
        "source": str(source),
        "projects_dir": str(dest),
        "project_ids": selected,
        "source_manifest_sha256": sha256_file(source / "MANIFEST.json"),
        "files": _tree_hashes(dest),
    }


def copy_reference_fixtures(source_root: str | Path, dest_dir: str | Path) -> dict[str, Any]:
    """Verify and copy reference media fixtures into an isolated directory."""
    source = Path(source_root)
    manifest = verify_reference_manifest(source)
    target = Path(dest_dir)
    target.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, target, dirs_exist_ok=True)
    return {
        "source": str(source),
        "dest_dir": str(target),
        "manifest_sha256": sha256_file(source / "MANIFEST.json"),
        "files": manifest,
    }


def write_synthetic_wav(
    path: str | Path,
    *,
    duration_sec: float = 1.0,
    sample_rate: int = 44100,
    freq_hz: float = 220.0,
) -> dict[str, Any]:
    """Write a deterministic beat-modulated stereo PCM16 WAV for clean-env tests."""
    if duration_sec <= 0:
        raise ReleaseAcceptanceError(f"synthetic wav duration must be positive, got {duration_sec}")
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    samples = int(round(duration_sec * sample_rate))
    frames = bytearray()
    noise_state = 0x12345678
    for index in range(samples):
        t = index / sample_rate
        beat = 0.55 + 0.45 * math.exp(-((t % 0.5) * 8.0))
        value = beat * 0.32 * math.sin(2.0 * math.pi * freq_hz * t)
        value += 0.12 * math.sin(2.0 * math.pi * (freq_hz * 2.5) * t)
        noise_state = (1103515245 * noise_state + 12345) & 0x7FFFFFFF
        value += 0.055 * ((noise_state >> 8) / float(0x7FFFFF) - 0.5)
        pcm = int(max(-0.98, min(0.98, value)) * 32767)
        frames.extend(struct.pack("<hh", pcm, pcm))
    with wave.open(str(target), "wb") as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(bytes(frames))
    return {
        "path": str(target),
        "duration_sec": duration_sec,
        "sample_rate": sample_rate,
        "channels": 2,
        "size_bytes": target.stat().st_size,
        "sha256": sha256_file(target),
    }
