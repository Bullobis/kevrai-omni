"""OpenAI-compatible deployment path: endpoint parsing and structured fallback."""
from __future__ import annotations

import pytest

from app import openai_runtime
from app.agent.model_router import ModelRouter


def test_endpoint_normalisation():
    assert openai_runtime._endpoint("http://x:8080/v1") == "http://x:8080/v1/chat/completions"
    assert openai_runtime._endpoint("http://x:8080/v1/") == "http://x:8080/v1/chat/completions"
    assert openai_runtime._endpoint("https://x/chat/completions") == "https://x/chat/completions"
    assert openai_runtime._endpoint("http://127.0.0.1:11434") == "http://127.0.0.1:11434/v1/chat/completions"
    with pytest.raises(openai_runtime.OpenAICompatError):
        openai_runtime._endpoint("ftp://x")


def test_chat_sends_schema_and_returns_data(monkeypatch):
    captured = {}

    def fake_post(url, payload, api_key, timeout):
        captured.update(url=url, payload=payload, api_key=api_key)
        return {"choices": [{"message": {"content": '{"name":"ok","count":2}'}}]}

    monkeypatch.setattr(openai_runtime, "_post", fake_post)
    schema = {"type": "object", "required": ["name", "count"],
              "properties": {"name": {"type": "string"},
                             "count": {"type": "integer"}}}
    res = openai_runtime.chat("http://127.0.0.1:8080/v1", "qwen", "go",
                              schema=schema, api_key="k")
    assert res["ok"] is True
    assert res["data"] == {"name": "ok", "count": 2}
    assert captured["payload"]["response_format"]["type"] == "json_schema"
    assert captured["api_key"] == "k"


def test_chat_retries_without_response_format_on_400(monkeypatch):
    calls = []

    def fake_post(url, payload, api_key, timeout):
        calls.append(dict(payload))
        if len(calls) == 1:
            raise openai_runtime.OpenAICompatError("HTTP 400: unknown field")
        return {"choices": [{"message": {"content": '{"name":"ok","count":2}'}}]}

    monkeypatch.setattr(openai_runtime, "_post", fake_post)
    schema = {"type": "object", "required": ["name", "count"],
              "properties": {"name": {"type": "string"},
                             "count": {"type": "integer"}}}
    res = openai_runtime.chat("http://x/v1", "m", "go", schema=schema)
    assert res["ok"] is True
    assert "response_format" in calls[0]
    assert "response_format" not in calls[1]


def test_router_accepts_openai_spec(tmp_path):
    router = ModelRouter(tmp_path / "brain.json")
    router.configure("openai:http://127.0.0.1:8080/v1|qwen2.5")
    assert router.backend == ("openai", "http://127.0.0.1:8080/v1|qwen2.5")
    ready, name = router.is_ready()
    assert ready is True and name == "openai:qwen2.5"
    with pytest.raises(ValueError):
        router.configure("openai:http://x/v1")
