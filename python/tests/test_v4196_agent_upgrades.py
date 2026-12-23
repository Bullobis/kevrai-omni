"""Tests for the 4.19.6 catch-up work: GGUF chat-template inspection,
ATIF trace export/replay, and MCP 2026-07-28 MRTR (input_required)."""
from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest

from app.agent.memory import AgentMemory
from app.agent.trace_export import (
    SCHEMA_VERSION,
    build_trace,
    export_trace_json,
    replay_trace,
    trace_summary,
    validate_trace,
)
from app.chat_template import (
    GGUFError,
    detect_family,
    detect_markers,
    inspect_chat_template,
    read_gguf_metadata,
    render_chat,
)
from app.mcp_manager import MCPError, MCPManager


# ---------------------------------------------------------------------------
# GGUF builder helpers
# ---------------------------------------------------------------------------
def _gguf_str(s: str) -> bytes:
    b = s.encode("utf-8")
    return struct.pack("<Q", len(b)) + b


def _kv_str(key: str, value: str) -> bytes:
    return _gguf_str(key) + struct.pack("<I", 8) + _gguf_str(value)


def _kv_u32(key: str, value: int) -> bytes:
    return _gguf_str(key) + struct.pack("<I", 4) + struct.pack("<I", value)


def _kv_bool(key: str, value: bool) -> bytes:
    return _gguf_str(key) + struct.pack("<I", 7) + struct.pack("<B", 1 if value else 0)


def _kv_str_array(key: str, values: list[str]) -> bytes:
    body = struct.pack("<IQ", 8, len(values))
    for v in values:
        body += _gguf_str(v)
    return _gguf_str(key) + struct.pack("<I", 9) + body


def _write_gguf(path: Path, kvs: list[bytes], *, version: int = 3) -> None:
    head = b"GGUF" + struct.pack("<IQQ", version, 0, len(kvs))
    path.write_bytes(head + b"".join(kvs))


CHATML_TPL = (
    "{% for m in messages %}<|im_start|>{{ m.role }}\n{{ m.content }}<|im_end|>\n"
    "{% endfor %}<|im_start|>assistant\n"
)


def test_read_gguf_metadata_extracts_template_and_skips_other_types(tmp_path):
    p = tmp_path / "m.gguf"
    _write_gguf(p, [
        _kv_str("general.architecture", "qwen3"),
        _kv_u32("tokenizer.ggml.bos_token_id", 151643),
        _kv_bool("general.use_foo", True),
        _kv_str_array("general.capabilities", ["vision", "tools"]),
        _kv_str("tokenizer.ggml.model", "gpt2"),
        _kv_str("tokenizer.chat_template", CHATML_TPL),
        _kv_str("tokenizer.ggml.pre", "qwen2"),
    ])
    meta = read_gguf_metadata(p)
    assert meta["tokenizer.chat_template"] == CHATML_TPL
    assert meta["tokenizer.ggml.bos_token_id"] == 151643
    assert meta["tokenizer.ggml.model"] == "gpt2"
    # Keys we do not keep are skipped, not stored.
    assert "tokenizer.ggml.pre" not in meta


def test_read_gguf_rejects_non_gguf_and_truncated(tmp_path):
    bad = tmp_path / "bad.gguf"
    bad.write_bytes(b"NOPE" + b"\0" * 32)
    with pytest.raises(GGUFError):
        read_gguf_metadata(bad)
    trunc = tmp_path / "trunc.gguf"
    trunc.write_bytes(b"GGUF" + struct.pack("<IQQ", 3, 0, 1) + _gguf_str("a"))
    with pytest.raises(GGUFError):
        read_gguf_metadata(trunc)


