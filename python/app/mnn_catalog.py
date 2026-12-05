"""MNN official pre-converted model marketplace.

The MNN team publishes pre-converted (int4-quantized, ready-to-run) MNN models
on HuggingFace (`taobao-mnn` org) and ModelScope (`MNN` org). This module
ships a curated list (verified 2026-08) plus live file enumeration with
mirror fallback so the downloader always has a reachable source.
"""
from __future__ import annotations

import logging
from typing import Any

from . import USER_AGENT

log = logging.getLogger("kevrai.mnn.catalog")

# Mirror prefixes tried in order for both API listing and file downloads.
# More sources = better reachability from CN networks (user preference).
# NOTE: ``hf-cdn.sufy.com`` is a typosquat/phishing clone and is hard-blocked
# by SECURITY.md / ``DEFAULT_BLOCKED_MIRRORS`` — it must never appear here, even
# as a last-resort fallback.
# NOTE: ``hf-mirror.us`` / ``hf-cn-mirror.com`` were removed: both fail DNS
# (verified 2026-10) and only added connection-timeout delays before falling
# through. They remain registered as *disabled* presets in sources_registry for
# recognition/migration, but must not be actively tried here.
_MIRRORS = (
    "https://hf-mirror.com",
    "https://huggingface.co",
)

# ModelScope hosts the same pre-converted models under the `MNN` org —
# fast, stable, and Range-friendly inside CN. Preferred for downloads.
_MS_API = "https://www.modelscope.cn/api/v1/models"
_MS_RESOLVE = "https://www.modelscope.cn/models"
_MS_ORG = "MNN"
# ModelScope 的组织模型列表不是 REST 资源，而是搜索端点上的组织条件查询。
# 前端「组织 → 模型」页在未登录时走同一个请求（PUT + Criterion.organizations）。
# 必须使用 www 前缀：裸域名的同一端点会被 YUNWAF 判为 unclassified client
# 并返回 403，而 www 域名正常返回 JSON。
_MS_ORG_SEARCH = "https://www.modelscope.cn/api/v1/dolphin/models"
_SKIP_SUFFIXES = (".md", ".gitattributes", ".png", ".jpg")

# ModelScope 上部分 MNN 仓库没有打 ``mnn`` library 标签，但已逐个核对
# config.json / llm.mnn，属于可加载的 MNN LLM 仓库。只对这类例外做显式白名单，
# 避免为了 6 个仓库把 180+ 个已验证名字硬编码进代码。
# HuggingFace 的模型列表不返回文件大小；这三个仓库是 HF-only，实测
# 下载体积后写入提示，避免「≤1GB」筛选取不到 0.72GB 的 S 版。
_HF_KNOWN_SIZE_GB = {
    "MobileMoE-L-SFT-MNN": 3.0,
    "MobileMoE-M-SFT-MNN": 1.59,
    "MobileMoE-S-SFT-MNN": 0.72,
}

_MS_UNTAGGED_VERIFIED = frozenset({
    "MiniCPM-V-4.7-1B-MNN",
    "MiniCPM-V-4.7-35B-A3B-MNN",
    "MNN-Pocket-0.3B-MNN",
    "MobileMoE-L-SFT-MNN",
    "MobileMoE-M-SFT-MNN",
    "MobileMoE-S-SFT-MNN",
})

# 这些仓库虽然可能带 llm.mnn，但运行时用途不是聊天：embedding/reranker/guard、
# 投机解码草稿头（Eagle）、基座续写、GGUF、语音/图像专用管线等。
_MS_NON_CHAT_MARKERS = (
    "-base-mnn", "gguf", "stable-diffusion", "bge-", "gte-", "embedding",
    "reranker", "eagle", "guard", "qnn_", "sana", "supertonic", "piper",
    "bert-vits2", "sherpa", "taoavatar", "unitalker", "397b-a17b",
    # 文档/版面理解且只有预发布目录，公开下载 404；不是通用对话模型。
    "smoldocling", "docling",
)


