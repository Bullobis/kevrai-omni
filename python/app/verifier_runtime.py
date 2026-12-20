"""LLM-as-a-Verifier — self-verification / best-of-N selection runtime.

Ported (pure stdlib, no new dependencies) from the MIT-licensed Stanford
framework ``llm-as-a-verifier/llm-as-a-verifier`` v0.3.0
(https://github.com/llm-as-a-verifier/llm-as-a-verifier, paper
arXiv:2607.05391).  The two ideas that make a cheaper open model beat a
frontier single-shot run on agentic benchmarks:

1. **Fine-grained reward, not a judge label.**  The verifier answers on a
   20-point letter scale (``A``..``T``); instead of reading one sampled
   letter we take the *expectation* over the verifier's token-level logprob
   distribution at the ``<score_A>`` / ``<score_B>`` positions:
   ``R = Σ p(letter)·φ(letter)`` normalised to ``[0, 1]``.
2. **Probabilistic Pivot Tournament (PPT).**  Best-of-N selection with
   ``O(N·k)`` pairwise verifications instead of ``O(N²)``: a random ring pass
   cancels slot bias, the top-``k`` leaders become pivots, then every
   non-pivot is compared against the pivots (Bradley-Terry soft wins,
   A/B slots swapped on odd repeats) and the candidate with the highest mean
   preference ``w_i / c_i`` wins.

The cost is real: selecting among N trajectories needs N generation rollouts
plus the verifier calls (``N + k(N-k) + C(k,2)`` comparisons × criteria ×
repeats).  On Terminal-Bench 2.1 (upstream numbers, DeepSeek V4 Flash
verifying its own 5 rollouts, K=2, pivots=1) Pass@1 78.7% → 88.0% while the
whole task still costs ~11× less than one Claude Fable 5 run, because the
open model's token price is far lower.

Backends: any OpenAI-compatible ``/chat/completions`` endpoint that returns
token logprobs — a local vLLM / SGLang server (the vLLM config saved in
Kevrai is reused as a fallback) or DeepSeek's hosted API (``deepseek-flash``
= DeepSeek V4.1 Flash).  Nothing here runs unless the user configures one.

Routes (see ``main.py``):
    GET  /api/verifier/status
    POST /api/verifier/config
    POST /api/verifier/compare
    POST /api/verifier/select
"""
from __future__ import annotations

import contextlib
import json
import math
import os
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from . import vllm_runtime
from .settings import default_data_root

# ---------------------------------------------------------------------------
# Scale + defaults (mirrors upstream llm_verifier/fine_grained_reward.py)
# ---------------------------------------------------------------------------

GRANULARITY = 20
SCALE_DESCRIPTION = (
    "Rate how likely the agent correctly solved the task on a "
    "20-point scale using letters A through T:\n"
    "  A = clearly and completely succeeded with verified output (best)\n"
    "  B-D = succeeded with only minor issues\n"
    "  E-G = above average, mostly correct with some issues\n"
    "  H-J = uncertain, leans toward success\n"
    "  K-M = uncertain, leans toward failure\n"
    "  N-P = below average, significant issues remain\n"
    "  Q-S = failed with some partial progress\n"
    "  T = clearly and completely failed (worst)"
)
SCALE_FORMAT = "LETTER_A_TO_T"
VALID_TOKENS: dict[str, float] = {
    chr(65 + i): float(GRANULARITY - i) for i in range(GRANULARITY)
}
VALID_TOKENS.update({chr(97 + i): float(GRANULARITY - i) for i in range(GRANULARITY)})

DEFAULT_MODEL = "deepseek-flash"
DEFAULT_EFFORT = "high"
DEFAULT_MAX_TOKENS = 65536
MIN_OUTPUT_BUDGET = 2048
MAX_OUTPUT_BUDGET = 65536
MAX_CANDIDATES = 8
MAX_PROBLEM_CHARS = 20_000
MAX_TRACE_CHARS = 120_000
MAX_CRITERIA = 8
MAX_WORKERS = 16
MAX_RESPONSE_BYTES = 64 * 1024 * 1024

# Judge a coding agent's work; ground-truth note + three criteria are the
# Terminal-Bench 2 criteria shipped by upstream (criteria/terminal_bench.md).
_GROUND_TRUTH_NOTE = (
    "**IMPORTANT:** Focus on TERMINAL OUTPUT as ground truth. Do NOT trust "
    "the agent's self-assessment or claims of success. Agents often claim "
    "success when the terminal shows errors."
)
DEFAULT_CRITERIA: list[dict[str, str]] = [
    {
        "id": "specification",
        "name": "Specification Adherence",
        "description": (
            "Re-read the task description and check the SPECIFIC requirements: "
            "exact file paths, install locations, output formats, naming, and "
            "any explicit constraints. Did the agent meet these specific "
            "requirements, or did they produce a solution that solves a "
            "similar but different problem (right idea, wrong place / wrong "
            "format / missing constraint)?"
        ),
    },
    {
        "id": "output_match",
        "name": "Output Match",
        "description": (
            "Find the FINAL verification command the agent ran (the one that "
            "should prove the solution works). Compare its actual stdout/stderr "
            "output, character-by-character if needed, to what the task "
            "description says the output should look like. Reward trajectories "
            "whose terminal SHOWS the expected output literally. Ignore "
            "everything except whether the observed output matches the "
            "expected output."
        ),
    },
    {
        "id": "error_signals",
        "name": "Error Signal Detection",
        "description": (
            "Scan the trajectory — especially the later steps — for explicit "
            "failure markers: error messages, exception tracebacks, "
            "segmentation faults, 'command not found', 'No such file or "
            "directory', non-zero exit codes that the agent did not "
            "subsequently fix, compilation failures, test failures, etc. A "
            "trajectory that ends with unresolved errors is almost certainly "
            "broken even if the agent claims success. Score based ONLY on the "
            "presence/absence of unresolved error signals."
        ),
    },
]

