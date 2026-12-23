"""Tests for 4.19.7: interactive MRTR input queue, sandboxed Jinja chat-template
rendering + extra family fallbacks."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from app import chat_template as ct
from app.mcp_manager import INPUT_WAIT_TIMEOUT, MCPConfigError, MCPManager


# ---------------------------------------------------------------------------
# MRTR interactive input queue
# ---------------------------------------------------------------------------
def test_submit_unknown_request_and_bad_action(tmp_path: Path) -> None:
    mgr = MCPManager(tmp_path)
    with pytest.raises(MCPConfigError):
        mgr.submit_input("inp_missing", "accept", {})
    with pytest.raises(MCPConfigError):
        mgr.submit_input("inp_missing", "nope", {})
    assert mgr.list_pending_inputs() == []


def test_wait_for_user_input_roundtrip(tmp_path: Path) -> None:
    mgr = MCPManager(tmp_path)

    async def scenario() -> dict:
        task = asyncio.create_task(mgr.wait_for_user_input({
            "tool": "ask_user", "message": "Which city?",
            "requestedSchema": {"type": "object",
                                "properties": {"city": {"type": "string"}},
                                "required": ["city"]},
        }))
        for _ in range(100):
            pending = mgr.list_pending_inputs()
            if pending:
                break
            await asyncio.sleep(0.01)
        assert len(pending) == 1
        req = pending[0]
        assert req["tool"] == "ask_user"
        assert req["message"] == "Which city?"
        assert req["requestedSchema"]["required"] == ["city"]
        res = mgr.submit_input(req["id"], "accept", {"city": "Shenzhen"})
        assert res["ok"] is True and res["action"] == "accept"
        return await asyncio.wait_for(task, 2)

    out = asyncio.run(scenario())
    assert out == {"action": "accept", "content": {"city": "Shenzhen"}}
    assert mgr.list_pending_inputs() == []


def test_wait_for_user_input_timeout_declines(tmp_path: Path,
                                              monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.mcp_manager.INPUT_WAIT_TIMEOUT", 0.05)
    mgr = MCPManager(tmp_path)
    out = asyncio.run(mgr.wait_for_user_input({"tool": "x", "message": "m"}))
    assert out is None
    assert mgr.list_pending_inputs() == []
    assert INPUT_WAIT_TIMEOUT > 1


# ---------------------------------------------------------------------------
# Jinja sandbox + family fallbacks
# ---------------------------------------------------------------------------
MSGS = [
    {"role": "system", "content": "Be brief."},
    {"role": "user", "content": "Hi"},
    {"role": "assistant", "content": "Hello"},
    {"role": "user", "content": "Again"},
]


def test_render_with_jinja_chatml() -> None:
    tpl = ("{% for m in messages %}<|im_start|>{{ m['role'] }}\n{{ m['content'] }}"
           "<|im_end|>\n{% endfor %}{% if add_generation_prompt %}"
           "<|im_start|>assistant\n{% endif %}")
    out = ct.render_with_jinja(tpl, MSGS)
    assert out.startswith("<|im_start|>system\nBe brief.<|im_end|>\n")
    assert out.endswith("<|im_start|>assistant\n")


def test_render_with_jinja_raise_exception_and_sandbox() -> None:
    tpl = "{% if messages|length > 2 %}{{ raise_exception('too many') }}{% endif %}ok"
    with pytest.raises(ct.TemplateRenderError, match="too many"):
        ct.render_with_jinja(tpl, MSGS)
    # sandbox blocks dunder attribute traversal
    bad = "{{ ''.__class__.__mro__ }}"
    with pytest.raises(ct.TemplateRenderError):
        ct.render_with_jinja(bad, MSGS)
    with pytest.raises(ct.TemplateRenderError):
        ct.render_with_jinja("plain text, no tags", MSGS)


def test_render_auto_jinja_then_fallback(tmp_path: Path) -> None:
    cfg = tmp_path / "tokenizer_config.json"
    tpl = ("<|im_start|>{% for m in messages %}[{{ m['role'] }}:{{ m['content'] }}]"
           "{% endfor %}{% if add_generation_prompt %}ASSIST{% endif %}")
    cfg.write_text(json.dumps({"chat_template": tpl}), encoding="utf-8")
    out = ct.render_auto(tmp_path, MSGS)
    assert out["method"] == "jinja"
    assert out["template_source"] == "tokenizer_config"
    assert "ASSIST" in out["prompt"]

    # broken template -> reviewed family fallback
    cfg.write_text(json.dumps({"chat_template": "<|im_start|>{% if x %}"}),
                   encoding="utf-8")
    out2 = ct.render_auto(tmp_path, MSGS)
    assert out2["method"] == "family_fallback"
    assert out2["prompt"].startswith("<|im_start|>system\nBe brief.<|im_end|>")
    assert any(e.startswith("jinja:") for e in out2["errors"])

    # prefer_jinja=False skips Jinja entirely
    cfg.write_text(json.dumps({"chat_template": tpl}), encoding="utf-8")
    out3 = ct.render_auto(tmp_path, MSGS, prefer_jinja=False)
    assert out3["method"] == "family_fallback"


def test_new_family_detection() -> None:
    assert ct.detect_family("[INST] <<SYS>>\nx\n<</SYS>>\n\ny [/INST]") == "llama2"
    assert ct.detect_family("<|system|>\nS\n<|user|>\nHi\n<|assistant|>\n") == "zephyr"
    assert ct.detect_family("<|user|>\nHi\n<|end|>\n<|assistant|>\n") == "phi3"
    assert ct.detect_family("[INST] hi [/INST]") == "mistral"


def test_render_new_families() -> None:
    phi = ct.render_chat(MSGS, "phi3")
    assert phi.startswith("<|system|>\nBe brief.<|end|>\n<|user|>\nHi<|end|>\n")
    assert phi.endswith("<|assistant|>\n")
    assert ct.render_chat(MSGS, "phi") == phi
    zephyr = ct.render_chat(MSGS, "zephyr")
    assert zephyr.startswith("<|system|>\nBe brief.<|endoftext|>\n")
    assert zephyr.endswith("<|assistant|>\n")
    l2 = ct.render_chat(MSGS, "llama2")
    assert l2.startswith("<s>[INST] <<SYS>>\nBe brief.\n<</SYS>>\n\nHi [/INST]")
    assert "Hello</s>" in l2 and "Again [/INST]" in l2
    with pytest.raises(ValueError):
        ct.render_chat(MSGS, "unknown")


def test_render_with_jinja_strftime_now() -> None:
    out = ct.render_with_jinja("{{ strftime_now('%Y') }}", MSGS)
    assert out.isdigit() and len(out) == 4

# ---------------------------------------------------------------------------
# External MCP config import (Claude Code / Codex / Cursor)
# ---------------------------------------------------------------------------
def test_import_external_configs(tmp_path: Path) -> None:
    claude = tmp_path / ".claude.json"
    claude.write_text(json.dumps({
        "mcpServers": {
            "fs": {"command": "npx", "args": ["-y", "@mcp/fs", "/tmp"], "env": {"A": "1"}},
            "remote": {"type": "http", "url": "https://example.com/mcp"},
        },
        "projects": {"/x": {"mcpServers": {
            "remote": {"url": "https://dup.example.com/mcp"},
            "sse1": {"url": "https://example.com/sse"},
        }}},
    }), encoding="utf-8")
    codex = tmp_path / "config.toml"
    codex_text = """