def _ms_name(repo: str) -> str:
    """taobao-mnn/Qwen3.6-27B-MNN → MNN/Qwen3.6-27B-MNN"""
    return f"{_MS_ORG}/{repo.split('/', 1)[1]}" if "/" in repo else f"{_MS_ORG}/{repo}"

# ---------------------------------------------------------------------------
# Curated marketplace (taobao-mnn org, verified via HF API 2026-08-25)
# ---------------------------------------------------------------------------

MARKET: list[dict[str, Any]] = [
    {
        "id": "qwen3.6-27b-mnn",
        "repo": "taobao-mnn/Qwen3.6-27B-MNN",
        "name": "Qwen3.6 27B (MNN int4)",
        "size_gb": 18.9,
        "quant": "int4",
        "category": "llm",
        "trending": True,
        "description": "Qwen3.6 27B 官方 MNN 预转换：int4 量化约 19GB，MNN CPU 后端速度显著优于 llama.cpp 同级。",
        "hardware": {"vram_gb": 4, "min_vram_gb": 0, "ram_gb": 20, "disk_gb": 19,
                     "notes": "MNN CPU 4 线程即可运行；建议 20GB 内存"},
    },
    {
        "id": "qwen3.6-35b-a3b-mnn",
        "repo": "taobao-mnn/Qwen3.6-35B-A3B-MNN",
        "name": "Qwen3.6 35B A3B (MNN int4)",
        "size_gb": 20.5,
        "quant": "int4",
        "category": "llm",
        "trending": True,
        "description": "35B MoE / 3B 激活官方 MNN 版：激活参数少，端侧吞吐极高。",
        "hardware": {"vram_gb": 4, "min_vram_gb": 0, "ram_gb": 24, "disk_gb": 21,
                     "notes": "MoE 激活 3B，但权重仍需约 21GB 磁盘/内存"},
    },
    {
        "id": "qwen3.5-9b-mnn",
        "repo": "taobao-mnn/Qwen3.5-9B-MNN",
        "name": "Qwen3.5 9B (MNN int4)",
        "size_gb": 7.3,
        "quant": "int4",
        "category": "vision",
        "description": "Qwen3.5 9B 官方 MNN 预转换：小钢炮能力接近上代 27B，自带 visual.mnn 可看图。",
        "hardware": {"vram_gb": 3, "min_vram_gb": 0, "ram_gb": 10, "disk_gb": 8,
                     "notes": "建议 10GB 内存"},
    },
    {
        "id": "qwen3.5-4b-mnn",
        "repo": "taobao-mnn/Qwen3.5-4B-MNN",
        "name": "Qwen3.5 4B (MNN int4)",
        "size_gb": 2.9,
        "quant": "int4",
        "category": "vision",
        "description": "Qwen3.5 4B 官方 MNN 预转换：轻薄本/迷你主机友好，自带 visual.mnn 可看图。",
        "hardware": {"vram_gb": 2, "min_vram_gb": 0, "ram_gb": 6, "disk_gb": 3,
                     "notes": "4GB 内存可跑"},
    },
    {
        "id": "gemma-4-e4b-mnn",
        "repo": "taobao-mnn/gemma-4-E4B-it-MNN",
        "name": "Gemma 4 E4B (MNN int4)",
        "size_gb": 5.5,
        "quant": "int4",
        "category": "llm",
        "trending": True,
        "description": "Google Gemma 4 高效架构 E4B（2026-04 发布）官方 MNN 预转换。",
        "hardware": {"vram_gb": 2, "min_vram_gb": 0, "ram_gb": 8, "disk_gb": 6,
                     "notes": "E 系列主打低功耗设备；建议 8GB 内存"},
    },
    {
        "id": "gemma-4-26b-a4b-mnn",
        "repo": "taobao-mnn/gemma-4-26B-A4B-it-MNN",
        "name": "Gemma 4 26B A4B (MNN int4)",
        "size_gb": 14.9,
        "quant": "int4",
        "category": "llm",
        "description": "Gemma 4 MoE：26B 总参 / 4B 激活，质量与速度兼得。",
        "hardware": {"vram_gb": 4, "min_vram_gb": 0, "ram_gb": 20, "disk_gb": 15,
                     "notes": "MoE 激活 4B：建议 20GB 内存"},
    },
    {
        "id": "gemma-4-31b-mnn",
        "repo": "taobao-mnn/gemma-4-31B-it-MNN",
        "name": "Gemma 4 31B (MNN int4)",
        "size_gb": 19.9,
        "quant": "int4",
        "category": "llm",
        "description": "Gemma 4 旗舰 dense 31B 官方 MNN 预转换。",
        "hardware": {"vram_gb": 4, "min_vram_gb": 0, "ram_gb": 24, "disk_gb": 20,
                     "notes": "建议 24GB 内存"},
    },
    {
        "id": "lfm2.5-8b-a1b-mnn",
        "repo": "taobao-mnn/LFM2.5-8B-A1B-MNN",
        "name": "LFM2.5 8B A1B (MNN)",
        "size_gb": 4.8,
        "quant": "int4",
        "category": "llm",
        "trending": True,
        "description": "Liquid AI 混合卷积架构（2026-06 官方 MNN 版）：1B 激活，decode 速度同级最快。",
        "hardware": {"vram_gb": 2, "min_vram_gb": 0, "ram_gb": 8, "disk_gb": 5,
                     "notes": "速度怪兽；建议 8GB 内存"},
    },
    {
        "id": "lfm2.5-230m-mnn",
        "repo": "taobao-mnn/LFM2.5-230M-MNN",
        "name": "LFM2.5 230M (MNN)",
        "size_gb": 0.13,
        "quant": "int4",
        "category": "llm",
        "description": "230M 超微模型：树莓派/老手机可跑，秒级加载。",
        "hardware": {"vram_gb": 1, "min_vram_gb": 0, "ram_gb": 1, "disk_gb": 1,
                     "notes": "任意设备可跑"},
    },
    {
        "id": "minicpm5-1b-mnn",
        "repo": "taobao-mnn/MiniCPM5-1B-MNN",
        "name": "MiniCPM5 1B (MNN)",
        "size_gb": 0.63,
        "quant": "int4",
        "category": "llm",
        "description": "面壁 MiniCPM5（2026-05）：1B 端侧旗舰，中文能力强。",
        "hardware": {"vram_gb": 1, "min_vram_gb": 0, "ram_gb": 3, "disk_gb": 1,
                     "notes": "2GB 内存可跑"},
    },
    {
        "id": "qwen2.5-coder-7b-mnn",
        "repo": "taobao-mnn/Qwen2.5-Coder-7B-Instruct-MNN",
        "name": "Qwen2.5 Coder 7B (MNN)",
        "size_gb": 5.5,
        "quant": "int4",
        "category": "llm",
        "description": "代码补全专用：离线 IDE 代码助手，MNN 版低延迟。",
        "hardware": {"vram_gb": 2, "min_vram_gb": 0, "ram_gb": 8, "disk_gb": 5,
                     "notes": "离线 FIM 补全"},
    },
    {
        "id": "deepseek-r1-1.5b-mnn",
        "repo": "taobao-mnn/DeepSeek-R1-1.5B-Qwen-MNN",
        "name": "DeepSeek R1 1.5B (MNN)",
        "size_gb": 1.0,
        "quant": "int4",
        "category": "llm",
        "description": "R1 蒸馏 1.5B：端侧推理链（CoT）体验模型。",
        "hardware": {"vram_gb": 1, "min_vram_gb": 0, "ram_gb": 3, "disk_gb": 2,
                     "notes": "带思考链输出"},
    },
    {
        "id": "glm-ocr-mnn",
        "repo": "taobao-mnn/GLM-OCR-MNN",
        "name": "GLM-OCR (MNN)",
        "size_gb": 1.0,
        "quant": "int4",
        "category": "vision",
        "description": "智谱 OCR 专用模型：端侧图片文字识别。",
        "hardware": {"vram_gb": 1, "min_vram_gb": 0, "ram_gb": 4, "disk_gb": 2,
                     "notes": "离线 OCR"},
    },
]


