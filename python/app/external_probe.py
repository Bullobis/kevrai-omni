"""发现本机已在跑的外部推理服务（vLLM / SGLang / Ollama / ComfyUI / …）。

引擎市场里 external 这一类引擎（`availability.EXTERNAL_ENGINES`）的正确
用法是"用户自己起服务，应用连过去"。但界面上只给了一个要手填地址的输入框，
用户并不知道自己机器上到底有没有、在哪个端口——于是这些引擎看起来像
"摆了样子"。这里按各服务**官方默认端口**做一次短超时探测，把"已经在跑"
的服务直接列出来，一键填进外部运行时。

只探测有公开默认端口的服务（见 `DEFAULT_ENDPOINTS`），不做端口扫描：
未登记的端口一律不猜，宁可说"没检测到"，也不编一个看起来合理的地址。
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx

# sglang-omni 没有在所有分支上都一致的默认端口，宁可不登记（见模块说明）。
#: engine id → 官方默认监听地址。port/path/kind 三项都来自各项目自带的默认值，
#: 不包含推测：vLLM 8000、SGLang 30000、Ollama 11434、ComfyUI 8188、
#: mlx_lm.server 8080、Fish Speech api_server 8080、GPT-SoVITS api 9880、
#: CosyVoice fastapi 50000。
DEFAULT_ENDPOINTS: dict[str, list[dict[str, Any]]] = {
    "vllm": [{"port": 8000, "path": "/v1/models", "kind": "openai"}],
    "sglang": [{"port": 30000, "path": "/v1/models", "kind": "openai"}],
    "ollama": [{"port": 11434, "path": "/api/tags", "kind": "ollama"}],
    "comfyui": [{"port": 8188, "path": "/system_stats", "kind": "comfyui"}],
    "comfyui-fl-minimaxmusic3": [{"port": 8188, "path": "/system_stats", "kind": "comfyui"}],
    "mlx": [{"port": 8080, "path": "/v1/models", "kind": "openai"}],
    "fish-speech": [{"port": 8080, "path": "/v1/health", "kind": "http"}],
    "gpt-sovits": [{"port": 9880, "path": "/docs", "kind": "http"}],
    "cosyvoice": [{"port": 50000, "path": "/docs", "kind": "http"}],
}

#: 探测结果缓存。界面刷新列表很频繁，连续打 8 个端口会拖慢首屏。
_CACHE_TTL_SECONDS = 20.0
_cache: dict[str, Any] = {"at": 0.0, "value": None}


def _models_from(kind: str, data: Any) -> list[str]:
    out: list[str] = []
    if kind == "openai":
        items = data.get("data") if isinstance(data, dict) else data
        for m in items or []:
            if isinstance(m, dict):
                mid = m.get("id") or m.get("name")
                if mid:
                    out.append(str(mid))
    elif kind == "ollama":
        for m in (data.get("models") or []) if isinstance(data, dict) else []:
            if isinstance(m, dict):
                name = m.get("name") or m.get("model")
                if name:
                    out.append(str(name))
    return out


def _probe(engine_id: str, ep: dict[str, Any], timeout: float) -> dict[str, Any] | None:
    base = f"http://127.0.0.1:{ep['port']}"
    try:
        with httpx.Client(timeout=httpx.Timeout(timeout, connect=timeout)) as c:
            r = c.get(base + str(ep["path"]))
    except Exception:  # noqa: BLE001 - 连不上就是"没在跑"
        return None
    if r.status_code >= 400:
        return None
    models: list[str] = []
    if ep["kind"] in {"openai", "ollama"}:
        try:
            models = _models_from(str(ep["kind"]), r.json())
        except ValueError:
            models = []
    return {
        "engine": engine_id,
        "url": base,
        "kind": ep["kind"],
        "port": ep["port"],
        "models": models,
    }


def scan(timeout: float = 0.8, force: bool = False) -> dict[str, Any]:
    """探测所有登记过的默认地址，返回在线的服务列表。"""
    now = time.time()
    cached = _cache.get("value")
    if (not force and cached is not None
            and now - float(_cache.get("at") or 0) < _CACHE_TTL_SECONDS):
        return {**cached, "cached": True}

    jobs: list[tuple[str, dict[str, Any]]] = []
    for engine_id, eps in DEFAULT_ENDPOINTS.items():
        for ep in eps:
            jobs.append((engine_id, ep))

    found: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(_probe, eid, ep, timeout) for eid, ep in jobs]
        for fut in futures:
            try:
                res = fut.result()
            except Exception:  # noqa: BLE001
                res = None
            if res:
                found.append(res)
    found.sort(key=lambda x: (x["engine"], x["port"]))
    value = {"ok": True, "found": found, "probed": len(jobs),
             "endpoints": {k: v for k, v in DEFAULT_ENDPOINTS.items()}}
    _cache["at"] = now
    _cache["value"] = value
    return {**value, "cached": False}


def peek() -> dict[str, dict[str, Any]]:
    """只读缓存：把上一次扫描的结果按 engine id 归并，不触发网络探测。

    引擎列表接口每刷新一次都去探 10 个端口会让首屏变慢，所以列表只用
    用户主动扫描过的结果；没扫描过就是空字典。
    """
    value = _cache.get("value") or {}
    out: dict[str, dict[str, Any]] = {}
    for hit in value.get("found") or []:
        out.setdefault(str(hit["engine"]), hit)
    return out
