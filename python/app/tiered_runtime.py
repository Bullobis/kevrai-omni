"""Tiered runtime planner: weights on GPU/RAM/SSD + KV on VRAM/SSD.

This is the join point between two ideas:

* Magnitude: sparse-MoE expert weights are tiered across VRAM, system RAM and
  NVMe, with read-ahead.  It requires VRAM to hold at least the experts active
  for one token.
* MiniMax MFlashKV: long-context KV blocks can spill from HBM to NVMe and be
  restored instead of recomputed.

The planner does not benchmark anything.  It only answers "does this model fit,
which tiers does it need, and which engine should run it", from explicit sizes.
That keeps the estimate honest: a capacity plan is not a tokens/second claim.
"""
from __future__ import annotations

from typing import Any

_GIB = 1024.0 ** 3


def _num(value: Any, default: float = 0.0) -> float:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return default
    return n if n == n and n not in (float("inf"), float("-inf")) else default


def _gb(value: Any, default: float = 0.0) -> float:
    return max(0.0, _num(value, default))


def _round(value: float) -> float:
    return round(max(0.0, value), 2)


def plan_tiers(
    total_weights_gb: float,
    active_weights_gb: float,
    vram_gb: float = 24.0,
    ram_gb: float = 64.0,
    ssd_free_gb: float = 500.0,
    kv_gb: float = 0.0,
    kv_vram_reserve_gb: float = 1.0,
    ram_reserve_gb: float = 4.0,
    is_moe: bool = True,
) -> dict[str, Any]:
    """Split weights and KV across VRAM / RAM / SSD.

    ``active_weights_gb`` is the bytes of experts that must be reachable for one
    token (Magnitude's hard floor).  ``kv_gb`` is the full KV footprint for the
    chosen context; pass 0 when it is not known rather than guessing.
    """
    total = _gb(total_weights_gb)
    active = min(total, _gb(active_weights_gb))
    vram = _gb(vram_gb)
    ram = _gb(ram_gb)
    ssd = _gb(ssd_free_gb)
    kv = _gb(kv_gb)

    usable_vram = max(0.0, vram - _gb(kv_vram_reserve_gb))
    usable_ram = max(0.0, ram - _gb(ram_reserve_gb))

    # Magnitude needs the active expert set resident.  Without that floor it
    # cannot run the model at all; do not pretend SSD streaming fixes it.
    missing_sizes = total <= 0 or active <= 0
    active_fits_vram = (not missing_sizes) and active <= usable_vram + 1e-9

    vram_weights = min(total, usable_vram)
    ram_weights = min(max(0.0, total - vram_weights), usable_ram)
    ssd_weights = max(0.0, total - vram_weights - ram_weights)

    vram_left = max(0.0, usable_vram - vram_weights)
    kv_vram = min(kv, vram_left)
    kv_ssd = max(0.0, kv - kv_vram)
    ssd_total = ssd_weights + kv_ssd

    fits = (not missing_sizes) and active_fits_vram and ssd_total <= ssd + 1e-9

    if missing_sizes:
        engine = "none"
    elif not is_moe or total <= usable_vram:
        engine = "llamacpp"
    elif active_fits_vram:
        engine = "magnitude"
    else:
        engine = "none"

    notes: list[str] = []
    if missing_sizes:
        notes.append(
            "模型总大小或每 token 激活权重大小未填；无法判断能否运行，"
            "请先填写这两个数值。"
        )
    elif not active_fits_vram:
        notes.append(
            f"激活专家需要 {_round(active)} GB，显存可用 {_round(usable_vram)} GB；"
            "Magnitude 要求激活专家必须驻留显存，因此这台机器跑不了这个量化。"
        )
    if ssd_total > ssd:
        notes.append(
            f"SSD 需要 {_round(ssd_total)} GB，可用 {_round(ssd)} GB；"
            "先清理磁盘或换更小的量化。"
        )
    if kv <= 0:
        notes.append("未填 KV 大小，KV 分层按 0 计算；长上下文请填入实际 KV footprint。")
    if is_moe and total > usable_vram and active_fits_vram:
        notes.append(
            "权重超过显存但激活专家放得下：适合 Magnitude 的专家流式；"
            "llama.cpp + KV SSD 快照更适合稠密模型或小模型。"
        )

    return {
        "ok": True,
        "engine": engine,
        "fits": fits,
        "is_moe": bool(is_moe),
        "weights": {
            "total_gb": _round(total),
            "active_gb": _round(active),
            "vram_gb": _round(vram_weights),
            "ram_gb": _round(ram_weights),
            "ssd_gb": _round(ssd_weights),
        },
        "kv": {
            "total_gb": _round(kv),
            "vram_gb": _round(kv_vram),
            "ssd_gb": _round(kv_ssd),
        },
        "ssd_total_gb": _round(ssd_total),
        "vram_usable_gb": _round(usable_vram),
        "ram_usable_gb": _round(usable_ram),
        "notes": notes,
    }


__all__ = ["plan_tiers"]