# 模型能力标注（对话/视觉模型）——供 OpenClaw 阅读技能与前端能力展示使用
MODALITY: dict[str, dict] = {
    'qwen3.6-27b-mnn': {'multimodal': False, 'understand': [], 'generate': ['text'], 'notes': '端侧文本模型'},
    'qwen3.6-35b-a3b-mnn': {'multimodal': False, 'understand': [], 'generate': ['text'], 'notes': '端侧文本模型'},
    'qwen3.5-9b-mnn': {'multimodal': True, 'understand': ['image'], 'generate': ['text'], 'notes': '端侧视觉模型'},
    'qwen3.5-4b-mnn': {'multimodal': True, 'understand': ['image'], 'generate': ['text'], 'notes': '端侧视觉模型'},
    'gemma-4-e4b-mnn': {'multimodal': False, 'understand': [], 'generate': ['text'], 'notes': '端侧文本模型'},
    'gemma-4-26b-a4b-mnn': {'multimodal': False, 'understand': [], 'generate': ['text'], 'notes': '端侧文本模型'},
    'gemma-4-31b-mnn': {'multimodal': False, 'understand': [], 'generate': ['text'], 'notes': '端侧文本模型'},
    'lfm2.5-8b-a1b-mnn': {'multimodal': False, 'understand': [], 'generate': ['text'], 'notes': '端侧文本模型'},
    'lfm2.5-230m-mnn': {'multimodal': False, 'understand': [], 'generate': ['text'], 'notes': '超微端侧文本模型'},
    'minicpm5-1b-mnn': {'multimodal': False, 'understand': [], 'generate': ['text'], 'notes': '端侧文本模型；MiniCPM-V 系视觉版需另行引入'},
    'qwen2.5-coder-7b-mnn': {'multimodal': False, 'understand': [], 'generate': ['text'], 'notes': '代码补全专用文本模型'},
    'deepseek-r1-1.5b-mnn': {'multimodal': False, 'understand': [], 'generate': ['text'], 'notes': '端侧推理文本模型'},
    'glm-ocr-mnn': {'multimodal': True, 'understand': ['image'], 'generate': ['text'], 'notes': 'OCR 专用：端侧图片文字识别'},
}


