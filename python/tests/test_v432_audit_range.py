"""Regression for the catalog liveness auditor's byte-range handling.

Some servers (notably the aliyun pypi simple index, and some mirrors that do
not support range requests on every object) answer a ``Range`` request with
HTTP 416 even though the resource is fully available. The auditor must not
flag those as suspicious:

* page/index URLs must not carry a Range header at all;
* file URLs that get a 416 must be retried once with a range-free GET.

The probes are exercised deterministically with ``httpx.MockTransport`` so no
real network is used.
"""
from __future__ import annotations

import sys
from pathlib import Path

import httpx
import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import audit_catalog_liveness as audit  # noqa: E402


def _transport() -> httpx.MockTransport:
    """416 for any ranged request, 200 otherwise."""

    def handler(request: httpx.Request) -> httpx.Response:
        ctype = ("application/octet-stream"
                 if request.url.path.endswith(".bin") else "text/html")
        if request.headers.get("range"):
            return httpx.Response(416, headers={"content-type": ctype})
        return httpx.Response(200, headers={"content-type": ctype})

    return httpx.MockTransport(handler)


async def _probe(url: str):
    async with httpx.AsyncClient(transport=_transport()) as client:
        return await audit.probe(client, url, 10.0)


@pytest.mark.asyncio
async def test_page_index_does_not_send_range_and_is_ok():
    # A pypi-style simple index page (kind == "page").
    r = await _probe("https://mirrors.aliyun.com/pypi/simple/mnn/")
    assert r.verdict == "OK"
    assert r.status == 200


@pytest.mark.asyncio
async def test_file_url_recovers_from_416_with_plain_get():
    # A file-looking URL whose server only rejects the byte-range.
    r = await _probe("https://hf-mirror.com/models/model.bin")
    assert r.verdict == "OK"
    assert r.status == 200


@pytest.mark.asyncio
async def test_genuinely_dead_file_still_flagged():
    """A real 404 must not be masked by the range retry."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        r = await audit.probe(client, "https://example.com/missing.bin", 10.0)
    assert r.verdict == "DEAD"

@pytest.mark.asyncio
@pytest.mark.parametrize("url", [
    "https://nvlabs.github.io/Sana/Open-H3-Regenerate-2K/",
    "https://sand.ai/blog/magi-2/",
    "https://www.minimaxi.com/news/minimax-h3-open-source",
])
async def test_official_project_pages_are_not_flagged_as_unknown_hosts(url: str):
    """Official lab/project pages are documentation sources, not mirrors.

    They used to be reported as SUSPICIOUS solely because their host was not
    in the old hand-maintained allowlist. A healthy 200 page must stay OK.
    """
    r = await _probe(url)
    assert r.verdict == "OK"
    assert r.status == 200
    assert "unknown host" not in (r.detail or "")

@pytest.mark.asyncio
async def test_unlisted_but_healthy_page_is_not_suspicious():
    """An unlisted host is a review note, not a failed liveness check."""
    r = await _probe("https://docs.example.org/guide/")
    assert r.verdict == "OK"
    assert r.status == 200
    assert "unlisted host" in (r.detail or "")



@pytest.mark.asyncio
async def test_http_429_is_rate_limited_not_suspicious():
    """A host throttling us (429) is not evidence of a bad URL."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        r = await audit.probe(client, "https://hf-mirror.com/some/model/", 10.0)
    assert r.status == 429
    assert r.verdict == "RATE_LIMITED"
    assert "rate limit" in (r.detail or "").lower()


@pytest.mark.asyncio
async def test_http_429_recovers_after_backoff():
    """A single 429 followed by 200 must be reported as healthy, not flagged."""
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429)
        return httpx.Response(200, headers={"content-type": "text/html"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        r = await audit.probe(client, "https://huggingface.co/some/model", 10.0)
    assert r.status == 200
    assert r.verdict in ("OK", "REDIRECT_OK")
    assert calls["n"] >= 2
