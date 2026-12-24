"""hybrid_runtime glue tests, against a fake hybrid-engine checkout.

The real engine is a third-party checkout that may not be present in CI, so the
fixture below reproduces exactly the surface our driver imports:
``ModelCfg`` / ``HardwareCfg`` / ``SimCfg`` / ``Simulation.run().as_dict()``.
Its numbers are synthetic but deterministic, which is what the glue needs: it
must pass the right knobs through, clamp bad ones, and shape the answer without
inventing fields.
"""
import os
import pathlib
import textwrap
from pathlib import Path

import pytest

from app import hybrid_runtime, tiered_runtime

FAKE_INIT = '__version__ = "9.9.9"\n'

FAKE_CONFIG = textwrap.dedent('''
from dataclasses import dataclass


@dataclass
class ModelCfg:
    name: str = "fake"
    layers: int = 62
    experts: int = 256
    topk: int = 8
    expert_bytes: int = 8 * 1024 * 1024


@dataclass
class HardwareCfg:
    name: str = "fake"
    vram_records: int = 768
    ram_records: int = 4096
    ssd_bw_GBs: float = 3.5
    dma_bw_GBs: float = 22.0
    ssd_policy: str = "uncached"


@dataclass
class SimCfg:
    tokens: int = 40
    draft_len: int = 2
    prefetch_steps: int = 1
    predict_accuracy: float = 0.85
    accept_rate: float = 0.8
    route_inertia: float = 0.55
    kv_mode: str = "full"
    kv_quant: str = "fp16"
''')

FAKE_SIM = textwrap.dedent('''
from .config import ModelCfg, HardwareCfg, SimCfg


class _Result:
    def __init__(self, m, hw, s):
        self.m, self.hw, self.s = m, hw, s

    def as_dict(self):
        # Deterministic and monotone in the knobs the glue passes through:
        # more draft tokens => higher tok/s; a wider window => lower tok/s.
        base = 6.0
        toks = base * (1.0 + 0.5 * self.s.draft_len) / self.s.prefetch_steps
        return {
            "tokens": self.s.tokens,
            "toks_per_s": toks,
            "hit_rate": 0.9 - 0.01 * self.s.prefetch_steps,
            "ssd_GB_per_token": 0.5,
            "stall_ms": 100.0,
            "sync_ms": 20.0,
            "compute_ms": 10.0,
            "worst_case_bound_toks_per_s": 0.841,
            "wasted": 7,
            "residency": {"bank": self.hw.vram_records, "host": self.hw.ram_records,
                          "file": self.m.layers * self.m.experts},
            "echo": {"layers": self.m.layers, "expert_bytes": self.m.expert_bytes,
                     "draft": self.s.draft_len, "window": self.s.prefetch_steps},
        }


class Simulation:
    def __init__(self, m, hw, s):
        self.m, self.hw, self.s = m, hw, s

    def run(self):
        return _Result(self.m, self.hw, self.s)
''')


@pytest.fixture()
def fake_engine(tmp_path, monkeypatch):
    d = tmp_path / "hybrid-engine"
    pkg = d / "hybrid_engine"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text(FAKE_INIT, encoding="utf-8")
    (pkg / "config.py").write_text(FAKE_CONFIG, encoding="utf-8")
    (pkg / "sim.py").write_text(FAKE_SIM, encoding="utf-8")
    monkeypatch.setenv("KEVRAI_HYBRID_ENGINE", str(d))
    monkeypatch.setattr(hybrid_runtime, "_data_root",
                        lambda: tmp_path / "data")
    return d


def test_status_reports_the_checkout_and_version(fake_engine):
    st = hybrid_runtime.status()
    assert st["available"] is True
    assert Path(st["engine_dir"]).resolve() == fake_engine.resolve()
    assert st["version"] == "9.9.9"
    assert st["license"] == "MIT"
    assert st["simulated"] is True
    assert st["missing"] == []


def test_status_offline_is_an_answer_not_an_error(monkeypatch, tmp_path):
    monkeypatch.setattr(hybrid_runtime, "_data_root", lambda: tmp_path / "data")
    monkeypatch.setenv("KEVRAI_HYBRID_ENGINE", str(tmp_path / "nope"))
    monkeypatch.setattr(hybrid_runtime, "candidate_dirs",
                        lambda: [tmp_path / "nope"])
    out = hybrid_runtime.status()
    assert out["ok"] is True
    assert out["available"] is False
    assert any("hybrid-engine" in m for m in out["missing"])


def test_simulate_shapes_only_known_fields_and_labels_it_as_simulated(fake_engine):
    out = hybrid_runtime.simulate({"tokens": 12, "draft_len": 2, "prefetch_steps": 1})
    assert out["ok"] is True
    assert out["simulated"] is True
    assert out["tokens"] == 12
    assert out["toks_per_s"] == pytest.approx(12.0, abs=0.01)
    assert out["residency"]["bank"] == 768
    assert "echo" not in out  # never leak the engine's internal dict


def test_simulate_is_cached_across_calls(fake_engine):
    first = hybrid_runtime.simulate({"tokens": 10, "draft_len": 1})
    second = hybrid_runtime.simulate({"tokens": 10, "draft_len": 1})
    assert first["cached"] is False
    assert second["cached"] is True
    assert second["toks_per_s"] == first["toks_per_s"]


def test_clamps_reject_absurd_inputs(fake_engine):
    cfg = hybrid_runtime.normalize_request({
        "tokens": 99999, "draft_len": 99, "prefetch_steps": 0,
        "ssd_bw_gbs": -3, "predict_accuracy": 5, "policy": "whatever",
    })
    assert cfg["tokens"] == hybrid_runtime.MAX_TOKENS
    assert cfg["draft_len"] == hybrid_runtime.MAX_DRAFT
    assert cfg["prefetch_steps"] == 1
    assert cfg["ssd_bw_gbs"] == 0.1
    assert cfg["predict_accuracy"] == 1.0
    assert cfg["policy"] == "uncached"


def test_sweep_finds_the_best_cell_and_the_mtp_gain(fake_engine):
    out = hybrid_runtime.sweep({"tokens": 10, "drafts": [0, 2], "windows": [1]})
    assert out["ok"] is True
    assert out["best"]["draft_len"] == 2
    assert out["baseline_no_mtp"]["toks_per_s"] == pytest.approx(6.0)
    assert out["mtp_gain"] == pytest.approx(2.0, abs=0.02)
    assert out["mtp_pays_off"] is True
    assert out["simulated"] is True


def test_sweep_caps_the_grid(fake_engine):
    out = hybrid_runtime.sweep({
        "drafts": [0, 1, 2, 3, 4, 5], "windows": [1, 2, 3, 4],
    })
    assert out["ok"] is False
    assert "格点" in out["error"]


def test_derive_from_plan_divides_weights_by_records():
    plan = tiered_runtime.plan_tiers(
        total_weights_gb=138, active_weights_gb=4, vram_gb=32, ram_gb=64,
        ssd_free_gb=400, kv_gb=8,
    )
    d = hybrid_runtime.derive_from_plan(plan, {"layers": 62, "experts": 256})
    assert d["ok"] is True
    assert d["expert_bytes"] % 4096 == 0
    # 138 GiB over 62 x 256 records ~= 8.9 MiB, the same order as the engine's
    # own default of 8 MiB for a 2-bit Magnitude checkpoint.
    assert 8.0 < d["expert_mib"] < 9.5
    assert d["vram_records"] > 0 and d["ram_records"] > 0


