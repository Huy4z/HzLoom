"""Launch one isolated copy of the web workbench and its API."""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def port(name: str, default: int) -> int:
    value = int(os.environ.get(name, str(default)))
    if not 1 <= value <= 65535:
        raise ValueError(f"{name} must be between 1 and 65535")
    return value


def require_free_port(port_number: int) -> None:
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind(("127.0.0.1", port_number))


def start(command: list[str], cwd: Path, env: dict[str, str]) -> subprocess.Popen[bytes]:
    return subprocess.Popen(command, cwd=cwd, env=env, start_new_session=True)


def stop_started(processes: list[subprocess.Popen[bytes]]) -> None:
    for process in processes:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            continue
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and any(exit_status(p) is None for p in processes):
        time.sleep(0.05)
    for process in processes:
        # The leader has not been reaped. Finish any descendants before releasing the group ID.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()


def exit_status(process: subprocess.Popen[bytes]) -> int | None:
    # Keep the child unreaped until cleanup so its process group ID cannot be reused.
    result = os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOWAIT | os.WNOHANG)
    return result.si_status if result is not None else None


def wait_for_api(process: subprocess.Popen[bytes], api_port: int) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        status = exit_status(process)
        if status is not None:
            raise RuntimeError(f"API exited ({status}) before starting on port {api_port}")
        try:
            with socket.create_connection(("127.0.0.1", api_port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError(f"API did not start on port {api_port} within 30 seconds")


def launch(processes: list[subprocess.Popen[bytes]]) -> None:
    api_port = port("HZLOOM_API_PORT", 8000)
    web_port = port("HZLOOM_WEB_PORT", 5173)
    if api_port == web_port:
        raise ValueError("API and web ports must be different")
    for name, number in (("API", api_port), ("web", web_port)):
        try:
            require_free_port(number)
        except OSError as exc:
            raise ValueError(f"{name} port {number} is unavailable: {exc}") from exc

    data = Path(os.environ.get("HZLOOM_DEV_DATA_DIR", str(ROOT / ".scratch/dev"))).resolve()
    env = {
        **os.environ,
        "HZLOOM_API_HOST": "127.0.0.1",
        "HZLOOM_API_PORT": str(api_port),
        "HZLOOM_PROJECTS_DIR": str(data / "projects"),
        "HZLOOM_CONFIG_DIR": str(data / "config"),
        "HZLOOM_DEV_API_TARGET": f"http://127.0.0.1:{api_port}",
    }
    vite = ROOT / "web/node_modules/vite/bin/vite.js"
    if not vite.is_file():
        raise ValueError("web dependencies are missing; run make setup")
    api = start([sys.executable, "-m", "hzloom.api"], ROOT, env)
    processes.append(api)
    wait_for_api(api, api_port)
    processes.append(
        start(
            ["node", str(vite), "--host", "127.0.0.1", "--port", str(web_port), "--strictPort"],
            ROOT / "web",
            env,
        )
    )
    print(f"Workbench http://127.0.0.1:{web_port}; API {api_port}; data {data}", flush=True)


def handle_stop(_signum: int, _frame: object) -> None:
    raise KeyboardInterrupt


def main() -> int:
    signal.signal(signal.SIGTERM, handle_stop)
    processes: list[subprocess.Popen[bytes]] = []
    try:
        launch(processes)
        while True:
            for service, process in zip(("API", "web"), processes, strict=True):
                status = exit_status(process)
                if status is not None:
                    raise RuntimeError(f"{service} exited ({status}); see its log above")
            time.sleep(0.2)
    except KeyboardInterrupt:
        return 0
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"make dev: {exc}", file=sys.stderr)
        return 1
    finally:
        # Both groups were created by this invocation. Never signal by name or port.
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        stop_started(processes)


if __name__ == "__main__":
    sys.exit(main())
