"""引擎资产下载：镜像按实测速度 + 延迟排序，而不是固定顺序。"""
from app import engines


def _fake_probe(table):
    def probe(url, **kwargs):
        ok, speed, ttfb = table[url]
        return engines._Probe(url, ok, speed_bps=speed, ttfb_ms=ttfb,
                              error="" if ok else "boom")
    return probe


def test_fast_mirror_overtakes_slow_origin(monkeypatch):
    origin = "https://github.com/x/y/releases/download/v1/a.tar.gz"
    mirror = "https://gh-proxy.com/" + origin
    # 源站能成功，但只有 60 KB/s；镜像 4 MB/s。旧逻辑会一直用源站。
    table = {origin: (True, 60 * 1024, 120.0),
             mirror: (True, 4 * 1024 * 1024, 300.0)}
    monkeypatch.setattr(engines, "_probe_candidate", _fake_probe(table))
    assert engines.rank_download_candidates([origin, mirror]) == [mirror, origin]


def test_latency_breaks_tie(monkeypatch):
    a = "https://github.com/a"
    b = "https://gh-proxy.com/https://github.com/a"
    table = {a: (True, 2 * 1024 * 1024, 900.0),
             b: (True, 2 * 1024 * 1024, 80.0)}
    monkeypatch.setattr(engines, "_probe_candidate", _fake_probe(table))
    assert engines.rank_download_candidates([a, b]) == [b, a]


def test_unprobeable_candidates_stay_as_fallback(monkeypatch):
    a, b, c = "https://github.com/a", "https://m1/a", "https://m2/a"
    table = {a: (False, 0, 0), b: (True, 1024 * 1024, 100.0),
             c: (False, 0, 0)}
    monkeypatch.setattr(engines, "_probe_candidate", _fake_probe(table))
    out = engines.rank_download_candidates([a, b, c])
    assert out[0] == b
    assert set(out[1:]) == {a, c}


def test_probe_can_be_disabled(monkeypatch):
    monkeypatch.setenv("KEVRAI_ENGINE_SPEED_PROBE", "0")
    calls = []
    monkeypatch.setattr(engines, "_probe_candidate",
                        lambda url, **kw: calls.append(url))
    urls = ["https://github.com/a", "https://m/a"]
    assert engines.rank_download_candidates(urls) == urls
    assert calls == []


def test_single_candidate_is_not_probed(monkeypatch):
    calls = []
    monkeypatch.setattr(engines, "_probe_candidate",
                        lambda url, **kw: calls.append(url))
    assert engines.rank_download_candidates(["https://x/a"]) == ["https://x/a"]
    assert calls == []
