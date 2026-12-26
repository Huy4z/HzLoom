"""Tests for release HTTP client helpers and ffprobe/keyframe media metrics."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from tools.release_acceptance.errors import ReleaseAcceptanceError
from tools.release_acceptance.http_client import (
    assert_status,
    get_bytes,
    request_json,
    request_multipart,
    wait_for_render_progress,
    wait_for_render_terminal,
)
from tools.release_acceptance.media_metrics import (
    extract_keyframe,
    extract_keyframes,
    probe_metrics,
    summarize_probe,
)

REFERENCE_MP4 = Path(__file__).resolve().parent / "fixtures" / "reference-media" / "anime-short.mp4"


class _TestState:
    polls = 0


class _Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, payload: object) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path == "/json":
            self._send(200, {"ok": True})
        elif self.path == "/missing":
            self._send(404, {"detail": "nope"})
        elif self.path == "/api/projects/pid/render":
            _TestState.polls += 1
            status = "rendering_frames" if _TestState.polls < 3 else "completed"
            self._send(
                200, {"render_state": {"status": status, "completed_frames": _TestState.polls}}
            )
        elif self.path.startswith("/bytes/"):
            data = b"binary-payload"
            self.send_response(200)
            self.send_header("content-type", "image/png")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        else:
            self._send(404, {"detail": "unknown"})

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length", "0"))
        raw = self.rfile.read(length)
        if self.path == "/echo":
            self._send(200, {"echo": json.loads(raw.decode("utf-8"))})
        elif self.path == "/upload":
            self._send(
                200,
                {
                    "content_type": self.headers.get("content-type", ""),
                    "has_audio": b'filename="tone.wav"' in raw and b"AUDIO-BYTES" in raw,
                    "has_analyze": b"auto_analyze" in raw and b"true" in raw,
                },
            )
        else:
            self._send(404, {"detail": "unknown"})

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture()
def base_url() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_http_json_json_error_binary_and_multipart_helpers(base_url: str) -> None:
    ok = request_json("GET", f"{base_url}/json")
    assert ok.status == 200 and ok.json() == {"ok": True}
    missing = request_json("GET", f"{base_url}/missing")
    assert missing.status == 404 and missing.json() == {"detail": "nope"}
    echo = request_json("POST", f"{base_url}/echo", payload={"hello": "world"})
    assert echo.json() == {"echo": {"hello": "world"}}
    raw = get_bytes(f"{base_url}/bytes/x.png")
    assert raw.status == 200 and raw.body == b"binary-payload"
    upload = request_multipart(
        f"{base_url}/upload",
        fields={"auto_analyze": "true"},
        files={"audio": ("tone.wav", b"AUDIO-BYTES", "audio/wav")},
    )
    body = upload.json()
    assert upload.status == 200 and body["has_audio"] and body["has_analyze"]


def test_wait_for_render_progress_and_terminal_fail_closed(base_url: str) -> None:
    _TestState.polls = 0
    state = wait_for_render_progress(base_url, "pid", min_frames=2, timeout_sec=5.0, poll_sec=0.01)
    assert state["status"] == "rendering_frames" and state["completed_frames"] >= 2
    final = wait_for_render_terminal(base_url, "pid", timeout_sec=5.0, poll_sec=0.01)
    assert final["status"] == "completed"
    assert_status(request_json("GET", f"{base_url}/missing"), [200, 404])
    with pytest.raises(ReleaseAcceptanceError, match="expected status"):
        assert_status(request_json("GET", f"{base_url}/missing"), [200])
    with pytest.raises(ReleaseAcceptanceError, match="HTTP request failed"):
        request_json("GET", "http://127.0.0.1:1/unreachable", timeout=0.2)


def test_summarize_probe_extracts_duration_fps_and_av_sync(tmp_path: Path) -> None:
    result = probe_metrics(
        REFERENCE_MP4,
        raw_json_path=tmp_path / "ffprobe.json",
        metrics_path=tmp_path / "metrics.json",
    )
    assert result["width"] == 640 and result["height"] == 360
    assert result["fps"] == 24.0
    assert result["video_codec"] == "h264"
    assert result["audio_codec"] == "aac"
    assert result["nb_video_frames"] == 24
    assert result["av_sync_delta_sec"] is not None
    assert result["av_sync_delta_sec"] <= 0.02
    assert (tmp_path / "ffprobe.json").is_file()
    assert json.loads((tmp_path / "metrics.json").read_text())["duration_sec"] == 1.0
    with pytest.raises(ReleaseAcceptanceError, match="ffprobe failed"):
        summarize_probe({"format": {}, "streams": []})


def test_extract_keyframes_writes_pngs_with_checksums(tmp_path: Path) -> None:
    frames = extract_keyframes(REFERENCE_MP4, 1.0, tmp_path / "keyframes")
    assert [frame["label"] for frame in frames] == ["start", "mid", "end"]
    for frame in frames:
        path = Path(frame["path"])
        assert path.is_file() and path.stat().st_size > 1000
        assert frame["sha256"] and frame["time_sec"] > 0
    single = extract_keyframe(REFERENCE_MP4, 0.5, tmp_path / "single.png")
    assert Path(single["path"]).is_file() and single["sha256"]
    with pytest.raises(ReleaseAcceptanceError, match="ffmpeg keyframe extraction failed"):
        extract_keyframe(tmp_path / "missing.mp4", 0.5, tmp_path / "missing.png")
