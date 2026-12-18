"""Hub (online market) licence family consistency tests.

The curated catalog path groups raw licence labels into families
(``app.search.license_family``).  Before this file's fix the hub path did not:
``/api/hub/search`` facets counted 59 raw spellings separately, the HF adapter
ignored ``spec.license`` completely, and ModelScope compared raw strings.  A
user who clicked a licence facet therefore saw unfiltered HF results.
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))

from hub_fake_server import hf_item, ms_item  # noqa: E402

from app.hub import HUB_HF, HUB_MODELSCOPE, SearchSpec  # noqa: E402
from app.hub.base import SourceCursor  # noqa: E402
from app.hub.hf import HuggingFaceAdapter  # noqa: E402
from app.hub.modelscope import ModelScopeAdapter  # noqa: E402
from app.main import _hub_facets  # noqa: E402
from app.search import license_family  # noqa: E402


def test_hub_facets_group_licence_families():
    items = [
        SimpleNamespace(engine=["llama.cpp"], license="apache-2.0", category="llm"),
        SimpleNamespace(engine=["llama.cpp"], license="Apache-2.0", category="llm"),
        SimpleNamespace(engine=["vllm"], license="mit", category="llm"),
        SimpleNamespace(engine=["vllm"], license="MIT", category="llm"),
        SimpleNamespace(engine=[], license="", category="llm"),
    ]
    lic = {x["value"]: x["count"] for x in _hub_facets(items)["licenses"]}
    assert lic == {"Apache-2.0": 2, "MIT": 2}
    # Empty licence must not create a bare "" bucket.
    assert "" not in lic


async def test_hf_adapter_filters_by_licence_family(fake_hub):
    fake_hub.hf_items = [
        hf_item("Qwen", "Qwen2.5-7B-Instruct", tags=["license:mit", "safetensors"]),
        hf_item("Qwen", "Qwen2.5-Apache", tags=["license:apache-2.0", "safetensors"]),
    ]
    adapter = HuggingFaceAdapter(base_url=f"{fake_hub.base_url}/api", mirrors=())
    page = await adapter.search(
        SearchSpec(q="qwen", sources=[HUB_HF], license="MIT", page_size=10),
        SourceCursor(),
    )
    assert [m.repo for m in page.items] == ["Qwen/Qwen2.5-7B-Instruct"]
    # The server-side narrowing request carried the HF licence tag.
    assert any("license%3Amit" in u or "license:mit" in u for u in fake_hub.requests)


async def test_hf_adapter_accepts_raw_and_family_value(fake_hub):
    """A facet value from the UI may still be the raw label; both must match."""
    fake_hub.hf_items = [hf_item("Qwen", "Qwen2.5-7B-Instruct")]
    adapter = HuggingFaceAdapter(base_url=f"{fake_hub.base_url}/api", mirrors=())
    for wanted in ("MIT", "mit"):
        page = await adapter.search(
            SearchSpec(q="qwen", sources=[HUB_HF], license=wanted, page_size=10),
            SourceCursor(),
        )
        assert [m.repo for m in page.items] == ["Qwen/Qwen2.5-7B-Instruct"], wanted


async def test_modelscope_adapter_filters_by_licence_family(fake_hub):
    fake_hub.ms_items = [
        ms_item("Qwen", "Qwen2.5-7B-Instruct", license_="apache-2.0"),
        ms_item("Qwen", "Qwen2.5-MIT", license_="mit"),
    ]
    adapter = ModelScopeAdapter(base_url=f"{fake_hub.base_url}/api/v1/models")
    page = await adapter.search(
        SearchSpec(q="qwen", sources=[HUB_MODELSCOPE], license="Apache-2.0", page_size=10),
        SourceCursor(),
    )
    assert [m.repo for m in page.items] == ["Qwen/Qwen2.5-7B-Instruct"]
    # Lowercase/raw spelling of the same family matches too.
    page2 = await adapter.search(
        SearchSpec(q="qwen", sources=[HUB_MODELSCOPE], license="apache-2.0", page_size=10),
        SourceCursor(),
    )
    assert [m.repo for m in page2.items] == ["Qwen/Qwen2.5-7B-Instruct"]


def test_license_family_is_idempotent():
    for raw in ("MIT", "mit", "apache-2.0", "Apache-2.0", "other", "其他（other）"):
        fam = license_family(raw)
        assert license_family(fam) == fam
