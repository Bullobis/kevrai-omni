"""hybrid-engine connector: run the user's three-project policy prototype.

hybrid-engine (https://github.com/Bullobis/hybrid-engine, MIT) is a pure-Python
event-driven prototype that joins three upstream ideas:

* Magnitude: experts streamed from BANK(VRAM) / HOST(RAM) / FILE(SSD);
* MiniMax: sparse MoE + MTP draft tokens;
* MNN: low-bit dequant fused into GEMV, KV quantisation.

It is **not** an inference server: it has no token loop, no GPU kernel and no
model weights.  What it does have is the decision layer that decides whether
that join is worth doing on a given machine: prefetch window, MTP draft length,
strict prefetch hit rate, and bytes read from SSD per token.

So Kevrai connects it as a *schedule preview*, not as an engine the user can
chat with.  This module never imports the third-party package into the Kevrai
process: it runs ``python3`` in a subprocess, with the engine directory as the
first ``sys.path`` entry, and reads one JSON line back.  That keeps a frozen
PyInstaller sidecar free of a package it does not own, and keeps a crash or a
bad engine copy from taking the app down.

Boundary (the reason this is not just "another engine id"):
* a real model still runs on llama.cpp or on Magnitude;
* hybrid-engine only answers "what would this schedule do here";
* its numbers are a simulation, and are labelled as such everywhere they
  surface -- absolute tok/s is not comparable to vendor benchmarks.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .tiered_runtime import plan_tiers

#: Default shape: MiniMax-M2 (62 layers, 256 experts, top-8).
LAYERS = 62
EXPERTS = 256
TOPK = 8

#: Bounds so a UI click cannot start a multi-minute run by accident.
MAX_TOKENS = 400
MAX_DRAFT = 6
MAX_WINDOW = 8
MAX_SWEEP_CELLS = 16
RUN_TIMEOUT_S = 120
SWEEP_TIMEOUT_S = 600

_DRIVER = r"""
import json, sys
sys.path.insert(0, sys.argv[1])
cfg = json.loads(sys.argv[2])
from hybrid_engine.config import ModelCfg, HardwareCfg, SimCfg
from hybrid_engine.sim import Simulation
m = ModelCfg(layers=cfg["layers"], experts=cfg["experts"], topk=cfg["topk"],
             expert_bytes=cfg["expert_bytes"], name="hybrid-preview")
hw = HardwareCfg(vram_records=cfg["vram_records"], ram_records=cfg["ram_records"],
                 ssd_bw_GBs=cfg["ssd_bw_gbs"], dma_bw_GBs=cfg["dma_bw_gbs"],
                 ssd_policy=cfg["policy"])
s = SimCfg(tokens=cfg["tokens"], draft_len=cfg["draft_len"],
           prefetch_steps=cfg["prefetch_steps"], predict_accuracy=cfg["predict_accuracy"],
           accept_rate=cfg["accept_rate"], route_inertia=cfg["route_inertia"],
           kv_mode=cfg["kv_mode"], kv_quant=cfg["kv_quant"])
