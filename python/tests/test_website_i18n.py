"""Website i18n contract: paired zh/en pages, hreflang, working local links.

Guards the static site the same way the renderer i18n completeness test guards
the app dictionaries.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[2] / "website"

PAIRS = {
    "index.html": "en/index.html",
    "downloads/index.html": "en/downloads/index.html",
    "docs/index.html": "en/docs/index.html",
    "showcase/index.html": "en/showcase/index.html",
}


class _Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.lang = ""
        self.hreflangs: dict[str, str] = {}
        self.links: list[str] = []
        self._in_script = False
        self._in_style = False

    def handle_starttag(self, tag, attrs):
        d = dict(attrs)
        if tag == "html":
            self.lang = d.get("lang", "")
        elif tag == "link" and d.get("rel") == "alternate" and d.get("hreflang"):
            self.hreflangs[d["hreflang"]] = d.get("href", "")
        elif tag in ("a", "link") and d.get("href"):
            self.links.append(d["href"])
        if tag == "script":
            self._in_script = True
        elif tag == "style":
            self._in_style = True

    def handle_endtag(self, tag):
        if tag == "script":
            self._in_script = False
        elif tag == "style":
            self._in_style = False


def _parse(path: Path) -> _Page:
    p = _Page()
    p.feed(path.read_text(encoding="utf-8"))
    return p


def _resolve(page: Path, href: str) -> Path | None:
    parsed = urlparse(href)
    if parsed.scheme or parsed.netloc or href.startswith(("#", "mailto:", "javascript:")):
        return None
    raw = href.split("#", 1)[0].split("?", 1)[0]
    if not raw:
        return None
    target = ROOT / raw.lstrip("/") if raw.startswith("/") else page.parent / raw
    if raw.endswith("/"):
        target = target / "index.html"
    return target.resolve()


def test_every_page_is_paired_and_declares_alternates():
    for zh_rel, en_rel in PAIRS.items():
        zh, en = ROOT / zh_rel, ROOT / en_rel
        assert zh.exists(), zh
        assert en.exists(), en
        zh_page, en_page = _parse(zh), _parse(en)
        assert zh_page.lang == "zh-CN"
        assert en_page.lang == "en"
        for page in (zh_page, en_page):
            assert set(page.hreflangs) == {"zh-CN", "en", "x-default"}, page.hreflangs
        assert zh_page.hreflangs["zh-CN"].endswith("/" + zh_rel.split("index")[0])
        assert zh_page.hreflangs["en"].endswith("/" + en_rel.split("index")[0])


def test_internal_links_resolve():
    missing: list[str] = []
    for path in ROOT.rglob("*.html"):
        for href in _parse(path).links:
            target = _resolve(path, href)
            if target is not None and not target.exists():
                missing.append(f"{path.relative_to(ROOT)} -> {href}")
    assert missing == []


def test_english_pages_have_no_chinese_copy():
    allowed = re.compile(r'class="lang-switch"')
    bad: list[str] = []
    for path in (ROOT / "en").rglob("*.html"):
        for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r"[\u4e00-\u9fff]", line) and not allowed.search(line):
                bad.append(f"{path.relative_to(ROOT)}:{i}: {line.strip()[:80]}")
    assert bad == []


def test_sitemap_is_valid_and_lists_both_languages():
    tree = ET.parse(ROOT / "sitemap.xml")
    ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    locs = [el.text for el in tree.findall(".//sm:loc", ns)]
    assert "https://kevrai.dpdns.org/en/" in locs
    assert "https://kevrai.dpdns.org/" in locs
    assert len(locs) == len(set(locs)) == 8


def test_language_switch_points_to_the_counterpart_page():
    pattern = re.compile(r'<a class="lang-switch" href="([^"]+)"')
    for zh_rel, en_rel in PAIRS.items():
        zh, en = ROOT / zh_rel, ROOT / en_rel
        zh_href = pattern.search(zh.read_text(encoding="utf-8"))
        en_href = pattern.search(en.read_text(encoding="utf-8"))
        assert zh_href and en_href, (zh_rel, en_rel)
        assert _resolve(zh, zh_href.group(1)) == en.resolve(), zh_rel
        assert _resolve(en, en_href.group(1)) == zh.resolve(), en_rel
