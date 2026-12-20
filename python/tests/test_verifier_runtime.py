"""Tests for the LLM-as-a-Verifier runtime (best-of-N self-verification).

A local mock OpenAI-compatible server (vLLM/SGLang shape: logprobs + prefill
constrained decode) makes the whole pipeline deterministic and offline:
fine-grained reward expectation, slot-swap repeats, probabilistic pivot
tournament, usage accounting, DeepSeek call shape, validation and routes.
"""
from __future__ import annotations

import json
import math
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from app import verifier_runtime as vr

# ---------------------------------------------------------------------------
# Mock OpenAI-compatible verifier server
# ---------------------------------------------------------------------------

_MARKER = re.compile(r"\[A=(HIGH|MID|LOW) B=(HIGH|MID|LOW)\]")
_TRACES = re.compile(
    r"\*\*Trajectory A:\*\*\n(.*?)\n\n\*\*Trajectory B:\*\*\n(.*?)\n\n\*\*Rating Scale:\*\*",
    re.DOTALL,
)
_GRADES = {
    "HIGH": ("A", 0.92, "B"),
    "MID": ("J", 0.55, "K"),
    "LOW": ("T", 0.92, "S"),
}


def _grade(trace: str) -> str:
    if "PERFECT" in trace:
        return "HIGH"
    if "BROKEN" in trace:
        return "LOW"
    return "MID"


def _logprobs_entry(letter: str, p: float, other: str) -> dict[str, Any]:
    return {
        "token": letter,
        "logprob": math.log(p),
        "top_logprobs": [
            {"token": letter, "logprob": math.log(p)},
            {"token": other, "logprob": math.log(1.0 - p)},
        ],
    }


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args: Any) -> None:  # silence test output
        pass

    def _send(self, code: int, obj: Any) -> None:
        raw = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        if self.path.rstrip("/").endswith("/models"):
            self._send(200, {"data": [{"id": "mock-verifier"}]})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        with self.server.lock:  # type: ignore[attr-defined]
            self.server.requests.append(body)  # type: ignore[attr-defined]
        messages = body.get("messages") or []
        user = messages[0].get("content", "") if messages else ""
        if "TRIGGER_500" in str(user):
            self._send(500, {"error": "mock failure"})
            return
        usage = {
            "prompt_tokens": 100,
            "prompt_cache_hit_tokens": 40,
            "completion_tokens": 20,
            "completion_tokens_details": {"reasoning_tokens": 5},
        }
        if body.get("continue_final_message"):
            prefix = str(messages[-1].get("content") or "")
            tag_a = prefix.endswith("<score_A>")
            m = _MARKER.search(prefix)
            ga, gb = (m.group(1), m.group(2)) if m else ("MID", "MID")
            letter, p, other = _GRADES[ga if tag_a else gb]
            self._send(200, {
                "choices": [{
                    "message": {"role": "assistant", "content": letter},
                    "finish_reason": "stop",
                    "logprobs": {"content": [_logprobs_entry(letter, p, other)]},
                }],
                "usage": usage,
            })
            return
        m = _TRACES.search(str(user))
        if m:
            ga, gb = _grade(m.group(1)), _grade(m.group(2))
        else:
            ga = gb = "MID"
        text = (
            f"Analysis [A={ga} B={gb}] comparing both trajectories carefully.\n"
            f"<score_A> {_GRADES[ga][0]} </score_A>\n<score_B> {_GRADES[gb][0]} </score_B>"
        )
        self._send(200, {
            "choices": [{
                "message": {"role": "assistant", "content": text},
                "finish_reason": "stop",
                "logprobs": None,
            }],
            "usage": usage,
        })


@pytest.fixture
def mock_server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    srv.lock = threading.Lock()  # type: ignore[attr-defined]
    srv.requests = []  # type: ignore[attr-defined]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{srv.server_address[1]}/v1"
    yield base, srv
    srv.shutdown()
    srv.server_close()
    t.join(timeout=3)


