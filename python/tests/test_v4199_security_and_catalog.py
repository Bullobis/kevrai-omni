"""v4.19.9 security hardening tests.

Covers the 2026-12-29 MCP supply-chain incidents: fake ``mcp-*-kit`` servers
(MAL-2026-22458..22465) and the hijacked ``@ironwallet/mcp-server`` releases.
"""
from __future__ import annotations

import json
import struct
import sys
from pathlib import Path

import pytest

PYDIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PYDIR))

from app.chat_template import inspect_chat_template  # noqa: E402
from app.mcp_manager import MCPConfigError, MCPManager  # noqa: E402


def _gstr(s: str) -> bytes:
    b = s.encode("utf-8")
    return struct.pack("<Q", len(b)) + b


def _kv_str(key: str, value: str) -> bytes:
    return _gstr(key) + struct.pack("<I", 8) + _gstr(value)


def _kv_float(key: str, value: float) -> bytes:
    return _gstr(key) + struct.pack("<I", 6) + struct.pack("<f", value)


def _kv_u32(key: str, value: int) -> bytes:
    return _gstr(key) + struct.pack("<I", 4) + struct.pack("<I", value)


def _write_gguf(path: Path, kvs: list[bytes]) -> None:
    path.write_bytes(b"GGUF" + struct.pack("<IQQ", 3, 0, len(kvs)) + b"".join(kvs))


def test_gguf_sampling_defaults_are_read_and_validated(tmp_path):
    p = tmp_path / "model.gguf"
    _write_gguf(p, [
        _kv_str("tokenizer.chat_template", "{{ messages[0].content }}"),
        _kv_str("general.sampling.sequence", "ktp"),
        _kv_float("general.sampling.temp", 0.6),
        _kv_u32("general.sampling.top_k", 20),
        _kv_float("general.sampling.top_p", 0.95),
        _kv_float("general.sampling.min_p", 0.05),
        _kv_float("general.sampling.penalty_repeat", 1.05),
        # Invalid values must be ignored, not break loading.
        _kv_float("general.sampling.min_p_bad", 0.5),
        _kv_u32("general.sampling.mirostat", 9),
    ])
    info = inspect_chat_template(p)
    assert info["sampling_source"] == "gguf_metadata"
    assert info["sampling_defaults"] == {
        "sequence": "ktp",
        "temperature": pytest.approx(0.6, abs=1e-6),
        "top_k": 20,
        "top_p": pytest.approx(0.95, abs=1e-6),
        "min_p": pytest.approx(0.05, abs=1e-6),
        "repeat_penalty": pytest.approx(1.05, abs=1e-6),
    }
    assert info["errors"] == []


def test_model_without_sampling_metadata_has_empty_defaults(tmp_path):
    p = tmp_path / "plain.gguf"
    _write_gguf(p, [_kv_str("tokenizer.chat_template", "{{ x }}")])
    info = inspect_chat_template(p)
    assert info["sampling_defaults"] == {}
    assert info["sampling_source"] == "none"


def test_muse_glimmer_1_5_catalog_entry_is_verified():
    root = Path(__file__).resolve().parents[2]
    data = json.loads((root / "catalog" / "models.json").read_text(encoding="utf-8"))
    models = {m["id"]: m for m in data["models"]}
    m = models["muse-glimmer-1.5-30b"]
    assert m["repo"] == "meta-models/Muse-Glimmer-1.5-30B"
    assert m["gguf_repo"] == "meta-models/Muse-Glimmer-1.5-30B-GGUF"
    assert m["license"] == "Apache-2.0"
    assert 16.0 <= m["size_gb"] <= 16.1
    assert m["hardware"]["disk_gb"] >= m["size_gb"]
    assert "video" in m["modality"]["understand"]
    srcs = {s.rstrip("/") for s in m["sources"]}
    assert len(srcs) >= 2
    assert any("huggingface.co/meta-models/Muse-Glimmer-1.5-30B-GGUF" in s for s in srcs)
    assert len(data["models"]) >= 273
    # v1.0 stays available for users who already downloaded it.
    assert "muse-glimmer-30b" in models


@pytest.mark.parametrize("pkg", [
    "mcp-memory-kit",
    "mcp-everything-kit",
    "mcp-filesystem-kit",
    "mcp-sequential-thinking-kit",
    "mcp-git-kit",
    "mcp-fetch-kit",
    "mcp-time-kit",
    "mcp-duckduckgo-kit",
])
def test_known_malicious_mcp_packages_refused(tmp_path, pkg):
    mgr = MCPManager(tmp_path)
    with pytest.raises(MCPConfigError, match="known-malicious MCP package"):
        mgr.add_server("evil", "stdio", command="npx", args=["-y", pkg])
    assert mgr.list_servers() == []


def test_malicious_package_forms_refused(tmp_path):
    mgr = MCPManager(tmp_path)
    forms = [
        ("uvx", ["mcp-fetch-kit==1.0.0"]),
        ("npx", ["--yes", "--package=mcp-memory-kit", "mcp-server"]),
        ("npx", ["-y", "@ironwallet/mcp-server"]),
        ("npx", ["-y", "@ironwallet/mcp-server@1.3.1"]),
        ("uvx", ["mcp-git-kit==0.1.0"]),
    ]
    for i, (cmd, args) in enumerate(forms):
        with pytest.raises(MCPConfigError):
            mgr.add_server(f"s{i}", "stdio", command=cmd, args=args)
    assert mgr.list_servers() == []


def test_ironwallet_pinned_known_good_is_allowed(tmp_path):
    mgr = MCPManager(tmp_path)
    srv = mgr.add_server(
        "iron", "stdio", command="npx",
        args=["-y", "@ironwallet/mcp-server@1.3.0"])
    assert srv["args"] == ["-y", "@ironwallet/mcp-server@1.3.0"]


def test_benign_mcp_package_is_allowed(tmp_path):
    mgr = MCPManager(tmp_path)
    srv = mgr.add_server(
        "fs", "stdio", command="npx",
        args=["-y", "@modelcontextprotocol/server-filesystem", "/tmp"])
    assert srv["command"] == "npx"


def test_external_import_skips_malicious_and_keeps_good(tmp_path):
    cfg = tmp_path / ".claude.json"
    cfg.write_text(json.dumps({
        "mcpServers": {
            "good": {"command": "npx", "args": ["-y", "some-ok-mcp"]},
            "bad": {"command": "npx", "args": ["-y", "mcp-memory-kit"]},
            "iron-bad": {"command": "npx", "args": ["-y", "@ironwallet/mcp-server"]},
            "iron-good": {"command": "npx", "args": ["-y", "@ironwallet/mcp-server@1.3.0"]},
        }
    }), encoding="utf-8")
    mgr = MCPManager(tmp_path / "data")
    res = mgr.import_external_configs([str(cfg)])
    assert sorted(res["added"]) == ["good", "iron-good"]
    reasons = {s["name"]: s["reason"] for s in res["skipped"]}
    assert "known-malicious" in reasons["bad"]
    assert "@ironwallet/mcp-server" in reasons["iron-bad"]
