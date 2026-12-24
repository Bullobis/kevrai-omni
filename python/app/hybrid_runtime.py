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

import base64
import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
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

#: v1.0.0 added ``runtime/``: a real token loop, not a simulation.  These bound
#: the *real* run so one click cannot occupy the CPU for a minute.
MAX_NEW_TOKENS = 256
MAX_SPEC = 8
MAX_PROMPT = 200
GEN_TIMEOUT_S = 180

#: v1.1.0 added Qwen2.5-0.5B through the same hand-written forward pass.  On a
#: 2-core CPU it is ~1 tok/s, so 96 tokens is already a 90-second wait; the cap
#: and the timeout both exist so a stray click cannot hang the sidecar.
MAX_CHAT_TOKENS = 96
CHAT_TIMEOUT_S = 300
DEFAULT_SYSTEM = "You are a helpful assistant."
#: v1.2.0 preallocates the KV cache up to ``max_pos`` (about 50 MB per 2048
#: positions for Qwen2.5-0.5B) and supports prompt-lookup speculative decoding.
DEFAULT_MAX_POS = 2048
MAX_POS = 8192
MAX_LOOKUP = 8

#: v1.4.0 / v1.5.0 added three more modalities (Whisper ASR, Piper TTS, sd-turbo
#: text-to-image) and Qwen3.5-0.8B (text + image).  Each is a subprocess CLI,
#: so each gets its own bound: ASR/TTS are seconds, sd-turbo is ~70 s on 2 vCPU.
MAX_ASR_BYTES = 25 * 1024 * 1024
MAX_TTS_CHARS = 500
MAX_IMAGE_PROMPT = 400
MAX_TTS_SPEED = 2.0
MIN_TTS_SPEED = 0.5
MAX_IMAGE_STEPS = 4
MIN_IMAGE_SIDE = 256
MAX_IMAGE_SIDE = 768
IMAGE_SIDE_MULTIPLE = 64
ASR_TIMEOUT_S = 180
TTS_TIMEOUT_S = 180
IMAGE_TIMEOUT_S = 420
MAX_Q35_TOKENS = 96

#: v1.6.0–v1.10.0 added the two 35B MoE runtimes (``runtime/q35moe`` for
#: Qwen3.5-35B-A3B, ``runtime/qwen4moe`` for Qwen4-35B-A3B).  Weights are
#: 24.5 GB / 67 GB GPTQ-Int4 checkpoint directories that are NOT shipped with
#: the repo, so the connector only offers the CLI when a checkpoint is found.
#: On the 2-core / 4 GB reference box decode is 0.30–0.55 tok/s, hence the
#: generous timeout (and the hard cap so one click cannot occupy the box forever).
MAX_MOE_TOKENS = 96
MAX_MOE_THREADS = 64
MAX_MOE_POS = 32768
MAX_MOE_MTP = 8
DEFAULT_MOE_POS = 4096
MOE_TIMEOUT_S = 600
MAX_MOE_TIMEOUT_S = 840
MOE35_SPECS = {
    "q35moe": {
        "label": "Qwen3.5-35B-A3B",
        "env": "QWEN35MOE_DIR",
        "weights_gb": "24.5 GB",
        "need": "v1.6.0+",
        "subdir": "q35moe",
    },
    "qwen4moe": {
        "label": "Qwen4-35B-A3B",
        "env": "QWEN4MOE_DIR",
        "weights_gb": "67 GB",
        "need": "v1.7.0+",
        "subdir": "qwen4moe",
    },
}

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
    "import sys, json, os; sys.path.insert(0, sys.argv[1]);"
    "import hybrid_engine; out = {'policy': hybrid_engine.__version__};"
    "p = os.path.join(sys.argv[1], 'runtime', '__init__.py');"
    "out['runtime'] = (__import__('importlib.util', fromlist=['x'])"
    ".spec_from_file_location('_rt_ver', p).loader"
    ".get_data(p).decode().split('__version__ = ')[1].split('\\n')[0].strip('\" '))"
    " if os.path.isfile(p) else '';"
    "print(json.dumps(out))"
)

#: Real inference driver.  ``runtime`` needs numpy, which the frozen sidecar
#: bundles but a plain ``python3`` may or may not have -- so this is a separate
#: probe and a missing numpy is reported as such, not as "engine broken".
_RT_DRIVER = r"""
import json, sys, time
sys.path.insert(0, sys.argv[1])
cfg = json.loads(sys.argv[2])
from runtime.engine import Engine
t0 = time.perf_counter()
eng = Engine(cfg["model"], cfg["tok"], cfg["draft"],
             stream=not cfg["resident"], dev_records=cfg["dev_records"],
             host_mb=cfg["host_mb"])
load_s = time.perf_counter() - t0
text, st = eng.generate(cfg["prompt"], max_new=cfg["n"],
                        temperature=cfg["temp"], seed=cfg["seed"],
                        spec_k=cfg["spec"])
st["load_s"] = round(load_s, 6)
st["dense_bytes"] = eng.dense_bytes
if eng.store is not None:
    st["store"] = eng.store.report()
print(json.dumps({"text": text, "stats": st}))
"""

#: Inspect driver: reads the container index only, no forward pass.
_RT_INSPECT_DRIVER = r"""
import json, sys
sys.path.insert(0, sys.argv[1])
cfg = json.loads(sys.argv[2])
from runtime.format import read_index
idx = read_index(cfg["model"])
kinds = {}
for name, t in idx.tensors.items():
    kind = "expert" if ".expert." in name else "dense"
    kinds[kind] = kinds.get(kind, 0) + t.nbytes
print(json.dumps({"config": idx.config, "file_bytes": idx.file_size,
                  "tensors": len(idx.tensors), "bytes": kinds}))
"""

#: Bench driver: the engine's own resident / stream / stream+spec comparison.
_RT_BENCH_DRIVER = r"""
import json, sys, time
sys.path.insert(0, sys.argv[1])
cfg = json.loads(sys.argv[2])
from runtime.engine import Engine

def one(resident, spec):
    t0 = time.perf_counter()
    eng = Engine(cfg["model"], cfg["tok"], None if resident else cfg["draft"],
                 stream=not resident, dev_records=cfg["dev_records"],
                 host_mb=cfg["host_mb"])
    load_s = time.perf_counter() - t0
    text, st = eng.generate(cfg["prompt"], max_new=cfg["n"], seed=cfg["seed"],
                            spec_k=spec)
    store = eng.store.report() if eng.store is not None else None
    return {"label": ("resident" if resident else "stream") + (f"+spec{spec}" if spec else ""),
            "text": text[len(cfg["prompt"]):][:80], "load_s": round(load_s, 6),
            "tok_per_s": st.get("tok_per_s"), "target_tokens_per_s": st.get("target_tokens_per_s"),
            "accept_rate": st.get("accept_rate"), "target_forwards": st.get("target_forwards"),
            "wall_s": st.get("wall_s"),
            "ssd_MB": round((store or {}).get("ssd_bytes", 0) / 1e6, 3),
            "preads": (store or {}).get("preads")}

rows = [one(True, 0), one(False, 0)]
for k in cfg["spec"]:
    rows.append(one(False, k))
print(json.dumps({"rows": rows}))
"""


