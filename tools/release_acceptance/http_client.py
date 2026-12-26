"""Standard-library JSON, multipart, media download, and render polling HTTP helpers."""

from __future__ import annotations

import json
import secrets
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from tools.release_acceptance.errors import ReleaseAcceptanceError

TERMINAL_RENDER_STATUSES = {"completed", "failed", "cancelled"}


@dataclass(frozen=True)
class HttpResult:
    """Captured HTTP response status, headers, and body bytes."""

    status: int
    headers: dict[str, str]
    body: bytes

    def json(self) -> Any:
        """Decode the response body as JSON."""
        return json.loads(self.body.decode("utf-8")) if self.body else None


def _request(
    method: str,
    url: str,
    *,
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 30.0,
) -> HttpResult:
    request = urllib.request.Request(url, data=data, method=method.upper(), headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return HttpResult(
                status=int(response.status),
                headers={key.lower(): value for key, value in response.headers.items()},
                body=response.read(),
            )
    except urllib.error.HTTPError as exc:
        return HttpResult(
            status=int(exc.code),
            headers={key.lower(): value for key, value in exc.headers.items()},
            body=exc.read(),
        )
    except (OSError, urllib.error.URLError) as exc:
        raise ReleaseAcceptanceError(f"HTTP request failed: {method} {url}: {exc}") from exc


def request_json(
    method: str,
    url: str,
    *,
    payload: Any = None,
    timeout: float = 30.0,
) -> HttpResult:
    """Send an optional JSON request body and return the captured response."""
    headers = {"Accept": "application/json"}
    data: bytes | None = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")
    return _request(method, url, data=data, headers=headers, timeout=timeout)


def get_bytes(url: str, *, timeout: float = 60.0) -> HttpResult:
    """Download a binary resource and return status, headers, and bytes."""
    return _request("GET", url, timeout=timeout)


def _multipart_payload(
    fields: dict[str, str],
    files: dict[str, tuple[str, bytes, str]],
    boundary: str,
) -> bytes:
    chunks: list[bytes] = []
    for name, value in fields.items():
        chunks.append(
            (
                f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'
            ).encode()
        )
    for name, (filename, content, content_type) in files.items():
        chunks.append(
            (
                f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; '
                f'filename="{filename}"\r\nContent-Type: {content_type}\r\n\r\n'
            ).encode()
        )
        chunks.append(content)
        chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode())
    return b"".join(chunks)


def request_multipart(
    url: str,
    *,
    fields: dict[str, str],
    files: dict[str, tuple[str, bytes, str]],
    timeout: float = 120.0,
) -> HttpResult:
    """Post a multipart form with text fields and binary file parts."""
    boundary = f"----hzloom-release-{secrets.token_hex(12)}"
    body = _multipart_payload(fields, files, boundary)
    headers = {
        "Accept": "application/json",
        "Content-Type": f"multipart/form-data; boundary={boundary}",
    }
    return _request("POST", url, data=body, headers=headers, timeout=timeout)


def assert_status(
    result: HttpResult,
    expected: int | Sequence[int],
    context: str = "",
) -> HttpResult:
    """Fail closed when an HTTP response is not one of the expected statuses."""
    allowed = {expected} if isinstance(expected, int) else set(expected)
    if result.status not in allowed:
        detail = result.body[:500].decode("utf-8", errors="replace")
        raise ReleaseAcceptanceError(
            f"Unexpected HTTP status {result.status}; expected status {sorted(allowed)}"
            f"{' in ' + context if context else ''}: {detail}"
        )
    return result


def expect_json(
    result: HttpResult,
    expected: int | Sequence[int],
    context: str = "",
) -> Any:
    """Assert an expected HTTP status and decode the JSON response body."""
    return assert_status(result, expected, context).json()


def _render_state_url(base_url: str, project_id: str) -> str:
    return f"{base_url}/api/projects/{project_id}/render"


def get_render_state(base_url: str, project_id: str) -> dict[str, Any]:
    """Fetch and return the render_state object for a project."""
    result = assert_status(
        request_json("GET", _render_state_url(base_url, project_id)),
        200,
        context=f"GET render {project_id}",
    )
    body = result.json()
    state = body.get("render_state") if isinstance(body, dict) else None
    if not isinstance(state, dict):
        raise ReleaseAcceptanceError(f"Render response missing render_state: {body}")
    return state


def _poll_until(
    fetch: Callable[[], dict[str, Any]],
    predicate: Callable[[dict[str, Any]], bool],
    *,
    timeout_sec: float,
    poll_sec: float,
    description: str,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_sec
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        last = fetch()
        if predicate(last):
            return last
        time.sleep(poll_sec)
    raise ReleaseAcceptanceError(f"Timed out waiting for {description}; last={last}")


def wait_for_render_terminal(
    base_url: str,
    project_id: str,
    *,
    timeout_sec: float = 300.0,
    poll_sec: float = 0.25,
) -> dict[str, Any]:
    """Poll a render job until it reaches a terminal status."""
    return _poll_until(
        lambda: get_render_state(base_url, project_id),
        lambda state: state.get("status") in TERMINAL_RENDER_STATUSES,
        timeout_sec=timeout_sec,
        poll_sec=poll_sec,
        description=f"render terminal state for {project_id}",
    )


def wait_for_render_progress(
    base_url: str,
    project_id: str,
    *,
    min_frames: int,
    timeout_sec: float = 120.0,
    poll_sec: float = 0.1,
) -> dict[str, Any]:
    """Poll until at least min_frames completed or the job reaches a terminal status."""
    return _poll_until(
        lambda: get_render_state(base_url, project_id),
        lambda state: (
            state.get("status") in TERMINAL_RENDER_STATUSES
            or int(state.get("completed_frames") or 0) >= min_frames
        ),
        timeout_sec=timeout_sec,
        poll_sec=poll_sec,
        description=f"{min_frames} render frames for {project_id}",
    )