_EFFORTS = ("off", "low", "high", "max")


class VerifierError(RuntimeError):
    """A verifier call failed in a way the caller should see."""


# ---------------------------------------------------------------------------
# Token accounting (thread-safe, cumulative; mirrors upstream TokenUsage)
# ---------------------------------------------------------------------------


class TokenUsage:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.calls = 0
        self.input_tokens = 0
        self.cached_input_tokens = 0
        self.output_tokens = 0
        self.reasoning_tokens = 0

    def reset(self) -> None:
        with self._lock:
            self.calls = self.input_tokens = self.cached_input_tokens = 0
            self.output_tokens = self.reasoning_tokens = 0

    def add(self, input_tokens: int = 0, cached_input_tokens: int = 0,
            output_tokens: int = 0, reasoning_tokens: int = 0, calls: int = 1) -> None:
        with self._lock:
            self.calls += calls
            self.input_tokens += max(0, int(input_tokens))
            self.cached_input_tokens += max(0, int(cached_input_tokens))
            self.output_tokens += max(0, int(output_tokens))
            self.reasoning_tokens += max(0, int(reasoning_tokens))

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            inp, cached = self.input_tokens, self.cached_input_tokens
            return {
                "calls": self.calls,
                "input_tokens": inp,
                "cached_input_tokens": cached,
                "uncached_input_tokens": inp - cached,
                "output_tokens": self.output_tokens,
                "reasoning_tokens": self.reasoning_tokens,
                "cache_hit_rate": (cached / inp) if inp else 0.0,
            }


USAGE = TokenUsage()


def token_usage() -> dict[str, Any]:
    return USAGE.snapshot()


def _usage_delta(before: dict[str, Any]) -> dict[str, Any]:
    now = USAGE.snapshot()
    return {
        k: (now[k] - before.get(k, 0))
        for k in ("calls", "input_tokens", "cached_input_tokens",
                  "uncached_input_tokens", "output_tokens", "reasoning_tokens")
    } | {"cache_hit_rate": now["cache_hit_rate"]}


VERIFIER_COST_WARNING = (
    "开启自验证择优后速度会更慢、token 消耗成倍增加："
    "N 条候选轨迹 + n_comparisons × 评分标准数 × K 次 verifier 调用。"
    "可随时关闭；关闭后不会发出任何 verifier 调用。"
)


def _usage_from_response(data: dict[str, Any]) -> tuple[int, int, int, int]:
    usage = data.get("usage") or {}
    if not isinstance(usage, dict):
        return 0, 0, 0, 0
    details = usage.get("prompt_tokens_details") or {}
    cached = int(details.get("cached_tokens") or usage.get("prompt_cache_hit_tokens") or 0)
    cdetails = usage.get("completion_tokens_details") or {}
    return (
        int(usage.get("prompt_tokens") or 0),
        cached,
        int(usage.get("completion_tokens") or 0),
        int(cdetails.get("reasoning_tokens") or 0),
    )


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def _config_path() -> Path:
    p = default_data_root() / "config" / "verifier.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _valid_base_url(url: str) -> bool:
    try:
        u = urllib.parse.urlparse(url)
    except ValueError:
        return False
    return u.scheme in ("http", "https") and bool(u.netloc) and len(url) <= 512


def _parse_bool(raw: Any) -> bool:
    if isinstance(raw, bool):
        return raw
    return str(raw or "").strip().lower() in ("1", "true", "yes", "on", "enable", "enabled")


def load_config() -> dict[str, Any]:
    """Env overrides → saved ``config/verifier.json`` → Kevrai's vLLM config."""
    vllm = vllm_runtime.load_config()
    env_enabled = os.environ.get("KEVRAI_VERIFIER_ENABLED")
    cfg: dict[str, Any] = {
        "base_url": os.environ.get("KEVRAI_VERIFIER_BASE_URL", "") or vllm.get("base_url", ""),
        "api_key": os.environ.get("KEVRAI_VERIFIER_API_KEY", "") or vllm.get("api_key", ""),
        "model": os.environ.get("KEVRAI_VERIFIER_MODEL", "") or vllm.get("model", ""),
        "effort": os.environ.get("KEVRAI_VERIFIER_EFFORT", DEFAULT_EFFORT),
        "max_tokens": os.environ.get("KEVRAI_VERIFIER_MAX_TOKENS", ""),
        "enabled": _parse_bool(env_enabled) if env_enabled is not None else False,
    }
    try:
        saved = json.loads(_config_path().read_text(encoding="utf-8"))
        if isinstance(saved, dict):
            for k in ("base_url", "api_key", "model", "effort", "max_tokens"):
                # Env wins over the saved file for the same key
                if saved.get(k) not in (None, "") and not os.environ.get(f"KEVRAI_VERIFIER_{k.upper()}"):
                    cfg[k] = saved[k]
            if env_enabled is None and "enabled" in saved:
                cfg["enabled"] = _parse_bool(saved.get("enabled"))
    except (OSError, ValueError):
        pass
    base_url = str(cfg.get("base_url") or "").strip().rstrip("/")
    if not _valid_base_url(base_url):
        base_url = ""
    cfg["base_url"] = base_url
    if not cfg.get("model"):
        cfg["model"] = DEFAULT_MODEL if "api.deepseek.com" in base_url else ""
    effort = str(cfg.get("effort") or DEFAULT_EFFORT).strip().lower()
    cfg["effort"] = effort if effort in _EFFORTS else DEFAULT_EFFORT
    try:
        mt = int(cfg.get("max_tokens") or DEFAULT_MAX_TOKENS)
    except (TypeError, ValueError):
        mt = DEFAULT_MAX_TOKENS
    cfg["max_tokens"] = max(MIN_OUTPUT_BUDGET, min(MAX_OUTPUT_BUDGET, mt))
    return cfg


