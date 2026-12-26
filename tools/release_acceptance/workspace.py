"""Shared isolated workspace context and probe/HTTP convenience methods."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tools.release_acceptance.clean_env import ServerHandle, run_probe
from tools.release_acceptance.errors import ReleaseAcceptanceError
from tools.release_acceptance.http_client import HttpResult, get_bytes, request_json


@dataclass
class ReleaseWorkspace:
    """Paths, clean environments, packages, and active server for acceptance checks."""

    repo_root: Path
    artifacts_dir: Path
    logs_dir: Path
    probes_dir: Path
    keyframes_dir: Path
    media_dir: Path
    scripts_dir: Path
    data_dir: Path
    probe_script: Path
    new_package: dict[str, Any]
    previous_package: dict[str, Any]
    new_venv: dict[str, Any]
    previous_venv: dict[str, Any]
    legacy_fixtures_source: Path
    reference_media_source: Path
    gpu: bool = True
    server: ServerHandle | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def new_package_dir(self) -> Path:
        return Path(str(self.new_package["package_dir"]))

    @property
    def previous_package_dir(self) -> Path:
        return Path(str(self.previous_package["package_dir"]))

    @property
    def projects_dir(self) -> Path:
        return self.data_dir / "projects"

    @property
    def config_dir(self) -> Path:
        return self.data_dir / "config"

    def base_url(self, *, previous: bool = False) -> str:
        """Return active server base URL or fail closed when no server is running."""
        if self.server is None:
            raise ReleaseAcceptanceError("No active API server")
        if previous and "previous_base_url" in self.extra:
            return str(self.extra["previous_base_url"])
        return self.server.base_url

    def probe(
        self,
        command: str,
        arguments: list[str],
        *,
        name: str,
        venv: str = "new",
        cwd: Path | None = None,
        extra_env: dict[str, str] | None = None,
        timeout: float = 300.0,
    ) -> dict[str, Any]:
        """Run a staged probe command in the selected clean venv and save JSON/log."""
        target_venv = self.new_venv if venv == "new" else self.previous_venv
        default_cwd = self.new_package_dir if venv == "new" else self.previous_package_dir
        result = run_probe(
            target_venv,
            self.probe_script,
            command,
            arguments,
            cwd=cwd or default_cwd,
            log_path=self.logs_dir / f"{name}.log",
            output_path=self.probes_dir / f"{name}.json",
            extra_env=extra_env,
            timeout=timeout,
        )
        return {
            **result["output"],
            "evidence": {
                "output": str(self.probes_dir / f"{name}.json"),
                "log": result["log"],
                "duration_sec": result["duration_sec"],
            },
        }

    def http(
        self,
        method: str,
        path: str,
        *,
        payload: Any = None,
        timeout: float = 60.0,
        base_url: str | None = None,
    ) -> HttpResult:
        """Send a JSON API request to the active server."""
        base = base_url or self.base_url()
        return request_json(method, f"{base}{path}", payload=payload, timeout=timeout)

    def http_bytes(
        self,
        path: str,
        *,
        timeout: float = 120.0,
        base_url: str | None = None,
    ) -> HttpResult:
        """Download bytes from the active server by path or absolute URL."""
        base = base_url or self.base_url()
        url = path if path.startswith("http") else f"{base}{path}"
        return get_bytes(url, timeout=timeout)

    def project_path(self, project_id: str, relpath: str = "") -> Path:
        """Resolve a path inside the acceptance server's projects data dir."""
        return self.projects_dir / project_id / relpath
