"""本机外部服务探测：只认官方默认端口，解析出模型名，不误报。"""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from app import external_probe


def _serve(payload: dict, path_prefix: str) -> tuple[HTTPServer, int]:
    class H(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - http.server API
            if self.path.startswith(path_prefix):
                body = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, *args):  # noqa: ANN002 - silence
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


@pytest.fixture(autouse=True)
def _clear_cache():
    external_probe._cache["value"] = None
    external_probe._cache["at"] = 0.0
    yield


def test_openai_models_are_parsed(monkeypatch):
    srv, port = _serve({"data": [{"id": "qwen2.5-0.5b"}, {"id": "llama3:8b"}]}, "/v1/models")
    monkeypatch.setitem(external_probe.DEFAULT_ENDPOINTS, "vllm",
                        [{"port": port, "path": "/v1/models", "kind": "openai"}])
    res = external_probe.scan(force=True)
    hits = [h for h in res["found"] if h["engine"] == "vllm"]
    assert hits and hits[0]["models"] == ["qwen2.5-0.5b", "llama3:8b"]
    assert hits[0]["url"] == f"http://127.0.0.1:{port}"
    srv.shutdown()


def test_ollama_tags_are_parsed(monkeypatch):
    srv, port = _serve({"models": [{"name": "llama3:8b"}]}, "/api/tags")
    monkeypatch.setitem(external_probe.DEFAULT_ENDPOINTS, "ollama",
                        [{"port": port, "path": "/api/tags", "kind": "ollama"}])
    hits = [h for h in external_probe.scan(force=True)["found"] if h["engine"] == "ollama"]
    assert hits and hits[0]["models"] == ["llama3:8b"]
    srv.shutdown()


def test_closed_port_is_not_reported(monkeypatch):
    # Port 1 is never a real service; the scan must stay silent, not guess.
    monkeypatch.setattr(external_probe, "DEFAULT_ENDPOINTS",
                        {"vllm": [{"port": 1, "path": "/v1/models", "kind": "openai"}]})
    assert external_probe.scan(force=True, timeout=0.2)["found"] == []


def test_scan_is_cached_until_forced(monkeypatch):
    calls = {"n": 0}
    real = external_probe._probe

    def counting(*a, **kw):
        calls["n"] += 1
        return real(*a, **kw)

    monkeypatch.setattr(external_probe, "_probe", counting)
    monkeypatch.setattr(external_probe, "DEFAULT_ENDPOINTS",
                        {"vllm": [{"port": 1, "path": "/v1/models", "kind": "openai"}]})
    first = external_probe.scan(force=True, timeout=0.2)
    second = external_probe.scan(timeout=0.2)
    assert calls["n"] == 1
    assert first["cached"] is False and second["cached"] is True


def test_default_endpoints_match_known_ports():
    assert external_probe.DEFAULT_ENDPOINTS["vllm"][0]["port"] == 8000
    assert external_probe.DEFAULT_ENDPOINTS["ollama"][0]["port"] == 11434
    assert external_probe.DEFAULT_ENDPOINTS["comfyui"][0]["port"] == 8188
    assert external_probe.DEFAULT_ENDPOINTS["sglang"][0]["port"] == 30000
    # 不确定的默认端口宁可不登记
    assert "sglang-omni" not in external_probe.DEFAULT_ENDPOINTS


def test_peek_only_reads_cache_and_merges_local_hit(monkeypatch):
    srv, port = _serve({"data": [{"id": "m1"}]}, "/v1/models")
    monkeypatch.setitem(external_probe.DEFAULT_ENDPOINTS, "vllm",
                        [{"port": port, "path": "/v1/models", "kind": "openai"}])
    external_probe.scan(force=True)
    assert external_probe.peek()["vllm"]["url"] == f"http://127.0.0.1:{port}"
    srv.shutdown()

    # 清掉缓存后 peek 必须是空，且不能偷偷发起探测
    external_probe._cache["value"] = None
    external_probe._cache["at"] = 0.0
    assert external_probe.peek() == {}


def test_engine_row_exposes_local_service_when_scan_found_it(tmp_path, monkeypatch):
    from app import engines as engines_mod

    monkeypatch.setattr(external_probe, "peek",
                        lambda: {"vllm": {"url": "http://127.0.0.1:8000", "models": ["m"]}})
    rows = engines_mod.list_engines_status({"vllm": {"name": "vLLM"}}, tmp_path)
    av = rows[0]["availability"]
    assert av["local_url"] == "http://127.0.0.1:8000"
    assert av["local_models"] == ["m"]
