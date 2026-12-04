"""Lightweight, local-only AI call tracing.

Every model / retrieval call can append one JSON line with timing, outcome and
shape metadata.  It is intentionally *not* a telemetry client: nothing leaves
the machine, prompts and answers are never stored, and query text is reduced
to a length + hash.  This is enough to answer "which model is slow", "how often
does structured output retry", and "did retrieval return nothing" without
building a full observability stack.

Enable with ``KEVRAI_AI_TRACE=1``; the default is off so tests and normal runs
do not create files.  The writer rotates at 5 MB and keeps one previous file.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

MAX_BYTES = 5 * 1024 * 1024
_SECRET_KEYS = ("key", "token", "secret", "password", "credential", "auth")

_lock = threading.Lock()
_path: Path | None = None
_enabled = False


def configure(root: Path | str, *, enabled: bool | None = None) -> Path | None:
    """Configure the trace destination.  Returns the active path (or None)."""
    global _path, _enabled
    if enabled is None:
        enabled = os.environ.get("KEVRAI_AI_TRACE", "") == "1"
    _enabled = bool(enabled)
    _path = Path(root) / "ai-trace.jsonl" if _enabled else None
    if _path is not None:
        _path.parent.mkdir(parents=True, exist_ok=True)
    return _path


def enabled() -> bool:
    return _enabled and _path is not None


def _clean(value: Any, depth: int = 0) -> Any:
    if depth > 3:
        return "…"
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if any(part in str(key).lower() for part in _SECRET_KEYS):
                out[key] = "[redacted]"
            else:
                out[key] = _clean(item, depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [_clean(item, depth + 1) for item in value[:20]]
    if isinstance(value, str):
        return value if len(value) <= 200 else value[:200] + "…"
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return str(value)[:200]


def _rotate(path: Path) -> None:
    try:
        if path.exists() and path.stat().st_size >= MAX_BYTES:
            backup = path.with_suffix(".jsonl.1")
            if backup.exists():
                backup.unlink()
            path.replace(backup)
    except OSError:
        pass


def record(event: str, **fields: Any) -> None:
    """Append one event; failures are swallowed (tracing must never break AI)."""
    if not enabled() or _path is None:
        return
    payload = {
        "ts": round(time.time(), 3),
        "event": str(event)[:80],
        **_clean(fields),
    }
    line = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    with _lock:
        try:
            _rotate(_path)
            with _path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError:
            pass


def query_fingerprint(query: str) -> dict[str, Any]:
    """Metadata for a user query without storing its text."""
    raw = str(query or "")
    return {
        "query_chars": len(raw),
        "query_sha256": hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16],
    }


class Timer:
    """Context manager measuring monotonic milliseconds."""

    def __init__(self) -> None:
        self.started = time.monotonic()
        self.elapsed_ms = 0

    def __enter__(self) -> Timer:
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.elapsed_ms = int((time.monotonic() - self.started) * 1000)


__all__ = [
    "Timer",
    "configure",
    "enabled",
    "query_fingerprint",
    "record",
]