#: Chat driver: Qwen2.5-0.5B-Instruct through runtime/qwen.py.
#: No transformers anywhere: tokenizers.Tokenizer holds the vocabulary and
#: runtime.qwen.Qwen2 does the forward pass (GQA / RoPE / SwiGLU / KV cache).
#: The prompt is ChatML so the answer is the same one ``runtime.chat`` prints.
#:
#: v1.2.0 (2026-12-18): the engine fixed a float64 leak (14-16 tok/s instead of
#: ~1), preallocates the KV cache (``max_pos``), accepts ``lookup`` for
#: prompt-lookup speculative decoding and raises ``ContextLengthError`` when the
#: prompt exceeds ``max_pos``.  The driver introspects the signatures so the
#: same code still runs against a v1.1.0 checkout (extra kwargs only passed
#: when the installed engine accepts them).
_QWEN_DRIVER = r"""
import inspect, json, sys, time
sys.path.insert(0, sys.argv[1])
cfg = json.loads(sys.argv[2])
import numpy as np
from tokenizers import Tokenizer
from runtime.qwen import Qwen2

tok = Tokenizer.from_file(cfg["tok"])
t0 = time.perf_counter()
init_kw = {"dev_layers": cfg["dev_layers"]}
if "max_pos" in inspect.signature(Qwen2.__init__).parameters:
    init_kw["max_pos"] = cfg["max_pos"]
m = Qwen2(cfg["model"], **init_kw)
load_s = time.perf_counter() - t0
pieces = []
for msg in cfg["messages"]:
    pieces.append("<|im_start|>%s\n%s<|im_end|>\n" % (msg["role"], msg["content"]))
pieces.append("<|im_start|>assistant\n")
ids = tok.encode("".join(pieces)).ids
gen_kw = dict(max_new=cfg["n"], temperature=cfg["temp"],
              rng=np.random.default_rng(cfg["seed"]),
              repetition_penalty=cfg["rp"], top_k=cfg["top_k"],
              top_p=cfg["top_p"], eos=151645)
gp = inspect.signature(m.generate).parameters
if "lookup" in gp:
    gen_kw["lookup"] = cfg["lookup"]
try:
    out, st = m.generate(ids, **gen_kw)
except Exception as exc:
    if type(exc).__name__ == "ContextLengthError":
        print(json.dumps({"error": "context_length", "message": str(exc)[:300],
                          "prompt_tokens": len(ids),
                          "max_pos": getattr(m, "max_pos", cfg["max_pos"])}))
        sys.exit(0)
    raise
new_ids = out[len(ids):]
kv = st.get("kv")
print(json.dumps({
    "text": tok.decode(new_ids, skip_special_tokens=True),
    "prompt_tokens": len(ids), "completion_tokens": len(new_ids),
    "prefill_s": st["prefill_s"], "wall_s": st["wall_s"],
    "tok_per_s": st["tok_per_s"], "new_tokens": st["new_tokens"],
    "finish_reason": st.get("finish_reason"),
    "spec_rounds": st.get("spec_rounds"),
    "spec_drafted": st.get("spec_drafted"),
    "spec_accepted": st.get("spec_accepted"),
    "kv_n": getattr(kv, "n", None),
    "max_pos": getattr(m, "max_pos", cfg["max_pos"]),
    "store": st["store"], "load_s": round(load_s, 3),
}))
"""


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


def _run(python: str, engine: Path, cfg: dict[str, Any], timeout: float,
         driver: str = _DRIVER,
         label: str = "仿真") -> tuple[dict[str, Any] | None, str]:
    """Run one pass in a subprocess; never import the package in-process."""
    payload = json.dumps(cfg, ensure_ascii=False)
    try:
        proc = subprocess.run(  # noqa: S603 - list argv, no shell, paths validated
            [python, "-c", driver, str(engine), payload],
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=str(engine),
            check=False,
        )
    except subprocess.TimeoutExpired:
        return None, f"{label}超时（>{int(timeout)}s）"
    except OSError as e:
        return None, f"无法启动 {python}：{e}"
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()
        if proc.returncode < 0:
            # Killed by a signal: there is no stderr line to quote.  On the
            # 2-core / 4 GB test box Qwen chat at dev_layers=24 was OOM-killed
            # (SIGKILL, -9) during the full test suite; say so instead of
            # surfacing a bare "退出码 -9".
            sig = -proc.returncode
            hint = ""
            if sig == 9:
                hint = "（SIGKILL，常见原因是内存不足：Qwen 对话可把 dev_layers 降到 4–8、n 降到 16 再试）"
            last = tail[-1][:160] if tail else ""
            return None, f"{label}子进程被信号 {sig} 终止{hint}{('：' + last) if last else ''}"
        return None, (tail[-1][:300] if tail else f"退出码 {proc.returncode}")
    out = (proc.stdout or "").strip().splitlines()
    if not out:
        return None, f"{label}没有输出"
    try:
        data = json.loads(out[-1])
    except ValueError:
        return None, f"{label}输出不是 JSON"
    if not isinstance(data, dict):
        return None, f"{label}输出结构异常"
    return data, ""


_Q35_DRIVER = r"""
import json, sys, time
sys.path.insert(0, sys.argv[1])
cfg = json.loads(sys.argv[2])
from runtime.q35.cli import Q35Chat

t0 = time.perf_counter()
chat = Q35Chat(cfg["model"], cfg["tok"], cfg["template"],
               cfg.get("backend", "auto"), cfg.get("threads", 2),
               cfg.get("max_pos", 4096))
load_s = time.perf_counter() - t0
text, st = chat.generate(cfg["prompt"], None, cfg["n"], cfg["temp"], cfg["seed"])
st["text"] = text
st["load_s"] = round(load_s, 3)
print(json.dumps(st, ensure_ascii=False))
"""


def _run_cli(python: str, engine: Path, argv: list[str], timeout: float,
             stdin: str | None = None,
             label: str = "运行时") -> tuple[str | None, str]:
    """Run ``python -m runtime.<module> ...`` inside the engine checkout."""
    try:
        proc = subprocess.run(  # noqa: S603 - list argv, no shell, validated cwd
            [python, "-m", *argv],
            capture_output=True,
            text=True,
            input=stdin,
            timeout=timeout,
            cwd=str(engine),
            check=False,
        )
    except subprocess.TimeoutExpired:
        return None, f"{label}超时（>{int(timeout)}s）"
    except OSError as e:
        return None, f"无法启动 {python}：{e}"
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()
        if proc.returncode < 0:
            sig = -proc.returncode
            hint = "（SIGKILL，常见原因是内存不足）" if sig == 9 else ""
            last = tail[-1][:160] if tail else ""
            return None, f"{label}子进程被信号 {sig} 终止{hint}{('：' + last) if last else ''}"
        return None, (tail[-1][:300] if tail else f"退出码 {proc.returncode}")
    return proc.stdout or "", ""


def status(base_url: str | None = None) -> dict[str, Any]:
    """Detect the engine checkout, its Python, and its version.

    ``base_url`` is reused as the optional engine-directory override so the
    renderer can pass a user-picked path through the same status call.
    """
    engine = find_engine(base_url)
    python = _python()
    version = ""
    runtime_version = ""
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
                line = (proc.stdout or "").strip().splitlines()[-1] if proc.stdout else ""
                try:
                    vers = json.loads(line)
                    version = str(vers.get("policy") or "")[:40]
                    runtime_version = str(vers.get("runtime") or "")[:40]
                except ValueError:
                    version = line[:40]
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
    rt = runtime_available(engine)
    models = list_models(engine) if engine and rt else []
    feats = runtime_features(engine) if engine else {}
    chat_models = [m["name"] for m in models if m.get("chat") and m.get("usable")]
    modalities = modality_status(engine, feats, python, models)
    return {
        "ok": True,
        "available": bool(engine and python),
        "engine_dir": str(engine) if engine else "",
        "config_path": str(_config_path()),
        "python": python,
        "version": version,
        "runtime_version": runtime_version,
        # v1.1.0 never bumped runtime/__version__; the changelog name is the
        # signal that is actually kept up to date.
        "release": release_version(engine) if engine else "",
        "license": "MIT",
        "simulated": True,
        # v1.0.0 half: real weights, real pread, real token loop.
        "runtime": rt,
        "features": feats,
        "models": models,
        "chat_models": chat_models,
        "modalities": modalities,
        "missing": missing,
        "searched": searched,
        "note": (
            "仿真（hybrid_engine/）回答「这套调度成不成立」；"
            "真引擎（runtime/）会真的加载权重、读盘并输出 token；"
            "v1.1.0 起可用 runtime/qwen.py 跑 Qwen2.5-0.5B 真模型，"
            "v1.2.0 起带 KV 预分配（max_pos）、真逐 token 流式 SSE 与 prompt-lookup 投机解码；"
            "v1.3.0 起有可选 AVX-512 C 内核（22 tok/s、760 MB RSS）；"
            "v1.4.0 起 Qwen3.5-0.8B 文本+图像；v1.5.0 起补齐 Whisper 转写、Piper 语音合成与 "
            "sd-turbo 文生图，serve 也支持 Qwen3.5 文本+图像；v1.6.0–v1.10.0 增加两个 35B MoE "
            "运行时（Qwen3.5-35B-A3B / Qwen4-35B-A3B，权重需另行下载）、AVX2/NEON 内核与 "
            "MoE 的 OpenAI 兼容 serve。"
        ),
        "defaults": defaults(),
    }


# ---------------------------------------------------------------------------
# v1.0.0: the real engine (runtime/)
#
# Until v0.2.0 this module could only *simulate*.  v1.0.0 added ``runtime/``:
# real weights, real pread, real int8 dequant, a real token loop and real
# speculative rollback -- a 2.6M-parameter char-level MoE that actually emits
# tokens.  So the connector now has two halves and never mixes their numbers:
#
#   simulate()/sweep()   -> policy layer, 62 layers / 256 experts, formula-based
#   generate()/bench()   -> real engine, 3 layers / 8 experts, measured
#
# The two tok/s figures are not comparable (2.6M vs 230B parameters); every
# payload carries ``real: true`` or ``simulated: true`` so the UI can label them.
# ---------------------------------------------------------------------------