# Live org catalog cache. The curated MARKET above is a hand-picked subset;
# taobao-mnn publishes 200+ pre-converted repos. Users repeatedly reported the
# MNN market as "extremely sparse" (15 rows vs 259 in the main market), so the
# page also exposes the live org catalog, with the curated entries taking
# precedence when a repo appears in both.
_LIVE_CACHE: dict[str, Any] = {"ts": 0.0, "items": []}
_LIVE_TTL_S = 600.0


def _live_item(repo: str, pipeline: str | None, created: str | None,
               size_gb: float = 0.0, category: str | None = None,
               modalities: list[str] | None = None) -> dict[str, Any]:
    short = repo.split("/", 1)[-1]
    display = short[:-4] if short.endswith("-MNN") else short
    display = display.replace("_", " ").replace("-", " ").strip()
    dest_id = short
    category = category or ("vision" if pipeline == "image-text-to-text" else "llm")
    modalities = modalities or (["image"] if category in ("vision", "multimodal") else [])
    return {
        "id": f"live-{short.lower().replace('/', '-')}",
        "dest_id": dest_id,
        "repo": repo,
        "name": display,
        "size_gb": round(float(size_gb or 0), 2),
        "quant": "MNN",
        "category": category,
        "description": "MNN 官方预转换仓库（在线目录，大小与内存需求在下载前枚举）",
        "hardware": {},
        "live": True,
        "created_at": created or "",
        "modality": {
            "multimodal": category != "llm",
            "understand": modalities,
            "generate": ["text"],
            "notes": "MNN 官方预转换仓库",
        },
    }


