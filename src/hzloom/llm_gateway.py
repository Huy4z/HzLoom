"""OpenAI-Compatible LLM gateway contract and httpx client implementation (Issue #17)."""

from __future__ import annotations

import time
from typing import Any, Protocol

import httpx
from pydantic import BaseModel, Field, field_validator


class LlmGatewayError(RuntimeError):
    """Raised when an OpenAI-Compatible LLM request fails or returns an invalid payload."""


def _normalize_base_url(value: str) -> str:
    cleaned = value.strip().rstrip("/")
    if cleaned and not (cleaned.startswith("http://") or cleaned.startswith("https://")):
        raise ValueError("base_url must start with http:// or https://")
    return cleaned


class LlmConfig(BaseModel):
    """Non-secret OpenAI-Compatible provider settings persisted to public config JSON."""

    base_url: str = Field(default="", max_length=500)
    model: str = Field(default="", max_length=200)
    auto_kickstart: bool = False
    timeout_sec: float = Field(default=30.0, ge=2.0, le=120.0)

    @field_validator("base_url")
    @classmethod
    def _validate_base_url(cls, value: str) -> str:
        return _normalize_base_url(value)

    @field_validator("model")
    @classmethod
    def _strip_model(cls, value: str) -> str:
        return value.strip()


class LlmConfigPublicView(BaseModel):
    """Public LLM configuration view returned over HTTP (never contains raw api_key)."""

    configured: bool
    base_url: str
    model: str
    auto_kickstart: bool
    timeout_sec: float
    has_api_key: bool
    api_key_masked: str | None = None


class UpdateLlmConfigRequest(BaseModel):
    """Partial update payload for custom OpenAI-Compatible LLM configuration."""

    base_url: str | None = Field(default=None, max_length=500)
    model: str | None = Field(default=None, max_length=200)
    api_key: str | None = Field(default=None, max_length=500)
    clear_api_key: bool = False
    auto_kickstart: bool | None = None
    timeout_sec: float | None = Field(default=None, ge=2.0, le=120.0)

    @field_validator("base_url")
    @classmethod
    def _validate_base_url(cls, value: str | None) -> str | None:
        return _normalize_base_url(value) if value is not None else None

    @field_validator("model")
    @classmethod
    def _strip_model(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None


class LlmTestRequest(BaseModel):
    """Optional overrides for testing an OpenAI-Compatible endpoint before saving."""

    base_url: str | None = Field(default=None, max_length=500)
    model: str | None = Field(default=None, max_length=200)
    api_key: str | None = Field(default=None, max_length=500)
    timeout_sec: float | None = Field(default=None, ge=2.0, le=120.0)

    @field_validator("base_url")
    @classmethod
    def _validate_base_url(cls, value: str | None) -> str | None:
        return _normalize_base_url(value) if value is not None else None

    @field_validator("model")
    @classmethod
    def _strip_model(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None


class LlmTestResult(BaseModel):
    """Result of an OpenAI-Compatible connectivity check."""

    ok: bool
    model: str
    latency_ms: int = Field(ge=0)
    message: str


class LlmGateway(Protocol):
    """Outer dependency seam for OpenAI-Compatible LLM calls."""

    def test_connection(self, config: LlmConfig, api_key: str) -> LlmTestResult:
        """Verify reachability and auth of the configured OpenAI-Compatible model."""
        ...

    def chat_completion(
        self,
        config: LlmConfig,
        api_key: str,
        *,
        system_prompt: str,
        user_prompt: str,
    ) -> str:
        """Execute a single chat completion and return assistant message text."""
        ...


def _chat_completions_url(base_url: str) -> str:
    clean = base_url.rstrip("/")
    if clean.endswith("/chat/completions"):
        return clean
    return f"{clean}/chat/completions"


def _extract_assistant_content(payload: dict[str, Any]) -> str:
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        raise LlmGatewayError("OpenAI-Compatible response missing 'choices'")
    first = choices[0]
    if not isinstance(first, dict):
        raise LlmGatewayError("Invalid choice entry in OpenAI-Compatible response")
    message = first.get("message")
    if not isinstance(message, dict) or not isinstance(message.get("content"), str):
        raise LlmGatewayError("OpenAI-Compatible response missing message.content")
    return message["content"]


class OpenAICompatibleGateway:
    """Standard httpx-based OpenAI-Compatible client (supports DeepSeek, OpenAI, Ollama, etc.)."""

    def test_connection(self, config: LlmConfig, api_key: str) -> LlmTestResult:
        if not config.base_url or not config.model:
            return LlmTestResult(
                ok=False,
                model=config.model,
                latency_ms=0,
                message="请先填写 Base URL 和模型名称",
            )
        if not api_key:
            return LlmTestResult(
                ok=False,
                model=config.model,
                latency_ms=0,
                message="请先填写 API Key",
            )

        started = time.perf_counter()
        try:
            reply = self.chat_completion(
                config,
                api_key,
                system_prompt="You are a connectivity test responder.",
                user_prompt="Reply with OK.",
            )
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            preview = reply.strip().splitlines()[0][:60] if reply.strip() else "OK"
            return LlmTestResult(
                ok=True,
                model=config.model,
                latency_ms=max(elapsed_ms, 0),
                message=f"连接成功（模型返回：{preview}）",
            )
        except Exception as exc:
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            return LlmTestResult(
                ok=False,
                model=config.model,
                latency_ms=max(elapsed_ms, 0),
                message=f"连接失败：{exc}",
            )

    def chat_completion(
        self,
        config: LlmConfig,
        api_key: str,
        *,
        system_prompt: str,
        user_prompt: str,
    ) -> str:
        url = _chat_completions_url(config.base_url)
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        body: dict[str, Any] = {
            "model": config.model,
            "temperature": 0.3,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        try:
            with httpx.Client(timeout=config.timeout_sec) as client:
                response = client.post(url, headers=headers, json=body)
        except httpx.HTTPError as exc:
            raise LlmGatewayError(f"HTTP error calling {url}: {exc}") from exc

        if response.status_code >= 400:
            snippet = response.text.strip()[:200]
            raise LlmGatewayError(
                f"LLM endpoint returned HTTP {response.status_code}: {snippet}"
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise LlmGatewayError(f"LLM endpoint returned non-JSON body: {exc}") from exc

        if not isinstance(data, dict):
            raise LlmGatewayError("LLM endpoint returned unexpected JSON root type")
        return _extract_assistant_content(data)
