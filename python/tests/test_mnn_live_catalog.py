"""Regression: MNN market must not stop at the 15 hand-picked rows.

The live org listing is filtered to loadable chat repos and merged behind the
curated rows (which keep their stable entry ids and richer metadata).
"""
from __future__ import annotations

from app import mnn_catalog as mc


def _row(repo: str, pipeline: str = "text-generation") -> dict:
    return {"id": f"taobao-mnn/{repo}", "pipeline_tag": pipeline,
            "createdAt": "2026-11-01T00:00:00.000Z"}


def test_live_rows_filters_non_chat_and_duplicate_repos():
    data = [
        _row("Qwen3.5-0.8B-MNN"),
        _row("Qwen3.5-4B-Base-MNN"),          # base checkpoint
        _row("MNN-Pocket-0.3B-GGUF"),          # GGUF, not MNN runtime
        _row("bge-large-zh-MNN"),              # embedding
        _row("Qwen2-Audio-7B-Instruct-MNN", "any-to-any"),  # audio chat is supported
        _row("stable-diffusion-v1-5-mnn-opencl"),
        _row("Qwen3.6-27B-MNN"),                # already curated
        _row("Qwen2.5-VL-3B-Instruct-MNN", "image-text-to-text"),
    ]
    rows = mc._live_rows(data)
    repos = [r["repo"] for r in rows]
    assert "taobao-mnn/Qwen3.5-0.8B-MNN" in repos
    assert "taobao-mnn/Qwen2.5-VL-3B-Instruct-MNN" in repos
    assert "taobao-mnn/Qwen3.5-4B-Base-MNN" not in repos
    assert "taobao-mnn/MNN-Pocket-0.3B-GGUF" not in repos
    assert "taobao-mnn/bge-large-zh-MNN" not in repos
    assert "taobao-mnn/Qwen2-Audio-7B-Instruct-MNN" in repos
    assert "taobao-mnn/stable-diffusion-v1-5-mnn-opencl" not in repos
    assert "taobao-mnn/Qwen3.6-27B-MNN" not in repos
    assert rows[0]["live"] is True
    assert rows[0]["dest_id"] == "Qwen3.5-0.8B-MNN"
    audio = next(r for r in rows if r["dest_id"] == "Qwen2-Audio-7B-Instruct-MNN")
    assert audio["category"] == "multimodal"
    assert audio["modality"]["understand"] == ["image", "audio"]


def test_market_list_merges_live_rows_after_curated(monkeypatch):
    dynamic = mc._live_rows([_row("Qwen3.5-0.8B-MNN")])
    monkeypatch.setattr(mc, "live_market_list", lambda: dynamic)
    items = mc.market_list(live=True)
    assert len(items) == len(mc.MARKET) + 1
    assert all(e["live"] is False for e in items[:len(mc.MARKET)])
    assert items[-1]["live"] is True
    assert items[-1]["modality"]["generate"] == ["text"]


def test_market_list_offline_is_static_only():
    items = mc.market_list(live=False)
    assert len(items) == len(mc.MARKET)
    assert all(e["live"] is False for e in items)


def _ms_row(name: str, tasks: tuple[str, ...] = ("text-generation",),
            libraries: tuple[str, ...] = ("mnn",), size: int = 1_000_000_000) -> dict:
    return {
        "Name": name,
        "Libraries": list(libraries),
        "Tasks": [{"Name": t} for t in tasks],
        "StorageSize": size,
        "LastUpdatedTime": 1_790_000_000,
    }


def test_modelscope_rows_includes_ms_only_chat_and_filters_specialists():
    data = [
        _ms_row("Qwen3.5-0.8B-MNN", size=547_649_117),
        _ms_row("Qwen3-VL-2B-Instruct-MNN", tasks=("image-text-to-text",)),
        _ms_row("LFM3-Audio-2B-MNN", tasks=("any-to-any",)),
        _ms_row("MNN-Pocket-0.3B-MNN", libraries=()),       # explicit allowlist
        _ms_row("Qwen3-Embedding-0.6B-MNN"),                # embedding
        _ms_row("Qwen3-Reranker-0.6B-MNN"),                 # reranker
        _ms_row("Qwen3-4B-Instruct-2507-Eagle3-MNN"),       # draft head
        _ms_row("Qwen3.5-2B-Base-MNN"),                     # base checkpoint
        _ms_row("gemma-3-1b-it-qat-q4_0-gguf-MNN"),         # GGUF
        _ms_row("Qwen3.6-27B-MNN"),                          # already curated
    ]
    rows = {r["dest_id"]: r for r in mc._modelscope_rows(data)}
    assert set(rows) == {
        "Qwen3.5-0.8B-MNN", "Qwen3-VL-2B-Instruct-MNN",
        "LFM3-Audio-2B-MNN", "MNN-Pocket-0.3B-MNN",
    }
    assert rows["Qwen3.5-0.8B-MNN"]["repo"] == "taobao-mnn/Qwen3.5-0.8B-MNN"
    assert rows["Qwen3.5-0.8B-MNN"]["size_gb"] == 0.55
    assert rows["Qwen3.5-0.8B-MNN"]["category"] == "vision"
    assert rows["Qwen3-VL-2B-Instruct-MNN"]["category"] == "vision"
    assert rows["Qwen3-VL-2B-Instruct-MNN"]["modality"]["understand"] == ["image"]
    assert rows["LFM3-Audio-2B-MNN"]["category"] == "multimodal"
    assert rows["LFM3-Audio-2B-MNN"]["modality"]["understand"] == ["image", "audio"]


