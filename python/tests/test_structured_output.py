"""Tests for schema-guided JSON output and the router integration."""
from __future__ import annotations

import json

import pytest

from app.structured_output import (
    StructuredOutputError,
    complete_json,
    extract_json,
    validate_json,
)

SCHEMA = {
    "type": "object",
    "required": ["name", "count"],
    "properties": {
        "name": {"type": "string"},
        "count": {"type": "integer", "minimum": 1},
        "tags": {"type": "array", "items": {"type": "string"}},
    },
    "additionalProperties": False,
}


def test_extract_json_handles_fences_and_prose():
    raw = '好的，结果如下：\n```json\n{"name": "a", "count": 2}\n```\n完成'
    assert extract_json(raw) == {"name": "a", "count": 2}


def test_extract_json_handles_trailing_text():
    assert extract_json('prefix {"name":"x","count":3} suffix')["count"] == 3


def test_extract_json_rejects_non_json():
    with pytest.raises(StructuredOutputError):
        extract_json("没有 JSON")


def test_validate_json_reports_missing_and_type_errors():
    errors = validate_json({"name": 1}, SCHEMA)
    assert any("count" in e for e in errors)
    assert any("name" in e for e in errors)


def test_complete_json_retries_with_error_feedback():
    calls = []

    def generate(prompt: str) -> str:
        calls.append(prompt)
        if len(calls) == 1:
            return '{"name": "ok"}'
        return '{"name": "ok", "count": 2}'

    value = complete_json(generate, "give me data", SCHEMA, attempts=2)
    assert value == {"name": "ok", "count": 2}
    assert len(calls) == 2
    assert "count" in calls[1]  # the validation error was fed back


def test_complete_json_raises_after_attempts():
    def generate(_prompt: str) -> str:
        return "not json"

    with pytest.raises(StructuredOutputError):
        complete_json(generate, "q", SCHEMA, attempts=2)


def test_router_chat_structured_returns_data(monkeypatch, tmp_path):
    from app.agent.model_router import ModelRouter

    class FakeManager:
        def answer_json(self, repo, question, schema, **kwargs):
            return {"name": "router", "count": 7}

    router = ModelRouter(tmp_path / "brain.json")
    router.configure("transformers:owner/model")
    router._brain_manager = FakeManager()

    result = router.chat("extract", schema=SCHEMA)
    assert result["ok"] is True
    assert result["data"] == {"name": "router", "count": 7}
    assert json.loads(result["text"])["count"] == 7
