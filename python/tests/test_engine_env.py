"""引擎依赖隔离（engine_env）与安装落库的回归测试。

背景：多个 ``pip --target`` 引擎共用一个 sidecar 进程，faster-whisper 的
httpx2 2.16 会 import 到 demucs 的 httpcore2 2.13，报
``default_ssl_context() got an unexpected keyword argument '_trust_env'``，
导致所有 huggingface_hub 下载失败。
"""
from __future__ import annotations

import importlib
import sys
from pathlib import Path

from app import engine_env, engines


def _write_pkg(root: Path, name: str, init_src: str) -> None:
    pkg = root / name
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "__init__.py").write_text(init_src, encoding="utf-8")


def test_activate_prefers_target_and_drops_siblings(tmp_path, monkeypatch):
    a = tmp_path / "engines" / "pip-a"
    b = tmp_path / "engines" / "pip-b"
    a.mkdir(parents=True)
    b.mkdir(parents=True)
    monkeypatch.setattr(sys, "path", [str(b)] + list(sys.path))
    engine_env.activate(str(a))
    assert sys.path[0] == str(a)
    assert str(b) not in sys.path


def test_httpcore2_compat_shim_accepts_trust_env(tmp_path, monkeypatch):
    engine = tmp_path / "engines" / "pip-httpx"
    _write_pkg(
        engine,
        "httpcore2",
        "def default_ssl_context():\n"
        "    return 'ssl-context'\n",
    )
    monkeypatch.setitem(sys.modules, "httpcore2", None)
    sys.modules.pop("httpcore2", None)
    monkeypatch.setattr(engine_env, "_PATCHED", False)
    engine_env.activate(str(engine))
    mod = importlib.import_module("httpcore2")
    # 老签名不接受 _trust_env；补丁后必须能调用且丢弃该参数。
    assert mod.default_ssl_context(_trust_env=False) == "ssl-context"
    assert mod.default_ssl_context() == "ssl-context"


def test_record_install_writes_manifest(tmp_path):
    mgr = engines.EngineManager(tmp_path)
    rec = mgr.record_install(
        "llama.cpp", str(tmp_path / "engines" / "llama.cpp"),
        ok=True, mode="binary", version="b12858",
    )
    assert rec is not None and rec.state == engines.EngineState.INSTALLED
    got = {r.id: r for r in engines.EngineManager(tmp_path).list_installed()}
    assert got["llama.cpp"].state == engines.EngineState.INSTALLED
    assert got["llama.cpp"].version == "b12858"


def test_reconcile_marks_existing_pip_dirs(tmp_path):
    mgr = engines.EngineManager(tmp_path)
    target = tmp_path / "engines" / "pip-piper"
    target.mkdir(parents=True)
    (target / "piper").mkdir()
    assert mgr.reconcile_from_status() == 1
    got = {r.id: r for r in engines.EngineManager(tmp_path).list_installed()}
    assert got["piper"].state == engines.EngineState.INSTALLED