def _live_rows(data: Any) -> list[dict[str, Any]]:
    """Filter the org API response down to loadable MNN chat repos."""
    curated_repos = {str(e.get("repo") or "") for e in MARKET}
    out: list[dict[str, Any]] = []
    for m in (data if isinstance(data, list) else []):
        repo = str(m.get("id") or "")
        if not repo.startswith("taobao-mnn/") or repo in curated_repos:
            continue
        short = repo.split("/", 1)[-1].lower()
        if not (short.endswith("-mnn") or "-mnn-" in short):
            continue
        if any(x in short for x in _MS_NON_CHAT_MARKERS):
            continue
        pipeline = m.get("pipeline_tag")
        if pipeline not in ("text-generation", "image-text-to-text", "any-to-any"):
            continue
        # Qwen3.5 ships visual.mnn for every size even though ModelScope/HF
        # reports the repo as text-generation; classify it as vision so the
        # market filter matches what the downloaded files can actually do.
        if short.startswith("qwen3.5-") or pipeline == "image-text-to-text":
            category, mods = "vision", ["image"]
        elif pipeline == "any-to-any":
            category, mods = "multimodal", ["image", "audio"]
        else:
            category, mods = "llm", []
        out.append(_live_item(
            repo, pipeline, m.get("createdAt"), category=category, modalities=mods,
            size_gb=_HF_KNOWN_SIZE_GB.get(repo.split("/", 1)[-1], 0.0),
        ))
    return out


def _modelscope_rows(models: Any) -> list[dict[str, Any]]:
    """Filter the ModelScope ``MNN`` org listing to loadable chat repos.

    ModelScope 的公开列表只给元数据，不能像 HF 那样读 ``pipeline_tag``。这里用
    ``Libraries`` 中的 ``mnn`` 标记 + 任务 + 名称排除法；每一条都是 MNN 预转换包，
    ``config.json`` 的 ``llm_model`` 指向仓库内真实存在的 ``.mnn`` 文件。
    少数没打 ``mnn`` 标签但已人工核对的仓库走显式白名单。
    """
    curated = {str(e.get("repo") or "").split("/", 1)[-1].lower() for e in MARKET}
    out: list[dict[str, Any]] = []
    for m in (models if isinstance(models, list) else []):
        short = str(m.get("Name") or "").strip()
        if not short or short.lower() in curated:
            continue
        low = short.lower()
        # ModelScope 的组织列表里混有 ``-NPU`` / 未发布占位仓库。只接受
        # MNN 预转换命名，避免把 NPU/ONNX/GGUF 包装成 MNN 模型。
        if not (low.endswith("-mnn") or "-mnn-" in low):
            continue
        libraries = {str(x).lower() for x in (m.get("Libraries") or [])}
        if "mnn" not in libraries and short not in _MS_UNTAGGED_VERIFIED:
            continue
        tasks = {str(t.get("Name") or "") for t in (m.get("Tasks") or [])
                 if isinstance(t, dict)}
        if not tasks and short in _MS_UNTAGGED_VERIFIED:
            tasks = {"text-generation"}
        if not tasks & {"text-generation", "image-text-to-text", "any-to-any"}:
            continue
        if any(marker in low for marker in _MS_NON_CHAT_MARKERS):
            continue
        if low.startswith("qwen3.5-") or "image-text-to-text" in tasks or any(
                x in low for x in ("-vl-", "vision", "-vlm-", "internvl", "deepseek-vl",
                                    "smolvlm", "fastvlm", "minicpm-v", "gui-owl", "glm-ocr")):
            category, mods = "vision", ["image"]
        elif "any-to-any" in tasks or "audio" in low or "omni" in low:
            category, mods = "multimodal", ["image", "audio"]
        else:
            category, mods = "llm", []
        size_gb = float(m.get("StorageSize") or 0) / 1_000_000_000
        created = m.get("LastUpdatedTime") or m.get("CreatedTime")
        out.append(_live_item(f"taobao-mnn/{short}", None, str(created or ""),
                              size_gb=size_gb, category=category, modalities=mods))
    return out