[mcp_servers.uvtools]
command = "uvx"
args = ["mcp-server-time"]

[mcp_servers.sh]
command = "bash"
args = ["-c", "echo hi"]

[mcp_servers.badurl]
url = "ftp://nope"
"""
    codex.write_text(codex_text, encoding="utf-8")
    missing = tmp_path / "nope.json"

    mgr = MCPManager(tmp_path / "data")
    res = mgr.import_external_configs([str(claude), str(codex), str(missing)])
    assert sorted(res["added"]) == ["fs", "remote", "sse1", "uvtools"]
    files = {Path(f["path"]).name: f for f in res["files"]}
    assert files["nope.json"]["status"] == "missing"
    assert files[".claude.json"]["added"] == 3
    reasons = {s["name"]: s["reason"] for s in res["skipped"]}
    assert "shell interpreter" in reasons["sh"]
    assert "badurl" in reasons
    servers = {s["name"]: s for s in mgr.list_servers()}
    assert servers["fs"]["transport"] == "stdio"
    assert servers["fs"]["args"] == ["-y", "@mcp/fs", "/tmp"]
    assert servers["remote"]["transport"] == "streamable-http"
    assert servers["sse1"]["transport"] == "sse"
    assert servers["uvtools"]["command"] == "uvx"
    res2 = mgr.import_external_configs([str(claude)])
    assert res2["added"] == []
    assert all("already exists" in s["reason"] for s in res2["skipped"])
