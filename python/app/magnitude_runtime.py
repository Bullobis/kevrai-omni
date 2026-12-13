"""Magnitude connector: an OpenAI-compatible engine that tiers model weights.

Magnitude is a separate Apache-2.0 project (https://github.com/magnitudedev/
magnitude).  This module does **not** vendor it or download its weights.  It
only detects a local install/service and exposes a stable status + planning
surface for Kevrai:

    GET  /api/magnitude/status
    POST /api/magnitude/config
    GET  /api/magnitude/models
    POST /api/magnitude/plan

Default endpoint: http://127.0.0.1:10100/inference
(the OpenAI-compatible API is `/inference/v1/...`).

Boundary with the existing KV cache tier: Magnitude owns its own KV residency
and prefix cache.  Kevrai's `electron/kv_cache.js` snapshots llama.cpp slots and
must not be attached while Magnitude is the active engine.  The planner returns
which engine should own a model; it never runs both against one model.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import httpx

from .tiered_runtime import plan_tiers

DEFAULT_BASE = "http://127.0.0.1:10100/inference"
_LICENSE = "Apache-2.0"


def _data_root() -> Path:
    root = os.environ.get("KEVRAI_DATA_ROOT")
    if root:
        return Path(root)
    return Path.home() / ".kevrai"


def _config_path() -> Path:
    p = _data_root() / "config" / "magnitude.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _normalize_base(value: str | None) -> str:
    """Accept both ``.../inference`` and ``.../inference/v1``.

    Magnitude's OpenAI-compatible surface lives under ``<base>/v1``.  Users
    usually copy the SDK base URL, which already ends in ``/v1``; appending
    ``/v1/models`` to that would produce ``/v1/v1/models``.
    """
    base = str(value or "").strip().rstrip("/")
    if base.endswith("/v1"):
        base = base[:-3].rstrip("/")
    return base or DEFAULT_BASE


def load_config() -> dict[str, Any]:
    cfg: dict[str, Any] = {
        "base_url": os.environ.get("KEVRAI_MAGNITUDE_BASE_URL", DEFAULT_BASE),
        "model": os.environ.get("KEVRAI_MAGNITUDE_MODEL", ""),
    }
    try:
        saved = json.loads(_config_path().read_text(encoding="utf-8"))
        if isinstance(saved, dict):
            cfg.update({k: v for k, v in saved.items() if v is not None})
    except (OSError, ValueError):
        pass
    cfg["base_url"] = _normalize_base(cfg.get("base_url") or DEFAULT_BASE)
    return cfg


def save_config(base_url: str | None = None, model: str | None = None) -> dict[str, Any]:
    cfg = load_config()
    if base_url is not None:
        cfg["base_url"] = _normalize_base(base_url)
    if model is not None:
        cfg["model"] = model
    _config_path().write_text(
        json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return cfg


def _client(cfg: dict[str, Any], timeout: float = 6.0) -> httpx.Client:
    return httpx.Client(
        base_url=cfg["base_url"],
        timeout=httpx.Timeout(timeout, connect=2.0, read=timeout, write=timeout, pool=2.0),
    )


def list_models(base_url: str | None = None, timeout: float = 6.0) -> dict[str, Any]:
    cfg = load_config()
    if base_url:
        cfg["base_url"] = _normalize_base(base_url)
    try:
        with _client(cfg, timeout) as c:
            r = c.get("/v1/models")
            r.raise_for_status()
            data = r.json()
        items = data.get("data") if isinstance(data, dict) else data
        models: list[dict[str, Any]] = []
        for m in items or []:
            if isinstance(m, dict):
                mid = m.get("id") or m.get("name")
                if mid:
                    models.append({"id": str(mid), "owned_by": m.get("owned_by", "")})
            elif isinstance(m, str):
                models.append({"id": m, "owned_by": ""})
        return {"ok": True, "base_url": cfg["base_url"], "models": models}
    except Exception as e:  # noqa: BLE001 - probe failure is the answer
        return {
            "ok": False,
            "base_url": cfg.get("base_url", ""),
            "models": [],
            "error": f"{type(e).__name__}: {e}",
        }


def _cli_version(binary: str) -> str:
    try:
        out = subprocess.run(  # noqa: S603 - binary comes from shutil.which, not user input
            [binary, "--version"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    text = (out.stdout or out.stderr or "").strip().splitlines()
    return text[0][:120] if text else ""


def status(base_url: str | None = None) -> dict[str, Any]:
    cfg = load_config()
    if base_url:
        cfg["base_url"] = _normalize_base(base_url)
    probe = list_models(cfg["base_url"], timeout=4.0)
    cli = shutil.which("magnitude") or ""
    running = bool(probe.get("ok"))
    return {
        "ok": True,
        "installed": bool(cli) or running,
        "cli": cli,
        "version": _cli_version(cli) if cli else "",
        "running": running,
        "reachable": running,
        "base_url": cfg["base_url"],
        "model": cfg.get("model", ""),
        "models": probe.get("models", []),
        "license": _LICENSE,
        "tiering": {
            "weights": ["vram", "ram", "ssd"],
            "kv": "runtime-managed",
            "ssd_read_only": True,
            "prefetch": "expert read-ahead",
        },
        "note": (
            "Magnitude 独立安装；Kevrai 只检测和连接，不打包其二进制或权重。"
            if not running
            else "已连接 Magnitude；KV 由 Magnitude 自己管理，不再挂 llama.cpp 快照。"
        ),
        "error": probe.get("error", ""),
    }


def plan(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    src = payload if isinstance(payload, dict) else {}
    result = plan_tiers(
        total_weights_gb=src.get("total_weights_gb", 0),
        active_weights_gb=src.get("active_weights_gb", 0),
        vram_gb=src.get("vram_gb", 24),
        ram_gb=src.get("ram_gb", 64),
        ssd_free_gb=src.get("ssd_free_gb", 500),
        kv_gb=src.get("kv_gb", 0),
        kv_vram_reserve_gb=src.get("kv_vram_reserve_gb", 1),
        ram_reserve_gb=src.get("ram_reserve_gb", 4),
        is_moe=bool(src.get("is_moe", True)),
    )
    result["inputs"] = {
        "total_weights_gb": src.get("total_weights_gb", 0),
        "active_weights_gb": src.get("active_weights_gb", 0),
        "vram_gb": src.get("vram_gb", 24),
        "ram_gb": src.get("ram_gb", 64),
        "ssd_free_gb": src.get("ssd_free_gb", 500),
        "kv_gb": src.get("kv_gb", 0),
        "is_moe": bool(src.get("is_moe", True)),
    }
    return result


def apply_as_external_runtime() -> dict[str, Any]:
    """Point the existing OpenAI-compatible connector at Magnitude.

    `vllm_runtime` appends `/v1/...` to its base URL, so the base must stop at
    `/inference`, not `/inference/v1`.
    """
    cfg = load_config()
    return {"base_url": _normalize_base(cfg["base_url"]), "model": cfg.get("model", "")}


__all__ = [
    "DEFAULT_BASE",
    "apply_as_external_runtime",
    "list_models",
    "load_config",
    "plan",
    "save_config",
    "status",
]