def _fetch_modelscope_org_models() -> list[dict[str, Any]]:
    """Read every page of the ModelScope ``MNN`` organization model listing."""
    import httpx

    headers = {"User-Agent": USER_AGENT}
    collected: list[dict[str, Any]] = []
    with httpx.Client(timeout=15.0, follow_redirects=True, headers=headers) as client:
        for page in range(1, 6):
            body = {
                "PageSize": 100,
                "PageNumber": page,
                "SortBy": "gmt_modified",
                "Name": "",
                # 预发布仓库在公开 resolve 端点会 404，不能进市场。
                "IncludePrePublish": False,
                "Criterion": [{
                    "category": "organizations",
                    "predicate": "contains",
                    "values": [_MS_ORG],
                }],
            }
            last_err: Exception | None = None
            for attempt in range(2):
                try:
                    r = client.put(_MS_ORG_SEARCH, json=body)
                    r.raise_for_status()
                    last_err = None
                    break
                except Exception as e:  # noqa: BLE001 — 403/限流时退避重试一次
                    last_err = e
                    if attempt == 0:
                        import time
                        time.sleep(1.5)
            if last_err is not None:
                # 已经读到前几页时保留可用结果，避免整份目录被一页失败清空。
                if collected:
                    log.warning("modelscope org page %s failed, keeping %s rows: %s",
                                page, len(collected), last_err)
                    break
                raise last_err
            payload = (r.json().get("Data") or {}).get("Model") or {}
            rows = payload.get("Models") or []
            if not isinstance(rows, list) or not rows:
                break
            collected.extend(rows)
            total = int(payload.get("TotalCount") or 0)
            if total and len(collected) >= total:
                break
    return collected


def _fetch_hf_org_models() -> list[dict[str, Any]]:
    """Read the ``taobao-mnn`` HuggingFace org listing (mirror fallback)."""
    import httpx

    headers = {"User-Agent": USER_AGENT}
    # HF API shape is mirrored by hf-mirror; try both for CN reachability.
    for base in _MIRRORS:
        try:
            url = (f"{base}/api/models?author=taobao-mnn&limit=500"
                   "&sort=createdAt&direction=-1")
            with httpx.Client(timeout=10.0, follow_redirects=True,
                              headers=headers) as client:
                r = client.get(url)
                r.raise_for_status()
                data = r.json()
            if isinstance(data, list) and data:
                return data
        except Exception:  # noqa: BLE001, S112 — try next mirror
            continue
    return []


def live_market_list() -> list[dict[str, Any]]:
    """Fetch HF + ModelScope org catalogs (cached) and return loadable rows.

    Network failure on one source must not hide the other: HuggingFace and
    ModelScope each get their own try/except. Rows are deduped by repository
    short name, with ModelScope taking precedence because its API covers
    repos that were never mirrored to ``taobao-mnn`` on HuggingFace.

    Only text/vision/audio chat repos are included: embedding, reranker,
    speculative-decoding draft heads, audio-only TTS/ASR pipelines, diffusion
    and ``-Base`` checkpoints would download successfully but cannot serve as
    a chat model in the MNN runtime.
    """
    import time

    now = time.time()
    if _LIVE_CACHE["items"] and now - _LIVE_CACHE["ts"] < _LIVE_TTL_S:
        return [dict(e) for e in _LIVE_CACHE["items"]]

    merged: dict[str, dict[str, Any]] = {}
    try:
        for row in _modelscope_rows(_fetch_modelscope_org_models()):
            merged.setdefault(row["dest_id"].lower(), row)
    except Exception:  # noqa: BLE001, S110 — HF catalog can still populate the page
        pass
    for row in _live_rows(_fetch_hf_org_models()):
        merged.setdefault(row["dest_id"].lower(), row)

    out = list(merged.values())
    _LIVE_CACHE["ts"] = now
    _LIVE_CACHE["items"] = out
    return [dict(e) for e in out]