def runtime_available(engine: Path | None) -> bool:
    if engine is None:
        return False
    return (engine / "runtime" / "engine.py").is_file() and (
        engine / "runtime" / "__init__.py"
    ).is_file()


def runtime_features(engine: Path | None) -> dict[str, bool]:
    """What this checkout can do, by the files it actually ships.

    File presence, not a version number: v1.1.0 never bumped
    ``runtime/__version__`` (it still says 1.0.0), so a version check would
    report a Qwen-capable checkout as the old tiny-moe-only one.
    """
    rt = (engine / "runtime") if engine else None
    qwen_src = ""
    serve_src = ""
    kernel_src = ""
    q35moe_cli = ""
    q4_cli = ""
    if rt and (rt / "qwen.py").is_file():
        with contextlib.suppress(OSError):
            qwen_src = (rt / "qwen.py").read_text(encoding="utf-8", errors="ignore")
    if rt and (rt / "serve.py").is_file():
        with contextlib.suppress(OSError):
            serve_src = (rt / "serve.py").read_text(encoding="utf-8", errors="ignore")
    csrc = rt / "csrc" / "q35moe_kernels.cpp" if rt else None
    if csrc and csrc.is_file():
        with contextlib.suppress(OSError):
            kernel_src = csrc.read_text(encoding="utf-8", errors="ignore")
    if rt and (rt / "q35moe" / "cli.py").is_file():
        with contextlib.suppress(OSError):
            q35moe_cli = (rt / "q35moe" / "cli.py").read_text(encoding="utf-8", errors="ignore")
    if rt and (rt / "qwen4moe" / "cli.py").is_file():
        with contextlib.suppress(OSError):
            q4_cli = (rt / "qwen4moe" / "cli.py").read_text(encoding="utf-8", errors="ignore")
    return {
        "tiny_moe": bool(rt and (rt / "engine.py").is_file()),
        "qwen": bool(rt and (rt / "qwen.py").is_file()),
        "serve": bool(rt and (rt / "serve.py").is_file()),
        # v1.2.0 capabilities, detected from the source that actually ships:
        "kv_cache": "class KVCache" in qwen_src,
        "stream": "on_token" in qwen_src,
        "lookup": "def lookup_draft" in qwen_src,
        "max_pos": "max_pos" in qwen_src,
        # v1.3.0+: optional AVX-512 C kernels (soft fallback to numpy when absent)
        "fast": bool(rt and (rt / "fastgemv.py").is_file()),
        # v1.4.0: Qwen3.5-0.8B (text + image)
        "q35": bool(rt and (rt / "q35" / "model.py").is_file()),
        # v1.5.0: the other three modalities
        "whisper": bool(rt and (rt / "whisper" / "model.py").is_file()),
        "tts": bool(rt and (rt / "tts" / "piper.py").is_file()),
        "diffusion": bool(rt and (rt / "diffusion" / "pipeline.py").is_file()),
        # v1.6.0 / v1.7.0: 35B MoE runtimes (checkpoint is external, see moe35)
        "q35moe": bool(rt and (rt / "q35moe" / "model.py").is_file()),
        "qwen4moe": bool(rt and (rt / "qwen4moe" / "model.py").is_file()),
        # v1.8.0: C++17 kernels with AVX2/FMA + prefetch; v1.10.0 adds NEON and
        # on-demand cross-platform build (HBE_CXX -> g++ -> clang++ -> c++).
        "kernels": bool(kernel_src or (rt and (rt / "q35moe" / "kernels.py").is_file())),
        "avx2": "q35moe_has_avx2" in kernel_src,
        "neon": "q35moe_has_neon" in kernel_src,
        "prefetch": "--no-prefetch" in q35moe_cli or "--no-prefetch" in q4_cli,
        # v1.9.0: Q4×Q8 activation kernels (qwen4moe --act8) and MTP drafts.
        "act8": "--act8" in q4_cli,
        "mtp": bool(rt and (rt / "qwen4moe" / "mtp.py").is_file()) or "--mtp" in q4_cli,
        # v1.10.0: weights layout/format adaptivity and MoE adapter in runtime.serve.
        "weight_adaptive": any(
            "detect_prefix" in (rt / sub / name).read_text(encoding="utf-8", errors="ignore")
            for sub, name in (("q35moe", "ckpt.py"), ("q35moe", "model.py"))
            if rt and (rt / sub / name).is_file()
        ),
        "serve_moe": "MoEAdapter" in serve_src and "qwen4moe" in serve_src,
    }


def release_version(engine: Path | None) -> str:
    """The newest ``CHANGELOG-vX.Y.Z.md`` in the checkout, or "".

    The repo names its releases this way; reading the file name is the only
    version signal that is actually kept up to date (see runtime_features).
    """
    if engine is None:
        return ""
    best: tuple[int, ...] = ()
    best_s = ""
    for f in engine.glob("CHANGELOG-v*.md"):
        raw = f.stem.split("CHANGELOG-v", 1)[-1]
        try:
            parts = tuple(int(x) for x in raw.split("."))
        except ValueError:
            continue
        if parts > best:
            best, best_s = parts, raw
    return best_s


def _moe_checkpoint_kind(d: Path) -> str:
    """Classify a GPTQ-Int4 checkpoint dir by its config.json ("" if not one)."""
    cfg = d / "config.json"
    if not cfg.is_file() or not any(d.glob("*.safetensors")):
        return ""
    try:
        text = cfg.read_text(encoding="utf-8", errors="ignore").lower()
    except OSError:
        return ""
    if "qwen4" in text and "moe" in text:
        return "qwen4moe"
    if ("qwen3_5" in text or "qwen3.5" in text or "qwen35" in text) and "moe" in text:
        return "q35moe"
    return ""


def _find_moe_weights(engine: Path, kind: str) -> Path | None:
    """Locate 35B MoE weights: env dir, then ``models/*`` / sibling dirs.

    Checkpoints are huge and never shipped with the repo; a user may point
    ``QWEN35MOE_DIR`` / ``QWEN4MOE_DIR`` at a downloaded directory, drop it
    under ``models/``, or keep it beside the checkout (the engine's own docs
    download to ``hbe_work/qwen35moe`` and ``hbe_work/qwen4moe`` next to
    ``hbe_work/repo``).  Only a dir with config.json + *.safetensors counts.
    """
    spec = MOE35_SPECS[kind]
    env = os.environ.get(spec["env"], "").strip()
    if env:
        cand = Path(env).expanduser()
        if cand.is_dir() and _moe_checkpoint_kind(cand) == kind:
            return cand
    for root in (engine / "models", engine.parent):
        if not root.is_dir():
            continue
        with contextlib.suppress(OSError):
            for sub in sorted(root.iterdir()):
                if sub.is_dir() and _moe_checkpoint_kind(sub) == kind:
                    return sub
    return None