print(json.dumps(Simulation(m, hw, s).run().as_dict()))
"""

_VERSION_DRIVER = (
    "import sys; sys.path.insert(0, sys.argv[1]);"
    "import hybrid_engine; print(hybrid_engine.__version__)"
)


def _data_root() -> Path:
    root = os.environ.get("KEVRAI_DATA_ROOT")
    if root:
        return Path(root)
    return Path.home() / ".kevrai"


def _cache_path(key: str) -> Path:
    p = _data_root() / "cache" / "hybrid" / f"{key}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _repo_root() -> Path:
    """Repository root when running from source (README/dev layout)."""
    return Path(__file__).resolve().parents[2]


def _config_path() -> Path:
    p = _data_root() / "config" / "hybrid.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def load_config() -> dict[str, Any]:
    cfg: dict[str, Any] = {
        "engine_dir": os.environ.get("KEVRAI_HYBRID_ENGINE", "").strip(),
    }
    try:
        saved = json.loads(_config_path().read_text(encoding="utf-8"))
        if isinstance(saved, dict) and saved.get("engine_dir"):
            cfg["engine_dir"] = str(saved["engine_dir"])
    except (OSError, ValueError):
        pass
    return cfg


def save_config(engine_dir: str | None = None) -> dict[str, Any]:
    cfg = load_config()
    if engine_dir is not None:
        cfg["engine_dir"] = str(engine_dir).strip()
    with contextlib.suppress(OSError):
        _config_path().write_text(
            json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return cfg


def _search_roots() -> list[Path]:
    """Roots to walk upward from when looking for ``references/hybrid-engine``.

    In a frozen sidecar ``__file__`` lives inside the bundle, so the source
    layout (``<repo>/python/app/hybrid_runtime.py``) no longer tells us where the
    repository is.  ``KEVRAI_REPO_ROOT`` (set by the launcher), the process cwd
    and the app's own data root are the honest fallbacks; each is walked upward a
    few levels because the checkout may sit one directory above the repo.
    """
    roots: list[Path] = []
    env_root = os.environ.get("KEVRAI_REPO_ROOT", "").strip()
    if env_root:
        roots.append(Path(env_root).expanduser())
    roots.append(_repo_root())
    with contextlib.suppress(OSError):
        roots.append(Path.cwd())
    roots.append(_data_root())
    return roots


def candidate_dirs() -> list[Path]:
    """Where a hybrid-engine checkout may live, in priority order.

    The saved path wins over the environment variable's default, so a user who
    picked a checkout in the UI keeps it across restarts.
    """
    out: list[Path] = []
    saved = str(load_config().get("engine_dir") or "").strip()
    if saved:
        out.append(Path(saved).expanduser())
    home = Path.home()
    for root in _search_roots():
        try:
            chain = [root, *list(root.resolve().parents)[:3]]
        except (OSError, RuntimeError):
            chain = [root]
        for base in chain:
            out.append(base / "references" / "hybrid-engine")
    out += [
        home / "hybrid-engine",
        home / "Documents" / "hybrid-engine",
        home / "repos" / "hybrid-engine",
    ]
    # Drop duplicates (the walk-up chains overlap) while keeping order.
    seen: set[str] = set()
    uniq: list[Path] = []
    for cand in out:
        key = str(cand)
        if key in seen:
            continue
        seen.add(key)
        uniq.append(cand)
    return uniq


def _is_engine_dir(path: Path) -> bool:
    try:
        p = path.expanduser().resolve()
    except (OSError, RuntimeError):
        return False
    return (p / "hybrid_engine" / "__init__.py").is_file() and (
        p / "hybrid_engine" / "sim.py"
    ).is_file()


def find_engine(override: str | None = None) -> Path | None:
    reasons = (
        [Path(override).expanduser()]
        if override and override.strip()
        else candidate_dirs()
    )
    for cand in reasons:
        if _is_engine_dir(cand):
            return cand.expanduser().resolve()
    return None


def _python() -> str:
    for name in ("python3", "python"):
        found = shutil.which(name)
        if found:
            return found
    return ""


def _run(python: str, engine: Path, cfg: dict[str, Any],
         timeout: float) -> tuple[dict[str, Any] | None, str]:
    """Run one simulation in a subprocess; never import the package in-process."""
    payload = json.dumps(cfg, ensure_ascii=False)
    try:
        proc = subprocess.run(  # noqa: S603 - list argv, no shell, paths validated
            [python, "-c", _DRIVER, str(engine), payload],
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=str(engine),
            check=False,
        )
    except subprocess.TimeoutExpired:
        return None, f"仿真超时（>{int(timeout)}s）"
    except OSError as e:
        return None, f"无法启动 {python}：{e}"
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()
        return None, (tail[-1][:300] if tail else f"退出码 {proc.returncode}")
    out = (proc.stdout or "").strip().splitlines()
    if not out:
        return None, "仿真没有输出"
    try:
        data = json.loads(out[-1])
    except ValueError:
        return None, "仿真输出不是 JSON"
    if not isinstance(data, dict):
        return None, "仿真输出结构异常"
    return data, ""


def status(base_url: str | None = None) -> dict[str, Any]:
    """Detect the engine checkout, its Python, and its version.

    ``base_url`` is reused as the optional engine-directory override so the
    renderer can pass a user-picked path through the same status call.
    """
    engine = find_engine(base_url)
    python = _python()
    version = ""
    if engine and python:
        try:
            proc = subprocess.run(  # noqa: S603 - validated path + list argv
                [python, "-c", _VERSION_DRIVER, str(engine)],
                capture_output=True,
                text=True,
                timeout=20,
                cwd=str(engine),
                check=False,
            )
            if proc.returncode == 0:
                version = (proc.stdout or "").strip().splitlines()[-1][:40]
        except (subprocess.SubprocessError, OSError):
            version = ""
    missing = []
    searched: list[str] = []
    if not engine:
        override = (base_url or "").strip()
        searched = [str(Path(override).expanduser())] if override else [
            str(p) for p in candidate_dirs()[:6]
        ]
        missing.append(
            "未找到 hybrid-engine 仓库：请在下方填入 checkout 路径，"
            "或设置 KEVRAI_HYBRID_ENGINE / KEVRAI_REPO_ROOT"
        )
    if not python:
        missing.append("未找到 python3（仿真需要本机 Python 3.10+）")
    return {
        "ok": True,
        "available": bool(engine and python),
        "engine_dir": str(engine) if engine else "",
        "config_path": str(_config_path()),
        "python": python,
        "version": version,
        "license": "MIT",
        "simulated": True,
        "missing": missing,
        "searched": searched,
        "note": (
            "hybrid-engine 是调度策略原型（仿真），不是推理服务；"
            "真实模型仍由 llama.cpp 或 Magnitude 运行。"
        ),
        "defaults": defaults(),
    }


def defaults() -> dict[str, Any]:
    return {
        "layers": LAYERS,
        "experts": EXPERTS,
        "topk": TOPK,
        "tokens": 40,
        "draft_len": 2,
        "prefetch_steps": 1,
        "predict_accuracy": 0.85,
        "accept_rate": 0.80,
        "route_inertia": 0.55,
        "ssd_bw_gbs": 3.5,
        "dma_bw_gbs": 22.0,
        "vram_records": 768,
        "ram_records": 4096,
        "expert_bytes": 8 * 1024 * 1024,
        "policy": "uncached",
        "kv_mode": "full",
        "kv_quant": "fp16",
    }


def _num(src: dict[str, Any], key: str, lo: float, hi: float, fallback: float) -> float:
    raw = src.get(key, fallback)
    try:
        v = float(raw) if raw is not None else fallback
    except (TypeError, ValueError):
        return fallback
    if v != v:  # NaN
        return fallback
    return max(lo, min(hi, v))


def _int(src: dict[str, Any], key: str, lo: int, hi: int, fallback: int) -> int:
    return int(_num(src, key, lo, hi, fallback))


def normalize_request(payload: dict[str, Any] | None) -> dict[str, Any]:
    """Clamp every knob into a range that finishes in bounded time."""
    src = payload if isinstance(payload, dict) else {}
    d: dict[str, Any] = defaults()
    out: dict[str, Any] = {
        "layers": _int(src, "layers", 1, 200, d["layers"]),
        "experts": _int(src, "experts", 1, 1024, d["experts"]),
        "topk": _int(src, "topk", 1, 64, d["topk"]),
        "tokens": _int(src, "tokens", 4, MAX_TOKENS, d["tokens"]),
        "draft_len": _int(src, "draft_len", 0, MAX_DRAFT, d["draft_len"]),
        "prefetch_steps": _int(src, "prefetch_steps", 1, MAX_WINDOW, d["prefetch_steps"]),
        "predict_accuracy": _num(src, "predict_accuracy", 0.0, 1.0, d["predict_accuracy"]),
        "accept_rate": _num(src, "accept_rate", 0.0, 1.0, d["accept_rate"]),
        "route_inertia": _num(src, "route_inertia", 0.0, 1.0, d["route_inertia"]),
        "ssd_bw_gbs": _num(src, "ssd_bw_gbs", 0.1, 100.0, d["ssd_bw_gbs"]),
        "dma_bw_gbs": _num(src, "dma_bw_gbs", 1.0, 200.0, d["dma_bw_gbs"]),
        "vram_records": _int(src, "vram_records", 1, 100000, d["vram_records"]),
        "ram_records": _int(src, "ram_records", 0, 200000, d["ram_records"]),
        "expert_bytes": _int(src, "expert_bytes", 4096, 1 << 40, d["expert_bytes"]),
    }
    out["expert_bytes"] -= out["expert_bytes"] % 4096
    policy = str(src.get("policy") or d["policy"])
    out["policy"] = policy if policy in ("uncached", "mmap") else d["policy"]
    kv_mode = str(src.get("kv_mode") or d["kv_mode"])
    out["kv_mode"] = kv_mode if kv_mode in ("full", "hybrid_linear", "linear") else d["kv_mode"]
    kv_quant = str(src.get("kv_quant") or d["kv_quant"])
    out["kv_quant"] = kv_quant if kv_quant in ("fp16", "mnn") else d["kv_quant"]
    return out


def _cache_key(cfg: dict[str, Any]) -> str:
    blob = json.dumps(cfg, sort_keys=True, ensure_ascii=False).encode()
    return hashlib.blake2b(blob, digest_size=12).hexdigest()


def _shape(raw: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    """Keep only the numbers a user can act on, plus the honesty labels."""
    def f(key: str) -> float:
        try:
            return float(raw.get(key) or 0.0)
        except (TypeError, ValueError):
            return 0.0

    residency_raw = raw.get("residency")
    residency: dict[str, Any] = residency_raw if isinstance(residency_raw, dict) else {}
    return {
        "tokens": int(raw.get("tokens") or 0),
        "toks_per_s": round(f("toks_per_s"), 2),
        "hit_rate": round(f("hit_rate"), 4),
        "ssd_gb_per_token": round(f("ssd_GB_per_token"), 4),
        "stall_ms": round(f("stall_ms"), 1),
        "sync_ms": round(f("sync_ms"), 1),
        "compute_ms": round(f("compute_ms"), 1),
        "worst_case_toks_per_s": round(f("worst_case_bound_toks_per_s"), 3),
        "wasted_reads": int(raw.get("wasted") or 0),
        "residency": {
            "bank": int(residency.get("bank") or 0),
            "host": int(residency.get("host") or 0),
            "file": int(residency.get("file") or 0),
        },
        "config": {
            "draft_len": cfg["draft_len"],
            "prefetch_steps": cfg["prefetch_steps"],
            "expert_bytes": cfg["expert_bytes"],
            "vram_records": cfg["vram_records"],
            "ram_records": cfg["ram_records"],
            "ssd_bw_gbs": cfg["ssd_bw_gbs"],
            "policy": cfg["policy"],
        },
        "simulated": True,
    }


def _engine_from(src: dict[str, Any]) -> Path | None:
    override = src.get("engine_dir")
    if isinstance(override, str) and override.strip():
        return find_engine(override)
    return find_engine()


def simulate(payload: dict[str, Any] | None, *, use_cache: bool = True) -> dict[str, Any]:
    src = payload if isinstance(payload, dict) else {}
    engine = _engine_from(src)
    python = _python()
    if not engine or not python:
        st = status()
        return {"ok": False, "simulated": True, "error": "；".join(st["missing"]) or "引擎不可用"}
    cfg = normalize_request(payload)
    cfg_path = str(engine)
    key = _cache_key({**cfg, "engine": cfg_path})
    if use_cache:
        try:
            cached = json.loads(_cache_path(key).read_text(encoding="utf-8"))
            if isinstance(cached, dict):
                cached["cached"] = True
                return cached
        except (OSError, ValueError):
            pass
    raw, err = _run(python, engine, cfg, RUN_TIMEOUT_S)
    if raw is None:
        return {"ok": False, "simulated": True, "error": err, "config": cfg}
    out = {"ok": True, **_shape(raw, cfg), "cached": False,
           "engine_dir": str(engine), "version": status()["version"]}
    with contextlib.suppress(OSError):
        _cache_path(key).write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return out


def sweep(payload: dict[str, Any] | None) -> dict[str, Any]:
    """Scan K (MTP draft length) x W (prefetch window) and pick the best.

    The point of the scan is the comparison the prototype exists to make:
    does adding MTP and widening the window actually pay for the extra reads
    on *this* machine, instead of assuming it does.
    """
    base = normalize_request(payload)
    src = payload if isinstance(payload, dict) else {}
    drafts = src.get("drafts")
    windows = src.get("windows")
    k_list = [int(k) for k in drafts] if isinstance(drafts, list) and drafts else [0, 1, 2, 3]
    w_list = [int(w) for w in windows] if isinstance(windows, list) and windows else [1]
    k_list = [max(0, min(MAX_DRAFT, k)) for k in k_list][:6]
    w_list = [max(1, min(MAX_WINDOW, w)) for w in w_list][:4]
    if len(k_list) * len(w_list) > MAX_SWEEP_CELLS:
        return {"ok": False, "error": f"扫描格点超过 {MAX_SWEEP_CELLS} 个，请减少 K 或 W"}

    rows: list[dict[str, Any]] = []
    errors: list[str] = []
    for k in k_list:
        for w in w_list:
            cfg = dict(base, draft_len=k, prefetch_steps=w)
            res = simulate(cfg)
            if not res.get("ok"):
                errors.append(f"K={k} W={w}: {res.get('error', '未知错误')}")
                continue
            rows.append({
                "draft_len": k,
                "prefetch_steps": w,
                "toks_per_s": res["toks_per_s"],
                "hit_rate": res["hit_rate"],
                "ssd_gb_per_token": res["ssd_gb_per_token"],
            })
    if not rows:
        return {"ok": False, "error": errors[0] if errors else "没有可用结果", "errors": errors}

    best = max(rows, key=lambda r: r["toks_per_s"])
    baseline = next(
        (r for r in rows if r["draft_len"] == 0 and r["prefetch_steps"] == 1), None
    )
    gain = None
    if baseline and baseline["toks_per_s"] > 0:
        gain = round(best["toks_per_s"] / baseline["toks_per_s"], 2)
    return {
        "ok": True,
        "simulated": True,
        "tokens_per_run": base["tokens"],
        "rows": rows,
        "best": best,
        "baseline_no_mtp": baseline,
        "mtp_gain": gain,
        "mtp_pays_off": bool(gain and gain > 1.0),
        "errors": errors,
        "note": "仿真值，不是真机 tok/s；倍数只说明该配置在仿真里相对更好。",
    }


def derive_from_plan(plan: dict[str, Any], payload: dict[str, Any] | None = None
                     ) -> dict[str, Any]:
    """Turn a capacity plan into the record counts the simulator wants.

    expert_record_bytes = total weight bytes / (layers * experts) is the only
    assumption here, and it is a division, not a guess: Magnitude stores one
    contiguous record per expert per layer, so the average record size is the
    checkpoint size divided by the record count.
    """
    src = payload if isinstance(payload, dict) else {}
    layers = _int(src, "layers", 1, 200, LAYERS)
    experts = _int(src, "experts", 1, 1024, EXPERTS)
    total_gb = float(plan.get("weights", {}).get("total_gb") or 0.0)
    if total_gb <= 0:
        return {"ok": False, "error": "容量规划里没有模型总大小，无法推导专家记录大小"}
    records = layers * experts
    expert_bytes = int(total_gb * (1024 ** 3) / records)
    expert_bytes -= expert_bytes % 4096
    vram_gb = float(plan.get("weights", {}).get("vram_gb") or 0.0)
    ram_gb = float(plan.get("weights", {}).get("ram_gb") or 0.0)
    return {
        "ok": True,
        "layers": layers,
        "experts": experts,
        "expert_bytes": expert_bytes,
        "vram_records": max(1, int(vram_gb * (1024 ** 3) / max(expert_bytes, 1))),
        "ram_records": max(0, int(ram_gb * (1024 ** 3) / max(expert_bytes, 1))),
        "expert_mib": round(expert_bytes / (1024 ** 2), 2),
    }


def recommend(payload: dict[str, Any] | None) -> dict[str, Any]:
    """Capacity plan + policy preview in one answer.

    The planner answers "does it fit"; the prototype answers "what would this
    schedule do".  Keeping both in one response is the actual join: without
    the second half the fit/no-fit verdict has no throughput dimension, and
    without the first half the simulated tokens/s has no hardware grounding.
    """
    src = payload if isinstance(payload, dict) else {}
    plan = plan_tiers(
        total_weights_gb=src.get("total_weights_gb", 0),
        active_weights_gb=src.get("active_weights_gb", 0),
        vram_gb=src.get("vram_gb", 24),
        ram_gb=src.get("ram_gb", 64),
        ssd_free_gb=src.get("ssd_free_gb", 500),
        kv_gb=src.get("kv_gb", 0),
        is_moe=bool(src.get("is_moe", True)),
    )
    out: dict[str, Any] = {"ok": True, "simulated": True, "plan": plan, "preview": None}
    if plan.get("engine") == "none":
        out["note"] = "容量规划已经判定跑不了；不做吞吐预览。"
        return out
    derived = derive_from_plan(plan, src)
    out["derived"] = derived
    if not derived.get("ok"):
        out["note"] = derived.get("error", "")
        return out
    sim_payload: dict[str, Any] = {
        **{k: src[k] for k in ("tokens", "predict_accuracy", "accept_rate",
                               "route_inertia", "ssd_bw_gbs", "dma_bw_gbs",
                               "policy", "kv_mode", "kv_quant") if k in src},
        "layers": derived["layers"],
        "experts": derived["experts"],
        "topk": src.get("topk", TOPK),
        "expert_bytes": derived["expert_bytes"],
        "vram_records": derived["vram_records"],
        "ram_records": derived["ram_records"],
        "draft_len": src.get("draft_len", 2),
        "prefetch_steps": src.get("prefetch_steps", 1),
    }
    res = simulate(sim_payload)
    out["preview"] = res if res.get("ok") else None
    if not res.get("ok"):
        out["note"] = res.get("error", "")
    return out


__all__ = [
    "LAYERS",
    "EXPERTS",
    "TOPK",
    "candidate_dirs",
    "defaults",
    "derive_from_plan",
    "find_engine",
    "normalize_request",
    "recommend",
    "simulate",
    "status",
    "sweep",
]
