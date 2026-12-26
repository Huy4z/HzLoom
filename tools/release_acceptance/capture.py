"""Capture previews, render outputs, keyframes, media metrics, and image analytics."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tools.release_acceptance.errors import ReleaseAcceptanceError
from tools.release_acceptance.http_client import assert_status, request_json
from tools.release_acceptance.media_metrics import extract_keyframes, probe_metrics
from tools.release_acceptance.release_inputs import sha256_file
from tools.release_acceptance.workspace import ReleaseWorkspace


def _write_artifact(path: Path, data: bytes) -> dict[str, Any]:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return {
        "path": str(path),
        "sha256": sha256_file(path),
        "size_bytes": path.stat().st_size,
    }


def capture_preview_png(
    ws: ReleaseWorkspace,
    *,
    name: str,
    project_id: str,
    payload: dict[str, Any],
    dest_path: Path,
    base_url: str | None = None,
) -> dict[str, Any]:
    """Request a single-frame preview and save the returned PNG artifact."""
    base = base_url or ws.base_url()
    response = assert_status(
        request_json(
            "POST",
            f"{base}/api/projects/{project_id}/preview/frame",
            payload=payload,
            timeout=180.0,
        ),
        200,
        context=f"preview frame {name}",
    )
    body = response.json()
    url = str(body.get("url", ""))
    if not url:
        raise ReleaseAcceptanceError(f"Preview response missing url for {name}: {body}")
    download = assert_status(
        ws.http_bytes(url, timeout=120.0, base_url=base),
        200,
        context=f"download preview {name}",
    )
    if not download.body.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ReleaseAcceptanceError(f"Preview download is not PNG for {name}: {url}")
    artifact = _write_artifact(dest_path, download.body)
    artifact["url"] = url
    artifact["cache_key"] = body.get("cache_key")
    artifact["cache_hit"] = body.get("cache_hit")
    return artifact


def download_render_output(
    ws: ReleaseWorkspace,
    *,
    name: str,
    state: dict[str, Any],
    dest_path: Path,
    base_url: str | None = None,
) -> dict[str, Any]:
    """Download a completed render's published MP4 via its public output URL."""
    output_url = state.get("output_url")
    if not output_url:
        raise ReleaseAcceptanceError(f"Completed render {name} has no output_url: {state}")
    base = base_url or ws.base_url()
    download = assert_status(
        ws.http_bytes(str(output_url), timeout=120.0, base_url=base),
        200,
        context=f"download output {name}",
    )
    if b"ftyp" not in download.body[:64]:
        raise ReleaseAcceptanceError(f"Downloaded output is not MP4 for {name}: {output_url}")
    artifact = _write_artifact(dest_path, download.body)
    artifact["url"] = str(output_url)
    artifact["content_type"] = download.headers.get("content-type")
    return artifact


def capture_image_metrics(
    ws: ReleaseWorkspace,
    *,
    name: str,
    image_path: Path,
) -> dict[str, Any]:
    """Run installed-package image metrics on a rendered PNG."""
    return ws.probe(
        "image-metrics",
        ["--image", str(image_path)],
        name=name,
    )


def _alignment_arguments(source_audio: Path, mp4_path: Path, duration: float) -> list[str]:
    position = round(max(0.05, min(0.5, duration * 0.5)), 3)
    window = round(max(0.04, min(0.2, duration / 5.0)), 3)
    max_offset = round(max(0.01, min(0.08, duration / 12.0)), 3)
    return [
        "--source",
        str(source_audio),
        "--video",
        str(mp4_path),
        "--positions",
        str(position),
        "--window-sec",
        str(window),
        "--max-offset-sec",
        str(max_offset),
    ]


def _verify_alignment(
    ws: ReleaseWorkspace,
    *,
    name: str,
    source_audio: Path,
    mp4_path: Path,
    duration: float,
    fps: int,
) -> dict[str, Any]:
    alignment = ws.probe(
        "audio-align",
        _alignment_arguments(source_audio, mp4_path, duration),
        name=f"{name}-audio-align",
    )
    positions = alignment.get("positions") or []
    if not positions:
        raise ReleaseAcceptanceError(f"Audio alignment produced no positions for {name}")
    position = positions[0]
    offset_limit_ms = 1000.0 / float(fps) + 2.0
    if position["similarity"] <= 0.9 or abs(position["audio_offset_ms"]) > offset_limit_ms:
        raise ReleaseAcceptanceError(
            f"Audio alignment failed for {name}: {position} (limit {offset_limit_ms:.2f}ms)"
        )
    return {
        "positions": positions,
        "offset_limit_ms": round(offset_limit_ms, 3),
        "passed": True,
        "evidence": alignment["evidence"],
    }


def verify_media_artifact(
    ws: ReleaseWorkspace,
    *,
    name: str,
    mp4_path: Path,
    source_audio: Path,
    width: int,
    height: int,
    fps: int,
    duration: float,
    screenshot_dir: Path,
) -> dict[str, Any]:
    """Run ffprobe, installed media validation, audio alignment, and keyframe extraction."""
    media_dir = ws.media_dir / name
    metrics = probe_metrics(
        mp4_path,
        raw_json_path=media_dir / "ffprobe.json",
        metrics_path=media_dir / "media_metrics.json",
    )
    media_check = ws.probe(
        "media-check",
        [
            "--media",
            str(mp4_path),
            "--expected-width",
            str(width),
            "--expected-height",
            str(height),
            "--expected-fps",
            str(fps),
            "--expected-duration",
            str(duration),
        ],
        name=f"{name}-media-check",
    )
    alignment = _verify_alignment(
        ws,
        name=name,
        source_audio=source_audio,
        mp4_path=mp4_path,
        duration=duration,
        fps=fps,
    )
    frames = extract_keyframes(mp4_path, duration, screenshot_dir)
    return {
        "metrics": metrics,
        "installed_validation": media_check["media"],
        "decoded": media_check["decoded"],
        "audio_alignment": alignment,
        "keyframes": frames,
        "artifacts": [
            str(media_dir / "ffprobe.json"),
            str(media_dir / "media_metrics.json"),
            str(ws.probes_dir / f"{name}-media-check.json"),
            str(ws.probes_dir / f"{name}-audio-align.json"),
            *[frame["path"] for frame in frames],
        ],
    }
