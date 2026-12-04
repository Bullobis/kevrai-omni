"""OpenAI-compatible chat client for local inference servers.

Kevrai already ships llama.cpp / vLLM / SGLang / Ollama as installable
engines, but the agent's reasoning path only knew Transformers and MNN.  This
client lets the user point the brain at any local OpenAI-compatible endpoint
(``/v1/chat/completions``), which is how a desktop app should use a GPU box on
the LAN without bundling server dependencies.

No third-party HTTP library: ``urllib`` keeps the sidecar small.  Structured
output is requested with ``response_format=json_schema`` when the caller
supplies a schema, then validated client-side as a fallback for servers that
ignore the field.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

from .structured_output import complete_json


class OpenAICompatError(RuntimeError):
    """The endpoint rejected the request or returned an unusable shape."""


def _endpoint(base_url: str) -> str:
    base = str(base_url or "").strip().rstrip("/")
    if not base:
        raise OpenAICompatError("base_url is empty")
    if not base.startswith(("http://", "https://")):
        raise OpenAICompatError("base_url must start with http:// or https://")
    if base.endswith("/chat/completions"):
        return base
    if base.endswith("/v1"):
        return base + "/chat/completions"
    # Bare host:port is the common thing users type; OpenAI-compatible
    # servers (llama.cpp, vLLM, Ollama) all expose /v1/chat/completions.
    return base + "/v1/chat/completions"


def _post(url: str, payload: dict[str, Any], api_key: str,
          timeout: int) -> dict[str, Any]:
    body = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")  # noqa: S310
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:500]
        raise OpenAICompatError(f"HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise OpenAICompatError(f"connection failed: {exc.reason}") from exc
    except TimeoutError as exc:
        raise OpenAICompatError("request timed out") from exc
    except OSError as exc:
        raise OpenAICompatError(f"connection failed: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise OpenAICompatError("response is not valid JSON") from exc


def _content(data: dict[str, Any]) -> str:
    try:
        choice = (data.get("choices") or [])[0]
        message = choice.get("message") or {}
        content = message.get("content")
        if isinstance(content, list):  # some gateways return content parts
            content = "".join(
                str(part.get("text", "")) for part in content
                if isinstance(part, dict)
            )
        return str(content or "")
    except (IndexError, AttributeError, TypeError) as exc:
        raise OpenAICompatError("response has no choices[0].message.content") from exc


def chat(
    base_url: str,
    model: str,
    prompt: str,
    *,
    system: str = "",
    temperature: float = 0.2,
    max_tokens: int = 1024,
    api_key: str = "",
    timeout: int = 120,
    schema: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return ``{"ok", "text", "data"?, "raw"?}``.

    ``schema`` is sent as a strict ``json_schema`` response format.  If the
    server rejects that field, the request is retried without it and the JSON
    is extracted/validated locally, so older llama.cpp/Ollama builds still work.
    """
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": float(temperature),
        "max_tokens": int(max_tokens),
    }
    if schema is not None:
        payload["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "result", "schema": schema, "strict": True},
        }
    url = _endpoint(base_url)
    try:
        data = _post(url, payload, api_key, timeout)
    except OpenAICompatError as exc:
        if schema is None or "HTTP 4" not in str(exc):
            return {"ok": False, "error": str(exc),
                    "error_type": type(exc).__name__}
        payload.pop("response_format", None)
        try:
            data = _post(url, payload, api_key, timeout)
        except OpenAICompatError as exc2:
            return {"ok": False, "error": str(exc2),
                    "error_type": type(exc2).__name__}

    try:
        text = _content(data)
    except OpenAICompatError as exc:
        return {"ok": False, "error": str(exc),
                "error_type": type(exc).__name__}
    if schema is None:
        return {"ok": True, "text": text, "model": model}

    try:
        value = complete_json(lambda _prompt: text, prompt, schema, attempts=1)
    except Exception as exc:  # noqa: BLE001 - surface structured failure
        return {"ok": False, "error": str(exc),
                "error_type": type(exc).__name__, "text": text}
    return {"ok": True, "text": json.dumps(value, ensure_ascii=False),
            "data": value, "model": model}


__all__ = ["OpenAICompatError", "chat"]