def test_modelscope_endpoints_use_www_host():
    # 裸域名会被 YUNWAF 返回 403；www 才返回 JSON。
    assert mc._MS_ORG_SEARCH.startswith("https://www.modelscope.cn/")
    assert mc._MS_API.startswith("https://www.modelscope.cn/")
    assert mc._MS_RESOLVE.startswith("https://www.modelscope.cn/")


def test_modelscope_rows_rejects_non_mnn_suffix_and_doc_pipeline():
    data = [
        _ms_row("SmolVLM2-256M-Video-Instruct-NPU"),
        _ms_row("SmolDocling-256M-preview-MNN"),
        _ms_row("Qwen3.5-2B-MNN"),
    ]
    rows = {r["dest_id"] for r in mc._modelscope_rows(data)}
    assert rows == {"Qwen3.5-2B-MNN"}


def test_live_market_merges_modelscope_and_hf_without_duplicates(monkeypatch):
    monkeypatch.setattr(mc, "_LIVE_CACHE", {"ts": 0.0, "items": []})
    monkeypatch.setattr(mc, "_fetch_modelscope_org_models", lambda: [
        _ms_row("Qwen3.5-0.8B-MNN"),
        _ms_row("MiniCPM-V-4.7-1B-MNN", tasks=("image-text-to-text",), libraries=("other",)),
        _ms_row("MS-Only-Chat-MNN"),
    ])
    monkeypatch.setattr(mc, "_fetch_hf_org_models", lambda: [
        _row("Qwen3.5-0.8B-MNN"),      # duplicate: ModelScope row wins
        _row("HF-Only-Chat-MNN"),
    ])
    rows = mc.live_market_list()
    repos = [r["repo"] for r in rows]
    assert repos.count("taobao-mnn/Qwen3.5-0.8B-MNN") == 1
    assert "taobao-mnn/MS-Only-Chat-MNN" in repos
    assert "taobao-mnn/HF-Only-Chat-MNN" in repos
    assert "taobao-mnn/MiniCPM-V-4.7-1B-MNN" in repos


def test_live_market_survives_modelscope_failure(monkeypatch):
    monkeypatch.setattr(mc, "_LIVE_CACHE", {"ts": 0.0, "items": []})

    def boom():
        raise RuntimeError("modelscope down")

    monkeypatch.setattr(mc, "_fetch_modelscope_org_models", boom)
    monkeypatch.setattr(mc, "_fetch_hf_org_models", lambda: [_row("HF-Only-Chat-MNN")])
    rows = mc.live_market_list()
    assert [r["repo"] for r in rows] == ["taobao-mnn/HF-Only-Chat-MNN"]


def test_validate_model_dir_accepts_declared_mnn_files(tmp_path):
    from app import mnn_runtime as mr

    d = tmp_path / "model"
    d.mkdir()
    (d / "config.json").write_text(
        '{"llm_model": "llm.mnn", "llm_weight": "llm.mnn.weight"}', encoding="utf-8")
    (d / "llm.mnn").write_bytes(b"x")
    (d / "llm.mnn.weight").write_bytes(b"x")
    assert mr.validate_model_dir(d) == d


def test_validate_model_dir_accepts_legacy_custom_mnn_name(tmp_path):
    from app import mnn_runtime as mr

    d = tmp_path / "baichuan"
    d.mkdir()
    (d / "config.json").write_text(
        '{"llm_model": "baichuan2-7b-int4.mnn"}', encoding="utf-8")
    (d / "baichuan2-7b-int4.mnn").write_bytes(b"x")
    (d / "baichuan2-7b-int4.mnn.weight").write_bytes(b"x")
    assert mr.validate_model_dir(d) == d


def test_validate_model_dir_rejects_missing_declared_file_or_hf_repo(tmp_path):
    import pytest

    from app import mnn_runtime as mr

    missing = tmp_path / "missing"
    missing.mkdir()
    (missing / "config.json").write_text('{"llm_model": "llm.mnn"}', encoding="utf-8")
    with pytest.raises(ValueError, match="文件不存在"):
        mr.validate_model_dir(missing)

    hf = tmp_path / "hf"
    hf.mkdir()
    (hf / "config.json").write_text('{"architectures": ["Qwen3ForCausalLM"]}',
                                    encoding="utf-8")
    (hf / "model.safetensors").write_bytes(b"x")
    with pytest.raises(ValueError, match="缺少 llm_config.json"):
        mr.validate_model_dir(hf)


def test_static_qwen35_entries_are_vision_models():
    rows = {r["id"]: r for r in mc.MARKET}
    for mid in ("qwen3.5-9b-mnn", "qwen3.5-4b-mnn"):
        assert rows[mid]["category"] == "vision"
        assert mc.MODALITY[mid]["multimodal"] is True
        assert mc.MODALITY[mid]["understand"] == ["image"]
