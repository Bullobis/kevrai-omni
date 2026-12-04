"""Tests for automatic discovery of downloaded local agent brains."""
from __future__ import annotations

import json
from pathlib import Path

from app.llm_runtime import discover_local_brain_models, inspect_local_causal_lm


def _make_model(
    root: Path,
    name: str,
    config: dict,
    *,
    tokenizer: bool = True,
    weights: bool = True,
    extra: dict[str, str] | None = None,
) -> Path:
    p = root / name
    p.mkdir(parents=True)
    (p / "config.json").write_text(json.dumps(config), encoding="utf-8")
    if tokenizer:
        (p / "tokenizer.json").write_text("{}", encoding="utf-8")
    if weights:
        (p / "model.safetensors").write_text("", encoding="utf-8")
    for filename, body in (extra or {}).items():
        (p / filename).write_text(body, encoding="utf-8")
    return p


def _registry(root: Path, entries: list[dict]) -> None:
    (root / "_local.json").write_text(json.dumps(entries), encoding="utf-8")


def test_detects_causal_lm_by_architecture(tmp_path: Path) -> None:
    p = _make_model(tmp_path, "qwen", {
        "model_type": "qwen2",
        "architectures": ["Qwen2ForCausalLM"],
    })
    meta = inspect_local_causal_lm(p)
    assert meta is not None
    assert meta["model_type"] == "qwen2"


def test_rejects_embedding_and_non_causal_models(tmp_path: Path) -> None:
    bert = _make_model(tmp_path, "bge", {
        "model_type": "bert",
        "architectures": ["BertModel"],
    })
    t5 = _make_model(tmp_path, "t5", {
        "model_type": "t5",
        "architectures": ["T5ForConditionalGeneration"],
    })
    assert inspect_local_causal_lm(bert) is None
    assert inspect_local_causal_lm(t5) is None


def test_rejects_incomplete_or_wrong_layout(tmp_path: Path) -> None:
    no_weights = _make_model(tmp_path, "no-weights", {
        "model_type": "llama",
        "architectures": ["LlamaForCausalLM"],
    }, weights=False)
    no_tokenizer = _make_model(tmp_path, "no-tokenizer", {
        "model_type": "llama",
        "architectures": ["LlamaForCausalLM"],
    }, tokenizer=False)
    diffusers = _make_model(tmp_path, "diffusers", {
        "model_type": "llama",
    }, extra={"model_index.json": "{}"})
    mnn = _make_model(tmp_path, "mnn", {
        "model_type": "llama",
    }, extra={"llm_config.json": "{}"})
    vision = _make_model(tmp_path, "vision", {
        "model_type": "qwen2_vl",
        "vision_config": {"depth": 1},
        "architectures": ["Qwen2VLForConditionalGeneration"],
    })
    for p in (no_weights, no_tokenizer, diffusers, mnn, vision):
        assert inspect_local_causal_lm(p) is None, p.name


def test_scans_registry_and_top_level_dirs_without_duplicates(tmp_path: Path) -> None:
    registered = _make_model(tmp_path, "registered", {
        "model_type": "mistral",
        "architectures": ["MistralForCausalLM"],
    })
    unregistered = _make_model(tmp_path, "manually-copied", {
        "model_type": "qwen3",
        "architectures": ["Qwen3ForCausalLM"],
    })
    _make_model(tmp_path, "embedding", {
        "model_type": "bert",
        "architectures": ["BertModel"],
    })
    _registry(tmp_path, [{
        "path": str(registered),
        "repo": "org/registered",
        "name": "Registered Model",
        "size_bytes": 2_500_000_000,
    }])

    models = discover_local_brain_models(tmp_path)
    paths = [m["path"] for m in models]
    assert paths.count(str(registered.resolve())) == 1
    assert str(unregistered.resolve()) in paths
    assert all("embedding" not in p for p in paths)
    by_name = {m["label"]: m for m in models}
    assert by_name["Registered Model"]["size_gb"] == 2.5
    assert by_name["Registered Model"]["spec"].startswith("transformers:/")


def test_detects_downloaded_mnn_llm(tmp_path: Path) -> None:
    p = tmp_path / "mnn-chat"
    p.mkdir()
    (p / "config.json").write_text("{}", encoding="utf-8")
    (p / "llm_config.json").write_text("{}", encoding="utf-8")
    (p / "llm.mnn").write_text("", encoding="utf-8")
    models = discover_local_brain_models(tmp_path)
    assert len(models) == 1
    assert models[0]["kind"] == "mnn"
    assert models[0]["spec"] == f"mnn:{p.resolve()}"


def test_curated_label_wins_and_sort_first(tmp_path: Path) -> None:
    p = _make_model(tmp_path, "qwen3", {
        "model_type": "qwen3",
        "architectures": ["Qwen3ForCausalLM"],
    })
    _make_model(tmp_path, "other", {
        "model_type": "llama",
        "architectures": ["LlamaForCausalLM"],
    })
    _registry(tmp_path, [{
        "path": str(p),
        "repo": "Qwen/Qwen3-0.6B",
        "name": "downloaded folder name",
    }])

    models = discover_local_brain_models(tmp_path)
    assert models[0]["curated"] is True
    assert models[0]["label"] == "Qwen3 0.6B (stronger)"
    assert models[0]["repo_id"] == "Qwen/Qwen3-0.6B"


def test_api_lists_all_downloaded_models(tmp_path: Path, monkeypatch) -> None:
    from app import main as main_mod

    p = _make_model(tmp_path, "local-qwen", {
        "model_type": "qwen2",
        "architectures": ["Qwen2ForCausalLM"],
    })

    class FakeRouter:
        backend = (None, None)

    class FakeAgent:
        router = FakeRouter()

    monkeypatch.setattr(main_mod, "MODELS_DIR", tmp_path)
    monkeypatch.setattr(main_mod, "_get_agent", lambda request: FakeAgent())
    body = main_mod.agent_brain(request=object())
    assert body["count"] == 1
    assert body["models"][0]["path"] == str(p.resolve())
    assert body["spec"] == "auto"