def modality_status(engine: Path | None, feats: dict[str, bool],
                    python: str, models: list[dict[str, Any]] | None = None
                    ) -> dict[str, Any]:
    """Which v1.4/v1.5 modalities this checkout can really run right now.

    "The code exists" is not enough: Whisper needs ``whisper-tiny.hbe``,
    Piper needs the voice onnx files under ``models/voices/<lang>/``, and
    sd-turbo needs its weights directory.  Each entry carries the concrete
    reason when unavailable so the UI never shows a dead button.
    """
    if engine is None or not python:
        reason = "未找到 hybrid-engine 仓库或 python3"
        out: dict[str, Any] = {k: {"available": False, "reason": reason}
                               for k in ("asr", "tts", "image", "qwen35", "fast")}
        out["moe35"] = {
            kind: {"available": False, "runtime": False, "weights": "",
                   "env": spec["env"], "reason": reason}
            for kind, spec in MOE35_SPECS.items()
        }
        return out
    mdir = engine / "models"
    rows = models if models is not None else list_models(engine)

    whisper_models = [m["name"] for m in rows if m.get("kind") == "asr" and m.get("usable")]
    whisper_file = mdir / "whisper-tiny.hbe"
    asr_ok = bool(feats.get("whisper") and (whisper_file.is_file() or whisper_models))
    asr = {
        "available": asr_ok,
        "model": whisper_models[0] if whisper_models else ("whisper-tiny.hbe" if whisper_file.is_file() else ""),
        "reason": "" if asr_ok else (
            "该 checkout 没有 runtime/whisper/（需要 v1.5.0+）" if not feats.get("whisper")
            else "缺少 models/whisper-tiny.hbe（运行 tools/pack_whisper.py 生成）"),
    }

    voices_dir = mdir / "voices"
    langs: list[str] = []
    for lang, name in (("zh", "zh_CN-huayan-medium"), ("en", "en_US-lessac-medium")):
        d = voices_dir / lang
        if (d / f"{name}.onnx").is_file() and (d / f"{name}.onnx.json").is_file():
            langs.append(lang)
    tts_ok = bool(feats.get("tts") and langs)
    tts = {
        "available": tts_ok,
        "langs": langs,
        "reason": "" if tts_ok else (
            "该 checkout 没有 runtime/tts/（需要 v1.5.0+）" if not feats.get("tts")
            else "缺少 models/voices/ 音色（运行 python -m runtime.tts.download）"),
    }

    sd_dir = mdir / "sd-turbo"
    sd_ok = bool(feats.get("diffusion") and (sd_dir / "model_index.json").is_file()
                 and (sd_dir / "unet").is_dir())
    image = {
        "available": sd_ok,
        "model": "sd-turbo" if sd_ok else "",
        "reason": "" if sd_ok else (
            "该 checkout 没有 runtime/diffusion/（需要 v1.5.0+）" if not feats.get("diffusion")
            else "缺少 models/sd-turbo 权重（运行 python -m runtime.diffusion.download）"),
    }

    q35_models = [m["name"] for m in rows if m.get("kind") == "qwen35" and m.get("usable")]
    tpl = mdir / "qwen35.chat_template.jinja"
    q35_ok = bool(feats.get("q35") and q35_models and tpl.is_file())
    qwen35 = {
        "available": q35_ok,
        "models": q35_models,
        "reason": "" if q35_ok else (
            "该 checkout 没有 runtime/q35/（需要 v1.4.0+）" if not feats.get("q35")
            else "缺少 models/qwen35-q8.hbe 或 qwen35.chat_template.jinja"),
    }
    moe35: dict[str, Any] = {}
    for kind, spec in MOE35_SPECS.items():
        has_code = bool(feats.get(kind))
        weights = _find_moe_weights(engine, kind) if has_code else None
        if not has_code:
            why = f"该 checkout 没有 runtime/{spec['subdir']}/（需要 {spec['need']}）"
        elif weights is None:
            why = (f"未找到 {spec['label']} GPTQ-Int4 权重（约 {spec['weights_gb']}）："
                   f"设置 {spec['env']} 或放到 models/<目录>")
        else:
            why = ""
        moe35[kind] = {
            "available": bool(has_code and weights is not None),
            "runtime": has_code,
            "weights": str(weights) if weights else "",
            "env": spec["env"],
            "label": spec["label"],
            "weights_gb": spec["weights_gb"],
            "reason": why,
        }
    return {
        "asr": asr, "tts": tts, "image": image, "qwen35": qwen35,
        "fast": {
            "available": bool(feats.get("fast")),
            "reason": "" if feats.get("fast") else "该 checkout 没有 runtime/fastgemv.py（AVX-512 C 内核需要 v1.3.0+）",
        },
        "moe35": moe35,
    }


def _tokenizer_for(model: Path) -> Path | None:
    """Companion vocabulary for a container.

    Usually ``<stem>.tok.json`` (char MoE) or ``<stem>.tokenizer.json`` (Qwen2);
    the v1.4/v1.5 families share one vocabulary across variants —
    ``qwen35-q8.hbe`` ↔ ``qwen35.tokenizer.json``, ``whisper-tiny.hbe`` ↔
    ``whisper.tokenizer.json`` — so the family prefix is checked first.
    """
    name = model.name.lower()
    for family in ("qwen35", "whisper"):
        if name.startswith(family):
            fam = model.parent / f"{family}.tokenizer.json"
            if fam.is_file():
                return fam
            break
    stem = model.with_suffix("")
    for suffix in (".tok.json", ".tokenizer.json"):
        cand = stem.with_suffix(suffix)
        if cand.is_file():
            return cand
    return None


def _model_kind(model: Path) -> str:
    """Which runtime consumes this container: char | chat | qwen35 | asr."""
    name = model.name.lower()
    if name.startswith("whisper"):
        return "asr"
    if name.startswith("qwen35"):
        return "qwen35"
    tok = _tokenizer_for(model)
    if tok is not None and tok.name.endswith(".tokenizer.json"):
        return "chat"
    return "char"


def _model_rank(m: dict[str, Any]) -> tuple[Any, ...]:
    """Runnable first, chat before the char toy, q8 quant before f16 / q4."""
    name = str(m["name"]).lower()
    return (
        not m["usable"],
        m["role"] == "draft",
        not m.get("chat") and m.get("kind") != "asr",
        "-q4" in name,
        0 if "-q8" in name else 1,
        -float(m.get("size_mb") or 0),
    )


def list_models(engine: Path) -> list[dict[str, Any]]:
    """Containers shipped inside the checkout's ``models/`` directory.

    Only ``*.hbe`` files inside that directory are advertised; the runtime needs
    a vocabulary beside it (``.tok.json`` for the char-level tiny MoE, or
    ``.tokenizer.json`` for the Qwen tokenizer), so a container without one is
    listed as unusable rather than silently attempted.
    """
    out: list[dict[str, Any]] = []
    mdir = engine / "models"
    if not mdir.is_dir():
        return out
    for f in mdir.glob("*.hbe"):
        kind = _model_kind(f)
        tok = _tokenizer_for(f)
        out.append({
            "name": f.name,
            "size_mb": round(f.stat().st_size / 1e6, 2),
            "tokenizer": tok.name if tok else "",
            "kind": kind,
            # A tokenizer is needed for every kind (char / chat / qwen35 / asr).
            "usable": tok is not None,
            # Qwen2 and Qwen3.5 are the chat models; the char-level MoE uses
            # .tok.json and goes through generate()/bench(); whisper is ASR.
            "chat": kind in ("chat", "qwen35"),
            "asr": kind == "asr",
            "multimodal": kind == "qwen35",
            # The draft model is 20x smaller than the target; putting it first in
            # a <select> would silently benchmark the wrong thing.
            "role": "draft" if f.stem.startswith("draft") else "target",
        })
    out.sort(key=_model_rank)
    return out


def _resolve_model(engine: Path, name: Any) -> tuple[Path | None, str]:
    """Only ``<engine>/models/<something>.hbe`` is reachable from the API."""
    models_dir = (engine / "models").resolve()
    wanted = str(name or "tiny_moe.hbe").strip() or "tiny_moe.hbe"
    # A bare file name only: no separators, no traversal. Taking Path().name
    # silently would turn "../draft.hbe" into a valid model, which reads as
    # "the path worked" -- a lie worth refusing instead.
    if "/" in wanted or "\\" in wanted or wanted.startswith("."):
        return None, f"模型名只能是 models/ 下的文件名：{wanted}"
    cand = (models_dir / wanted).resolve()
    with contextlib.suppress(ValueError):
        if cand.is_relative_to(models_dir) and cand.suffix == ".hbe" and cand.is_file():
            return cand, ""
    return None, f"模型不在 {models_dir} 里：{wanted}"


def _rt_cfg(engine: Path, model: Path, src: dict[str, Any]) -> dict[str, Any] | None:
    tok = model.with_suffix("").with_suffix(".tok.json")
    if not tok.is_file():
        return None
    draft = model.parent / "draft.hbe"
    draft_tok = draft.with_suffix("").with_suffix(".tok.json")
    use_draft = draft.is_file() and draft_tok.is_file()
    return {
        "model": str(model),
        "tok": str(tok),
        "draft": str(draft) if use_draft else None,
        "prompt": str(src.get("prompt") or "static int ")[:MAX_PROMPT],
        "n": _int(src, "n", 1, MAX_NEW_TOKENS, 64),
        "spec": _int(src, "spec", 0, MAX_SPEC, 0),
        "temp": _num(src, "temp", 0.0, 2.0, 0.0),
        "seed": _int(src, "seed", 0, 2 ** 31 - 1, 0),
        "resident": bool(src.get("resident", False)),
        "dev_records": _int(src, "dev_records", 1, 100000, 24),
        "host_mb": _int(src, "host_mb", 0, 65536, 12),
    }


