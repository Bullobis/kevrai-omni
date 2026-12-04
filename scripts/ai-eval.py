#!/usr/bin/env python3
"""Minimal OpenAI-compatible structured-output evaluation.

Use this against a local llama.cpp server, vLLM, Ollama, or any gateway that
implements ``POST /v1/chat/completions``.  It is deliberately dependency-light:
one JSONL file in, pass/fail per case plus an aggregate out.

Example::

    python scripts/ai-eval.py \
      --endpoint http://127.0.0.1:8080/v1 \
      --model local-model \
      --cases verification/ai-eval/cases.jsonl

The script never sends data anywhere except the endpoint you pass.
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "python"))

from app.openai_runtime import _endpoint
from app.structured_output import extract_json, validate_json


def _post(url: str, payload: dict, api_key: str, timeout: int) -> dict:
    body = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def run_case(case: dict, endpoint: str, model: str, api_key: str,
             timeout: int) -> dict:
    schema = case["schema"]
    messages = [
        {"role": "system", "content": "只输出符合给定 JSON Schema 的 JSON，不要解释。"},
        {"role": "user", "content": case["prompt"]},
    ]
    payload = {
        "model": model,
        "messages": messages,
        "temperature": 0,
        "max_tokens": int(case.get("max_tokens") or 512),
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": case.get("name", "result"),
                "schema": schema,
                "strict": True,
            },
        },
    }
    url = _endpoint(endpoint)
    try:
        try:
            data = _post(url, payload, api_key, timeout)
        except urllib.error.HTTPError as exc:
            # Older llama.cpp/Ollama builds reject response_format; retry
            # without it and let the local validator do the work.
            if exc.code != 400 or "response_format" not in payload:
                raise
            payload.pop("response_format", None)
            data = _post(url, payload, api_key, timeout)
        content = (data.get("choices") or [{}])[0].get("message", {}).get("content", "")
        value = extract_json(content)
        errors = validate_json(value, schema)
    except (urllib.error.URLError, TimeoutError, KeyError, ValueError) as exc:
        return {"name": case.get("name"), "ok": False, "error": str(exc)}
    return {
        "name": case.get("name"),
        "ok": not errors,
        "errors": errors,
        "value": value,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--endpoint", required=True,
                        help="base URL, e.g. http://127.0.0.1:8080/v1")
    parser.add_argument("--model", required=True)
    parser.add_argument("--cases", default=str(ROOT / "verification/ai-eval/cases.jsonl"))
    parser.add_argument("--api-key", default="")
    parser.add_argument("--timeout", type=int, default=120)
    parser.add_argument("--json-out", default="")
    args = parser.parse_args()

    cases = [json.loads(line) for line in Path(args.cases).read_text(
        encoding="utf-8").splitlines() if line.strip()]
    results = [run_case(c, args.endpoint, args.model, args.api_key, args.timeout)
               for c in cases]
    passed = sum(1 for r in results if r["ok"])
    for r in results:
        mark = "PASS" if r["ok"] else "FAIL"
        detail = "" if r["ok"] else f" — {r.get('error') or r.get('errors')}"
        print(f"[{mark}] {r['name']}{detail}")
    print(f"\n{passed}/{len(results)} passed")
    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps({"passed": passed, "total": len(results),
                        "results": results}, ensure_ascii=False, indent=2),
            encoding="utf-8")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
