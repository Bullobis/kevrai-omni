"""Local AI trace writer: no prompts, no secrets, safe rotation."""
from __future__ import annotations

import json

from app import ai_trace


def test_trace_records_metadata_and_redacts_secrets(tmp_path):
    path = ai_trace.configure(tmp_path, enabled=True)
    assert path == tmp_path / "ai-trace.jsonl"
    ai_trace.record("brain_chat", model="x", api_key="sk-secret",
                    duration_ms=12, ok=True)
    row = json.loads(path.read_text().splitlines()[-1])
    assert row["event"] == "brain_chat"
    assert row["model"] == "x"
    assert row["api_key"] == "[redacted]"
    assert row["duration_ms"] == 12


def test_trace_does_not_store_query_text(tmp_path):
    path = ai_trace.configure(tmp_path, enabled=True)
    fp = ai_trace.query_fingerprint("非常私密的问题")
    ai_trace.record("retrieval", hits=2, **fp)
    text = path.read_text()
    assert "非常私密" not in text
    assert json.loads(text)["query_chars"] == 7
    assert len(json.loads(text)["query_sha256"]) == 16


def test_trace_disabled_writes_nothing(tmp_path):
    path = ai_trace.configure(tmp_path, enabled=False)
    assert path is None
    ai_trace.record("x", n=1)
    assert not (tmp_path / "ai-trace.jsonl").exists()
