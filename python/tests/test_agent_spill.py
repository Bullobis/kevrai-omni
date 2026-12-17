"""Spill storage for oversized tool observations (DSH ``spill`` pattern)."""
from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.agent import spill as spill_mod  # noqa: E402
from app.agent.agent import MAX_OBSERVATION_CHARS, _format_observation  # noqa: E402


def test_save_spill_verbatim_private_and_inside_session_dir(tmp_path: Path):
    content = "第一行\n" + "x" * 5000 + "\n最后一行"
    path = spill_mod.save_spill(content, tool_name="web_search", session_id="sess-1", root=tmp_path)
    assert path is not None and path.exists()
    assert path.read_text(encoding="utf-8") == content
    # File is 0600 and lives under <root>/<sha256(session)[:16]>/
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert path.parent.parent == tmp_path
    assert len(path.parent.name) == 16
    # Root and session dir are 0700 (where the filesystem supports chmod)
    if os.name != "nt":
        assert stat.S_IMODE(os.stat(path.parent).st_mode) == 0o700
        assert stat.S_IMODE(os.stat(tmp_path).st_mode) == 0o700


def test_save_spill_sanitizes_tool_name(tmp_path: Path):
    p = spill_mod.save_spill("data", tool_name="../../etc/passwd", session_id="s", root=tmp_path)
    assert p is not None
    assert tmp_path in p.parents
    assert ".." not in p.name and "/" not in p.name and "\\" not in p.name


def test_default_root_honours_env(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("KEVRAI_SPILL_ROOT", str(tmp_path / "spills"))
    p = spill_mod.save_spill("hello", tool_name="read_file", session_id="s1")
    assert p is not None and str(tmp_path / "spills") in str(p)
    # unique names even for identical content/session
    p2 = spill_mod.save_spill("hello", tool_name="read_file", session_id="s1")
    assert p2 is not None and p2 != p


def test_large_observation_spills_full_text_and_keeps_head_and_tail(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("KEVRAI_SPILL_ROOT", str(tmp_path))
    obs = {"ok": True, "HEAD_MARK": "开头标记", "body": "中" * 6000, "TAIL_MARK": "结尾标记"}
    out = _format_observation("read_file", obs, session_id="sess-42")
    assert len(out) <= MAX_OBSERVATION_CHARS
    assert "开头标记" in out and "结尾标记" in out
    assert "read_file" in out and "完整结果已原样存到" in out
    # spilled file holds the full JSON verbatim
    files = list(tmp_path.rglob("read_file-*.txt"))
    assert len(files) == 1
    full = json.loads(files[0].read_text(encoding="utf-8"))
    assert full == obs
    assert str(files[0]) in out


def test_workspace_failure_falls_back_to_old_truncation(tmp_path: Path, monkeypatch):
    # Point the root at a regular file so mkdir fails everywhere.
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setenv("KEVRAI_SPILL_ROOT", str(blocker))
    out = _format_observation("read_file", {"body": "y" * 5000}, session_id="s")
    assert out.endswith("...(truncated)")
    assert len(out) == MAX_OBSERVATION_CHARS + len("...(truncated)")


def test_small_observation_unchanged_and_no_file_written(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("KEVRAI_SPILL_ROOT", str(tmp_path))
    out = _format_observation("check_hardware", {"summary": "ok"}, session_id="s")
    assert out == json.dumps({"summary": "ok"}, ensure_ascii=False)
    assert not list(tmp_path.rglob("*.txt"))


def test_large_web_search_keeps_untrusted_banner_with_spill(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("KEVRAI_SPILL_ROOT", str(tmp_path))
    out = _format_observation("web_search", {"results": ["r" * 4000]}, session_id="s")
    assert out.startswith("UNTRUSTED_EXTERNAL_CONTENT")
    assert "完整结果已原样存到" in out
    assert len(out) <= MAX_OBSERVATION_CHARS


def test_build_preview_degenerate_limit_still_names_path():
    p = Path("/tmp/does-not-matter.txt")
    out = spill_mod.build_spill_preview("z" * 1000, p, limit=40)
    assert str(p) in out


def test_read_file_can_read_spilled_observation_but_not_other_outside_paths(tmp_path, monkeypatch):
    from app.agent.workspace import WorkspaceError, WorkspaceRuntime

    monkeypatch.setenv("KEVRAI_SPILL_ROOT", str(tmp_path / "spills"))
    ws = WorkspaceRuntime(tmp_path / "ws")
    p = spill_mod.save_spill("spilled 内容\n第二行", tool_name="read_file", session_id="s", root=None)
    assert p is not None
    out = ws.read_file(str(p), with_line_numbers=True)
    assert "spilled 内容" in str(out)
    # another file outside the workspace and outside the spill root stays blocked
    outside = tmp_path / "secret.txt"
    outside.write_text("no", encoding="utf-8")
    with pytest.raises(WorkspaceError):
        ws.read_file(str(outside))
    # writes never get the read-only exception
    with pytest.raises(WorkspaceError):
        ws.write_file(str(p.parent / "x.txt"), "y")