def inspect_model(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Read a container's header: layer/expert counts, dense vs expert bytes."""
    src = payload if isinstance(payload, dict) else {}
    engine = _engine_from(src)
    python = _python()
    if engine is None or not runtime_available(engine):
        return {"ok": False, "error": "未找到 hybrid-engine 的 runtime/（需要 v1.0.0+）"}
    if not python:
        return {"ok": False, "error": "未找到 python3"}
    model, err = _resolve_model(engine, src.get("model"))
    if model is None:
        return {"ok": False, "error": err}
    data, err = _run(python, engine, {"model": str(model)},
                     RUN_TIMEOUT_S, driver=_RT_INSPECT_DRIVER, label="检查")
    if data is None:
        return {"ok": False, "error": err}
    cfg = data.get("config") or {}
    kinds = data.get("bytes") or {}
    tok = _tokenizer_for(model)
    return {
        "ok": True,
        "real": True,
        "model": model.name,
        "config": cfg,
        "arch": str(cfg.get("arch") or ("moe" if cfg.get("n_expert") else "")),
        # A real HF tokenizer means a chat model (Qwen); the char-level MoE
        # uses .tok.json and the generate/bench path.
        "chat": bool(tok is not None and tok.name.endswith(".tokenizer.json")),
        "params_m": round(_param_estimate(cfg), 2),
        "dense_mb": round(kinds.get("dense", 0) / 1e6, 3),
        "expert_mb": round(kinds.get("expert", 0) / 1e6, 3),
        "tensors": data.get("tensors"),
        "note": "这是 runtime/ 实际可运行的模型；不是仿真层的 62 层 230B 形态。",
    }


def _param_estimate(cfg: dict[str, Any]) -> float:
    """Approximate parameter count from the container config (millions).

    Two shapes exist: the tiny MoE (d_model / n_expert / expert_hidden) and
    Qwen2 (hidden_size / n_head / n_kv_head / intermediate).  Qwen2.5-0.5B comes
    out at ~494 M, which matches the upstream model card.
    """
    layers = float(cfg.get("n_layer") or 0)
    vocab = float(cfg.get("vocab") or 0)
    if "hidden_size" in cfg:
        h = float(cfg.get("hidden_size") or 0)
        heads = float(cfg.get("n_head") or 0)
        kv_heads = float(cfg.get("n_kv_head") or heads)
        hd = float(cfg.get("head_dim") or (h / heads if heads else 0))
        inter = float(cfg.get("intermediate") or 0)
        per_layer = (
            h * heads * hd                # q_proj
            + 2 * (h * kv_heads * hd)     # k_proj, v_proj (GQA)
            + heads * hd * h              # o_proj
            + 3 * h * inter               # gate, up, down
            + 2 * h                       # two RMSNorms
        )
        embed = vocab * h if cfg.get("tie_embeddings", True) else 2 * vocab * h
        return (layers * per_layer + embed) / 1e6
    d = float(cfg.get("d_model") or 0)
    experts = float(cfg.get("n_expert") or 0)
    hid = float(cfg.get("expert_hidden") or 0)
    dense = layers * (4 * d * d + 2 * d * hid) + vocab * d
    moe = layers * experts * (3 * d * hid)
    return (dense + moe) / 1e6


def generate(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Run the real engine and return the emitted text plus measured counters."""
    src = payload if isinstance(payload, dict) else {}
    engine = _engine_from(src)
    python = _python()
    if engine is None:
        return {"ok": False, "error": "未找到 hybrid-engine 仓库"}
    if not runtime_available(engine):
        return {"ok": False, "error": "该 checkout 没有 runtime/（需要 v1.0.0+）"}
    if not python:
        return {"ok": False, "error": "未找到 python3（真引擎需要本机 Python 3.10+）"}
    model, err = _resolve_model(engine, src.get("model"))
    if model is None:
        return {"ok": False, "error": err}
    kind = _model_kind(model)
    if kind in ("chat", "qwen35"):
        return {"ok": False,
                "error": f"{model.name} 是对话模型，请用「对话」而不是字符级生成/基准"}
    if kind == "asr":
        return {"ok": False,
                "error": f"{model.name} 是语音识别模型（Whisper），请用「语音转文字」"}
    cfg = _rt_cfg(engine, model, src)
    if cfg is None:
        return {"ok": False, "error": "模型缺少配套的 .tok.json 词表"}
    data, err = _run(python, engine, cfg, GEN_TIMEOUT_S,
                     driver=_RT_DRIVER, label="生成")
    if data is None:
        return {"ok": False, "error": err}
    st = data.get("stats") or {}
    store = st.get("store") or {}
    text = str(data.get("text") or "")
    prompt = cfg["prompt"]
    return {
        "ok": True,
        "real": True,
        "simulated": False,
        "model": model.name,
        "prompt": prompt,
        "text": text,
        "completion": text[len(prompt):] if text.startswith(prompt) else text,
        "mode": st.get("mode"),
        "tok_per_s": st.get("tok_per_s"),
        "target_tokens_per_s": st.get("target_tokens_per_s"),
        "target_forwards": st.get("target_forwards"),
        "target_tokens": st.get("target_tokens"),
        "drafted": st.get("drafted"),
        "accepted": st.get("accepted"),
        "rejected": st.get("rejected"),
        "accept_rate": st.get("accept_rate"),
        "new_tokens": st.get("new_tokens"),
        "wall_s": st.get("wall_s"),
        "load_s": st.get("load_s"),
        "dense_bytes": st.get("dense_bytes"),
        "residency": {
            "dev_hit": store.get("dev_hit"),
            "host_hit": store.get("host_hit"),
            "ssd_read": store.get("ssd_read"),
            "ssd_bytes": store.get("ssd_bytes"),
            "preads": store.get("preads"),
            "read_ms": store.get("file_read_ms", store.get("read_ms")),
        } if store else {},
        "note": "真引擎实测：3 层 / 8 专家 / 2.6M 参数的字符级模型，输出是代码片段风格，不是聊天模型。",
    }


def _chat_messages(src: dict[str, Any]) -> list[dict[str, str]]:
    """Normalise the request to OpenAI-style ``[{role, content}]``.

    Either ``messages`` (system/user/assistant, at most 8 turns) or a single
    ``prompt`` + ``system`` string is accepted.  Strings are clamped so a pasted
    novel cannot turn into a 10-minute prefill.
    """
    out: list[dict[str, str]] = []
    raw = src.get("messages")
    if isinstance(raw, list):
        for m in raw[:8]:
            if isinstance(m, dict) and m.get("role") in ("system", "user", "assistant"):
                out.append({"role": str(m["role"]),
                            "content": str(m.get("content") or "")[:2000]})
    if not out:
        prompt = str(src.get("prompt") or "").strip()[:2000]
        system = str(src.get("system") if src.get("system") is not None
                     else DEFAULT_SYSTEM).strip()[:500]
        if system:
            out.append({"role": "system", "content": system})
        out.append({"role": "user",
                    "content": prompt or "你好，请用一句话介绍你自己。"})
    if out[-1].get("role") != "user":
        out.append({"role": "user", "content": "继续。"})
    return out


def chat(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Real chat with Qwen2.5-0.5B-Instruct through ``runtime/qwen.py``.

    No transformers: the vocabulary is a ``tokenizers.Tokenizer`` and the
    forward pass is the engine's own numpy implementation (GQA, RoPE, SwiGLU,
    KV cache with a tiered layer store).  The prompt is ChatML, the same as
    ``runtime.chat`` and ``runtime.serve``, so answers match those tools.
    """
    src = payload if isinstance(payload, dict) else {}
    engine = _engine_from(src)
    python = _python()
    if engine is None:
        return {"ok": False, "error": "未找到 hybrid-engine 仓库"}
    feats = runtime_features(engine)
    if not python:
        return {"ok": False, "error": "未找到 python3（真模型需要本机 Python 3.10+）"}
    model, err = _resolve_model(engine, src.get("model") or "qwen05b.hbe")
    if model is None:
        return {"ok": False, "error": err}
    kind = _model_kind(model)
    if kind == "asr":
        return {"ok": False,
                "error": f"{model.name} 是语音识别模型（Whisper），请用「语音转文字」而不是对话"}
    tok = _tokenizer_for(model)
    if kind == "qwen35":
        if tok is None:
            return {"ok": False, "error": f"{model.name} 缺少配套 qwen35.tokenizer.json"}
        return _chat_q35(engine, python, model, tok, feats, src)
    if kind != "chat" or tok is None or not tok.name.endswith(".tokenizer.json"):
        return {"ok": False,
                "error": f"{model.name} 不是聊天模型：缺少配套 .tokenizer.json"}
    if not feats.get("qwen"):
        return {"ok": False,
                "error": "该 checkout 没有 runtime/qwen.py（Qwen 对话需要 v1.1.0+）"}
    cfg = {
        "model": str(model),
        "tok": str(tok),
        "messages": _chat_messages(src),
        "n": _int(src, "n", 1, MAX_CHAT_TOKENS, 24),
        "temp": _num(src, "temp", 0.0, 2.0, 0.0),
        "top_k": _int(src, "top_k", 0, 200, 0),
        "top_p": _num(src, "top_p", 0.0, 1.0, 0.0),
        "rp": _num(src, "rp", 0.5, 2.0, 1.1),
        "seed": _int(src, "seed", 0, 2 ** 31 - 1, 0),
        "dev_layers": _int(src, "dev_layers", 1, 64, 24),
        "max_pos": _int(src, "max_pos", 256, MAX_POS, DEFAULT_MAX_POS),
        # lookup drafting is greedy-only; the engine ignores it unless its
        # generate() accepts the kwarg (checked in the driver).
        "lookup": _int(src, "lookup", 0, MAX_LOOKUP, 0),
    }
    data, err = _run(python, engine, cfg, CHAT_TIMEOUT_S,
                     driver=_QWEN_DRIVER, label="对话")
    if data is None:
        return {"ok": False, "error": err}
    if data.get("error") == "context_length":
        return {
            "ok": False,
            "code": "context_length",
            "error": (
                f"上下文超过上限（prompt {data.get('prompt_tokens')} tokens，"
                f"max_pos={data.get('max_pos')}）：{data.get('message') or ''}"
                "。请缩短对话或把 max_pos 调大后重试。"
            ),
            "prompt_tokens": data.get("prompt_tokens"),
            "max_pos": data.get("max_pos"),
        }
    store = data.get("store") or {}
    return {
        "ok": True,
        "real": True,
        "simulated": False,
        "model": model.name,
        "text": str(data.get("text") or "").strip(),
        "prompt_tokens": data.get("prompt_tokens"),
        "completion_tokens": data.get("completion_tokens"),
        "new_tokens": data.get("new_tokens"),
        "tok_per_s": data.get("tok_per_s"),
        "prefill_s": data.get("prefill_s"),
        "wall_s": data.get("wall_s"),
        "load_s": data.get("load_s"),
        "finish_reason": data.get("finish_reason"),
        "dev_layers": cfg["dev_layers"],
        "max_pos": data.get("max_pos") or cfg["max_pos"],
        "kv_n": data.get("kv_n"),
        "lookup": {
            "requested": cfg["lookup"] if feats.get("lookup") else 0,
            "rounds": data.get("spec_rounds"),
            "drafted": data.get("spec_drafted"),
            "accepted": data.get("spec_accepted"),
        },
        "residency": {
            "layer_hit": store.get("layer_hit"),
            "layer_miss": store.get("layer_miss"),
            "preads": store.get("preads"),
            "read_mb": round((store.get("bytes") or 0) / 1e6, 1),
            "read_ms": store.get("read_ms"),
            "dequant_ms": store.get("dequant_ms"),
            "dev_used": store.get("dev_used"),
            "dev_capacity": store.get("dev_capacity"),
        },
        "note": (
            "Qwen2.5-0.5B-Instruct 真模型：手写 numpy 前向 + 量化块读盘，不是仿真；"
            "v1.2.0 修复 float64 泄漏后在 2 核 CPU 上约 14–16 tok/s。"
        ),
    }


def _q35_prompt(messages: list[dict[str, str]]) -> str:
    """Qwen3.5's template renders one user turn; flatten history into it."""
    if len(messages) == 1 and messages[0].get("role") == "user":
        return messages[0].get("content", "")
    lines = []
    for m in messages:
        role, content = m.get("role"), m.get("content", "")
        if role == "user":
            lines.append(f"用户：{content}")
        elif role == "assistant":
            lines.append(f"助手：{content}")
        elif role == "system":
            lines.append(f"系统：{content}")
    return "\n".join(lines)


def _chat_q35(engine: Path, python: str, model: Path, tok: Path,
              feats: dict[str, bool], src: dict[str, Any]) -> dict[str, Any]:
    """Qwen3.5-0.8B chat via runtime/q35/cli.py (v1.4.0+)."""
    if not feats.get("q35"):
        return {"ok": False, "error": "该 checkout 没有 runtime/q35/（Qwen3.5 需要 v1.4.0+）"}
    template = engine / "models" / "qwen35.chat_template.jinja"
    if not template.is_file():
        return {"ok": False, "error": f"缺少 {template.name}（qwen35 聊天模板）"}
    cfg = {
        "model": str(model),
        "tok": str(tok),
        "template": str(template),
        "prompt": _q35_prompt(_chat_messages(src)),
        "n": _int(src, "n", 1, MAX_Q35_TOKENS, 32),
        "temp": _num(src, "temp", 0.0, 2.0, 0.0),
        "seed": _int(src, "seed", 0, 2 ** 31 - 1, 0),
        "threads": _int(src, "threads", 1, 8, 2),
        "backend": str(src.get("backend") or "auto") if str(src.get("backend") or "auto") in ("auto", "fast", "numpy") else "auto",
        "max_pos": _int(src, "max_pos", 512, 8192, 4096),
    }
    data, err = _run(python, engine, cfg, CHAT_TIMEOUT_S,
                     driver=_Q35_DRIVER, label="Qwen3.5 对话")
    if data is None:
        return {"ok": False, "error": err}
    return {
        "ok": True,
        "real": True,
        "simulated": False,
        "model": model.name,
        "engine_kind": "qwen35",
        "text": str(data.get("text") or "").strip(),
        "prompt_tokens": data.get("prompt_tokens"),
        "completion_tokens": data.get("new_tokens"),
        "new_tokens": data.get("new_tokens"),
        "tok_per_s": data.get("tok_per_s"),
        "prefill_s": data.get("prefill_s"),
        "wall_s": round(float(data.get("load_s") or 0) + float(data.get("prefill_s") or 0)
                        + float(data.get("decode_s") or 0), 3),
        "load_s": data.get("load_s"),
        "finish_reason": "stop" if data.get("new_tokens", 0) < cfg["n"] else "length",
        "max_pos": cfg["max_pos"],
        "backend": data.get("backend") or "",
        "note": (
            "Qwen3.5-0.8B 真模型（v1.4.0+）：Gated DeltaNet + GQA 文本 24 层 + 视觉塔，"
            "backend=fast 时走 AVX-512 C 内核（不可用自动退回 numpy）。"
            "本机 2 核 CPU 实测 prefill 约 5s、decode 约 5 tok/s，首次包含 0.7s 加载。"
        ),
    }


def _decode_base64_audio(raw: Any) -> tuple[bytes | None, str]:
    """Decode ``data:audio/...;base64,`` or bare base64; bound the size."""
    if not isinstance(raw, str) or not raw.strip():
        return None, "缺少 audio（base64 音频数据）"
    text = raw.strip()
    if text.startswith("data:") and "," in text:
        text = text.split(",", 1)[1]
    if len(text) > int(MAX_ASR_BYTES * 1.4) + 1024:
        return None, f"音频过大（上限 {MAX_ASR_BYTES // (1024 * 1024)} MB）"
    try:
        data = base64.b64decode(text, validate=False)
    except Exception:  # noqa: BLE001 - any decode failure is the same 400
        return None, "audio 不是合法的 base64 数据"
    if not data:
        return None, "音频为空"
    if len(data) > MAX_ASR_BYTES:
        return None, f"音频过大（上限 {MAX_ASR_BYTES // (1024 * 1024)} MB）"
    return data, ""


def transcribe(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Whisper-tiny speech-to-text through ``runtime.whisper.cli`` (v1.5.0+)."""
    src = payload if isinstance(payload, dict) else {}
    engine = _engine_from(src)
    python = _python()
    if engine is None:
        return {"ok": False, "error": "未找到 hybrid-engine 仓库"}
    if not python:
        return {"ok": False, "error": "未找到 python3"}
    feats = runtime_features(engine)
    if not feats.get("whisper"):
        return {"ok": False, "error": "该 checkout 没有 runtime/whisper/（语音转写需要 v1.5.0+）"}
    audio, err = _decode_base64_audio(src.get("audio"))
    if audio is None:
        return {"ok": False, "error": err}
    name = str(src.get("filename") or "audio.wav")
    suffix = Path(name).suffix.lower()
    if suffix not in (".wav", ".flac", ".ogg"):
        suffix = ".wav"
    model, merr = _resolve_model(engine, src.get("model") or "whisper-tiny.hbe")
    if model is None:
        return {"ok": False, "error": merr or "缺少 models/whisper-tiny.hbe"}
    lang = str(src.get("lang") or "").strip().lower()[:8]
    argv = ["runtime.whisper.cli", "--model", str(model), "--json"]
    if lang and lang != "auto":
        argv += ["--lang", lang]
    with tempfile.TemporaryDirectory(prefix="kevrai-hyb-asr-") as tmp:
        audio_path = Path(tmp) / f"input{suffix}"
        audio_path.write_bytes(audio)
        argv.append(str(audio_path))
        out, err = _run_cli(python, engine, argv, ASR_TIMEOUT_S, label="语音转写")
    if out is None:
        return {"ok": False, "error": err}
    data: dict[str, Any] = {}
    for line in reversed(out.strip().splitlines()):
        try:
            parsed = json.loads(line)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            data = parsed
            break
    if not data and out.strip():
        data = {"text": out.strip()}
    # upstream --json returns token *ids* as a list under "tokens": count them.
    raw_tokens = data.get("tokens")
    n_tokens = len(raw_tokens) if isinstance(raw_tokens, list) else raw_tokens
    return {
        "ok": True,
        "real": True,
        "model": model.name,
        "text": str(data.get("text") or "").strip(),
        "tokens": n_tokens,
        "seconds": data.get("seconds"),
        "lang": data.get("lang"),
        "note": "Whisper-tiny 真模型（v1.5.0+，log-mel + 编码器/解码器均手写）；2 核 CPU 实测 2 秒/段。",
    }


def tts(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Piper VITS text-to-speech through ``runtime.tts.cli`` (v1.5.0+)."""
    src = payload if isinstance(payload, dict) else {}
    engine = _engine_from(src)
    python = _python()
    if engine is None:
        return {"ok": False, "error": "未找到 hybrid-engine 仓库"}
    if not python:
        return {"ok": False, "error": "未找到 python3"}
    feats = runtime_features(engine)
    if not feats.get("tts"):
        return {"ok": False, "error": "该 checkout 没有 runtime/tts/（语音合成需要 v1.5.0+）"}
    text = str(src.get("text") or "").strip()
    if not text:
        return {"ok": False, "error": "缺少 text"}
    text = text[:MAX_TTS_CHARS]
    lang = str(src.get("lang") or "zh").strip().lower()
    if lang not in ("zh", "en"):
        return {"ok": False, "error": "lang 只支持 zh / en"}
    speed = _num(src, "speed", MIN_TTS_SPEED, MAX_TTS_SPEED, 1.0)
    voices_dir = engine / "models" / "voices" / lang
    if not voices_dir.is_dir() or not list(voices_dir.glob("*.onnx")):
        return {"ok": False,
                "error": f"缺少 {lang} 音色（运行 python -m runtime.tts.download 下载到 models/voices/）"}
    with tempfile.TemporaryDirectory(prefix="kevrai-hyb-tts-") as tmp:
        out_path = Path(tmp) / "speech.wav"
        argv = ["runtime.tts.cli", "-", "--lang", lang, "--speed", f"{speed:.2f}",
                "-o", str(out_path)]
        out, err = _run_cli(python, engine, argv, TTS_TIMEOUT_S,
                            stdin=text, label="语音合成")
        if out is None:
            return {"ok": False, "error": err}
        if not out_path.is_file() or out_path.stat().st_size == 0:
            return {"ok": False, "error": "语音合成没有生成 wav 文件"}
        wav = out_path.read_bytes()
    return {
        "ok": True,
        "real": True,
        "lang": lang,
        "speed": speed,
        "bytes": len(wav),
        "audio": "data:audio/wav;base64," + base64.b64encode(wav).decode("ascii"),
        "info": out.strip().splitlines()[-1][:200] if out.strip() else "",
        "note": f"Piper VITS 音色 {lang}（v1.5.0+，espeak 音素化 + onnxruntime CPU）；2 核实测 RTF 约 1.7，生成比音频略慢。",
    }


def text_to_image(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """sd-turbo text-to-image through ``runtime.diffusion.cli`` (v1.5.0+)."""
    src = payload if isinstance(payload, dict) else {}
    engine = _engine_from(src)
    python = _python()
    if engine is None:
        return {"ok": False, "error": "未找到 hybrid-engine 仓库"}
    if not python:
        return {"ok": False, "error": "未找到 python3"}
    feats = runtime_features(engine)
    if not feats.get("diffusion"):
        return {"ok": False, "error": "该 checkout 没有 runtime/diffusion/（文生图需要 v1.5.0+）"}
    prompt = str(src.get("prompt") or "").strip()[:MAX_IMAGE_PROMPT]
    if not prompt:
        return {"ok": False, "error": "缺少 prompt"}
    steps = _int(src, "steps", 1, MAX_IMAGE_STEPS, 2)
    seed = _int(src, "seed", 0, 2 ** 31 - 1, 0)
    def _side(key: str) -> int:
        v = _int(src, key, MIN_IMAGE_SIDE, MAX_IMAGE_SIDE, 512)
        return max(MIN_IMAGE_SIDE, min(MAX_IMAGE_SIDE, int(round(v / IMAGE_SIDE_MULTIPLE)) * IMAGE_SIDE_MULTIPLE))
    height, width = _side("height"), _side("width")
    model_dir = (engine / "models" / "sd-turbo").resolve()
    if not (model_dir / "model_index.json").is_file() or not (model_dir / "unet").is_dir():
        return {"ok": False,
                "error": "缺少 models/sd-turbo 权重（运行 python -m runtime.diffusion.download 下载）"}
    with tempfile.TemporaryDirectory(prefix="kevrai-hyb-sd-") as tmp:
        out_path = Path(tmp) / "image.png"
        argv = ["runtime.diffusion.cli", prompt, "--model-dir", str(model_dir),
                "-o", str(out_path), "--steps", str(steps), "--seed", str(seed),
                "--size", str(height), str(width), "--quiet"]
        out, err = _run_cli(python, engine, argv, IMAGE_TIMEOUT_S, label="文生图")
        if out is None:
            return {"ok": False, "error": err}
        if not out_path.is_file() or out_path.stat().st_size == 0:
            return {"ok": False, "error": "文生图没有生成 png 文件"}
        png = out_path.read_bytes()
    return {
        "ok": True,
        "real": True,
        "model": "sd-turbo",
        "prompt": prompt,
        "steps": steps,
        "seed": seed,
        "width": width,
        "height": height,
        "bytes": len(png),
        "image": "data:image/png;base64," + base64.b64encode(png).decode("ascii"),
        "info": out.strip().splitlines()[-1][:200] if out.strip() else "",
        "note": "sd-turbo 真模型（v1.5.0+，CLIP ViT-L + UNet + VAE 全 numpy）；2 核 CPU 512×512 2 步实测约 80 秒，运行时请耐心等待。",
    }


_MOE_STAT_RE = re.compile(
    r"backend=(\S+) load ([\d.]+)s \| prompt (\d+) tok prefill ([\d.]+)s \| "
    r"(\d+) new tok in ([\d.]+)s = ([\d.]+) tok/s \(ttft ([\d.]+)s\)"
)
_MOE_MTP_RE = re.compile(
    r"mtp: drafts=(\d+) cycles=(\d+) accepted=(\d+)/(\d+) \(([\d.]+)%\)"
)
_MOE_MEM_RE = re.compile(
    r"memory: RssAnon (\d+) -> (\d+) MB \| RssFile (\d+) -> (\d+) MB \| VmHWM (\d+) MB"
)


def _parse_moe_output(out: str) -> tuple[str, str, dict[str, Any]]:
    """Split ``runtime.{q35moe,qwen4moe}.cli`` stdout into text + stats.

    The CLI prints the generated text, a dashed separator, then one stats line
    (plus optional mtp / memory lines with --mtp / --report).  Older or
    interrupted runs may skip the separator, so fall back to the backend= line.
    """
    lines = out.replace("\r\n", "\n").splitlines()
    sep = next((i for i, ln in enumerate(lines)
                if len(ln.strip()) >= 10 and set(ln.strip()) == {"-"}), None)
    if sep is None:
        sep = next((i for i, ln in enumerate(lines)
                    if ln.strip().startswith("backend=")), len(lines))
    text = "\n".join(lines[:sep]).strip()
    report = "\n".join(lines[sep:]).strip()
    stats: dict[str, Any] = {}
    m = _MOE_STAT_RE.search(report)
    if m:
        stats = {
            "backend": m.group(1),
            "load_s": float(m.group(2)),
            "prompt_tokens": int(m.group(3)),
            "prefill_s": float(m.group(4)),
            "new_tokens": int(m.group(5)),
            "decode_s": float(m.group(6)),
            "tok_per_s": float(m.group(7)),
            "ttft_s": float(m.group(8)),
        }
        # One generated token has no decode interval (decode_s ≈ 0), so the
        # CLI's new_tokens/decode_s ratio explodes; report null instead.
        if stats["new_tokens"] < 2:
            stats["tok_per_s"] = None
    mtp = _MOE_MTP_RE.search(report)
    if mtp:
        stats["mtp"] = {
            "drafts": int(mtp.group(1)),
            "cycles": int(mtp.group(2)),
            "accepted": int(mtp.group(3)),
            "drafted": int(mtp.group(4)),
            "accept_pct": float(mtp.group(5)),
        }
    mem = _MOE_MEM_RE.search(report)
    if mem:
        stats["memory"] = {
            "rss_anon_mb": [int(mem.group(1)), int(mem.group(2))],
            "rss_file_mb": [int(mem.group(3)), int(mem.group(4))],
            "vm_hwm_mb": int(mem.group(5)),
        }
    return text, report, stats


def moe35_chat(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Run one prompt through the 35B MoE CLI (v1.6.0+ / v1.7.0+).

    ``runtime/q35moe/cli.py`` (Qwen3.5-35B-A3B) and ``runtime/qwen4moe/cli.py``
    (Qwen4-35B-A3B) read a GPTQ-Int4 HF checkpoint directory in place.  We never
    copy or download 24.5 GB / 67 GB of weights here: the caller must point at
    a local checkpoint (env QWEN35MOE_DIR / QWEN4MOE_DIR, models/<dir>, or the
    ``weights_dir`` field).  For qwen4moe, ``act8`` and ``mtp`` pass through;
    other engines ignore them.  ``real=true``: tok/s is measured on this box.
    """
    src = payload if isinstance(payload, dict) else {}
    engine = _engine_from(src)
    python = _python()
    if engine is None:
        return {"ok": False, "error": "未找到 hybrid-engine 仓库"}
    if not python:
        return {"ok": False, "error": "未找到 python3"}
    kind = str(src.get("engine_kind") or "q35moe").strip().lower()
    if kind not in MOE35_SPECS:
        return {"ok": False, "error": "engine_kind 只支持 q35moe / qwen4moe"}
    spec = MOE35_SPECS[kind]
    feats = runtime_features(engine)
    if not feats.get(kind):
        return {"ok": False,
                "error": f"该 checkout 没有 runtime/{spec['subdir']}/（需要 {spec['need']}）"}
    prompt = str(src.get("prompt") or "").strip()
    if not prompt:
        return {"ok": False, "error": "缺少 prompt"}
    prompt = prompt[:2000]
    override = str(src.get("weights_dir") or "").strip()
    if override:
        cand = Path(override).expanduser()
        if not cand.is_dir() or _moe_checkpoint_kind(cand) != kind:
            return {"ok": False,
                    "error": f"weights_dir 不是 {spec['label']} 的 GPTQ-Int4 权重目录：{override}"}
        model_dir: Path | None = cand
    else:
        model_dir = _find_moe_weights(engine, kind)
    if model_dir is None:
        return {"ok": False,
                "error": (f"未找到 {spec['label']} GPTQ-Int4 权重（约 {spec['weights_gb']}）："
                          f"设置 {spec['env']} 或放到 {engine / 'models'} 下的子目录")}

    n = _int(src, "n", 1, MAX_MOE_TOKENS, 24)
    temp = _num(src, "temp", 0.0, 2.0, 0.0)
    seed = _int(src, "seed", 0, 2 ** 31 - 1, 0)
    threads = _int(src, "threads", 1, MAX_MOE_THREADS, 2)
    max_pos = _int(src, "max_pos", 256, MAX_MOE_POS, DEFAULT_MOE_POS)
    timeout = _int(src, "timeout", 30, MAX_MOE_TIMEOUT_S, MOE_TIMEOUT_S)
    backend = str(src.get("backend") or "auto").strip().lower()
    if backend not in ("auto", "cpp", "numpy"):
        backend = "auto"
    packed = str(src.get("packed") or "auto").strip().lower()
    if packed not in ("auto", "require", "none"):
        packed = "auto"
    prefetch = bool(src.get("prefetch", True))
    act8 = bool(src.get("act8", False)) and kind == "qwen4moe" and bool(feats.get("act8"))
    mtp = _int(src, "mtp", 0, MAX_MOE_MTP, 0) if kind == "qwen4moe" else 0
    if mtp and not feats.get("mtp"):
        mtp = 0

    argv = [f"runtime.{kind}.cli", "--model-dir", str(model_dir),
            "--prompt", prompt, "-n", str(n), "--temperature", f"{temp:.2f}",
            "--seed", str(seed), "--backend", backend, "--threads", str(threads),
            "--max-pos", str(max_pos), "--packed", packed, "--report"]
    if not prefetch:
        argv.append("--no-prefetch")
    if act8:
        argv.append("--act8")
    if mtp:
        argv += ["--mtp", str(mtp)]
    t0 = time.perf_counter()
    out, err = _run_cli(python, engine, argv, float(timeout),
                        label=f"{spec['label']} 35B 对话")
    elapsed = round(time.perf_counter() - t0, 3)
    if out is None:
        return {"ok": False, "error": err, "engine_kind": kind,
                "elapsed_s": elapsed, "timeout_s": timeout}
    text, report, stats = _parse_moe_output(out)
    return {
        "ok": True,
        "real": True,
        "engine_kind": kind,
        "label": spec["label"],
        "weights_dir": str(model_dir),
        "prompt": prompt,
        "text": text,
        "stats": stats,
        "report": report[:400],
        "elapsed_s": elapsed,
        "params": {
            "n": n, "temp": temp, "seed": seed, "threads": threads,
            "max_pos": max_pos, "backend": backend, "packed": packed,
            "prefetch": prefetch, "act8": act8, "mtp": mtp,
        },
        "note": (f"{spec['label']} GPTQ-Int4 真模型（{spec['need']}，mmap 按需加载）；"
                 "2 核 / 4 GB 实测 decode 约 0.3–0.55 tok/s，首次回答通常需要数十秒到数分钟。"),
    }


def bench(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Resident vs stream vs stream+spec, measured on this machine."""
    src = payload if isinstance(payload, dict) else {}
    engine = _engine_from(src)
    python = _python()
    if engine is None or not runtime_available(engine):
        return {"ok": False, "error": "未找到 hybrid-engine 的 runtime/（需要 v1.0.0+）"}
    if not python:
        return {"ok": False, "error": "未找到 python3"}
    model, err = _resolve_model(engine, src.get("model"))
    if model is None:
        return {"ok": False, "error": err}
    cfg = _rt_cfg(engine, model, src)
    if cfg is None:
        return {"ok": False,
                "error": "该模型不是字符级 MoE（缺少 .tok.json）；Qwen 请用对话接口"}
    raw_spec = src.get("specs")
    specs: list[int] = []
    if isinstance(raw_spec, list):
        for x in raw_spec:
            try:
                v = int(x)
            except (TypeError, ValueError):
                continue
            if 0 < v <= MAX_SPEC:
                specs.append(v)
    cfg = {**cfg, "spec": (specs or [2, 4])[:3], "n": _int(src, "n", 1, 128, 96)}
    cfg.pop("resident", None)
    data, err = _run(python, engine, {k: cfg[k] for k in
                                     ("model", "tok", "draft", "prompt", "n",
                                      "seed", "dev_records", "host_mb", "spec")},
                     GEN_TIMEOUT_S, driver=_RT_BENCH_DRIVER, label="基准")
    if data is None:
        return {"ok": False, "error": err}
    rows = data.get("rows") or []
    base = next((r for r in rows if r.get("label") == "stream"), None)
    spec_rows = [r for r in rows if str(r.get("label", "")).startswith("stream+spec")]
    best = max(spec_rows, key=lambda r: r.get("tok_per_s") or 0) if spec_rows else None
    gain = (
        round((best.get("tok_per_s") or 0) / (base.get("tok_per_s") or 1), 3)
        if best and base and (base.get("tok_per_s") or 0) > 0 else None
    )
    return {
        "ok": True,
        "real": True,
        "simulated": False,
        "model": model.name,
        "rows": rows,
        "best": best.get("label") if best else None,
        "spec_gain": gain,
        # A "best" that is slower than plain streaming is not a win; say so.
        "pays_off": bool(gain and gain > 1.0),
        "note": "真引擎同机对比：resident 是全部权重常驻，stream 走三级驻留，stream+spec 开投机。",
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
    "bench",
    "candidate_dirs",
    "chat",
    "defaults",
    "generate",
    "inspect_model",
    "list_models",
    "release_version",
    "runtime_available",
    "runtime_features",
    "derive_from_plan",
    "find_engine",
    "normalize_request",
    "recommend",
    "simulate",
    "status",
    "sweep",
]