def market_list(live: bool = False) -> list[dict[str, Any]]:
    """Curated list, optionally merged with the live org catalog."""
    items = [dict(e) for e in MARKET]
    for e in items:
        e["live"] = False
        md = MODALITY.get(e["id"])
        if md is not None:
            e["modality"] = md
        else:
            e["modality"] = {"multimodal": False, "understand": [], "generate": [], "notes": "未标注"}
    if live:
        for e in live_market_list():
            if not isinstance(e.get("modality"), dict):
                e["modality"] = {
                    "multimodal": e["category"] != "llm",
                    "understand": ["image"] if e["category"] == "vision" else [],
                    "generate": ["text"],
                    "notes": "MNN 官方预转换仓库",
                }
            items.append(e)
    return items


def get_entry(entry_id: str) -> dict[str, Any] | None:
    for e in MARKET:
        if e["id"] == entry_id:
            return e
    return None


# ---------------------------------------------------------------------------
# Live file enumeration (with mirror fallback)
# ---------------------------------------------------------------------------

def list_mnn_files(repo: str) -> list[dict[str, Any]]:
    """Enumerate files of a pre-converted MNN model repo.

    Strategy: ModelScope first (fast & Range-friendly inside CN), then HF
    mirrors. Each entry carries the primary resolve URL plus the HF fallback
    so the downloader can rotate sources per file.
    """
    import httpx

    headers = {"User-Agent": USER_AGENT}
    last_err: Exception | None = None

    # ---- 1) ModelScope ----
    ms_repo = _ms_name(repo)
    try:
        url = f"{_MS_API}/{ms_repo}/repo/files?Revision=master&Root="
        with httpx.Client(timeout=15.0, follow_redirects=True, headers=headers) as client:
            r = client.get(url)
            r.raise_for_status()
            files = (r.json().get("Data") or {}).get("Files") or []
        out = []
        for item in files:
            if item.get("Type") != "blob":
                continue
            path = item.get("Path", "")
            if path.startswith(".") or path.endswith(_SKIP_SUFFIXES):
                continue
            out.append({
                "path": path,
                "size": int(item.get("Size") or 0),
                "repo": repo,
                "url": f"{_MS_RESOLVE}/{ms_repo}/resolve/master/{path}",
                "hf_url": f"{_MIRRORS[0]}/{repo}/resolve/main/{path}",
            })
        if out:
            return out
    except Exception as e:  # noqa: BLE001 — fall through to HF mirrors
        last_err = e

    # ---- 2) HF mirrors ----
    for base in _MIRRORS:
        url = f"{base}/api/models/{repo}/tree/main?recursive=true"
        try:
            with httpx.Client(timeout=15.0, follow_redirects=True, headers=headers) as client:
                r = client.get(url)
                r.raise_for_status()
                page = r.json()
            out = []
            for item in page:
                if item.get("type") == "file":
                    path = item.get("path", "")
                    if path.startswith(".") or path.endswith(_SKIP_SUFFIXES):
                        continue
                    out.append({
                        "path": path,
                        "size": item.get("size", 0),
                        "repo": repo,
                        "url": f"{base}/{repo}/resolve/main/{path}",
                        "hf_url": f"{base}/{repo}/resolve/main/{path}",
                    })
            if out:
                return out
        except Exception as e:  # noqa: BLE001 — try next mirror
            last_err = e
            continue
    if last_err is not None:
        raise RuntimeError(f"所有镜像均不可达：{last_err}")
    return []