def test_derive_from_plan_refuses_without_a_model_size():
    d = hybrid_runtime.derive_from_plan({"weights": {"total_gb": 0}})
    assert d["ok"] is False


def test_recommend_combines_capacity_and_preview(fake_engine):
    out = hybrid_runtime.recommend({
        "total_weights_gb": 138, "active_weights_gb": 4,
        "vram_gb": 32, "ram_gb": 64, "ssd_free_gb": 400, "tokens": 10,
    })
    assert out["plan"]["engine"] == "magnitude"
    assert out["preview"] and out["preview"]["simulated"] is True
    # The preview must run on the plan's derived capacity, not the defaults.
    assert out["derived"]["vram_records"] != 768


def test_recommend_stops_when_the_plan_says_it_cannot_fit(fake_engine):
    out = hybrid_runtime.recommend({
        "total_weights_gb": 138, "active_weights_gb": 40, "vram_gb": 24,
        "ram_gb": 64, "ssd_free_gb": 500,
    })
    assert out["plan"]["engine"] == "none"
    assert out["preview"] is None
    assert "跑不了" in out["note"]


def test_saved_engine_dir_wins_over_the_environment(fake_engine, tmp_path):
    other = tmp_path / "second"
    pkg = other / "hybrid_engine"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text(FAKE_INIT, encoding="utf-8")
    (pkg / "config.py").write_text(FAKE_CONFIG, encoding="utf-8")
    (pkg / "sim.py").write_text(FAKE_SIM, encoding="utf-8")
    hybrid_runtime.save_config(str(other))
    assert Path(hybrid_runtime.status()["engine_dir"]) == other.resolve()


def test_engine_dir_in_payload_overrides_everything(fake_engine, tmp_path):
    other = tmp_path / "third"
    pkg = other / "hybrid_engine"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text(FAKE_INIT, encoding="utf-8")
    (pkg / "config.py").write_text(FAKE_CONFIG, encoding="utf-8")
    (pkg / "sim.py").write_text(FAKE_SIM, encoding="utf-8")
    out = hybrid_runtime.simulate({"engine_dir": str(other), "tokens": 8})
    assert out["ok"] is True
    assert Path(out["engine_dir"]) == other.resolve()


def test_broken_engine_reports_stderr_not_a_traceback(fake_engine):
    (fake_engine / "hybrid_engine" / "sim.py").write_text(
        "raise RuntimeError('boom')\n", encoding="utf-8"
    )
    out = hybrid_runtime.simulate({"tokens": 8, "draft_len": 3})
    assert out["ok"] is False
    assert "boom" in out["error"] or out["error"]


def test_api_routes_expose_the_same_contract(fake_engine):
    from fastapi.testclient import TestClient

    from app.main import app

    client = TestClient(app)
    st = client.get("/api/hybrid/status").json()
    assert st["available"] is True
    sim = client.post("/api/hybrid/simulate", json={"tokens": 9, "draft_len": 1}).json()
    assert sim["ok"] is True and sim["simulated"] is True
    sw = client.post("/api/hybrid/sweep", json={
        "tokens": 9, "drafts": [0, 2], "windows": [1]
    }).json()
    assert sw["ok"] is True
    rec = client.post("/api/hybrid/recommend", json={
        "total_weights_gb": 138, "active_weights_gb": 4, "vram_gb": 32,
        "ram_gb": 64, "ssd_free_gb": 400, "tokens": 9,
    }).json()
    assert rec["plan"]["engine"] == "magnitude"


def test_real_checkout_if_present_is_usable():
    """Optional: the dev machine has the checkout, CI may not."""
    engine = hybrid_runtime.find_engine()
    if not engine or not hybrid_runtime._python():
        pytest.skip("no hybrid-engine checkout on this machine")
    out = hybrid_runtime.simulate({"tokens": 8, "draft_len": 0, "prefetch_steps": 1},
                                  use_cache=False)
    assert out["ok"] is True, out.get("error")
    assert out["simulated"] is True
    assert out["toks_per_s"] > 0
    assert 0.0 <= out["hit_rate"] <= 1.0
    # The engine must see the shape we passed, not its own defaults.
    assert out["config"]["draft_len"] == 0
    assert os.path.isabs(out["engine_dir"])