def test_inspect_chat_template_from_gguf_dir_and_config(tmp_path):
    d = tmp_path / "qwen3-0.6b"
    d.mkdir()
    _write_gguf(d / "qwen3-0.6b-q4.gguf", [
        _kv_str("tokenizer.chat_template",
                CHATML_TPL + "{% if 'think' in tools %}x{% endif %}"),
        _kv_str("tokenizer.ggml.model", "gpt2"),
        _kv_u32("tokenizer.ggml.eos_token_id", 151645),
    ])
    info = inspect_chat_template(d)
    assert info["source"] == "gguf_metadata"
    assert info["family"] == "chatml"
    assert info["reasoning"] is False
    assert info["tool_calls"] is False
    assert info["eos_token_id"] == 151645

    # tokenizer_config.json fallback when no GGUF carries a template
    d2 = tmp_path / "llama3-8b"
    d2.mkdir()
    (d2 / "tokenizer_config.json").write_text(json.dumps({
        "chat_template": [
            {"name": "default", "template": "{% for m in messages %}"
             "<|start_header_id|>{{ m.role }}<|end_header_id|>"
             "{{ m.content }}<|eot_id|>{% endfor %}"}
        ]
    }), encoding="utf-8")
    info2 = inspect_chat_template(d2)
    assert info2["source"] == "tokenizer_config"
    assert info2["family"] == "llama3"


def test_inspect_missing_path_never_raises(tmp_path):
    info = inspect_chat_template(tmp_path / "nope")
    assert info["source"] == "none"
    assert info["family"] == "unknown"


def test_detect_family_and_markers():
    assert detect_family("<|start_header_id|>x<|eot_id|>") == "llama3"
    assert detect_family("<start_of_turn>user") == "gemma"
    assert detect_family("[INST] hi [/INST]") == "mistral"
    assert detect_family("<|im_start|>user\nhi<|im_end|>") == "chatml"
    assert detect_family("") == "unknown"
    m = detect_markers("<think>…</think><tool_call>x</tool_call>")
    assert m["reasoning"] and "think" in m["reasoning_markers"]
    assert m["tool_calls"] and "<tool_call>" in m["tool_call_markers"]


def test_render_chat_families_and_unknown():
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello"},
        {"role": "user", "content": "again"},
    ]
    chatml = render_chat(msgs, "chatml")
    assert chatml.startswith("<|im_start|>system\nsys<|im_end|>\n")
    assert chatml.endswith("<|im_start|>assistant\n")
    assert "<|im_start|>user\nagain<|im_end|>\n" in chatml

    llama = render_chat(msgs, "llama3")
    assert llama.startswith("<|begin_of_text|><|start_header_id|>system")
    assert llama.endswith("<|start_header_id|>assistant<|end_header_id|>\n\n")

    mistral = render_chat(msgs, "mistral")
    assert mistral.startswith("<s>[INST] sys\n\nhi [/INST]")
    assert " hello</s>" in mistral

    gemma = render_chat(msgs, "gemma")
    assert gemma.startswith("<bos><start_of_turn>user\n")
    assert gemma.endswith("<start_of_turn>model\n")

    deepseek = render_chat(msgs, "deepseek")
    assert deepseek.startswith("<｜begin▁of▁sentence｜>sys")
    assert deepseek.endswith("<｜Assistant｜>")

    with pytest.raises(ValueError):
        render_chat(msgs, "definitely-not-a-family")
    with pytest.raises(ValueError):
        render_chat([], "chatml")


# ---------------------------------------------------------------------------
# ATIF trace export / validate / replay
# ---------------------------------------------------------------------------
def _sample_messages():
    return [
        {"id": 1, "role": "user", "content": "查一下目录",
         "tool_name": "", "tool_params": "", "created_at": 100.0},
        {"id": 2, "role": "assistant", "content": "",
         "tool_name": "search_catalog", "tool_params": '{"q":"qwen"}',
         "created_at": 101.0},
        {"id": 3, "role": "tool", "content": "found 2",
         "tool_name": "search_catalog", "tool_params": "", "created_at": 102.0},
        {"id": 4, "role": "assistant", "content": "找到 2 个。",
         "tool_name": "", "tool_params": "", "created_at": 103.0},
    ]


