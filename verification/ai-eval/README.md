# AI evaluation baseline

`cases.jsonl` is a small, model-agnostic structured-output suite. It checks the
things that usually break a local agent: tool-call JSON, invoice extraction,
answer-or-refuse, intent enums, citations, multilingual output, nested plans,
and hallucination refusal.

Run it against any OpenAI-compatible server (llama.cpp, vLLM, SGLang, Ollama):

```bash
python scripts/ai-eval.py \
  --endpoint http://127.0.0.1:8080/v1 \
  --model your-model \
  --cases verification/ai-eval/cases.jsonl \
  --json-out /tmp/ai-eval.json
```

The script sends `response_format=json_schema`; if the server rejects it, it
retries without that field and validates locally. It prints per-case PASS/FAIL
and exits non-zero when any case fails, so it can gate a model upgrade.

Do not treat a single run as a quality verdict: run it three times at
temperature 0 and compare. The point is regression detection, not a leaderboard.