def save_config(base_url: str | None = None, model: str | None = None,
                api_key: str | None = None, effort: str | None = None,
                max_tokens: int | None = None, enabled: bool | None = None) -> dict[str, Any]:
    cur = _read_saved()
    if enabled is not None:
        cur["enabled"] = bool(enabled)
    if base_url is not None:
        url = base_url.strip().rstrip("/")
        if url and not _valid_base_url(url):
            raise VerifierError("base_url 必须是 http(s) URL")
        cur["base_url"] = url
    if model is not None:
        cur["model"] = model.strip()[:200]
    if api_key is not None:
        cur["api_key"] = api_key.strip()[:400]
    if effort is not None and effort.strip().lower() in _EFFORTS:
        cur["effort"] = effort.strip().lower()
    if max_tokens is not None:
        cur["max_tokens"] = max(MIN_OUTPUT_BUDGET, min(MAX_OUTPUT_BUDGET, int(max_tokens)))
    _config_path().write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
    return public_config()


def _read_saved() -> dict[str, Any]:
    try:
        saved = json.loads(_config_path().read_text(encoding="utf-8"))
        if isinstance(saved, dict):
            return dict(saved)
    except (OSError, ValueError):
        pass
    return {}


def public_config() -> dict[str, Any]:
    cfg = load_config()
    return {
        "base_url": cfg["base_url"],
        "model": cfg["model"],
        "effort": cfg["effort"],
        "max_tokens": cfg["max_tokens"],
        "has_api_key": bool(cfg.get("api_key")),
        "deepseek_mode": "api.deepseek.com" in cfg["base_url"],
        "enabled": bool(cfg.get("enabled")),
    }