def test_build_trace_shape_validation_and_replay():
    trace = build_trace(_sample_messages(), session_id="s1", title="T",
                        created_at=99.0)
    assert trace["schema_version"] == SCHEMA_VERSION
    assert [s["source"] for s in trace["steps"]] == ["user", "agent", "agent"]
    agent_step = trace["steps"][1]
    assert agent_step["tool_calls"][0]["tool_call_id"] == "call_2"
    assert agent_step["tool_calls"][0]["function_name"] == "search_catalog"
    assert agent_step["tool_calls"][0]["arguments"] == {"q": "qwen"}
    assert agent_step["observation"]["results"] == [
        {"source_call_id": "call_2", "content": "found 2"}]
    assert validate_trace(trace) == []

    events = replay_trace(trace)
    kinds = [e["kind"] for e in events]
    assert kinds == ["message", "tool_call", "observation", "message"]
    assert events[1]["tool_args"] == {"q": "qwen"}
    assert events[2]["text"] == "found 2"

    summary = trace_summary(trace)
    assert summary == {
        "schema_version": SCHEMA_VERSION, "steps": 3, "user_steps": 1,
        "agent_steps": 2, "tool_calls": 1, "issues": 0,
    }
    parsed = json.loads(export_trace_json(trace))
    assert parsed["steps"][0]["message"] == "查一下目录"


def test_validate_trace_flags_structural_problems():
    assert validate_trace("nope") == ["trace is not an object"]
    bad = {
        "schema_version": "ATIF-v0",
        "steps": [
            {"step_id": 2, "source": "user", "message": "x"},
            {"step_id": 2, "source": "weird", "message": "y",
             "tool_calls": [{"tool_call_id": "c1", "function_name": "f"}],
             "observation": {"results": [{"source_call_id": "missing"}]}},
            {"step_id": 3, "source": "agent",
             "tool_calls": [{"tool_call_id": "c1", "function_name": ""}]},
        ],
    }
    issues = validate_trace(bad)
    joined = " | ".join(issues)
    assert "schema_version" in joined
    assert "out of order" in joined
    assert "invalid source" in joined
    assert "unknown call" in joined
    assert "duplicate tool_call_id" in joined
    assert "without function_name" in joined


def test_orphan_tool_message_kept_as_own_step_and_bad_params_preserved():
    msgs = [
        {"id": 7, "role": "assistant", "content": "跑一下",
         "tool_name": "run", "tool_params": "not json", "created_at": 1.0},
        {"id": 8, "role": "tool", "content": "lonely", "tool_name": "other",
         "created_at": 2.0},
    ]
    trace = build_trace(msgs)
    assert trace["steps"][0]["tool_calls"][0]["arguments"] == {"_raw": "not json"}
    assert trace["steps"][1]["source"] == "tool"
    assert trace["steps"][1]["message"] == "lonely"
    assert validate_trace(trace) == []


def test_agent_export_and_replay_session_trace(tmp_path):
    mem = AgentMemory(tmp_path / "mem.sqlite")
    mem.create_session("s-1", "会话")
    mem.add_message("s-1", "user", "你好")
    mem.add_message("s-1", "assistant", "思考中", tool_name="echo",
                    tool_params='{"x":1}')
    mem.add_message("s-1", "tool", "1", tool_name="echo")
    mem.add_message("s-1", "assistant", "完成")

    class _Shim:
        def __init__(self, m):
            self.memory = m

    from app.agent.agent import Agent
    shim = _Shim(mem)
    shim.export_session_trace = lambda sid: Agent.export_session_trace(shim, sid)
    trace = Agent.export_session_trace(shim, "s-1")
    assert trace["validation"]["ok"] is True
    assert trace["title"] == "会话"
    assert len(trace["steps"]) == 3
    replay = Agent.replay_session_trace(shim, "s-1")
    assert replay["summary"]["tool_calls"] == 1
    assert [e["kind"] for e in replay["events"]] == [
        "message", "message", "tool_call", "observation", "message"]
    with pytest.raises(KeyError):
        Agent.export_session_trace(shim, "missing")


# ---------------------------------------------------------------------------
# MCP MRTR (2026-07-28 input_required)
# ---------------------------------------------------------------------------
class _FakeSession:
    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def call_tool(self, tool, arguments, **kwargs):
        self.calls.append((tool, arguments, kwargs))
        item = self.results.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class _FakeCtx:
    async def __aenter__(self):
        return (None, None)

    async def __aexit__(self, *a):
        return False


