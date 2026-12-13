"""hybrid_runtime glue tests, against a fake hybrid-engine checkout.

The real engine is a third-party checkout that may not be present in CI, so the
fixture below reproduces exactly the surface our driver imports:
``ModelCfg`` / ``HardwareCfg`` / ``SimCfg`` / ``Simulation.run().as_dict()``.
Its numbers are synthetic but deterministic, which is what the glue needs: it
must pass the right knobs through, clamp bad ones, and shape the answer without
inventing fields.
"""
import os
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