def test_discovery_walks_up_from_cwd_and_reports_what_it_searched(
    monkeypatch, tmp_path
):
    """A frozen sidecar cannot use __file__ to find the repo, so cwd must work."""
    engine = tmp_path / "repo" / "references" / "hybrid-engine"
    engine.mkdir(parents=True)
    (engine / "hybrid_engine").mkdir()
    (engine / "hybrid_engine" / "__init__.py").write_text("__version__='0.0.1'\n")
    (engine / "hybrid_engine" / "sim.py").write_text("")
    # Frozen sidecar: __file__ is inside the bundle, so pretend the source
    # layout is unknown and only cwd can be trusted.
    monkeypatch.setattr(hybrid_runtime, "_repo_root", lambda: tmp_path / "bundle")
    monkeypatch.chdir(tmp_path / "repo")
    monkeypatch.setenv("KEVRAI_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("KEVRAI_HYBRID_ENGINE", "")
    assert hybrid_runtime.find_engine() == engine

    other = tmp_path / "nowhere"
    other.mkdir()
    monkeypatch.chdir(other)
    status = hybrid_runtime.status("")
    assert status["available"] is False
    # An empty answer still has to tell the user where we looked.
    assert status["searched"]
    assert "hybrid-engine" in status["missing"][0]


# ---------------------------------------------------------------------------
# v1.0.0: the real engine half (runtime/)
#
# Same rule as above: the checkout may be absent in CI, so these fakes expose
# exactly the surface our drivers import (``runtime.engine.Engine``,
# ``runtime.format.read_index``) and return deterministic numbers.  What is
# under test is the glue: prompt/n/spec clamping, prompt stripping, honest
# ``real=true`` labelling, and refusing model names that are really paths.
# ---------------------------------------------------------------------------

FAKE_RT_INIT = '__version__ = "1.0.0"\n'

FAKE_RT_ENGINE = textwrap.dedent('''
class _Store:
    def report(self):
        return {"dev_hit": 100, "host_hit": 0, "ssd_read": 20, "ssd_bytes": 2048,
                "preads": 5, "read_ms": 0.5, "file_read_ms": 0.5}


class Engine:
    def __init__(self, model, tok, draft=None, stream=True, dev_records=24,
                 host_mb=12):
        self.model, self.tok, self.draft = model, tok, draft
        self.stream, self.dev_records, self.host_mb = stream, dev_records, host_mb
        self.dense_bytes = 1234
        self.store = _Store() if stream else None

    def generate(self, prompt, max_new=64, temperature=0.0, seed=0, spec_k=0):
        text = prompt + "x = 0;"
        st = {"mode": "spec" if spec_k else "plain", "prefill_tokens": len(prompt),
              "target_tokens": max_new, "target_forwards": 3, "drafted": 4,
              "accepted": 2, "rejected": 1, "rollbacks": 1, "new_tokens": max_new + 1,
              "wall_s": 0.01, "tok_per_s": 1000.0 + spec_k,
              "target_tokens_per_s": 1200.0,
              "accept_rate": 0.5 if spec_k else 0.0}
        return text, st
''')

FAKE_RT_FORMAT = textwrap.dedent('''
class _T:
    def __init__(self, n):
        self.nbytes = n


class _Idx:
    config = {"n_layer": 3, "d_model": 128, "n_expert": 8, "expert_hidden": 256,
              "vocab": 159, "top_k": 2}
    file_size = 3576064
    tensors = {"a.weight": _T(1000), "blk.0.expert.0.w": _T(2000)}


def read_index(path):
    return _Idx()
''')


@pytest.fixture()
def fake_real_engine(tmp_path, monkeypatch):
    d = tmp_path / "hybrid-engine"
    pkg = d / "hybrid_engine"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text(FAKE_INIT, encoding="utf-8")
    (pkg / "config.py").write_text(FAKE_CONFIG, encoding="utf-8")
    (pkg / "sim.py").write_text(FAKE_SIM, encoding="utf-8")
    rt = d / "runtime"
    rt.mkdir()
    (rt / "__init__.py").write_text(FAKE_RT_INIT, encoding="utf-8")
    (rt / "engine.py").write_text(FAKE_RT_ENGINE, encoding="utf-8")
    (rt / "format.py").write_text(FAKE_RT_FORMAT, encoding="utf-8")
    models = d / "models"
    models.mkdir()
    (models / "tiny_moe.hbe").write_bytes(b"hbe")
    (models / "tiny_moe.tok.json").write_text("{}", encoding="utf-8")
    (models / "draft.hbe").write_bytes(b"hbe")
    (models / "draft.tok.json").write_text("{}", encoding="utf-8")
    (models / "orphan.hbe").write_bytes(b"hbe")  # no tokenizer beside it
    monkeypatch.setenv("KEVRAI_HYBRID_ENGINE", str(d))
    monkeypatch.setattr(hybrid_runtime, "_data_root", lambda: tmp_path / "data")
    return d


def test_status_separates_the_simulator_from_the_real_runtime(fake_real_engine):
    st = hybrid_runtime.status()
    assert st["version"] == "9.9.9"          # policy layer
    assert st["runtime_version"] == "1.0.0"  # real engine
    assert st["runtime"] is True
    names = {m["name"]: m for m in st["models"]}
    assert names["tiny_moe.hbe"]["usable"] is True
    # A container without its .tok.json cannot run; say so instead of trying.
    assert names["orphan.hbe"]["usable"] is False
    assert names["orphan.hbe"]["tokenizer"] == ""


def test_generate_returns_real_text_and_strips_the_prompt(fake_real_engine):
    out = hybrid_runtime.generate({"prompt": "int ", "n": 20, "spec": 3})
    assert out["ok"] is True and out["real"] is True and out["simulated"] is False
    assert out["completion"] == "x = 0;"
    assert out["mode"] == "spec" and out["accept_rate"] == 0.5
    assert out["residency"]["ssd_bytes"] == 2048
    assert out["tok_per_s"] == 1003.0


def test_generate_clamps_n_and_spec(fake_real_engine):
    out = hybrid_runtime.generate({"n": 10_000, "spec": 99})
    assert out["ok"] is True
    assert out["new_tokens"] == hybrid_runtime.MAX_NEW_TOKENS + 1
    # spec was clamped to MAX_SPEC, and the fake echoes it in tok/s
    assert out["tok_per_s"] == 1000.0 + hybrid_runtime.MAX_SPEC


def test_generate_refuses_a_path_instead_of_a_model_name(fake_real_engine):
    for bad in ("../draft.hbe", "sub/tiny_moe.hbe", ".hidden"):
        out = hybrid_runtime.generate({"model": bad})
        assert out["ok"] is False
        assert "models/" in out["error"]


def test_generate_says_plainly_when_runtime_is_missing(fake_engine):
    out = hybrid_runtime.generate({})
    assert out["ok"] is False
    assert "runtime/" in out["error"]
    assert hybrid_runtime.status()["runtime"] is False


def test_bench_labels_rows_and_picks_the_best_spec(fake_real_engine):
    out = hybrid_runtime.bench({"n": 64, "specs": [2, 4]})
    assert out["ok"] is True and out["real"] is True
    labels = [r["label"] for r in out["rows"]]
    assert labels == ["resident", "stream", "stream+spec2", "stream+spec4"]
    assert out["best"] == "stream+spec4"
    assert out["spec_gain"] > 1.0


def test_inspect_reports_params_and_weight_split(fake_real_engine):
    out = hybrid_runtime.inspect_model({"model": "tiny_moe.hbe"})
    assert out["ok"] is True
    assert out["dense_mb"] == 0.001 and out["expert_mb"] == 0.002
    assert out["params_m"] > 0


def test_api_routes_for_the_real_engine(fake_real_engine):
    from fastapi.testclient import TestClient

    from app.main import app

    c = TestClient(app)
    m = c.post("/api/hybrid/models", json={"model": "tiny_moe.hbe"}).json()
    assert m["ok"] is True and m["config"]["n_layer"] == 3
    g = c.post("/api/hybrid/generate", json={"n": 8, "spec": 2}).json()
    assert g["real"] is True and g["completion"] == "x = 0;"
    b = c.post("/api/hybrid/bench", json={"n": 8}).json()
    assert b["ok"] is True and len(b["rows"]) == 4


def test_real_runtime_if_present_emits_tokens():
    """Optional: on a machine with the v1.0.0 checkout, the real engine must run."""
    engine = hybrid_runtime.find_engine()
    if not engine or not hybrid_runtime._python():
        pytest.skip("no hybrid-engine checkout on this machine")
    if not hybrid_runtime.runtime_available(engine):
        pytest.skip("checkout predates v1.0.0 (no runtime/)")
    # The char-level MoE only: a chat container (Qwen) has no .tok.json and
    # must go through chat(), not generate()/bench().
    models = [m for m in hybrid_runtime.list_models(engine)
              if m["usable"] and m.get("kind") == "char" and m.get("role") != "draft"]
    if not models:
        pytest.skip("no usable char-level container in models/")

    out = hybrid_runtime.generate({"model": models[0]["name"], "n": 8, "spec": 0})
    assert out["ok"], out.get("error")
    assert out["real"] is True and out["simulated"] is False
    assert out["new_tokens"] >= 8
    assert out["tok_per_s"] > 0
    # Real counters, not placeholders: byte counts come from os.pread returns.
    assert out["residency"]["ssd_bytes"] > 0 or out["residency"]["dev_hit"] > 0

    b = hybrid_runtime.bench({"model": models[0]["name"], "n": 16, "specs": [2]})
    assert b["ok"], b.get("error")
    assert len(b["rows"]) == 3
    assert all(r["tok_per_s"] > 0 for r in b["rows"])


def test_target_model_sorts_before_the_draft(fake_real_engine):
    """A <select> that defaults to draft.hbe would benchmark the wrong model."""
    names = [m["name"] for m in hybrid_runtime.list_models(fake_real_engine)]
    assert names[0] == "tiny_moe.hbe"          # runnable target first
    assert names.index("draft.hbe") < names.index("orphan.hbe")
    roles = {m["name"]: m["role"] for m in hybrid_runtime.status()["models"]}
    assert roles["draft.hbe"] == "draft"


# ---------------------------------------------------------------------------
# v1.1.0: Qwen2.5-0.5B-Instruct chat (runtime/qwen.py) + OpenAI-style server
# (runtime/serve.py).  Same rule: the glue is tested against a fake checkout,
# and the real model only runs when the machine actually has the 720 MB
# container (it is gitignored upstream).
# ---------------------------------------------------------------------------

def _add_v110(engine: Path) -> None:
    rt = engine / "runtime"
    (rt / "qwen.py").write_text("# fake: chat driver import target\n", encoding="utf-8")
    (rt / "serve.py").write_text("# fake: OpenAI-compatible server\n", encoding="utf-8")
    (engine / "CHANGELOG-v1.1.0.md").write_text("# 1.1.0\n", encoding="utf-8")
    models = engine / "models"
    (models / "qwen05b.hbe").write_bytes(b"hbe" * 8)
    (models / "qwen05b.tokenizer.json").write_text("{}", encoding="utf-8")


@pytest.fixture()
def fake_qwen_engine(fake_real_engine):
    _add_v110(fake_real_engine)
    return fake_real_engine


def test_v110_detection_reads_files_not_the_stale_runtime_version(fake_qwen_engine):
    # runtime/__init__.py still says 1.0.0 upstream; the changelog is the truth.
    st = hybrid_runtime.status()
    assert st["runtime_version"] == "1.0.0"
    assert st["release"] == "1.1.0"
    # v1.2.0 capabilities are detected from the source file; the fake qwen.py
    # is a one-line stub, so they read as False there.
    expected = {"tiny_moe": True, "qwen": True, "serve": True,
                "kv_cache": False, "stream": False,
                "lookup": False, "max_pos": False,
                # v1.3.0–v1.5.0 modules are absent from this stub
                "fast": False, "q35": False, "whisper": False,
                "tts": False, "diffusion": False,
                # v1.6.0–v1.10.0 modules are absent too
                "q35moe": False, "qwen4moe": False, "kernels": False,
                "avx2": False, "neon": False, "prefetch": False,
                "act8": False, "mtp": False, "weight_adaptive": False,
                "serve_moe": False}
    for key, value in expected.items():
        assert st["features"][key] is value, key
    # Modalities are all "not here, and here is why" — never a dead button.
    for k in ("asr", "tts", "image", "qwen35", "fast"):
        assert st["modalities"][k]["available"] is False
        assert st["modalities"][k]["reason"]
    assert st["chat_models"] == ["qwen05b.hbe"]


def test_tokenizer_json_makes_a_container_usable_and_chat(fake_qwen_engine):
    by = {m["name"]: m for m in hybrid_runtime.list_models(fake_qwen_engine)}
    q = by["qwen05b.hbe"]
    assert q["usable"] is True and q["chat"] is True
    assert q["tokenizer"] == "qwen05b.tokenizer.json"
    assert by["tiny_moe.hbe"]["chat"] is False
    # The chat model is the one the <select> opens on.
    assert hybrid_runtime.list_models(fake_qwen_engine)[0]["name"] == "qwen05b.hbe"


def test_param_estimate_handles_qwen2_shape():
    cfg = {"arch": "qwen2", "hidden_size": 896, "n_layer": 24, "n_head": 14,
           "n_kv_head": 2, "head_dim": 64, "intermediate": 4864,
           "vocab": 151936, "tie_embeddings": True}
    # Qwen2.5-0.5B's official count is 494 M.
    assert hybrid_runtime._param_estimate(cfg) == pytest.approx(494.0, abs=1.0)


def test_chat_refuses_when_the_checkout_has_no_qwen_runtime(fake_real_engine):
    # A char-level container is turned away as "not a chat model" ...
    out = hybrid_runtime.chat({"model": "tiny_moe.hbe", "prompt": "hi"})
    assert out["ok"] is False and "不是聊天模型" in out["error"]
    # ... and a real chat container without runtime/qwen.py names the missing file
    # (checked before any subprocess: CI has no `tokenizers`, so the driver must
    # never be started for a checkout that lacks qwen.py).
    _add_v110(fake_real_engine)
    (fake_real_engine / "runtime" / "qwen.py").unlink()
    out = hybrid_runtime.chat({"model": "qwen05b.hbe", "prompt": "hi"})
    assert out["ok"] is False
    assert "qwen.py" in out["error"]


def test_chat_refuses_a_non_chat_container(fake_qwen_engine):
    out = hybrid_runtime.chat({"model": "tiny_moe.hbe", "prompt": "hi"})
    assert out["ok"] is False
    assert ".tokenizer.json" in out["error"]


def test_chat_refuses_a_path_instead_of_a_model_name(fake_qwen_engine):
    out = hybrid_runtime.chat({"model": "../qwen05b.hbe", "prompt": "hi"})
    assert out["ok"] is False


def test_chat_builds_chatml_and_clamps_every_knob(fake_qwen_engine, monkeypatch):
    seen = {}

    def fake_run(python, engine, cfg, timeout, driver=None, label=""):
        seen["cfg"] = cfg
        seen["timeout"] = timeout
        seen["label"] = label
        return ({"text": " 2\n", "prompt_tokens": 29, "completion_tokens": 2,
                 "prefill_s": 1.5, "wall_s": 2.0, "tok_per_s": 1.25,
                 "new_tokens": 2, "load_s": 3.0,
                 "store": {"layer_hit": 24, "layer_miss": 24, "preads": 24,
                           "bytes": 447_800_000, "read_ms": 10.0,
                           "dequant_ms": 20.0, "dev_used": 24,
                           "dev_capacity": 24}}, None)

    monkeypatch.setattr(hybrid_runtime, "_run", fake_run)
    out = hybrid_runtime.chat({"model": "qwen05b.hbe", "prompt": "1+1？",
                               "n": 10_000, "dev_layers": 999, "rp": 9,
                               "temp": -1, "top_k": 99999, "top_p": 5})
    assert out["ok"] is True and out["real"] is True and out["simulated"] is False
    assert out["text"] == "2"                 # stripped
    assert out["tok_per_s"] == 1.25
    assert out["residency"]["read_mb"] == 447.8
    assert out["dev_layers"] == 64            # clamped
    cfg = seen["cfg"]
    assert cfg["n"] == hybrid_runtime.MAX_CHAT_TOKENS
    assert cfg["rp"] == 2.0 and cfg["temp"] == 0.0 and cfg["top_k"] == 200
    assert cfg["top_p"] == 1.0
    assert cfg["messages"] == [
        {"role": "system", "content": hybrid_runtime.DEFAULT_SYSTEM},
        {"role": "user", "content": "1+1？"},
    ]
    assert seen["timeout"] == hybrid_runtime.CHAT_TIMEOUT_S
    assert seen["label"] == "对话"


def test_chat_accepts_messages_and_appends_a_user_turn(fake_qwen_engine, monkeypatch):
    seen = {}

    def fake_run(python, engine, cfg, timeout, driver=None, label=""):
        seen["cfg"] = cfg
        return ({"text": "ok", "prompt_tokens": 1, "completion_tokens": 1,
                 "prefill_s": 0.0, "wall_s": 0.0, "tok_per_s": 1.0,
                 "new_tokens": 1, "load_s": 0.0, "store": {}}, None)

    monkeypatch.setattr(hybrid_runtime, "_run", fake_run)
    out = hybrid_runtime.chat({"model": "qwen05b.hbe",
                               "messages": [{"role": "user", "content": "你好"},
                                            {"role": "assistant", "content": "你好！"}]})
    assert out["ok"] is True
    assert [m["role"] for m in seen["cfg"]["messages"]] == ["user", "assistant", "user"]


def test_bench_points_qwen_models_at_chat_instead(fake_qwen_engine):
    out = hybrid_runtime.bench({"model": "qwen05b.hbe"})
    assert out["ok"] is False
    assert "对话" in out["error"]


def test_api_route_for_qwen_chat_returns_the_error_contract(fake_qwen_engine):
    from fastapi.testclient import TestClient

    from app.main import app

    c = TestClient(app)
    # tiny_moe is not a chat model: the route must answer ok:false, not 500.
    r = c.post("/api/hybrid/chat", json={"model": "tiny_moe.hbe", "prompt": "hi"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False and "tokenizer.json" in body["error"]


def _mem_available_gb() -> float:
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) / 1024 / 1024
    except OSError:
        return 999.0
    return 999.0


def test_qwen_chat_if_present_answers():
    """Optional: needs the gitignored 720 MB qwen05b.hbe in the checkout.

    Qwen2.5-0.5B peaks at 2.25–3.34 GB RSS (dev_layers 4→24).  On a 4 GB
    machine the full suite can have < 2.5 GB available, in which case the
    child is OOM-killed (exit -9) -- that is the machine, not the glue, so
    skip with a reason instead of reporting a false failure.
    """
    engine = hybrid_runtime.find_engine()
    if not engine or not hybrid_runtime.runtime_features(engine).get("qwen"):
        pytest.skip("no v1.1.0 hybrid-engine checkout on this machine")
    # Qwen2.5 only: Qwen3.5 goes through runtime/q35 (see test_qwen35_chat_if_present).
    chats = [m["name"] for m in hybrid_runtime.list_models(engine)
             if m.get("chat") and m.get("usable") and m.get("kind") == "chat"]
    if not chats:
        pytest.skip("no qwen container (qwen05b.hbe) in models/")
    # dev_layers=4 / n=4 keeps peak RSS near 2.25 GB (upstream Qwen实测.md);
    # the default 24 layers peaks at 3.34 GB and got OOM-killed in the full
    # suite even when ~3 GB looked available at test start.
    avail = _mem_available_gb()
    if avail < 2.5:
        pytest.skip(f"need >= 2.5 GB available RAM for Qwen dev_layers=4 (have {avail:.1f} GB)")
    out = hybrid_runtime.chat({"model": chats[0], "prompt": "1+1等于几？只回答数字。",
                               "n": 4, "dev_layers": 4})
    assert out["ok"], out.get("error")
    assert out["real"] is True and out["text"]
    assert out["dev_layers"] == 4
    assert out["tok_per_s"] > 0 and out["prefill_s"] >= 0


def test_signal_killed_child_reports_sigkill_memory_hint(monkeypatch):
    """A child killed by a signal has no stderr line; _run must not say just '-9'."""
    class _Done:
        returncode = -9
        stdout = ""
        stderr = ""

    monkeypatch.setattr(hybrid_runtime.subprocess, "run", lambda *a, **k: _Done())
    data, err = hybrid_runtime._run("python3", Path("/tmp"), {}, 5.0, label="对话")
    assert data is None
    assert "信号 9" in err and "内存不足" in err and "dev_layers" in err


def test_signal_killed_with_other_signal_has_no_oom_hint(monkeypatch):
    class _Done:
        returncode = -15
        stdout = ""
        stderr = ""

    monkeypatch.setattr(hybrid_runtime.subprocess, "run", lambda *a, **k: _Done())
    data, err = hybrid_runtime._run("python3", Path("/tmp"), {}, 5.0, label="生成")
    assert data is None and "信号 15" in err and "内存不足" not in err


# ---------------------------------------------------------------------------
# v1.2.0: KV preallocation (max_pos), ContextLengthError, prompt-lookup
# ---------------------------------------------------------------------------

def _add_v120(engine: Path) -> None:
    rt = engine / "runtime"
    (rt / "qwen.py").write_text(
        "class KVCache:\n    pass\n"
        "def __init__(self, path, dev_layers=4, max_pos=2048):\\n    pass\\n"
        "def forward(self, ids, kv=None, pos0=None, last_only=False):\n"
        "    pass\n"
        "def generate(self, ids, on_token=None, lookup=0):\n"
        "    pass\n"
        "def lookup_draft(seq, max_draft=8):\n    return []\n",
        encoding="utf-8",
    )
    (engine / "CHANGELOG-v1.2.0.md").write_text("# 1.2.0\n", encoding="utf-8")


@pytest.fixture()
def fake_v120_engine(fake_qwen_engine):
    _add_v120(fake_qwen_engine)
    return fake_qwen_engine


def test_v120_capabilities_are_detected_from_source(fake_v120_engine):
    st = hybrid_runtime.status()
    assert st["release"] == "1.2.0"
    feats = st["features"]
    assert feats["qwen"] is True
    assert feats["kv_cache"] is True
    assert feats["stream"] is True
    assert feats["lookup"] is True
    assert feats["max_pos"] is True


def test_v120_driver_passes_max_pos_and_lookup_and_clamps(fake_v120_engine, monkeypatch):
    seen = {}

    def fake_run(python, engine, cfg, timeout, driver=None, label=""):
        seen["cfg"] = cfg
        seen["driver"] = driver
        return ({"text": " 4\n", "prompt_tokens": 12, "completion_tokens": 1,
                 "new_tokens": 1, "prefill_s": 0.2, "wall_s": 0.3,
                 "tok_per_s": 15.0, "finish_reason": "stop", "kv_n": 13,
                 "max_pos": 1024, "spec_rounds": 2, "spec_drafted": 8,
                 "spec_accepted": 5, "load_s": 1.0, "store": {}}, None)

    monkeypatch.setattr(hybrid_runtime, "_run", fake_run)
    out = hybrid_runtime.chat({"model": "qwen05b.hbe", "prompt": "hi",
                               "max_pos": 10_000_000, "lookup": 999, "n": 8})
    assert out["ok"] is True and out["text"] == "4"
    assert out["finish_reason"] == "stop" and out["kv_n"] == 13
    assert out["max_pos"] == 1024
    assert out["lookup"] == {"requested": hybrid_runtime.MAX_LOOKUP,
                             "rounds": 2, "drafted": 8, "accepted": 5}
    cfg = seen["cfg"]
    assert cfg["max_pos"] == hybrid_runtime.MAX_POS      # clamped
    assert cfg["lookup"] == hybrid_runtime.MAX_LOOKUP
    # v1.2.0 API names appear in the driver that is actually executed.
    assert "max_pos" in seen["driver"] and "lookup" in seen["driver"]
    assert "ContextLengthError" in seen["driver"]


def test_v120_chat_clamps_max_pos_low(fake_v120_engine, monkeypatch):
    seen = {}

    def fake_run(python, engine, cfg, timeout, driver=None, label=""):
        seen["cfg"] = cfg
        return ({"text": "ok", "prompt_tokens": 1, "completion_tokens": 1,
                 "store": {}}, None)

    monkeypatch.setattr(hybrid_runtime, "_run", fake_run)
    hybrid_runtime.chat({"model": "qwen05b.hbe", "prompt": "hi", "max_pos": 1})
    assert seen["cfg"]["max_pos"] == 256


def test_v120_context_length_error_is_actionable(fake_v120_engine, monkeypatch):
    def fake_run(python, engine, cfg, timeout, driver=None, label=""):
        return ({"error": "context_length", "message": "context length 3100 exceeds max_pos 2048",
                 "prompt_tokens": 3100, "max_pos": 2048}, None)

    monkeypatch.setattr(hybrid_runtime, "_run", fake_run)
    out = hybrid_runtime.chat({"model": "qwen05b.hbe", "prompt": "hi"})
    assert out["ok"] is False
    assert out["code"] == "context_length"
    assert "max_pos=2048" in out["error"] and "缩短" in out["error"]
    assert out["prompt_tokens"] == 3100 and out["max_pos"] == 2048


# ---------------------------------------------------------------- v1.5.0 ----
@pytest.fixture()
def fake_v150_engine(fake_real_engine):
    """A stub checkout that mirrors the v1.5.0 layout closely enough for detection."""
    d = fake_real_engine
    rt = d / "runtime"
    (rt / "fastgemv.py").write_text("def gemv(): pass\n", encoding="utf-8")
    for sub, name in (("q35", "model.py"), ("whisper", "model.py"),
                      ("tts", "piper.py"), ("diffusion", "pipeline.py")):
        (rt / sub).mkdir()
        (rt / sub / name).write_text("# stub\n", encoding="utf-8")
    (d / "CHANGELOG-v1.5.0.md").write_text("# 1.5.0\n", encoding="utf-8")
    m = d / "models"
    (m / "qwen35-q8.hbe").write_bytes(b"hbe" * 4)
    (m / "qwen35.tokenizer.json").write_text("{}", encoding="utf-8")
    (m / "qwen35.chat_template.jinja").write_text("{% for m in messages %}{{ m.content }}{% endfor %}", encoding="utf-8")
    (m / "whisper-tiny.hbe").write_bytes(b"hbe" * 3)
    (m / "whisper.tokenizer.json").write_text("{}", encoding="utf-8")
    for lang, voice in (("zh", "zh_CN-huayan-medium"), ("en", "en_US-lessac-medium")):
        v = m / "voices" / lang
        v.mkdir(parents=True)
        (v / f"{voice}.onnx").write_bytes(b"onnx")
        (v / f"{voice}.onnx.json").write_text("{}", encoding="utf-8")
    sd = m / "sd-turbo"
    (sd / "unet").mkdir(parents=True)
    (sd / "model_index.json").write_text("{}", encoding="utf-8")
    return d


def test_v150_features_and_modalities_detected(fake_v150_engine):
    st = hybrid_runtime.status()
    assert st["release"] == "1.5.0"
    f = st["features"]
    assert f["fast"] and f["q35"] and f["whisper"] and f["tts"] and f["diffusion"]
    mod = st["modalities"]
    assert mod["asr"] == {"available": True, "model": "whisper-tiny.hbe", "reason": ""}
    assert mod["tts"]["available"] is True and mod["tts"]["langs"] == ["zh", "en"]
    assert mod["image"]["available"] is True and mod["image"]["model"] == "sd-turbo"
    assert "qwen35-q8.hbe" in mod["qwen35"]["models"]
    assert mod["fast"]["available"] is True


def test_v150_model_kinds_and_family_tokenizers(fake_v150_engine):
    by = {m["name"]: m for m in hybrid_runtime.list_models(fake_v150_engine)}
    q = by["qwen35-q8.hbe"]
    assert q["kind"] == "qwen35" and q["chat"] is True and q["multimodal"] is True
    assert q["tokenizer"] == "qwen35.tokenizer.json" and q["usable"] is True
    w = by["whisper-tiny.hbe"]
    assert w["kind"] == "asr" and w["chat"] is False and w["asr"] is True
    assert w["tokenizer"] == "whisper.tokenizer.json"
    # q8 sorts ahead of the f16 container and ahead of non-chat toys
    names = [m["name"] for m in hybrid_runtime.list_models(fake_v150_engine)]
    (fake_v150_engine / "models" / "qwen35.hbe").write_bytes(b"hbe" * 8)
    names = [m["name"] for m in hybrid_runtime.list_models(fake_v150_engine)]
    assert names.index("qwen35-q8.hbe") < names.index("qwen35.hbe")
    assert names.index("qwen35.hbe") < names.index("qwen35-q4.hbe") if "qwen35-q4.hbe" in names else True


def test_v150_chat_refuses_whisper_and_routes_qwen35(fake_v150_engine, monkeypatch):
    out = hybrid_runtime.chat({"model": "whisper-tiny.hbe", "prompt": "hi"})
    assert out["ok"] is False and "语音识别" in out["error"]
    seen = {}

    def fake_run(python, engine, cfg, timeout, driver=None, label=""):
        seen["cfg"] = cfg
        assert "Q35Chat" in driver and "runtime.q35.cli" in driver
        return ({"text": " 你好", "prompt_tokens": 5, "new_tokens": 96,
                 "tok_per_s": 4.0, "prefill_s": 0.5, "decode_s": 0.5,
                 "load_s": 0.2, "backend": "fast"}, None)

    monkeypatch.setattr(hybrid_runtime, "_run", fake_run)
    out = hybrid_runtime.chat({"model": "qwen35-q8.hbe", "prompt": "你好", "n": 999, "temp": 5})
    assert out["ok"] is True and out["engine_kind"] == "qwen35" and out["text"] == "你好"
    assert out["backend"] == "fast" and out["finish_reason"] == "length"
    cfg = seen["cfg"]
    assert cfg["n"] == hybrid_runtime.MAX_Q35_TOKENS and cfg["temp"] == 2.0
    assert cfg["template"].endswith("qwen35.chat_template.jinja")
    assert cfg["backend"] == "auto"


def test_v150_modalities_refuse_cleanly_without_a_checkout(fake_engine, monkeypatch):
    # fake_engine has the simulator only: every modality answers ok=False with a reason
    for fn in (hybrid_runtime.transcribe, hybrid_runtime.tts, hybrid_runtime.text_to_image):
        out = fn({"audio": "AAAA", "text": "hi", "prompt": "cat"})
        assert out["ok"] is False and out["error"]


def test_v150_transcribe_decodes_and_bounds_audio(fake_v150_engine, monkeypatch, tmp_path):
    import base64 as _b64
    seen = {}

    def fake_cli(python, engine, argv, timeout, stdin=None, label=""):
        seen["argv"] = argv
        seen["size"] = pathlib.Path(argv[-1]).stat().st_size
        return ('log line\n{"text": "hello", "tokens": [1, 2, 3], "seconds": 1.5, "lang": "en"}\n', "")

    monkeypatch.setattr(hybrid_runtime, "_run_cli", fake_cli)
    wav = _b64.b64encode(b"RIFFfake").decode()
    out = hybrid_runtime.transcribe({"audio": "data:audio/wav;base64," + wav, "filename": "a.wav", "lang": "en"})
    assert out["ok"] is True and out["text"] == "hello" and out["tokens"] == 3
    assert seen["size"] == 8 and "--json" in seen["argv"] and "--lang" in seen["argv"]
    bad = hybrid_runtime.transcribe({"audio": "not base64 !!!"})
    assert bad["ok"] is False
    assert hybrid_runtime.transcribe({})["ok"] is False


def test_v150_tts_validates_lang_and_returns_wav(fake_v150_engine, monkeypatch):
    seen = {}

    def fake_cli(python, engine, argv, timeout, stdin=None, label=""):
        seen["argv"] = argv
        seen["stdin"] = stdin
        out_idx = argv.index("-o") + 1
        pathlib.Path(argv[out_idx]).write_bytes(b"RIFF" + b"\x00" * 40)
        return ("ok: 1.0s audio\n", "")

    monkeypatch.setattr(hybrid_runtime, "_run_cli", fake_cli)
    out = hybrid_runtime.tts({"text": "你好", "lang": "zh", "speed": 9})
    assert out["ok"] is True and out["audio"].startswith("data:audio/wav;base64,")
    assert out["speed"] == hybrid_runtime.MAX_TTS_SPEED
    assert seen["stdin"] == "你好" and "-" in seen["argv"]
    assert hybrid_runtime.tts({"text": "hi", "lang": "fr"})["ok"] is False
    assert hybrid_runtime.tts({"text": "  "})["ok"] is False


def test_v150_text_to_image_clamps_size_and_steps(fake_v150_engine, monkeypatch):
    seen = {}

    def fake_cli(python, engine, argv, timeout, stdin=None, label=""):
        seen["argv"] = argv
        out_idx = argv.index("-o") + 1
        pathlib.Path(argv[out_idx]).write_bytes(b"\x89PNG" + b"\x00" * 20)
        return ("512x512 in 1.0s\n", "")

    monkeypatch.setattr(hybrid_runtime, "_run_cli", fake_cli)
    out = hybrid_runtime.text_to_image({"prompt": "a fox", "steps": 99, "width": 1000, "height": 100})
    assert out["ok"] is True and out["image"].startswith("data:image/png;base64,")
    assert out["steps"] == hybrid_runtime.MAX_IMAGE_STEPS
    assert out["width"] == hybrid_runtime.MAX_IMAGE_SIDE and out["height"] == hybrid_runtime.MIN_IMAGE_SIDE
    size_idx = seen["argv"].index("--size") + 1
    assert seen["argv"][size_idx:size_idx + 2] == [str(out["height"]), str(out["width"])]
    assert hybrid_runtime.text_to_image({"prompt": ""})["ok"] is False


def test_v150_api_routes_exist(fake_v150_engine, monkeypatch):
    from fastapi.testclient import TestClient

    from app import main as app_main

    monkeypatch.setattr(hybrid_runtime, "transcribe", lambda p: {"ok": True, "echo": "asr"})
    monkeypatch.setattr(hybrid_runtime, "tts", lambda p: {"ok": True, "echo": "tts"})
    monkeypatch.setattr(hybrid_runtime, "text_to_image", lambda p: {"ok": True, "echo": "img"})
    c = TestClient(app_main.app)
    assert c.post("/api/hybrid/transcribe", json={"audio": "x"}).json()["echo"] == "asr"
    assert c.post("/api/hybrid/tts", json={"text": "x"}).json()["echo"] == "tts"
    assert c.post("/api/hybrid/image", json={"prompt": "x"}).json()["echo"] == "img"
    # HybridChatReq must carry the v1.2–v1.4 knobs instead of dropping them.
    got = {}
    monkeypatch.setattr(hybrid_runtime, "chat", lambda p: got.update(p) or {"ok": True})
    c.post("/api/hybrid/chat", json={"prompt": "hi", "max_pos": 4096, "lookup": 3})
    assert got["max_pos"] == 4096 and got["lookup"] == 3


# ---------------------------------------------------------------- v1.10.0 ----
@pytest.fixture()
def fake_v110_engine(fake_v150_engine, tmp_path, monkeypatch):
    """hybrid-engine v1.10.0 layout: 35B MoE runtimes, kernels, MoE serve."""
    d = fake_v150_engine
    rt = d / "runtime"
    for sub, files in (("q35moe", ("model.py", "cli.py", "ckpt.py", "kernels.py")),
                       ("qwen4moe", ("model.py", "cli.py", "mtp.py"))):
        (rt / sub).mkdir(exist_ok=True)
        for name in files:
            (rt / sub / name).write_text("# stub\n", encoding="utf-8")
    (rt / "q35moe" / "cli.py").write_text("--no-prefetch\n", encoding="utf-8")
    (rt / "q35moe" / "ckpt.py").write_text("def detect_prefix():\n    pass\n", encoding="utf-8")
    (rt / "qwen4moe" / "cli.py").write_text("--no-prefetch\n--act8\n--mtp\n", encoding="utf-8")
    (rt / "csrc").mkdir()
    (rt / "csrc" / "q35moe_kernels.cpp").write_text(
        "q35moe_has_avx2 q35moe_has_neon HBE_CXX\n", encoding="utf-8")
    (rt / "serve.py").write_text("class MoEAdapter: pass  # qwen4moe\n", encoding="utf-8")
    (d / "CHANGELOG-v1.10.0.md").write_text("# 1.10.0\n", encoding="utf-8")
    q35 = d / "models" / "qwen35-35b-gptq"
    q35.mkdir()
    (q35 / "config.json").write_text('{"model_type": "qwen3_5_moe"}', encoding="utf-8")
    (q35 / "model-00001.safetensors").write_bytes(b"s")
    q4 = tmp_path / "weights-store" / "qwen4-weights"
    q4.mkdir(parents=True)
    (q4 / "config.json").write_text('{"model_type": "qwen4moe"}', encoding="utf-8")
    (q4 / "model-00001.safetensors").write_bytes(b"s")
    monkeypatch.setenv("QWEN4MOE_DIR", str(q4))
    monkeypatch.delenv("QWEN35MOE_DIR", raising=False)
    return d


def test_v110_features_detected_from_source(fake_v110_engine):
    st = hybrid_runtime.status()
    assert st["release"] == "1.10.0"
    f = st["features"]
    assert f["q35moe"] and f["qwen4moe"] and f["kernels"]
    assert f["avx2"] and f["neon"] and f["prefetch"]
    assert f["act8"] and f["mtp"] and f["weight_adaptive"] and f["serve_moe"]


def test_v110_moe35_modalities_find_weights(fake_v110_engine):
    mod = hybrid_runtime.status()["modalities"]["moe35"]
    q35, q4 = mod["q35moe"], mod["qwen4moe"]
    assert q35["available"] is True and q35["weights"].endswith("qwen35-35b-gptq")
    assert q4["available"] is True and q4["weights"].endswith("qwen4-weights")
    assert q35["env"] == "QWEN35MOE_DIR" and q4["env"] == "QWEN4MOE_DIR"


def test_v110_moe35_missing_weights_explains_where_to_put_them(fake_v110_engine, monkeypatch):
    monkeypatch.delenv("QWEN4MOE_DIR", raising=False)
    (fake_v110_engine / "models" / "qwen35-35b-gptq" / "model-00001.safetensors").unlink()
    mod = hybrid_runtime.status()["modalities"]["moe35"]
    assert mod["q35moe"]["available"] is False and "QWEN35MOE_DIR" in mod["q35moe"]["reason"]
    assert mod["qwen4moe"]["available"] is False and "QWEN4MOE_DIR" in mod["qwen4moe"]["reason"]
    out = hybrid_runtime.moe35_chat({"engine_kind": "q35moe", "prompt": "hi"})
    assert out["ok"] is False and "24.5 GB" in out["error"]


def test_v110_moe35_chat_passes_act8_mtp_and_parses_stats(fake_v110_engine, monkeypatch):
    seen = {}

    def fake_cli(python, engine, argv, timeout, stdin=None, label=""):
        seen["argv"] = argv
        seen["timeout"] = timeout
        return (" Paris, and the capital of\n" + "-" * 60 + "\n"
                "backend=cpp load 1.20s | prompt 5 tok prefill 14.90s | "
                "8 new tok in 16.00s = 0.50 tok/s (ttft 15.20s)\n"
                "mtp: drafts=3 cycles=4 accepted=5/6 (83.3%)\n"
                "memory: RssAnon 227 -> 300 MB | RssFile 180 -> 2900 MB | VmHWM 3330 MB\n", "")

    monkeypatch.setattr(hybrid_runtime, "_run_cli", fake_cli)
    out = hybrid_runtime.moe35_chat({
        "engine_kind": "qwen4moe", "prompt": "The capital of France is", "n": 999,
        "threads": 999, "max_pos": 10_000_000, "act8": True, "mtp": 99,
        "prefetch": False, "timeout": 99999,
    })
    assert out["ok"] is True and out["real"] is True and out["engine_kind"] == "qwen4moe"
    assert out["text"] == "Paris, and the capital of"
    st = out["stats"]
    assert st["backend"] == "cpp" and st["tok_per_s"] == 0.50 and st["new_tokens"] == 8
    assert st["mtp"]["accepted"] == 5 and st["mtp"]["accept_pct"] == 83.3
    assert st["memory"]["vm_hwm_mb"] == 3330
    argv = seen["argv"]
    assert argv[0] == "runtime.qwen4moe.cli"
    assert "--act8" in argv and argv[argv.index("--mtp") + 1] == "8"
    assert "--no-prefetch" in argv and "--report" in argv
    assert argv[argv.index("-n") + 1] == "96"
    assert argv[argv.index("--threads") + 1] == "64"
    assert argv[argv.index("--max-pos") + 1] == "32768"
    assert seen["timeout"] == hybrid_runtime.MAX_MOE_TIMEOUT_S
    assert out["params"]["n"] == 96 and out["params"]["act8"] is True


def test_v110_moe35_single_token_reports_no_tok_s(fake_v110_engine, monkeypatch):
    def fake_cli(python, engine, argv, timeout, stdin=None, label=""):
        return (" Paris\n" + "-" * 60 + "\n"
                "backend=cpp load 0.50s | prompt 5 tok prefill 10.00s | "
                "1 new tok in 0.0001s = 9999.00 tok/s (ttft 10.00s)\n", "")

    monkeypatch.setattr(hybrid_runtime, "_run_cli", fake_cli)
    out = hybrid_runtime.moe35_chat({"engine_kind": "q35moe", "prompt": "hi", "n": 1})
    assert out["ok"] is True and out["text"] == "Paris"
    assert out["stats"]["new_tokens"] == 1 and out["stats"]["tok_per_s"] is None


def test_v110_moe35_q35_ignores_act8_mtp_and_validates_input(fake_v110_engine, monkeypatch):
    seen = {}

    def fake_cli(python, engine, argv, timeout, stdin=None, label=""):
        seen["argv"] = argv
        return (" hello\n" + "-" * 60 + "\n"
                "backend=numpy load 0.50s | prompt 3 tok prefill 1.00s | "
                "2 new tok in 5.00s = 0.40 tok/s (ttft 1.10s)\n", "")

    monkeypatch.setattr(hybrid_runtime, "_run_cli", fake_cli)
    out = hybrid_runtime.moe35_chat({"engine_kind": "q35moe", "prompt": "hi",
                                     "act8": True, "mtp": 4})
    assert out["ok"] is True and out["engine_kind"] == "q35moe"
    argv = seen["argv"]
    assert argv[0] == "runtime.q35moe.cli"
    assert "--act8" not in argv and "--mtp" not in argv
    assert out["params"]["act8"] is False and out["params"]["mtp"] == 0
    assert hybrid_runtime.moe35_chat({"engine_kind": "q35moe", "prompt": "  "})["ok"] is False
    assert hybrid_runtime.moe35_chat({"engine_kind": "bogus", "prompt": "hi"})["ok"] is False
    bad = hybrid_runtime.moe35_chat({"engine_kind": "q35moe", "prompt": "hi",
                                     "weights_dir": "/no/such/dir"})
    assert bad["ok"] is False and "weights_dir" in bad["error"]
    assert hybrid_runtime.moe35_chat({"engine_kind": "q35moe", "prompt": "hi",
                                      "engine_dir": "/no/such/engine"})["ok"] is False


def test_v110_moe35_api_route_passes_fields(fake_v110_engine, monkeypatch):
    from fastapi.testclient import TestClient

    from app import main as app_main

    got = {}

    def fake_chat(p):
        got.update(p)
        return {"ok": True, "text": "ok"}

    monkeypatch.setattr(hybrid_runtime, "moe35_chat", fake_chat)
    c = TestClient(app_main.app)
    r = c.post("/api/hybrid/moe-chat", json={
        "engine_kind": "qwen4moe", "prompt": "hi", "act8": True, "mtp": 3,
        "prefetch": False, "threads": 4, "max_pos": 8192,
    })
    assert r.json()["text"] == "ok"
    assert got["engine_kind"] == "qwen4moe" and got["act8"] is True and got["mtp"] == 3
    assert got["prefetch"] is False and got["threads"] == 4 and got["max_pos"] == 8192
