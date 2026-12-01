"""Per-engine import isolation for the frozen sidecar.

为什么需要这个模块
------------------
所有 ``pip install --target`` 引擎（faster-whisper / demucs / piper /
sentence-transformers / rapidocr …）共享同一个 sidecar 进程。每个 runtime 都把
自己的引擎目录 ``insert(0, sys.path)``，但**从不移除别人的目录**。结果是
A 引擎的库和 B 引擎的库拼在一起：

    pip-faster-whisper/httpx2 2.16.0
      → import httpcore2
      → 命中 pip-demucs/httpcore2 2.13.1
      → TypeError: default_ssl_context() got an unexpected keyword
                   argument '_trust_env'

所有走 ``huggingface_hub`` 的下载（Whisper 权重、bge-m3、transformers 模型）
都会因此失败，而错误信息完全看不出是引擎串版本。

这里的做法
----------
1. ``activate(engine_dir)``：把 sys.path 收敛到当前引擎——移除其它引擎目录，
   把当前目录放到最前面，保证「谁在用，谁的家依赖优先」。
2. 给 ``httpcore2`` 打向后兼容补丁：老版本 ``default_ssl_context`` 不接受
   ``_trust_env``，包装一层丢掉该参数即可，不改变 SSL 行为。
3. ``engine_lock()``：引擎线程互斥。切换 sys.path 时不能有另一个引擎正在导入。

刻意**不**清空 ``sys.modules``：已加载的模块对象可能正被另一个线程持有
（例如 TTS 正在用 numpy 数组），强删会让后续 import 半死不活。收敛路径 +
兼容补丁已经能解决已观测到的冲突，代价远小于全量 purge。
"""

from __future__ import annotations

import contextlib
import inspect
import sys
import threading
from collections.abc import Iterator
from pathlib import Path

_LOCK = threading.RLock()
_ACTIVE: str = ""
_PATCHED = False


def _is_under(path: str, root: str) -> bool:
    try:
        p = Path(path).resolve()
        r = Path(root).resolve()
    except (OSError, RuntimeError):
        return False
    return r == p or r in p.parents


def engine_root(data_root: Path | str) -> Path:
    return Path(data_root) / "engines"


def _engine_dirs(data_root: Path | str) -> list[str]:
    root = engine_root(data_root)
    return [str(p) for p in root.glob("*") if p.is_dir()]


def _patch_httpcore2() -> None:
    """Make any httpcore2 version accept ``_trust_env=``.

    httpx2 2.16 calls ``httpcore2.default_ssl_context(_trust_env=...)``;
    httpcore2 2.13's function takes no arguments. Passing the flag through
    would be wrong (2.13 has no trust-env concept in that call), so drop it.
    """
    global _PATCHED
    if _PATCHED:
        return
    try:
        import httpcore2  # type: ignore
        fn = getattr(httpcore2, "default_ssl_context", None)
        if fn is None:
            return
    except Exception:  # noqa: BLE001 — engine may not ship httpx2 at all
        return
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return
    if "_trust_env" in params:
        _PATCHED = True
        return
    orig = fn

    def _compat(*args, **kwargs):  # type: ignore[no-untyped-def]
        kwargs.pop("_trust_env", None)
        return orig(*args, **kwargs)

    _compat.__wrapped__ = orig  # type: ignore[attr-defined]
    httpcore2.default_ssl_context = _compat  # type: ignore[attr-defined]
    _PATCHED = True


def activate(engine_dir: Path | str, data_root: Path | str | None = None) -> str:
    """Point ``sys.path`` at one engine directory.

    ``data_root`` defaults to the parent of ``engines/``; callers pass it when
    the engine lives under a custom data root. Returns the activated path.
    """
    target = str(Path(engine_dir))
    if not Path(target).is_dir():
        return target
    with _LOCK:
        # 未显式给 data_root 时，引擎目录的父目录就是 ``engines/``。
        root = engine_root(data_root) if data_root is not None else Path(target).parent
        roots = [str(p) for p in root.glob("*") if p.is_dir()]
        # 1) drop every other engine dir; keep ordering of the rest.
        if roots:
            sys.path[:] = [p for p in sys.path if p not in roots or p == target]
        while target in sys.path:
            sys.path.remove(target)
        sys.path.insert(0, target)
        # 2) patch whichever httpcore2 is now visible.
        _patch_httpcore2()
        global _ACTIVE
        _ACTIVE = target
    return target


@contextlib.contextmanager
def engine_lock() -> Iterator[None]:
    """Serialize engine calls that switch/observe ``sys.path``."""
    with _LOCK:
        yield


def active_engine() -> str:
    return _ACTIVE


def is_module_from_engine(name: str, data_root: Path | str) -> bool:
    """Diagnostics helper: is ``name`` imported from an engine directory?"""
    mod = sys.modules.get(name)
    f = getattr(mod, "__file__", None)
    if not f:
        return False
    root = str(engine_root(data_root))
    return _is_under(str(f), root)
