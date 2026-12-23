"""Isolated storage for OpenAI-Compatible LLM settings and secret API keys (Issue #17)."""

from __future__ import annotations

import os
import tempfile
import threading
from pathlib import Path

from pydantic import ValidationError

from hzloom.llm_gateway import LlmConfig, LlmConfigPublicView, UpdateLlmConfigRequest


def mask_api_key(api_key: str | None) -> str | None:
    """Return a safe masked representation of an API key, never exposing the full secret."""
    if not api_key:
        return None
    cleaned = api_key.strip()
    if not cleaned:
        return None
    if len(cleaned) <= 8:
        return "****"
    prefix = cleaned[:3] if cleaned.startswith("sk-") else cleaned[:2]
    return f"{prefix}...{cleaned[-4:]}"


def _atomic_write_text(path: Path, content: str, *, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        if mode is not None:
            os.chmod(tmp_path, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
        if mode is not None:
            os.chmod(path, mode)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


class FilesystemLlmSettingsStore:
    """Stores public LLM settings in `llm_config.json` and isolates secrets in `.llm_secret`."""

    def __init__(self, config_dir: str | Path) -> None:
        self._config_dir = Path(config_dir).resolve()
        self._config_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    @property
    def config_path(self) -> Path:
        return self._config_dir / "llm_config.json"

    @property
    def secret_path(self) -> Path:
        return self._config_dir / ".llm_secret"

    def load_config(self) -> LlmConfig:
        with self._lock:
            config = LlmConfig()
            if self.config_path.is_file():
                try:
                    config = LlmConfig.model_validate_json(
                        self.config_path.read_text(encoding="utf-8")
                    )
                except (OSError, ValidationError):
                    config = LlmConfig()

            base_url = config.base_url or os.environ.get("HZLOOM_LLM_BASE_URL", "").strip()
            model = config.model or os.environ.get("HZLOOM_LLM_MODEL", "").strip()
            return config.model_copy(update={"base_url": base_url.rstrip("/"), "model": model})

    def load_api_key(self) -> str | None:
        with self._lock:
            if self.secret_path.is_file():
                try:
                    stored = self.secret_path.read_text(encoding="utf-8").strip()
                    if stored:
                        return stored
                except OSError:
                    pass
            env_key = os.environ.get("HZLOOM_LLM_API_KEY", "").strip()
            return env_key or None

    def get_public_view(self) -> LlmConfigPublicView:
        with self._lock:
            config = self.load_config()
            api_key = self.load_api_key()
            has_key = bool(api_key)
            configured = bool(config.base_url and config.model and has_key)
            return LlmConfigPublicView(
                configured=configured,
                base_url=config.base_url,
                model=config.model,
                auto_kickstart=config.auto_kickstart,
                timeout_sec=config.timeout_sec,
                has_api_key=has_key,
                api_key_masked=mask_api_key(api_key),
            )

    def update(self, patch: UpdateLlmConfigRequest) -> LlmConfigPublicView:
        with self._lock:
            current = self.load_config()
            updates: dict[str, object] = {}
            if patch.base_url is not None:
                updates["base_url"] = patch.base_url
            if patch.model is not None:
                updates["model"] = patch.model
            if patch.auto_kickstart is not None:
                updates["auto_kickstart"] = patch.auto_kickstart
            if patch.timeout_sec is not None:
                updates["timeout_sec"] = patch.timeout_sec

            next_config = current.model_copy(update=updates)
            _atomic_write_text(self.config_path, next_config.model_dump_json(indent=2))

            if patch.clear_api_key:
                self.secret_path.unlink(missing_ok=True)
            elif patch.api_key is not None:
                cleaned_key = patch.api_key.strip()
                if cleaned_key:
                    _atomic_write_text(self.secret_path, cleaned_key, mode=0o600)
                else:
                    self.secret_path.unlink(missing_ok=True)

            return self.get_public_view()
