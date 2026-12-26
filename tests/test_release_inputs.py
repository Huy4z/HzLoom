"""Tests for fixture copy integrity, synthetic media, and staged image metrics."""

from __future__ import annotations

import hashlib
import json
import subprocess
import wave
from pathlib import Path

import pytest
from PIL import Image

from tools.release_acceptance.errors import ReleaseAcceptanceError
from tools.release_acceptance.release_inputs import (
    copy_legacy_fixtures,
    copy_reference_fixtures,
    verify_fixture_manifest,
    verify_reference_manifest,
    write_synthetic_wav,
)
from tools.release_acceptance.staged_probe import main as probe_main


def _write(path: Path, content: str | bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_legacy_fixture(root: Path) -> Path:
    case = root / "cases" / "case-a"
    _write(case / "project.json", '{"project_id": "case-a"}\n')
    _write(case / "notes.md", "notes\n")
    manifest = {
        "baseline_commit": "329f6f3",
        "files": {
            "cases/case-a/project.json": _sha(case / "project.json"),
            "cases/case-a/notes.md": _sha(case / "notes.md"),
        },
        "project_ids": ["case-a"],
    }
    _write(root / "MANIFEST.json", json.dumps(manifest, indent=2))
    return root


def test_legacy_fixture_manifest_verification_and_safe_copy(tmp_path: Path) -> None:
    source = _make_legacy_fixture(tmp_path / "source")
    assert verify_fixture_manifest(source)["project_ids"] == ["case-a"]
    copy = copy_legacy_fixtures(source, tmp_path / "dest" / "projects")
    assert (Path(copy["projects_dir"]) / "case-a" / "project.json").is_file()
    assert copy["project_ids"] == ["case-a"]

    _write(source / "cases" / "case-a" / "notes.md", "tampered\n")
    with pytest.raises(ReleaseAcceptanceError, match="fixture checksum mismatch"):
        verify_fixture_manifest(source)
    with pytest.raises(ReleaseAcceptanceError, match="fixture checksum mismatch"):
        copy_legacy_fixtures(source, tmp_path / "dest2")


def test_reference_media_manifest_copy_and_extra_file_detection(tmp_path: Path) -> None:
    source = tmp_path / "reference"
    _write(source / "a.png", b"png-data")
    manifest = {"a.png": _sha(source / "a.png")}
    _write(source / "MANIFEST.json", json.dumps(manifest))
    assert verify_reference_manifest(source) == manifest
    copied = copy_reference_fixtures(source, tmp_path / "copied")
    assert (Path(copied["dest_dir"]) / "a.png").read_bytes() == b"png-data"
    _write(source / "extra.png", b"extra")
    with pytest.raises(ReleaseAcceptanceError, match="reference media"):
        verify_reference_manifest(source)


def test_synthetic_wav_is_deterministic_and_readable(tmp_path: Path) -> None:
    first = write_synthetic_wav(tmp_path / "one.wav", duration_sec=1.0)
    second = write_synthetic_wav(tmp_path / "two.wav", duration_sec=1.0)
    assert first["sha256"] == second["sha256"]
    with wave.open(str(tmp_path / "one.wav"), "rb") as handle:
        assert (handle.getnchannels(), handle.getframerate(), handle.getsampwidth()) == (
            2,
            44100,
            2,
        )
        assert handle.getnframes() == 44100
        assert any(handle.readframes(1000))
    with pytest.raises(ReleaseAcceptanceError, match="duration"):
        write_synthetic_wav(tmp_path / "bad.wav", duration_sec=0.0)


def test_staged_probe_image_metrics_finds_green_marker_and_centroid(tmp_path: Path) -> None:
    image_path = tmp_path / "marker.png"
    image = Image.new("RGB", (100, 100), (10, 20, 30))
    for x in range(5, 25):
        for y in range(40, 60):
            image.putpixel((x, y), (0, 240, 0))
    image.save(image_path)
    output = tmp_path / "metrics.json"
    assert probe_main(["image-metrics", "--image", str(image_path), "--output", str(output)]) == 0
    metrics = json.loads(output.read_text(encoding="utf-8"))
    assert metrics["width"] == 100 and metrics["height"] == 100
    assert metrics["green_dominant"] is True
    assert metrics["green_pixel_count"] == 400
    assert 0.10 <= metrics["green_centroid_x"] <= 0.20
    assert 0.45 <= metrics["green_centroid_y"] <= 0.55


def test_staged_probe_audio_align_uses_normalized_correlation(tmp_path: Path) -> None:
    wav = write_synthetic_wav(tmp_path / "tone.wav", duration_sec=1.0)
    encoded = tmp_path / "tone.m4a"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", wav["path"], "-c:a", "aac", str(encoded)],
        check=True,
        timeout=30,
    )
    output = tmp_path / "align.json"
    code = probe_main(
        [
            "audio-align",
            "--source",
            str(wav["path"]),
            "--video",
            str(encoded),
            "--positions",
            "0.5",
            "--window-sec",
            "0.2",
            "--max-offset-sec",
            "0.05",
            "--output",
            str(output),
        ]
    )
    assert code == 0
    position = json.loads(output.read_text(encoding="utf-8"))["positions"][0]
    assert abs(position["audio_offset_ms"]) <= 2.0
    assert position["similarity"] > 0.99