@pytest.fixture
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("KEVRAI_DATA_ROOT", str(tmp_path))
    for k in ("KEVRAI_VERIFIER_BASE_URL", "KEVRAI_VERIFIER_API_KEY", "KEVRAI_VERIFIER_MODEL",
              "KEVRAI_VERIFIER_EFFORT", "KEVRAI_VERIFIER_MAX_TOKENS", "KEVRAI_VERIFIER_ENABLED",
              "KEVRAI_VLLM_BASE_URL", "KEVRAI_VLLM_MODEL", "KEVRAI_VLLM_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    # The feature is opt-in: tests that exercise compare/select enable it here.
    monkeypatch.setenv("KEVRAI_VERIFIER_ENABLED", "1")
    vr.USAGE.reset()
    yield tmp_path
    vr.USAGE.reset()


# ---------------------------------------------------------------------------
# Fine-grained reward extraction
# ---------------------------------------------------------------------------


def _pos(alts: list[tuple[str, float]]) -> list[Any]:
    return [[("TAG", 0.0)], alts, [("END", 0.0)]]


def test_extract_score_expectation_over_distribution():
    tokens = ["<score_A>", " A", "</score_A>"]
    positions = [[("x", 0.0)], [("A", math.log(0.9)), ("B", math.log(0.1))], [("y", 0.0)]]
    got = vr.extract_score("", tokens, positions, "<score_A>")
    expected = ((20 * 0.9 + 19 * 0.1) - 1.0) / 19.0
    assert got == pytest.approx(expected, abs=1e-6)


def test_extract_score_fused_gt_and_lowercase_and_pct_scale():
    # DeepSeek fuses '>' with the letter: token ">A"
    tokens = ["<score_A>", ">A", "</score_A>"]
    positions = [[("x", 0.0)], [(">A", math.log(0.5)), (">B", math.log(0.5))], [("y", 0.0)]]
    got = vr.extract_score("", tokens, positions, "<score_A>")
    assert got == pytest.approx(((20 * 0.5 + 19 * 0.5) - 1.0) / 19.0)
    # lowercase letters count too
    tokens2 = ["<score_A>", " t", "</score_A>"]
    pos2 = [[("x", 0.0)], [("t", math.log(1.0))], [("y", 0.0)]]
    assert vr.extract_score("", tokens2, pos2, "<score_A>") == pytest.approx(0.0)


def test_extract_score_ignores_blank_token_shadowing_and_takes_last_match():
    # A blank token after the tag must not re-match and shadow the captured dist.
    tokens = ["<score_A>", " A", " ", "</score_A>", " then again <score_A>", " J", "</score_A>"]
    pos = [
        [("z", 0.0)],
        [("A", math.log(1.0))],
        [("blank", 0.0)],
        [("z", 0.0)],
        [("z", 0.0)],
        [("J", math.log(0.5)), ("K", math.log(0.5))],
        [("z", 0.0)],
    ]
    got = vr.extract_score("", tokens, pos, "<score_A>")
    assert got == pytest.approx(((11 * 0.5 + 10 * 0.5) - 1.0) / 19.0)


def test_extract_score_literal_fallback_and_default():
    txt = "blah <score_A> B </score_A> and again <score_A> R </score_A>"
    assert vr.extract_score(txt, None, None, "<score_A>") == pytest.approx((3.0 - 1.0) / 19.0)
    assert vr.extract_score(txt, None, None, "<score_B>") == 0.5


def test_scale_covers_twenty_letters():
    assert vr.GRANULARITY == 20
    assert vr.VALID_TOKENS["A"] == 20.0 and vr.VALID_TOKENS["T"] == 1.0
    assert vr.VALID_TOKENS["a"] == 20.0 and vr.VALID_TOKENS["t"] == 1.0


# ---------------------------------------------------------------------------
# Prompt + criteria
# ---------------------------------------------------------------------------


def test_build_prompt_puts_criterion_at_the_tail():
    note, crits = vr.normalize_criteria("coding")
    p = vr.build_prompt("Fix the bug", "TRACE_A", "TRACE_B", crits[0], note)
    assert "**Task:**\nFix the bug" in p
    assert "**Trajectory A:**\nTRACE_A" in p and "**Trajectory B:**\nTRACE_B" in p
    assert "<score_A> LETTER_A_TO_T </score_A>" in p
    assert p.rstrip().endswith("Begin your analysis now.")
    assert p.index(crits[0]["name"]) > p.index("**Rating Scale:**")
    # shared prefix across criteria: everything before the guideline is identical
    p2 = vr.build_prompt("Fix the bug", "TRACE_A", "TRACE_B", crits[1], note)
    assert p.split("**Evaluation Guideline")[0] == p2.split("**Evaluation Guideline")[0]


def test_normalize_criteria_forms():
    note, crits = vr.normalize_criteria(None)
    assert note.startswith("**IMPORTANT:**")
    assert [c["id"] for c in crits] == ["specification", "output_match", "error_signals"]
    _, crits = vr.normalize_criteria({"Correctness": "Does it work?"})
    assert crits == [{"id": "correctness", "name": "Correctness", "description": "Does it work?"}]
    _, crits = vr.normalize_criteria(["Is it fast?", {"name": "Spec", "id": "s1", "description": "ok"}])
    assert [c["id"] for c in crits] == ["is_it_fast", "s1"]
    with pytest.raises(vr.VerifierError):
        vr.normalize_criteria(123)
    with pytest.raises(vr.VerifierError):
        vr.normalize_criteria({"": "x"})
    with pytest.raises(vr.VerifierError):
        vr.normalize_criteria([{"name": f"c{i}", "description": "d"} for i in range(vr.MAX_CRITERIA + 1)])


# ---------------------------------------------------------------------------
# Pivot tournament primitives
# ---------------------------------------------------------------------------


def test_bradley_terry_and_ring_cycle():
    assert vr.bradley_terry(0.6, 0.6) == 0.5
    assert vr.bradley_terry(1.0, 0.0) > 0.7
    import random
    ring = vr.ring_cycle(5, random.Random(0))
    assert len(ring) == 5
    assert sorted({x for pair in ring for x in pair}) == [0, 1, 2, 3, 4]
    assert vr.ring_cycle(1, random.Random(0)) == []
    assert vr.total_comparisons(5, 1) == 5 + 1 * 4 + 0
    assert vr.total_comparisons(5, 2) == 5 + 2 * 3 + 1
    assert vr.pivot_round_pairs(5, [0, 1]) == [(2, 0), (2, 1), (3, 0), (3, 1), (4, 0), (4, 1), (0, 1)]


def test_select_pivots_ties_broken_by_index():
    w = [1.0, 2.0, 2.0, 0.5]
    c = [2, 2, 2, 1]
    assert vr.select_pivots(w, c, 2) == [1, 2]
    assert vr.select_pivots(w, c, 0) == []


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------


def test_valid_base_url():
    assert vr._valid_base_url("http://127.0.0.1:8000/v1")
    assert vr._valid_base_url("https://api.deepseek.com")
    for bad in ("ftp://x", "file:///etc/passwd", "javascript:alert(1)", "", "not a url", "http://"):
        assert not vr._valid_base_url(bad)


def test_config_roundtrip_hides_api_key(isolated: Path):
    st = vr.status(probe=False)
    assert st["ok"] is True
    cfg = vr.save_config(base_url="http://127.0.0.1:8000/v1/", model="m", api_key="sk-secret",
                         effort="low", max_tokens=4096)
    assert cfg["base_url"] == "http://127.0.0.1:8000/v1"
    assert cfg["has_api_key"] is True and "sk-secret" not in json.dumps(cfg)
    assert cfg["model"] == "m" and cfg["effort"] == "low" and cfg["max_tokens"] == 4096
    saved = (isolated / "config" / "verifier.json").read_text(encoding="utf-8")
    assert "sk-secret" in saved
    with pytest.raises(vr.VerifierError):
        vr.save_config(base_url="ftp://bad")
    # max_tokens is clamped
    cfg2 = vr.save_config(max_tokens=999999)
    assert cfg2["max_tokens"] == vr.MAX_OUTPUT_BUDGET


def test_config_env_wins_over_saved(isolated: Path, monkeypatch: pytest.MonkeyPatch):
    vr.save_config(base_url="http://127.0.0.1:1/v1", model="saved-model", api_key="k")
    monkeypatch.setenv("KEVRAI_VERIFIER_MODEL", "env-model")
    cfg = vr.load_config()
    assert cfg["model"] == "env-model"
    assert cfg["base_url"] == "http://127.0.0.1:1/v1"


def test_deepseek_extra_params():
    body, mt = vr._deepseek_extra({"effort": "off", "max_tokens": 4096})
    assert body == {"thinking": {"type": "disabled"}} and mt == 4096
    body, mt = vr._deepseek_extra({"effort": "high", "max_tokens": 65536})
    assert body == {"thinking": {"type": "enabled"}, "reasoning_effort": "high"}
    assert mt == 65536


# ---------------------------------------------------------------------------
# With the mock OpenAI-compatible server
# ---------------------------------------------------------------------------


def test_status_probe_finds_models(isolated: Path, mock_server):
    base, _srv = mock_server
    vr.save_config(base_url=base, model="mock-verifier")
    st = vr.status(probe=True)
    assert st["configured"] is True and st["reachable"] is True
    assert st["models"] == ["mock-verifier"]
    assert st["defaults"]["granularity"] == 20 and st["criteria_presets"] == ["coding"]


def test_status_unreachable_does_not_raise(isolated: Path):
    vr.save_config(base_url="http://127.0.0.1:9/v1", model="x")
    st = vr.status(probe=True)
    assert st["ok"] is True and st["reachable"] is False and st["error"]


def test_compare_prefers_the_perfect_candidate(isolated: Path, mock_server):
    base, srv = mock_server
    res = vr.compare("Fix the parser", "BROKEN crash", "PERFECT all tests pass",
                     criteria={"Correctness": "Did it solve it?"}, n_evaluations=2,
                     base_url=base, model="mock-verifier")
    assert res["ok"] is True, res
    assert res["reward_a"] < 0.01 and res["reward_b"] > 0.98
    assert res["errors"] == 0 and res["n_evaluations"] == 2
    assert res["criteria"] == ["correctness"]
    # 2 reps × 1 criterion; every scoring call is 1 text call + 2 prefill calls
    assert res["usage"]["calls"] == 2 * 3
    assert res["usage"]["input_tokens"] == res["usage"]["calls"] * 100
    assert res["usage"]["cached_input_tokens"] == res["usage"]["calls"] * 40
    assert res["usage"]["output_tokens"] == res["usage"]["calls"] * 20
    assert res["usage"]["reasoning_tokens"] == res["usage"]["calls"] * 5
    # odd rep swaps the prompt slots: second request pair must have A=PERFECT
    bodies = [b for b in srv.requests if not b.get("continue_final_message")]
    assert len(bodies) == 2
    first, second = (b["messages"][0]["content"] for b in bodies)
    assert "**Trajectory A:**\nBROKEN crash" in first
    assert "**Trajectory A:**\nPERFECT all tests pass" in second
    # prefill requests were constrained to the 20 letters
    prefills = [b for b in srv.requests if b.get("continue_final_message")]
    assert len(prefills) == 4
    assert prefills[0]["structured_outputs"]["choice"][:3] == ["A", "B", "C"]
    assert " A" in prefills[0]["structured_outputs"]["choice"]


def test_select_picks_best_with_ppt_and_is_deterministic(isolated: Path, mock_server):
    base, _srv = mock_server
    cands = ["BROKEN traceback", "PERFECT verified output", "MID partial", "BROKEN timeout"]
    args = dict(problem="Fix the parser", candidates=cands, criteria="coding",
                n_evaluations=1, pivots=2, seed=7, max_workers=4,
                base_url=base, model="mock-verifier")
    res = vr.select(**args)
    assert res["ok"] is True, res
    assert res["index"] == 1 and res["ranking"][0] == 1
    assert res["best"] == "PERFECT verified output"
    # N + k(N-k) + C(k,2) = 4 + 4 + 1 = 9 directed comparisons
    assert res["n_comparisons"] == vr.total_comparisons(4, 2) == 9
    assert res["scores"][1] > res["scores"][2] > res["scores"][0]
    assert res["errors"] == 0
    assert res["usage"]["calls"] == 9 * 3 * 3  # comparisons × criteria × (1 text + 2 prefill)
    again = vr.select(**args)
    assert again["index"] == res["index"] and again["ranking"] == res["ranking"]
    assert again["scores"] == res["scores"]


def test_select_single_candidate_has_no_calls(isolated: Path, mock_server):
    base, srv = mock_server
    res = vr.select("p", ["PERFECT"], base_url=base, model="mock-verifier")
    assert res["ok"] is True and res["index"] == 0 and res["n_comparisons"] == 0
    assert res["ranking"] == [0] and srv.requests == []


def test_select_all_calls_fail_reports_error(isolated: Path, mock_server):
    base, _srv = mock_server
    res = vr.select("TRIGGER_500 task", ["a", "b"], n_evaluations=1,
                    base_url=base, model="mock-verifier")
    assert res["ok"] is False and "全部 verifier 调用失败" in res["error"]
    r2 = vr.compare("TRIGGER_500", "a", "b", n_evaluations=1, on_error="raise",
                    base_url=base, model="mock-verifier")
    assert r2["ok"] is False and "500" in r2["error"]


def test_validation_errors(isolated: Path):
    assert vr.select("", ["a"], base_url="http://x/v1", model="m")["ok"] is False
    assert vr.select("p", [], base_url="http://x/v1", model="m")["ok"] is False
    assert vr.select("p", ["x"] * (vr.MAX_CANDIDATES + 1), base_url="http://x/v1", model="m")["ok"] is False
    assert vr.select("p", ["x" * (vr.MAX_TRACE_CHARS + 1)], base_url="http://x/v1", model="m")["ok"] is False
    assert vr.compare("p", "", "b", base_url="http://x/v1", model="m")["ok"] is False
    assert vr.compare("p", "a", "b", base_url="ftp://x", model="m")["ok"] is False
    assert vr.compare("p", "a", "b", on_error="weird", base_url="http://x/v1", model="m")["ok"] is False
    assert vr.select("p", ["a", "b"], base_url="", model="m")["ok"] is False


# ---------------------------------------------------------------------------
# DeepSeek call shape (monkeypatched transport)
# ---------------------------------------------------------------------------


def _deepseek_response(score_a: str, score_b: str, finish: str = "stop") -> dict[str, Any]:
    content = [
        {"token": "<score_A>", "logprob": -1.0, "top_logprobs": [{"token": "<score_A>", "logprob": -1.0}]},
        {"token": " " + score_a, "logprob": -0.1, "top_logprobs": [{"token": " " + score_a, "logprob": -0.1},
                                                                   {"token": " B", "logprob": -6.0}]},
        {"token": "</score_A>", "logprob": -0.01, "top_logprobs": [{"token": "</score_A>", "logprob": -0.01}]},
        {"token": "\n<score_B>", "logprob": -1.0, "top_logprobs": [{"token": "\n<score_B>", "logprob": -1.0}]},
        {"token": " " + score_b, "logprob": -0.1, "top_logprobs": [{"token": " " + score_b, "logprob": -0.1},
                                                                   {"token": " S", "logprob": -6.0}]},
        {"token": "</score_B>", "logprob": -0.01, "top_logprobs": [{"token": "</score_B>", "logprob": -0.01}]},
    ]
    return {
        "choices": [{
            "message": {"role": "assistant", "content": "reasoning <score_A> A </score_A>"},
            "finish_reason": finish,
            "logprobs": {"content": content} if finish == "stop" else None,
        }],
        "usage": {"prompt_tokens": 50, "prompt_cache_hit_tokens": 10, "completion_tokens": 7},
    }


def test_deepseek_call_body_and_errors(isolated: Path, monkeypatch: pytest.MonkeyPatch):
    captured: list[dict[str, Any]] = []

    def fake_post(cfg, body, timeout):
        captured.append(body)
        if "LENGTH_ERROR" in body["messages"][0]["content"]:
            return _deepseek_response("A", "T", finish="length")
        return _deepseek_response("A", "T")

    monkeypatch.setattr(vr, "_post_chat", fake_post)
    res = vr.compare("fix", "PERFECT", "BROKEN", criteria={"C": "d"}, n_evaluations=1,
                     base_url="https://api.deepseek.com", model="deepseek-flash", effort="high")
    assert res["ok"] is True and res["reward_a"] > 0.9 and res["reward_b"] < 0.1
    body = captured[0]
    assert body["model"] == "deepseek-flash" and body["thinking"] == {"type": "enabled"}
    assert body["reasoning_effort"] == "high" and body["max_tokens"] == vr.DEFAULT_MAX_TOKENS
    assert body["logprobs"] is True and body["top_logprobs"] == 20
    assert "chat_template_kwargs" not in body and "continue_final_message" not in body

    bad = vr.compare("LENGTH_ERROR", "PERFECT", "BROKEN", criteria={"C": "d"},
                     base_url="https://api.deepseek.com", model="deepseek-flash")
    assert bad["ok"] is False and "finish_reason='length'" in bad["error"]


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


def _client():
    from fastapi.testclient import TestClient

    from app.main import app
    return TestClient(app)


def test_routes_roundtrip(isolated: Path, mock_server):
    base, _srv = mock_server
    c = _client()
    r = c.post("/api/verifier/config", json={"base_url": base, "model": "mock-verifier"})
    assert r.json()["ok"] is True and r.json()["config"]["model"] == "mock-verifier"
    st = c.get("/api/verifier/status").json()
    assert st["configured"] is True and st["reachable"] is True
    cmp_res = c.post("/api/verifier/compare", json={
        "problem": "p", "candidate_a": "BROKEN", "candidate_b": "PERFECT",
        "criteria": {"Correctness": "d"}, "n_evaluations": 1,
    }).json()
    assert cmp_res["ok"] is True and cmp_res["reward_b"] > 0.9
    sel = c.post("/api/verifier/select", json={
        "problem": "p", "candidates": ["BROKEN", "PERFECT", "MID"],
        "criteria": {"Correctness": "d"}, "n_evaluations": 1, "pivots": 1, "seed": 1,
    }).json()
    assert sel["ok"] is True and sel["index"] == 1
    usage = c.post("/api/verifier/usage/reset").json()
    assert usage["usage"]["calls"] == 0
    bad = c.post("/api/verifier/config", json={"base_url": "ftp://nope"}).json()
    assert bad["ok"] is False
    bad2 = c.post("/api/verifier/select", json={"problem": "p", "candidates": []}).json()
    assert bad2["ok"] is False


# ---------------------------------------------------------------------------
# Opt-in toggle: slower + more tokens, can be turned off at any time
# ---------------------------------------------------------------------------


def test_disabled_by_default_and_guards_calls(isolated, monkeypatch):
    monkeypatch.delenv("KEVRAI_VERIFIER_ENABLED", raising=False)
    assert vr.load_config()["enabled"] is False
    st = vr.status(probe=True)
    assert st["enabled"] is False and st["available"] is False
    assert st["reachable"] is False
    assert "更慢" in st["cost_warning"] and "token" in st["cost_warning"]
    bad = vr.compare("fix", "a", "b", n_evaluations=1)
    assert bad["ok"] is False and "已关闭" in bad["error"]
    bad2 = vr.select("fix", ["a", "b"], n_evaluations=1)
    assert bad2["ok"] is False and "已关闭" in bad2["error"]


def test_toggle_persists_and_env_overrides(isolated, monkeypatch):
    monkeypatch.delenv("KEVRAI_VERIFIER_ENABLED", raising=False)
    cfg = vr.save_config(enabled=True)
    assert cfg["enabled"] is True
    assert vr.load_config()["enabled"] is True
    assert vr.status(probe=False)["enabled"] is True
    cfg = vr.save_config(enabled=False)
    assert cfg["enabled"] is False and vr.load_config()["enabled"] is False
    # explicit env wins over the saved file
    vr.save_config(enabled=True)
    monkeypatch.setenv("KEVRAI_VERIFIER_ENABLED", "0")
    assert vr.load_config()["enabled"] is False
    monkeypatch.setenv("KEVRAI_VERIFIER_ENABLED", "1")
    assert vr.load_config()["enabled"] is True


def test_routes_can_turn_feature_on_and_off(isolated, monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import app

    monkeypatch.delenv("KEVRAI_VERIFIER_ENABLED", raising=False)
    with TestClient(app) as c:
        s0 = c.get("/api/verifier/status?probe=false").json()
        assert s0["enabled"] is False
        off = c.post("/api/verifier/select", json={"problem": "p", "candidates": ["a", "b"]}).json()
        assert off["ok"] is False and "已关闭" in off["error"]
        on = c.post("/api/verifier/config", json={"enabled": True}).json()
        assert on["ok"] is True and on["config"]["enabled"] is True
        s1 = c.get("/api/verifier/status?probe=false").json()
        assert s1["enabled"] is True
        off2 = c.post("/api/verifier/config", json={"enabled": False}).json()
        assert off2["ok"] is True and off2["config"]["enabled"] is False
