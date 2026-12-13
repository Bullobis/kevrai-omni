from app import magnitude_runtime, tiered_runtime
from app.engine_router import resolve_engine


def test_dense_model_stays_on_llamacpp():
    plan = tiered_runtime.plan_tiers(
        total_weights_gb=17.5,
        active_weights_gb=17.5,
        vram_gb=24,
        ram_gb=64,
        ssd_free_gb=200,
        kv_gb=2,
        is_moe=False,
    )
    assert plan["engine"] == "llamacpp"
    assert plan["fits"] is True
    assert plan["weights"]["vram_gb"] == 17.5


def test_sparse_moe_over_vram_uses_magnitude_and_splits_weights():
    plan = tiered_runtime.plan_tiers(
        total_weights_gb=138.0,
        active_weights_gb=4.0,
        vram_gb=32,
        ram_gb=64,
        ssd_free_gb=400,
        kv_gb=8,
    )
    assert plan["engine"] == "magnitude"
    assert plan["fits"] is True
    assert plan["weights"]["vram_gb"] == 31.0  # 32 - 1 GB KV reserve
    assert plan["weights"]["ram_gb"] == 60.0  # 64 - 4 GB RAM reserve
    assert plan["weights"]["ssd_gb"] == 47.0
    assert plan["kv"]["vram_gb"] == 0.0
    assert plan["kv"]["ssd_gb"] == 8.0
    assert plan["ssd_total_gb"] == 55.0


def test_active_experts_must_fit_in_vram():
    plan = tiered_runtime.plan_tiers(
        total_weights_gb=138.0,
        active_weights_gb=40.0,
        vram_gb=24,
        ram_gb=64,
        ssd_free_gb=500,
    )
    assert plan["engine"] == "none"
    assert plan["fits"] is False
    assert any("激活专家" in n for n in plan["notes"])


def test_ssd_shortage_marks_not_fit():
    plan = tiered_runtime.plan_tiers(
        total_weights_gb=138.0,
        active_weights_gb=4.0,
        vram_gb=32,
        ram_gb=64,
        ssd_free_gb=10,
    )
    assert plan["fits"] is False
    assert any("SSD" in n for n in plan["notes"])


def test_unknown_model_size_is_not_a_green_light():
    plan = tiered_runtime.plan_tiers(
        total_weights_gb=0,
        active_weights_gb=0,
        vram_gb=24,
        ram_gb=64,
        ssd_free_gb=500,
    )
    assert plan["engine"] == "none"
    assert plan["fits"] is False
    assert any("未填" in n for n in plan["notes"])


def test_unknown_kv_is_not_silently_estimated():
    plan = tiered_runtime.plan_tiers(
        total_weights_gb=17.5,
        active_weights_gb=17.5,
        vram_gb=24,
        ram_gb=64,
        ssd_free_gb=200,
        kv_gb=0,
    )
    assert plan["kv"]["total_gb"] == 0
    assert any("KV" in n for n in plan["notes"])


def test_magnitude_status_offline_is_a_normal_answer(monkeypatch):
    monkeypatch.setattr(magnitude_runtime, "load_config", lambda: {
        "base_url": "http://127.0.0.1:9/inference", "model": "",
    })
    monkeypatch.setattr(magnitude_runtime.shutil, "which", lambda _: "")
    out = magnitude_runtime.status()
    assert out["ok"] is True
    assert out["installed"] is False
    assert out["running"] is False
    assert out["license"] == "Apache-2.0"
    assert out["tiering"]["weights"] == ["vram", "ram", "ssd"]


def test_magnitude_plan_wraps_inputs():
    out = magnitude_runtime.plan({"total_weights_gb": 138, "active_weights_gb": 4,
                                  "vram_gb": 32, "ram_gb": 64, "ssd_free_gb": 400})
    assert out["engine"] == "magnitude"
    assert out["inputs"]["vram_gb"] == 32


def test_engine_router_marks_magnitude_external():
    out = resolve_engine(["magnitude"], explicit="magnitude")
    assert out["runtime"] == "external"
    assert out["route"] is None
    assert "Magnitude" in out["note"]


def test_base_url_accepts_openai_style_v1_suffix():
    assert magnitude_runtime._normalize_base("http://127.0.0.1:10100/inference/v1") == (
        "http://127.0.0.1:10100/inference"
    )
    assert magnitude_runtime._normalize_base(" http://127.0.0.1:10100/inference/v1/ ") == (
        "http://127.0.0.1:10100/inference"
    )
    assert magnitude_runtime._normalize_base("") == magnitude_runtime.DEFAULT_BASE


def test_apply_as_external_runtime_strips_v1(monkeypatch):
    monkeypatch.setattr(magnitude_runtime, "load_config", lambda: {
        "base_url": "http://127.0.0.1:10100/inference/v1", "model": "qwen-test",
    })
    out = magnitude_runtime.apply_as_external_runtime()
    assert out["base_url"] == "http://127.0.0.1:10100/inference"
    assert out["model"] == "qwen-test"


def test_magnitude_probe_reads_openai_models(monkeypatch):
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - stdlib handler name
            if self.path != "/v1/models":
                self.send_response(404)
                self.end_headers()
                return
            body = json.dumps({"data": [{"id": "qwen-test", "owned_by": "local"}]}).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{srv.server_port}"
        monkeypatch.setattr(magnitude_runtime, "load_config", lambda: {"base_url": base, "model": ""})
        out = magnitude_runtime.status()
        assert out["running"] is True
        assert out["models"][0]["id"] == "qwen-test"
        # A pasted OpenAI base ending in /v1 must not become /v1/v1/models.
        with_v1 = magnitude_runtime.list_models(base + "/v1")
        assert with_v1["ok"] is True
        assert with_v1["models"][0]["id"] == "qwen-test"
    finally:
        srv.shutdown()
        srv.server_close()