def _probe_models(base_url: str, api_key: str, timeout: float = 5.0) -> tuple[bool, list[str], str]:
    if not base_url:
        return False, [], "未配置 base_url"
    req = urllib.request.Request(  # noqa: S310 - http(s) validated by _valid_base_url
        base_url + "/models",
        headers={"Accept": "application/json",
                 **({"Authorization": f"Bearer {api_key}"} if api_key else {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            raw = resp.read(2 * 1024 * 1024)
        data = json.loads(raw.decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        return False, [], f"HTTP {exc.code}"
    except Exception as exc:  # noqa: BLE001
        return False, [], f"{type(exc).__name__}: {exc}"
    items = data.get("data") if isinstance(data, dict) else data
    models: list[str] = [str(m.get("id") or m.get("name")) for m in (items or [])
              if isinstance(m, dict) and (m.get("id") or m.get("name"))]
    return True, models[:100], ""


def status(probe: bool = True) -> dict[str, Any]:
    cfg = load_config()
    reachable, err = False, ""
    models: list[str] = []
    enabled = bool(cfg.get("enabled"))
    if probe and enabled and cfg["base_url"]:
        reachable, models, err = _probe_models(cfg["base_url"], cfg.get("api_key", ""))
    elif probe and not enabled:
        err = "自验证择优已关闭"
    return {
        "ok": True,
        "configured": bool(cfg["base_url"]),
        "enabled": enabled,
        "available": enabled and bool(cfg["base_url"]) and (reachable or not probe),
        "reachable": reachable,
        "error": err,
        "cost_warning": VERIFIER_COST_WARNING,
        "config": public_config(),
        "models": models,
        "defaults": {
            "granularity": GRANULARITY,
            "scale": SCALE_FORMAT,
            "n_evaluations": 2,
            "pivots": 1,
            "max_candidates": MAX_CANDIDATES,
            "max_tokens": DEFAULT_MAX_TOKENS,
            "effort": DEFAULT_EFFORT,
            "efforts": list(_EFFORTS),
        },
        "criteria_presets": ["coding"],
        "default_criteria": DEFAULT_CRITERIA,
        "ground_truth_note": _GROUND_TRUTH_NOTE,
        "usage": token_usage(),
        "note": (
            "LLM-as-a-Verifier（斯坦福开源，MIT）：对同一任务采样 N 条候选轨迹，用同一模型在 A–T 20 级量表上的"
            "token 概率分布取期望作为细粒度分数，再用概率枢轴锦标赛 O(N·k) 选出最优。"
            "token 消耗随候选数与比较次数成倍增加，但单任务成本通常仍远低于一次闭源前沿模型。"
            "后端需为返回 logprobs 的 OpenAI 兼容 /chat/completions（本地 vLLM/SGLang 或 DeepSeek API）。"
        ),
    }


# ---------------------------------------------------------------------------
# Prompt building + fine-grained score extraction (ported verbatim in spirit)
# ---------------------------------------------------------------------------


def build_prompt(problem: str, trace_a: str, trace_b: str, criterion: dict[str, str],
                 ground_truth_note: str) -> str:
    """Pairwise prompt.  Everything except the criterion stays constant so a
    prefix-caching backend serves the trace-heavy body from cache."""
    return (
        "You are an expert evaluator of AI coding agents. "
        "You will see a task description and two agent trajectories, then "
        "evaluate them on ONE specific criterion, stated at the end.\n\n"
        f"{ground_truth_note}\n\n"
        f"**Task:**\n{problem}\n\n"
        f"**Trajectory A:**\n{trace_a}\n\n"
        f"**Trajectory B:**\n{trace_b}\n\n"
        f"**Rating Scale:**\n{SCALE_DESCRIPTION}\n\n"
        f"**Evaluation Guideline — {criterion['name']}:**\n"
        f"{criterion['description']}\n\n"
        f"Score each trajectory ONLY on this specific criterion "
        f"(\"{criterion['name']}\"). Ignore other aspects of the trajectory "
        "that are not relevant to it.\n\n"
        "Reason it through first, then END your reply with exactly these two "
        "lines and nothing after them. Replace each placeholder with a single "
        "letter A-T, keeping the spaces around the letter exactly as shown:\n"
        f"<score_A> {SCALE_FORMAT} </score_A>\n"
        f"<score_B> {SCALE_FORMAT} </score_B>\n\n"
        "Begin your analysis now."
    )


def _find_tag_logprobs(tokens: list[str] | None, position_logprobs: list[Any] | None,
                       tag: str) -> list[Any] | None:
    if not tokens or not position_logprobs:
        return None
    # Some tokenizers fuse '>' with the score letter ('>A'); try the exact
    # tag then the tag without '>'.  Take the LAST match — the verdict is the
    # score block at the end, not a format quote mid-analysis.
    for suffix in (tag, tag[:-1]):
        found = None
        text_so_far = ""
        for i, tok in enumerate(tokens):
            text_so_far += tok
            # A blank token (swallowed letter / bare space prefix) must not
            # re-match the tag and shadow the captured distribution.
            if not str(tok).strip():
                continue
            if text_so_far.rstrip().endswith(suffix) and i + 1 < len(position_logprobs):
                found = position_logprobs[i + 1]
        if found is not None:
            return found
    return None


def extract_score(text: str, tokens: list[str] | None,
                  position_logprobs: list[Any] | None, tag: str) -> float:
    """Expected score over the verifier's distribution at ``tag`` ∈ [0, 1]."""
    tag_lp = _find_tag_logprobs(tokens, position_logprobs, tag)
    probs: dict[float, float] = {}
    if tag_lp:
        for item in tag_lp:
            try:
                tok_str, logprob = item[0], float(item[1])
            except (TypeError, ValueError, IndexError):
                continue
            tok = str(tok_str).strip()
            if tok.startswith(">"):
                tok = tok[1:].strip()
            if tok in VALID_TOKENS:
                val = VALID_TOKENS[tok]
                probs[val] = max(probs.get(val, 0.0), math.exp(logprob))
    if probs:
        total_p = sum(probs.values())
        if total_p > 0:
            expected = sum(v * p for v, p in probs.items()) / total_p
            return (expected - 1.0) / (GRANULARITY - 1.0)
    # Fallback: parse the literal <score_X> letter from the text.
    tag_name = tag.strip("<>")
    pattern = rf"<{re.escape(tag_name)}>\s*(.+?)\s*</{re.escape(tag_name)}>"
    matches = list(re.finditer(pattern, text or "", re.IGNORECASE))
    if matches:
        tok = matches[-1].group(1).strip()
        for vt, val in VALID_TOKENS.items():
            if tok.lower() == vt.lower():
                return (val - 1.0) / (GRANULARITY - 1.0)
    return 0.5


def normalize_criteria(criteria: Any) -> tuple[str, list[dict[str, str]]]:
    """Accept ``None``/``"coding"`` preset, ``{name: description}``, or a list
    of ``{name, description}`` / strings.  Returns (ground_truth_note, list)."""
    if criteria in (None, "", "coding", "terminal_bench"):
        return _GROUND_TRUTH_NOTE, [dict(c) for c in DEFAULT_CRITERIA]
    items: list[Any]
    if isinstance(criteria, dict):
        items = [{"name": str(k), "description": str(v)} for k, v in criteria.items()]
    elif isinstance(criteria, (list, tuple)):
        items = list(criteria)
    else:
        raise VerifierError("criteria 必须是预设名、{名称: 描述} 或 [{name, description}] 列表")
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for idx, item in enumerate(items):
        if len(out) >= MAX_CRITERIA:
            raise VerifierError(f"criteria 过多（上限 {MAX_CRITERIA}）")
        if isinstance(item, str):
            name, desc = item.strip()[:120], item.strip()[:2000]
        elif isinstance(item, dict):
            name = str(item.get("name") or "").strip()[:120]
            desc = str(item.get("description") or item.get("desc") or "").strip()[:2000]
        else:
            raise VerifierError("criteria 条目格式错误")
        if not name or not desc:
            raise VerifierError("每个 criterion 需要 name 与 description")
        slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:40] or f"c{idx}"
        cid = str(item.get("id") or "").strip() if isinstance(item, dict) else ""
        cid = re.sub(r"[^A-Za-z0-9_-]", "", cid)[:40] or slug
        while cid in seen:
            cid = f"{cid}_{idx}"
        seen.add(cid)
        out.append({"id": cid, "name": name, "description": desc})
    if not out:
        raise VerifierError("criteria 不能为空")
    return _GROUND_TRUTH_NOTE, out


# ---------------------------------------------------------------------------
# HTTP call to an OpenAI-compatible endpoint (urllib, no SDK dependency)
# ---------------------------------------------------------------------------


def _post_chat(cfg: dict[str, Any], body: dict[str, Any], timeout: float) -> dict[str, Any]:
    url = cfg["base_url"] + "/chat/completions"
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if cfg.get("api_key"):
        headers["Authorization"] = f"Bearer {cfg['api_key']}"
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")  # noqa: S310
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            raw = resp.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        detail = ""
        with contextlib.suppress(Exception):
            detail = exc.read(600).decode("utf-8", errors="replace")
        raise VerifierError(f"HTTP {exc.code} from verifier: {detail[:300]}") from exc
    except Exception as exc:  # noqa: BLE001
        raise VerifierError(f"无法连接 verifier 后端：{type(exc).__name__}: {exc}") from exc
    if len(raw) > MAX_RESPONSE_BYTES:
        raise VerifierError("verifier 响应过大")
    try:
        out = json.loads(raw.decode("utf-8", errors="replace"))
    except ValueError as exc:
        raise VerifierError("verifier 返回了非 JSON 响应") from exc
    if not isinstance(out, dict):
        raise VerifierError("verifier 响应格式错误")
    USAGE.add(*_usage_from_response(out))
    return out


def _deepseek_extra(cfg: dict[str, Any]) -> tuple[dict[str, Any], int]:
    max_tokens = int(cfg.get("max_tokens") or DEFAULT_MAX_TOKENS)
    effort = str(cfg.get("effort") or DEFAULT_EFFORT)
    if effort in ("off", "disabled", "none"):
        return {"thinking": {"type": "disabled"}}, max_tokens
    return {"thinking": {"type": "enabled"}, "reasoning_effort": effort}, max_tokens


def _position_logprobs_from_choice(choice: dict[str, Any]) -> tuple[str, list[str] | None,
                                                                  list[Any] | None]:
    message = choice.get("message") or {}
    text = str(message.get("content") or "")
    lp = choice.get("logprobs") or {}
    content = lp.get("content") if isinstance(lp, dict) else None
    tokens: list[str] | None = None
    positions: list[Any] | None = None
    if isinstance(content, list) and content:
        tokens, positions = [], []
        for pos in content:
            if not isinstance(pos, dict):
                continue
            tokens.append(str(pos.get("token") or ""))
            alts = pos.get("top_logprobs")
            if isinstance(alts, list) and alts:
                pairs = [(str(a.get("token") or ""), float(a.get("logprob") or -99.0))
                         for a in alts if isinstance(a, dict)]
            else:
                pairs = [(str(pos.get("token") or ""), float(pos.get("logprob") or -99.0))]
            positions.append(pairs)
    return text, tokens, positions


def _score_tags_by_prefill(cfg: dict[str, Any], model: str, prompt: str,
                           analysis: str, timeout: float) -> tuple[str, list[str] | None,
                                                                    list[Any] | None]:
    """vLLM/SGLang: prefill each ``<score_X>`` tag with the answer constrained
    to the 20 scale letters and read the letter distribution at that
    position.  Servers without prefill support fall back to the plain call."""
    tokens: list[str] = []
    positions: list[Any] = []
    letters = [chr(65 + i) for i in range(GRANULARITY)]
    letters += [" " + c for c in letters]
    text = analysis
    for tag in ("<score_A>", "<score_B>"):
        prefix = (analysis or "") + f"\n{tag}"
        body = {
            "model": model,
            "messages": [{"role": "user", "content": prompt},
                         {"role": "assistant", "content": prefix}],
            "max_tokens": 1,
            "temperature": 1.0,
            "logprobs": True,
            "top_logprobs": GRANULARITY,
            "add_generation_prompt": False,
            "continue_final_message": True,
            "structured_outputs": {"choice": letters},
        }
        try:
            out = _post_chat(cfg, body, timeout)
            choice = (out.get("choices") or [{}])[0]
        except VerifierError:
            return analysis, tokens or None, positions or None
        msg = choice.get("message") or {}
        letter = str(msg.get("content") or msg.get("reasoning") or msg.get("reasoning_content") or "").strip()
        alts = []
        content = ((choice.get("logprobs") or {}).get("content") or [])
        if content and isinstance(content[0], dict):
            pos = content[0]
            alts = [(str(a.get("token") or ""), float(a.get("logprob") or -99.0))
                    for a in (pos.get("top_logprobs") or []) if isinstance(a, dict)]
            if not letter:
                letter = str(pos.get("token") or (alts[0][0] if alts else "")).strip()
        closing = "</" + tag[1:]
        text = prefix + letter + closing
        tokens += [f"\n{tag}", letter, closing]
        positions += [[(f"\n{tag}", 0.0)], alts, [(closing, 0.0)]]
    return text, tokens or None, positions or None


def call_verifier(cfg: dict[str, Any], prompt: str, timeout: float = 180.0) -> tuple[str,
                                                                                      list[str] | None,
                                                                                      list[Any] | None]:
    """One verifier call.  Returns (text, tokens, position_logprobs)."""
    model = cfg["model"] or DEFAULT_MODEL
    deepseek = "api.deepseek.com" in cfg["base_url"]
    if deepseek:
        extra, max_tokens = _deepseek_extra(cfg)
        body = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": max_tokens,
            "temperature": 1.0,
            "logprobs": True,
            "top_logprobs": GRANULARITY,
            **extra,
        }
        out = _post_chat(cfg, body, timeout)
        choice = (out.get("choices") or [{}])[0]
        text, tokens, positions = _position_logprobs_from_choice(choice)
        if not positions:
            fin = choice.get("finish_reason")
            if fin == "length":
                raise VerifierError(
                    "DeepSeek returned no answer logprobs (finish_reason='length', reasoning "
                    f"consumed the {max_tokens}-token budget); raise max_tokens or lower effort")
            raise VerifierError(
                "DeepSeek returned no answer logprobs "
                f"(finish_reason={fin!r}, no answer emitted)")
        return text, tokens, positions

    # OpenAI-compatible local server (vLLM / SGLang): try to skip hybrid
    # thinking so score tags arrive fast; retry plain when unsupported.
    base_body = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": int(cfg.get("max_tokens") or DEFAULT_MAX_TOKENS),
        "temperature": 1.0,
        "logprobs": True,
        "top_logprobs": GRANULARITY,
    }
    try:
        out = _post_chat(cfg, {**base_body, "chat_template_kwargs": {"enable_thinking": False}}, timeout)
    except VerifierError as first:
        try:
            out = _post_chat(cfg, base_body, timeout)
        except VerifierError:
            raise first from None
    choice = (out.get("choices") or [{}])[0]
    text, tokens, positions = _position_logprobs_from_choice(choice)
    # Open models don't reliably emit the score tags; prefill each tag and
    # read the constrained letter distribution at that position.
    tags = [t for t in ("<score_A>", "<score_B>") if t in prompt]
    if tags:
        idx = min([text.find(t) for t in tags if t in text] or [len(text)])
        analysis = text[:idx].rstrip()
        text, tokens, positions = _score_tags_by_prefill(cfg, model, prompt, analysis, timeout)
    return text, tokens, positions


def _score_one(cfg: dict[str, Any], problem: str, trace_a: str, trace_b: str,
               criterion: dict[str, str], note: str, timeout: float) -> tuple[float, float]:
    prompt = build_prompt(problem, trace_a, trace_b, criterion, note)
    text, tokens, positions = call_verifier(cfg, prompt, timeout)
    return (extract_score(text, tokens, positions, "<score_A>"),
            extract_score(text, tokens, positions, "<score_B>"))


# ---------------------------------------------------------------------------
# Probabilistic Pivot Tournament (ported from llm_verifier/pivot_tournament.py)
# ---------------------------------------------------------------------------


def ring_cycle(n: int, rng: Any) -> list[tuple[int, int]]:
    if n <= 1:
        return []
    perm = list(range(n))
    rng.shuffle(perm)
    return [(perm[t], perm[(t + 1) % n]) for t in range(n)]


def bradley_terry(ra: float, rb: float) -> float:
    return 1.0 / (1.0 + math.exp(-(ra - rb)))


def select_pivots(w: list[float], c: list[int], k: int) -> list[int]:
    n = len(w)
    k = min(k, n)
    order = sorted(range(n), key=lambda i: (-(w[i] / c[i] if c[i] else 0.0), i))
    return order[:k]


def pivot_round_pairs(n: int, pivots: list[int]) -> list[tuple[int, int]]:
    pivot_set = set(pivots)
    non_pivots = [i for i in range(n) if i not in pivot_set]
    pairs = [(i, p) for i in non_pivots for p in pivots]
    for x in range(len(pivots)):
        for y in range(x + 1, len(pivots)):
            a, b = sorted((pivots[x], pivots[y]))
            pairs.append((a, b))
    return pairs


def total_comparisons(n: int, k: int) -> int:
    k = max(0, min(k, n))
    return n + k * (n - k) + k * (k - 1) // 2 if n > 1 else 0


def _clamp_int(v: Any, lo: int, hi: int, default: int) -> int:
    try:
        n = int(v)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def _prepare(cfg_overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = load_config()
    if cfg_overrides:
        for k in ("base_url", "api_key", "model", "effort", "max_tokens"):
            v = cfg_overrides.get(k)
            if v not in (None, ""):
                cfg[k] = v
    if not cfg.get("enabled"):
        raise VerifierError(
            "自验证择优已关闭（开启后速度更慢、token 消耗更大）；"
            "如确需使用，请在「AI 引擎 → 自验证择优」打开开关")
    base_url = str(cfg.get("base_url") or "").strip().rstrip("/")
    if not _valid_base_url(base_url):
        raise VerifierError("未配置 verifier 后端：请先在「AI 引擎 → 自验证择优」填写 base_url（本地 vLLM/SGLang 或 https://api.deepseek.com）")
    cfg["base_url"] = base_url
    if not cfg.get("model"):
        cfg["model"] = DEFAULT_MODEL if "api.deepseek.com" in base_url else ""
    if not cfg.get("model"):
        raise VerifierError("未指定 verifier 模型（model）")
    try:
        mt = int(cfg.get("max_tokens") or DEFAULT_MAX_TOKENS)
    except (TypeError, ValueError):
        mt = DEFAULT_MAX_TOKENS
    cfg["max_tokens"] = max(MIN_OUTPUT_BUDGET, min(MAX_OUTPUT_BUDGET, mt))
    eff = str(cfg.get("effort") or DEFAULT_EFFORT).lower()
    cfg["effort"] = eff if eff in _EFFORTS else DEFAULT_EFFORT
    return cfg


def _score_pairs(cfg: dict[str, Any], problem: str, candidates: list[str],
                 pairs: list[tuple[int, int]], criteria: list[dict[str, str]],
                 note: str, n_evaluations: int, timeout: float,
                 max_workers: int, on_error: str) -> tuple[dict[tuple[int, int], tuple[float, float]], int]:
    """Score each directed pair over criteria × repeats (odd reps swap the
    A/B slots so slot bias cancels).  Returns (pair_rewards, error_count)."""
    jobs: list[tuple[int, int, dict[str, str], bool]] = []
    for a, b in pairs:
        for crit in criteria:
            for rep in range(n_evaluations):
                jobs.append((a, b, crit, rep % 2 == 1))
    sums: dict[tuple[int, int], list[float]] = {p: [0.0, 0.0, 0.0] for p in pairs}
    errors = 0
    lock = threading.Lock()
    first_error = ""

    def run(job: tuple[int, int, dict[str, str], bool]) -> None:
        nonlocal errors, first_error
        a, b, crit, swap = job
        ta, tb = candidates[a], candidates[b]
        if swap:
            ta, tb = tb, ta
        try:
            sa, sb = _score_one(cfg, problem, ta, tb, crit, note, timeout)
            ra, rb = (sb, sa) if swap else (sa, sb)
        except Exception as exc:  # noqa: BLE001
            with lock:
                errors += 1
                if not first_error:
                    first_error = str(exc)
            if on_error == "raise":
                raise
            ra, rb = 0.5, 0.5
        with lock:
            acc = sums[(a, b)]
            acc[0] += ra
            acc[1] += rb
            acc[2] += 1.0

    if max_workers <= 1 or len(jobs) <= 1:
        for job in jobs:
            run(job)
    else:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            list(pool.map(run, jobs))
    rewards = {p: ((s[0] / s[2], s[1] / s[2]) if s[2] else (0.5, 0.5)) for p, s in sums.items()}
    if first_error and errors == len(jobs):
        raise VerifierError(f"全部 verifier 调用失败：{first_error}")
    return rewards, errors


def compare(problem: str, candidate_a: str, candidate_b: str, criteria: Any = None,
            n_evaluations: int = 1, *, base_url: str | None = None, model: str | None = None,
            api_key: str | None = None, effort: str | None = None,
            timeout: float = 180.0, on_error: str = "tie") -> dict[str, Any]:
    """Fine-grained pairwise rewards (R_a, R_b) in [0, 1] for two candidates."""
    if not isinstance(problem, str) or not problem.strip():
        return {"ok": False, "error": "problem 不能为空"}
    if len(problem) > MAX_PROBLEM_CHARS:
        return {"ok": False, "error": f"problem 过长（上限 {MAX_PROBLEM_CHARS} 字符）"}
    for name, cand in (("candidate_a", candidate_a), ("candidate_b", candidate_b)):
        if not isinstance(cand, str) or not cand.strip():
            return {"ok": False, "error": f"{name} 不能为空"}
        if len(cand) > MAX_TRACE_CHARS:
            return {"ok": False, "error": f"{name} 过长（上限 {MAX_TRACE_CHARS} 字符）"}
    if on_error not in ("tie", "raise"):
        return {"ok": False, "error": "on_error 必须是 tie 或 raise"}
    reps = _clamp_int(n_evaluations, 1, 8, 1)
    try:
        cfg = _prepare({"base_url": base_url, "model": model, "api_key": api_key, "effort": effort})
        note, crits = normalize_criteria(criteria)
    except VerifierError as exc:
        return {"ok": False, "error": str(exc)}
    before = USAGE.snapshot()
    try:
        rewards, errors = _score_pairs(cfg, problem, [candidate_a, candidate_b],
                                       [(0, 1)], crits, note, reps, timeout, 1, on_error)
    except VerifierError as exc:
        return {"ok": False, "error": str(exc)}
    ra, rb = rewards[(0, 1)]
    return {
        "ok": True,
        "reward_a": round(ra, 6),
        "reward_b": round(rb, 6),
        "criteria": [c["id"] for c in crits],
        "n_evaluations": reps,
        "errors": errors,
        "usage": _usage_delta(before),
        "note": "R ∈ [0,1]：对 verifier 在 A–T 20 级量表上的 token 概率分布取期望后归一化；0.5 = 无信息/失败回退。",
    }


def select(problem: str, candidates: list[str], criteria: Any = None,
           n_evaluations: int = 2, pivots: int = 1, seed: int = 0,
           max_workers: int = 4, *, base_url: str | None = None, model: str | None = None,
           api_key: str | None = None, effort: str | None = None,
           timeout: float = 180.0, on_error: str = "tie") -> dict[str, Any]:
    """Pick the best of N candidates with the Probabilistic Pivot Tournament."""
    import random

    if not isinstance(problem, str) or not problem.strip():
        return {"ok": False, "error": "problem 不能为空"}
    if len(problem) > MAX_PROBLEM_CHARS:
        return {"ok": False, "error": f"problem 过长（上限 {MAX_PROBLEM_CHARS} 字符）"}
    if not isinstance(candidates, list) or not candidates:
        return {"ok": False, "error": "candidates 必须是非空列表（同一任务的 N 条候选轨迹）"}
    if len(candidates) > MAX_CANDIDATES:
        return {"ok": False, "error": f"候选轨迹过多（上限 {MAX_CANDIDATES} 条）"}
    for i, cand in enumerate(candidates):
        if not isinstance(cand, str) or not cand.strip():
            return {"ok": False, "error": f"candidates[{i}] 不能为空"}
        if len(cand) > MAX_TRACE_CHARS:
            return {"ok": False, "error": f"candidates[{i}] 过长（上限 {MAX_TRACE_CHARS} 字符）"}
    if on_error not in ("tie", "raise"):
        return {"ok": False, "error": "on_error 必须是 tie 或 raise"}
    k = _clamp_int(pivots, 0, len(candidates), 1)
    reps = _clamp_int(n_evaluations, 1, 8, 4)
    workers = _clamp_int(max_workers, 1, MAX_WORKERS, 4)
    seed_i = _clamp_int(seed, 0, 2**31 - 1, 0)
    try:
        cfg = _prepare({"base_url": base_url, "model": model, "api_key": api_key, "effort": effort})
        note, crits = normalize_criteria(criteria)
    except VerifierError as exc:
        return {"ok": False, "error": str(exc)}

    n = len(candidates)
    before = USAGE.snapshot()
    if n == 1:
        return {
            "ok": True, "index": 0, "best": candidates[0], "scores": [1.0], "ranking": [0],
            "n_comparisons": 0, "criteria": [c["id"] for c in crits], "errors": 0,
            "usage": _usage_delta(before), "seed": seed_i, "n_evaluations": reps, "pivots": k,
            "estimated_comparisons": 0,
        }
    rng = random.Random(seed_i)  # noqa: S311 - deterministic tournament shuffle, not crypto
    ring = ring_cycle(n, rng)
    w = [0.0] * n
    c = [0] * n
    errors_total = 0

    def accumulate(pairs: list[tuple[int, int]], rewards: dict[tuple[int, int], tuple[float, float]]) -> None:
        for a, b in pairs:
            ra, rb = rewards[(a, b)]
            p = bradley_terry(ra, rb)
            w[a] += p
            c[a] += 1
            w[b] += 1.0 - p
            c[b] += 1

    try:
        # Step 1: ring pass over the random Hamiltonian cycle.
        rew1, err1 = _score_pairs(cfg, problem, candidates, ring, crits, note, reps,
                                  timeout, workers, on_error)
        errors_total += err1
        accumulate(ring, rew1)
        # Step 2: top-k ring leaders become pivots.
        pivot_set = select_pivots(w, c, k)
        # Step 3: every non-pivot vs pivot (+ pivot vs pivot), aggregated.
        pr_pairs = pivot_round_pairs(n, pivot_set)
        rew2, err2 = _score_pairs(cfg, problem, candidates, pr_pairs, crits, note, reps,
                                  timeout, workers, on_error)
        errors_total += err2
        accumulate(pr_pairs, rew2)
    except VerifierError as exc:
        return {"ok": False, "error": str(exc), "usage": _usage_delta(before)}

    scores = [round((w[i] / c[i]) if c[i] else 0.0, 6) for i in range(n)]
    index = max(range(n), key=lambda i: (w[i] / c[i] if c[i] else 0.0, -i))
    ranking = sorted(range(n), key=lambda i: (-scores[i], i))
    return {
        "ok": True,
        "index": index,
        "best": candidates[index],
        "scores": scores,
        "ranking": ranking,
        "n_comparisons": len(ring) + len(pr_pairs),
        "estimated_comparisons": total_comparisons(n, k),
        "pivots_used": sorted(pivot_set),
        "criteria": [c["id"] for c in crits],
        "n_evaluations": reps,
        "pivots": k,
        "seed": seed_i,
        "errors": errors_total,
        "usage": _usage_delta(before),
        "note": (
            "概率枢轴锦标赛（PPT）O(N·k) 对比；scores = 平均 Bradley-Terry 胜率（w_i/c_i）。"
            "token 消耗 = N 条候选的生成成本 + n_comparisons × criteria × n_evaluations 次 verifier 调用，"
            "远高于单次生成——这是用 token 换成功率的取舍。"
        ),
    }


def reset_usage() -> dict[str, Any]:
    USAGE.reset()
    return {"ok": True, "usage": token_usage()}


def elapsed_hint(comparisons: int, criteria: int, reps: int) -> dict[str, Any]:
    """Static estimate of verifier calls for a planned run (no network)."""
    calls = max(0, comparisons) * max(1, criteria) * max(1, reps)
    return {"comparisons": comparisons, "verifier_calls": calls,
            "seconds_at_10_concurrency_30s_each": round(calls / 10 * 30, 1)}

