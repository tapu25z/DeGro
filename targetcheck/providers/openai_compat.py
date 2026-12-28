from __future__ import annotations

import http.client
import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable


class OpenAICompatError(RuntimeError):
    pass


def load_dotenv(path: str | Path = ".env") -> dict[str, str]:
    """Read key=value pairs from a local .env file without exposing values."""
    env: dict[str, str] = {}
    p = Path(path)
    if not p.exists():
        return env
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        if k.startswith("export "):
            k = k[len("export ") :].strip()
        v = v.strip().strip("'\"")
        if k:
            env[k] = v
    return env


def load_modal_proxy_api_key(dotenv_path: str | Path = ".env") -> str:
    """Resolve Modal Proxy Bearer key as '<TOKEN_ID>.<TOKEN_SECRET>'."""
    file_env = load_dotenv(dotenv_path)
    token_id = os.environ.get("MODAL_PROXY_TOKEN_ID") or file_env.get("MODAL_PROXY_TOKEN_ID")
    token_secret = os.environ.get("MODAL_PROXY_TOKEN_SECRET") or file_env.get(
        "MODAL_PROXY_TOKEN_SECRET"
    )
    if not token_id or not token_secret:
        raise ValueError(
            "Missing MODAL_PROXY_TOKEN_ID or MODAL_PROXY_TOKEN_SECRET in environment or .env"
        )
    return f"{token_id}.{token_secret}"


@dataclass(frozen=True)
class ChatResult:
    content: str
    reasoning_content: str | None
    model: str
    prompt_tokens: int | None
    completion_tokens: int | None
    total_tokens: int | None
    wall_s: float
    raw: dict[str, Any]


class OpenAICompatClient:
    """Minimal OpenAI-compatible chat client (works with Modal, OpenRouter, DeepSeek, OpenAI)."""

    _RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})

    def __init__(
        self,
        base_url: str,
        api_key: str,
        timeout_s: float = 180.0,
        max_retries: int = 3,
        opener: Callable[..., Any] = urllib.request.urlopen,
    ) -> None:
        if not api_key:
            raise ValueError("api_key must be non-empty")
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key
        self.timeout_s = timeout_s
        self.max_retries = max_retries
        self._opener = opener

    def chat(
        self,
        model: str,
        messages: list[dict[str, str]],
        *,
        temperature: float | None = 0.0,
        top_p: float | None = None,
        max_tokens: int | None = 2048,
        response_format: dict[str, Any] | None = None,
        extra_body: dict[str, Any] | None = None,
    ) -> ChatResult:
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": False,
        }
        if temperature is not None:
            payload["temperature"] = temperature
        if top_p is not None:
            payload["top_p"] = top_p
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if response_format is not None:
            payload["response_format"] = response_format
        if extra_body:
            payload.update(extra_body)

        body = json.dumps(payload).encode("utf-8")
        url = f"{self.base_url}/chat/completions"
        t0 = time.perf_counter()
        last_err: str | None = None

        for attempt in range(self.max_retries):
            req = urllib.request.Request(
                url,
                data=body,
                method="POST",
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                    "User-Agent": "targetcheck/0.1",
                },
            )
            try:
                with self._opener(req, timeout=self.timeout_s) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                wall_s = time.perf_counter() - t0
                choice = (data.get("choices") or [{}])[0]
                msg = choice.get("message") or {}
                usage = data.get("usage") or {}
                return ChatResult(
                    content=msg.get("content") or "",
                    reasoning_content=msg.get("reasoning_content"),
                    model=data.get("model") or model,
                    prompt_tokens=usage.get("prompt_tokens"),
                    completion_tokens=usage.get("completion_tokens"),
                    total_tokens=usage.get("total_tokens"),
                    wall_s=wall_s,
                    raw=data,
                )
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace")[:240]
                last_err = f"HTTP {exc.code}: {detail}"
                if exc.code in self._RETRY_STATUSES and attempt + 1 < self.max_retries:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise OpenAICompatError(last_err) from exc
            except (
                urllib.error.URLError,
                TimeoutError,
                ConnectionError,
                http.client.RemoteDisconnected,
                json.JSONDecodeError,
            ) as exc:
                last_err = f"{type(exc).__name__}: {exc}"
                if attempt + 1 < self.max_retries:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise OpenAICompatError(last_err) from exc

        raise OpenAICompatError(last_err or "request failed")