@pytest.mark.asyncio
async def test_mcp_mrtr_elicitation_accepts_via_handler(tmp_path, monkeypatch):
    import mcp.types as mt
    mgr = MCPManager(tmp_path)
    srv = mgr.add_server("x", "streamable-http", "https://h/mcp")
    need = mt.InputRequiredResult(
        input_requests={"q1": mt.ElicitRequest(params=mt.ElicitRequestFormParams(
            message="要确认吗?", requested_schema={"type": "object"}))},
        request_state="state-1")
    ok = mt.CallToolResult(content=[mt.TextContent(type="text", text="done")])
    sess = _FakeSession([need, ok])
    monkeypatch.setattr(MCPManager, "_session",
                        staticmethod(_fake_session(sess)))
    seen = []
    mgr.set_input_handler(lambda info: (seen.append(info) or
                                        {"action": "accept", "content": {"ok": True}}))
    out = await mgr.a_call(srv["id"], "do", {"a": 1})
    assert out["text"] == "done"
    assert seen and seen[0]["message"] == "要确认吗?"
    assert sess.calls[0][2]["allow_input_required"] is True
    assert "input_responses" not in sess.calls[0][2]
    resp = sess.calls[1][2]["input_responses"]["q1"]
    assert resp.action == "accept" and resp.content == {"ok": True}
    assert sess.calls[1][2]["request_state"] == "state-1"


@pytest.mark.asyncio
async def test_mcp_mrtr_without_handler_declines(tmp_path, monkeypatch):
    import mcp.types as mt
    mgr = MCPManager(tmp_path)
    srv = mgr.add_server("x", "streamable-http", "https://h/mcp")
    need = mt.InputRequiredResult(
        input_requests={"q1": mt.ElicitRequest(params=mt.ElicitRequestFormParams(
            message="?", requested_schema={"type": "object"}))},
        request_state="st")
    ok = mt.CallToolResult(content=[mt.TextContent(type="text", text="declined-ok")])
    sess = _FakeSession([need, ok])
    monkeypatch.setattr(MCPManager, "_session",
                        staticmethod(_fake_session(sess)))
    out = await mgr.a_call(srv["id"], "do", {})
    assert out["text"] == "declined-ok"
    assert sess.calls[1][2]["input_responses"]["q1"].action == "decline"


@pytest.mark.asyncio
async def test_mcp_mrtr_loops_are_bounded(tmp_path, monkeypatch):
    import mcp.types as mt
    mgr = MCPManager(tmp_path)
    srv = mgr.add_server("x", "streamable-http", "https://h/mcp")
    def need():
        return mt.InputRequiredResult(
            input_requests={"q1": mt.ElicitRequest(params=mt.ElicitRequestFormParams(
                message="?", requested_schema={"type": "object"}))},
            request_state="st")
    sess = _FakeSession([need(), need(), need(), need(), need()])
    monkeypatch.setattr(MCPManager, "_session",
                        staticmethod(_fake_session(sess)))
    with pytest.raises(MCPError, match="still requires input"):
        await mgr.a_call(srv["id"], "do", {})


@pytest.mark.asyncio
async def test_mcp_mrtr_unsupported_request_type_is_reported(tmp_path, monkeypatch):
    import mcp.types as mt
    mgr = MCPManager(tmp_path)
    srv = mgr.add_server("x", "streamable-http", "https://h/mcp")
    req = mt.CreateMessageRequest(params=mt.CreateMessageRequestParams(
        messages=[], max_tokens=16))
    need = mt.InputRequiredResult(input_requests={"s1": req}, request_state="st")
    sess = _FakeSession([need])
    monkeypatch.setattr(MCPManager, "_session",
                        staticmethod(_fake_session(sess)))
    with pytest.raises(MCPError, match="unsupported input"):
        await mgr.a_call(srv["id"], "do", {})


def _fake_session(sess):
    async def _session(server):
        return sess, _FakeCtx()
    return _session


def test_routes_trace_and_chat_template(tmp_path):
    from starlette.testclient import TestClient

    from app.main import app
    c = TestClient(app)
    r = c.get("/api/chat-template/inspect")
    assert r.status_code == 400
    r = c.get("/api/chat-template/inspect", params={"path": "../../etc"})
    assert r.status_code == 400
    r = c.get("/api/chat-template/inspect", params={"path": "nope-xyz"})
    assert r.status_code in (404, 400)
    r = c.get("/api/agent/sessions/no-such-session/trace")
    assert r.status_code == 404
