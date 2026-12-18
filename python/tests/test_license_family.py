"""Licence-family grouping for the market facet / filter (2026-12-17)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.search import SearchQuery, compute_facets, license_family, search  # noqa: E402

CATALOG = json.loads((Path(__file__).resolve().parents[2] / "catalog" / "models.json").read_text(encoding="utf-8"))["models"]


def test_family_basics():
    assert license_family("Apache-2.0") == "Apache-2.0"
    assert license_family("apache-2.0") == "Apache-2.0"
    assert license_family("MIT") == license_family("mit") == "MIT"
    assert license_family("CC-BY-NC-SA-4.0") == "CC-BY-NC-SA"
    assert license_family("CC-BY-NC-4.0") == "CC-BY-NC"
    assert license_family("CC-BY-4.0") == "CC-BY"
    assert license_family("AGPL-3.0") == "AGPL-3.0"
    assert license_family("GPL-3.0") == "GPL-3.0"
    assert license_family("腾讯社区许可（地域限制）") == "腾讯社区许可"
    assert license_family("MiniMax H3 Community License") == "MiniMax 社区许可"
    assert license_family("其他（other）") == "其他"
    assert license_family("other") == "其他"
    assert license_family("") == ""


def test_real_catalog_facet_is_grouped_not_one_per_string():
    f = compute_facets(CATALOG)
    values = [x["value"] for x in f["licenses"]]
    # Before grouping the catalog produced ~59 distinct licence strings (the
    # facet only keeps the top 20, most of them one-offs).  Grouping leaves a
    # long tail of named community licences, still far fewer than 59 / and the
    # big families now dominate the top.
    all_values = {license_family(m["license"]) for m in CATALOG if m.get("license")}
    assert len(all_values) < 35, len(all_values)
    assert values[:3] == ["Apache-2.0", "MIT", "其他"] or set(values[:3]) == {"Apache-2.0", "MIT", "其他"}
    assert len(values) == 20 and f["licenses"][0]["count"] >= 100
    assert sum(x["count"] for x in f["licenses"]) <= sum(1 for m in CATALOG if m.get("license"))


def test_filter_matches_whole_family():
    res = search(CATALOG, SearchQuery(license="Apache-2.0", page_size=500))
    ids = {r["id"] for r in res["items"]}
    assert ids and ids <= {m["id"] for m in CATALOG if license_family(m["license"]) == "Apache-2.0"}
    assert len(ids) >= 100  # 90 + 14 + 3 variants collapse into one family


def test_unknown_license_falls_back_to_itself():
    assert license_family("LTX-Open") == "LTX-Open"
    res = search(CATALOG, SearchQuery(license="LTX-Open", page_size=50))
    assert res["items"] and all(license_family(r["license"]) == "LTX-Open" for r in res["items"])
