"""Spill storage for oversized tool observations.

Pattern adapted from DeepSeek Harness (deepseek-harness ``packages/spill``,
Apache-2.0, v0.3.0-rc.3 — read 2026-12-17):

* The *policy* (here: :func:`app.agent.agent._format_observation`) decides
  what is too big and owns the preview; the *store* only persists the supplied
  text verbatim and returns a model-facing path plus retrieval guidance.
* Spilled files live under a private (0700) per-user root, in a
  ``sha256(session_id)`` sub-directory, and are created exclusively with mode
  0600 (``O_CREAT|O_EXCL``) so a planted symlink cannot redirect the write.
* Saving is best-effort: a storage failure keeps the old inline truncation and
  never turns a successful tool call into an error.
"""
from __future__ import annotations

import contextlib
import hashlib
import os
import re
import secrets
import time
from pathlib import Path

# Suggested base names are hints, never paths: collapse to one safe segment.
_UNSAFE_RE = re.compile(r"[^A-Za-z0-9_.-]+")


def default_spill_root() -> Path:
    """Root for spilled observations (override with ``KEVRAI_SPILL_ROOT``)."""
    env = os.environ.get("KEVRAI_SPILL_ROOT")
    if env:
        return Path(env)
    data = os.environ.get("KEVRAI_DATA_DIR")
    base = Path(data) if data else Path.home() / ".kevrai"
    return base / "agent-spills"


def _safe_name(tool_name: str) -> str:
    stem = _UNSAFE_RE.sub("_", str(tool_name or "tool")).strip("._") or "tool"
    return stem[:48]


def save_spill(
    content: str,
    *,
    tool_name: str,
    session_id: str = "",
    root: Path | None = None,
) -> Path | None:
    """Persist ``content`` verbatim and return its path, or ``None`` on failure."""
    try:
        base = Path(root) if root is not None else default_spill_root()
        sid = hashlib.sha256((session_id or "anonymous").encode("utf-8")).hexdigest()[:16]
        folder = base / sid
        folder.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(base, 0o700)
        with contextlib.suppress(OSError):
            os.chmod(folder, 0o700)
        name = f"{_safe_name(tool_name)}-{int(time.time() * 1000)}-{secrets.token_hex(3)}.txt"
        path = folder / name
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(content)
        except Exception:
            with contextlib.suppress(OSError):
                os.unlink(path)
            raise
        return path
    except Exception:
        return None


def build_spill_preview(full_text: str, path: Path, *, limit: int) -> str:
    """Head/tail preview of ``full_text`` that fits in ``limit`` characters.

    The tail is kept larger than the head because tool conclusions usually sit
    at the end (same rationale as the existing ``history.truncate_content``).
    The notice names the spilled file and how to read it, so the model can ask
    for the rest instead of guessing what was cut.
    """
    total = len(full_text)
    notice = (
        f"\n…[输出过长，这里省略 {total} 字中的中段。完整结果已原样存到: {path} 。"
        "需要细节时用 read_file 读取该路径（可配合 offset / limit）]…\n"
    )
    budget = max(0, limit - len(notice))
    if budget < 80:
        # Degenerate tiny limit: still surface the address, nothing else.
        return (full_text[: max(0, budget)] + notice)[: max(limit, len(notice))]
    head_len = budget // 3
    tail_len = budget - head_len
    return full_text[:head_len] + notice + full_text[-tail_len:]
