"""GitHub 镜像候选：下载、release 页面、git clone。"""
from app.engines import (
    GITHUB_ACCEL_PREFIXES,
    GITHUB_GIT_PREFIXES,
    expand_engine_candidates,
    expand_git_candidates,
)


def test_release_asset_candidates_include_known_proxies():
    url = "https://github.com/ggml-org/llama.cpp/releases/download/b1/x.tar.gz"
    cands = expand_engine_candidates(url)
    assert cands[0] == url
    for prefix in ("https://ghfast.top/", "https://gh-proxy.com/",
                   "https://ghproxy.net/"):
        assert prefix + url in cands
    # 不重复
    assert len(cands) == len(set(cands))


def test_git_candidates_use_smart_http_proxy_only():
    url = "https://github.com/Comfy-Org/ComfyUI.git"
    cands = expand_git_candidates(url)
    assert cands[0] == url
    assert "https://gh-proxy.com/" + url in cands
    # 只把支持 git-upload-pack 的前缀放进 git 候选
    assert all(any(c.startswith(p) for p in GITHUB_GIT_PREFIXES)
               for c in cands[1:])


def test_non_github_urls_are_untouched():
    url = "https://example.com/a.zip"
    assert expand_engine_candidates(url) == [url]
    assert expand_git_candidates(url) == [url]


def test_prefix_tables_are_non_empty_and_unique():
    assert GITHUB_ACCEL_PREFIXES and len(set(GITHUB_ACCEL_PREFIXES)) == len(GITHUB_ACCEL_PREFIXES)
    assert GITHUB_GIT_PREFIXES and len(set(GITHUB_GIT_PREFIXES)) == len(GITHUB_GIT_PREFIXES)


def test_mirror_hosts_are_allowlisted():
    from app.catalog import DEFAULT_ENGINE_HOSTS

    for host in ("ghfast.top", "gh-proxy.com", "ghproxy.net"):
        assert host in DEFAULT_ENGINE_HOSTS
