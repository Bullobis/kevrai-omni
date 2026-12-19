"""Tests for the Sculta parametric 3D/CAD runtime (pure-Rust, CPU-only).

Most tests stay offline and deterministic: a tiny fake ``sculta`` executable is
written to ``tmp_path`` and injected through ``KEVRAI_SCULTA_BIN`` / PATH, so
the runtime contract (arg construction, output parsing, export collection,
validation, error propagation, routes) is exercised without the real engine.
A final group runs against the real engine when one is installed locally and
is skipped otherwise.
"""
from __future__ import annotations

import base64
import os
import stat
import sys
from pathlib import Path

import pytest

from app import sculta_runtime as sc

FAKE_NATIVE = r'''#!{py}
import base64, json, os, sys
args = sys.argv[1:]
if args[:1] == ["--version"]:
    print("sculta 9.9.9"); sys.exit(0)
if not args:
    sys.exit(2)
sub = args[0]
if sub == "spec":
    print("Sculta-Pipe (Z-up, watertight)"); sys.exit(0)
if sub == "lint":
    print(json.dumps({{"clean": True, "contacts": [], "findings": [], "warnings": []}}))
    sys.exit(0)
if sub == "inspect":
    if "--json" in args:
        print("NOTE: inspecting")
        print(json.dumps({{"elapsed_ms": 1.0, "features": {{"bbox_max": [1, 1, 1]}}}}))
    else:
        print("OK features")
    sys.exit(0)
if sub == "eval":
    script = args[-1]
    src = open(script, encoding="utf-8").read()
    if "rubbish" in src:
        print(json.dumps({{"ok": False, "error": "line 1: unknown identifier 'rubbish'"}})); sys.exit(1)
    outputs = []
    i = 1
    def val(flag):
        global i
        if flag in args:
            return args[args.index(flag) + 1]
        return None
    out = val("--out"); render = val("--render"); draw = val("--draw")
    if out:
        for p in out.split(","):
            open(p, "wb").write(b"mesh-" + p.encode()); outputs.append(p)
    if render:
        open(render, "wb").write(b"\x89PNG\r\n\x1a\n" + b"0" * 16)
    if draw:
        open(draw, "w", encoding="utf-8").write("<svg></svg>")
    if "--scene" in args:
        print("NOTE: scene mode")
    body = {{"ok": True, "elapsed_ms": 1.5, "parts": {{"a": {{"verts": 8, "watertight": True}}}},
             "text": "OK", "diff": "+a", "warnings": [], "boolean_approximate": False,
             "lint": {{"clean": True, "findings": [], "contacts": []}}}}
    print(json.dumps(body))
    sys.exit(0)
print(json.dumps({{"ok": False, "error": "unknown"}})); sys.exit(2)
'''


def _install_fake(tmp_path: Path) -> Path:
    exe = tmp_path / "sculta"
    exe.write_text(FAKE_NATIVE.format(py=sys.executable), encoding="utf-8")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return exe


@pytest.fixture
def fake_engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    exe = _install_fake(tmp_path)
    monkeypatch.setenv("KEVRAI_SCULTA_BIN", str(exe))
    monkeypatch.setenv("KEVRAI_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setattr(sc.shutil, "which", lambda name: str(exe) if name in ("sculta",) else None)
    sc._VER_CACHE.clear()
    yield exe
    sc._VER_CACHE.clear()


@pytest.fixture
def no_engine(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("KEVRAI_SCULTA_BIN", raising=False)
    monkeypatch.setattr(sc.shutil, "which", lambda name: None)
    sc._VER_CACHE.clear()
    yield
    sc._VER_CACHE.clear()


# ---------------------------------------------------------------------------
# pure helpers
# ---------------------------------------------------------------------------


def test_presets_are_well_formed():
    ids = [p["id"] for p in sc.PRESETS]
    assert ids == ["flange", "enclosure", "mug", "gear"]
    for p in sc.PRESETS:
        assert p["script"].strip()
        assert p["label_zh"] and p["label_en"]
        assert isinstance(p["scene"], bool)


def test_release_asset_matches_platform():
    name, kind = sc.release_asset()
    if os.name == "nt":
        assert name == "sculta-windows-x86_64.zip" and kind == "zip"
    elif sys.platform == "darwin":
        assert name.startswith("sculta-macos-") and kind == "tar.gz"
    else:
        assert name.startswith("sculta-linux-") and name.endswith(".tar.gz") and kind == "tar.gz"


def test_unit_and_format_validation():
    assert sc._unit_of({"unit": "mm"}) == ("mm", "")
    assert sc._unit_of({"unit": "km"})[0] is None
    assert sc._unit_of({}) == ("m", "")
    fmts, err = sc._formats_of({"formats": ["glb", "glb", "STEP"]})
    assert err == "" and fmts == ["glb", "step"]
    assert sc._formats_of({"formats": "stl,obj"}) == (["stl", "obj"], "")
    assert sc._formats_of({"formats": ["exe"]})[0] == []
    assert sc._formats_of({"formats": 5})[0] == []


def test_script_validation():
    assert sc._script_of({"script": "  "})[0] is None
    assert sc._script_of({"script": None})[0] is None
    assert sc._script_of({"script": "a = box(1,1,1)"})[0] == "a = box(1,1,1)\n"
    assert sc._script_of({"script": "x" * (sc.MAX_SCRIPT_CHARS + 1)})[0] is None
    assert sc._script_of({"script": "a\x00b"})[0] is None


def test_size_and_view_are_clamped():
    assert sc._size_of({"size": 10}) == sc.SIZE_MIN
    assert sc._size_of({"size": 99999}) == sc.SIZE_MAX
    assert sc._size_of({"size": "bad"}) == sc.SIZE_DEFAULT
    assert sc._view_of({"view": "iso"}) == "iso"
    assert sc._view_of({"view": "evil"}) == "quad"


def test_safe_slug():
    assert sc._safe_slug({"name": "../../etc/passwd"}) == "etcpasswd"
    assert sc._safe_slug({"name": "My Part!"}) == "mypart"
    assert sc._safe_slug({}) == "model"


def test_last_json_skips_human_notes():
    out = 'NOTE: scene has 2 objects\n{"ok": true, "parts": {}}\n'
    assert sc._last_json(out) == {"ok": True, "parts": {}}
    assert sc._last_json("not json") is None
    assert sc._last_json('{"bad": json\n{"ok": 1}') == {"ok": 1}


def test_inspect_path_validation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("KEVRAI_DATA_ROOT", str(tmp_path))
    assert sc._inspect_path({})[0] is None
    assert sc._inspect_path({"path": "/x/evil.txt"})[0] is None
    assert sc._inspect_path({"path": "missing.glb"})[0] is None
    good = tmp_path / "outputs" / "3d" / "sculta" / "m.glb"
    good.parent.mkdir(parents=True)
    good.write_bytes(b"glb")
    p, err = sc._inspect_path({"path": "m.glb"})
    assert err == "" and p == good.resolve()


# ---------------------------------------------------------------------------
# status / no engine
# ---------------------------------------------------------------------------


def test_status_without_engine_is_unavailable_with_hint(no_engine: pytest.MonkeyPatch):
    st = sc.status(force=True)
    assert st["ok"] is True and st["available"] is False
    assert st["kind"] == "" and st["inspect"] is False
    assert "Sculta" in st["reason"]
    assert st["license"] == "GPL-3.0"
    assert st["formats"] == list(sc.MESH_FORMATS)


def test_eval_and_lint_without_engine_report_error(no_engine: pytest.MonkeyPatch, tmp_path: Path,
                                                   monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("KEVRAI_DATA_ROOT", str(tmp_path))
    assert sc.eval_script({"script": "a = box(1,1,1)"})["ok"] is False
    r = sc.lint_script({"script": "a = box(1,1,1)"})
    assert r["ok"] is False and "Sculta" in r["error"]


# ---------------------------------------------------------------------------
# with fake engine
# ---------------------------------------------------------------------------


def test_status_detects_native_engine(fake_engine: Path):
    st = sc.status(force=True)
    assert st["available"] is True
    assert st["kind"] == "native" and st["inspect"] is True
    assert st["version"] == "sculta 9.9.9"
    assert st["path"] == str(fake_engine)


def test_eval_exports_files_and_parses_lint_and_note(fake_engine: Path, tmp_path: Path):
    r = sc.eval_script({
        "script": "a = box(1,1,1)", "name": "part", "formats": ["glb", "step"],
        "render": True, "draw": True, "scene": True, "unit": "mm", "size": 256,
    })
    assert r["ok"] is True and r["elapsed_ms"] == 1.5
    assert r["lint"]["clean"] is True
    assert r["parts"]["a"]["watertight"] is True
    kinds = {f["kind"] for f in r["files"]}
    assert kinds == {"glb", "step", "png", "svg"}
    assert r["render"]["data_uri"].startswith("data:image/png;base64,")
    assert base64.b64decode(r["render"]["data_uri"].split(",", 1)[1]).startswith(b"\x89PNG")
    assert r["blueprint"]["svg"] == "<svg></svg>"
    out_dir = Path(r["out_dir"])
    assert out_dir.is_dir() and (out_dir / "model.sculta").is_file()
    assert str(out_dir).startswith(str(tmp_path / "data" / "outputs" / "3d" / "sculta"))
    assert "part" in out_dir.name


def test_eval_accepts_string_formats_and_no_render(fake_engine: Path):
    r = sc.eval_script({"script": "a = box(1,1,1)", "formats": "stl,obj", "render": False})
    assert r["ok"] is True
    assert [f["kind"] for f in r["files"]] == ["stl", "obj"]
    assert r["render"] is None and r["blueprint"] is None


def test_eval_propagates_engine_error(fake_engine: Path):
    r = sc.eval_script({"script": "x = box(1,1,1) | bevel(rubbish)"})
    assert r["ok"] is False
    assert "rubbish" in r["error"] and r["exit_code"] == 1


def test_eval_rejects_bad_inputs_before_running(fake_engine: Path):
    assert sc.eval_script({"script": ""})["ok"] is False
    assert sc.eval_script({"script": "a = box(1,1,1)", "unit": "km"})["ok"] is False
    assert sc.eval_script({"script": "a = box(1,1,1)", "formats": ["exe"]})["ok"] is False


def test_eval_writes_unique_output_dirs(fake_engine: Path):
    a = sc.eval_script({"script": "a = box(1,1,1)", "format": None, "formats": [], "render": False})
    b = sc.eval_script({"script": "a = box(1,1,1)", "formats": [], "render": False})
    assert a["ok"] and b["ok"] and a["out_dir"] != b["out_dir"]


def test_lint_clean_and_findings(fake_engine: Path):
    r = sc.lint_script({"script": "a = box(1,1,1)"})
    assert r["ok"] is True and r["clean"] is True and r["findings"] == []


def test_inspect_native(fake_engine: Path, tmp_path: Path):
    g = tmp_path / "m.glb"
    g.write_bytes(b"glb")
    r = sc.inspect_model({"path": str(g)})
    assert r["ok"] is True and r["features"]["bbox_max"] == [1, 1, 1]


def test_inspect_requires_native_binary(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setattr(sc, "find_sculta", lambda: {"kind": "npx", "cmd": ["npx"], "path": "npx", "version": "x"})
    g = tmp_path / "m.glb"
    g.write_bytes(b"glb")
    r = sc.inspect_model({"path": str(g)})
    assert r["ok"] is False and "inspect" in r["error"]


def test_spec_reference_and_topics(fake_engine: Path):
    r = sc.spec()
    assert r["ok"] is True and r["text"].startswith("Sculta-Pipe") and r["topic"] == ""
    assert sc.spec("deform")["topic"] == "deform"
    bad = sc.spec("nope")
    assert bad["ok"] is False


def test_process_runner_handles_timeout(fake_engine: Path, monkeypatch: pytest.MonkeyPatch):
    def boom(*a, **k):
        raise sc.subprocess.TimeoutExpired(cmd="sculta", timeout=1)
    monkeypatch.setattr(sc.subprocess, "run", boom)
    rc, out, err = sc._run(["eval"], 1)
    assert rc == 124 and "超时" in err


# ---------------------------------------------------------------------------
# install: archive extraction safety + checksum handling (offline)
# ---------------------------------------------------------------------------


def test_extract_members_ignores_traversal_and_other_files(tmp_path: Path):
    import io
    import tarfile
    import zipfile

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in [("sculta", b"BIN"), ("sculta-mcp", b"MCP"),
                           ("docs/readme.md", b"hi"), ("../../etc/evil", b"x")]:
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
    dest = tmp_path / "out"
    dest.mkdir()
    written = sc._extract_members(buf.getvalue(), "tar.gz", dest)
    assert sorted(written) == ["sculta", "sculta-mcp"]
    assert (dest / "sculta").read_bytes() == b"BIN"
    assert not (tmp_path / "etc").exists() and not (dest / "evil").exists()

    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w") as zf:
        zf.writestr("release/sculta.exe", b"WIN")
        zf.writestr("release/notes.txt", b"n")
    dest2 = tmp_path / "out2"
    dest2.mkdir()
    written2 = sc._extract_members(zbuf.getvalue(), "zip", dest2)
    assert written2 == ["sculta.exe"]
    assert (dest2 / "sculta.exe").read_bytes() == b"WIN"


def test_install_verifies_sha256_and_installs(fake_engine: Path, tmp_path: Path,
                                                monkeypatch: pytest.MonkeyPatch):
    import hashlib
    import io
    import tarfile

    monkeypatch.setenv("KEVRAI_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setattr(sc.shutil, "which", lambda name: None)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        ti = tarfile.TarInfo("sculta")
        ti.size = 4
        tf.addfile(ti, io.BytesIO(b"BIN!"))
    blob = buf.getvalue()
    asset = sc.release_asset()[0]
    digest = hashlib.sha256(blob).hexdigest()
    seen = []

    def fake_download(url, limit=sc.MAX_DOWNLOAD_BYTES):
        seen.append(url)
        if url.endswith(".sha256"):
            return f"0000  sculta-server-x.tar.gz\n{digest}  {asset}\n".encode()
        return blob

    monkeypatch.setattr(sc, "_download", fake_download)
    # Make fake binary executable so status() reports it
    r = sc.install()
    assert r["ok"] is True and r["installed_now"] is True, r
    assert r["sha256"] == digest
    assert any(u.endswith(asset) for u in seen)
    installed = tmp_path / "data" / "engines" / "sculta" / "sculta"
    assert installed.is_file() and os.access(installed, os.X_OK)

    # Tampered checksum must abort
    def bad_download(url, limit=sc.MAX_DOWNLOAD_BYTES):
        if url.endswith(".sha256"):
            return f"{'f' * 64}  {asset}\n".encode()
        return blob
    monkeypatch.setattr(sc, "_download", bad_download)
    r2 = sc.install()
    assert r2["ok"] is False and "SHA-256" in r2["error"]


# ---------------------------------------------------------------------------
# HTTP routes
# ---------------------------------------------------------------------------


def _client():
    from fastapi.testclient import TestClient

    from app.main import app
    return TestClient(app)


def test_routes_roundtrip(fake_engine: Path, tmp_path: Path):
    c = _client()
    st = c.get("/api/sculta/status", params={"force": "true"}).json()
    assert st["kind"] == "native"
    r = c.post("/api/sculta/eval", json={"script": "a = box(1,1,1)", "formats": ["glb"], "size": 99999})
    body = r.json()
    assert r.status_code == 200 and body["ok"] is True
    assert c.post("/api/sculta/lint", json={"script": "a = box(1,1,1)"}).json()["clean"] is True
    assert c.get("/api/sculta/spec").json()["ok"] is True
    bad = c.post("/api/sculta/eval", json={"script": "x = rubbish"}).json()
    assert bad["ok"] is False
    g = Path(body["files"][0]["path"])
    ins = c.post("/api/sculta/inspect", json={"path": str(g)}).json()
    assert ins["ok"] is True


# ---------------------------------------------------------------------------
# real engine (skipped when not installed)
# ---------------------------------------------------------------------------


def _real_available() -> bool:
    return bool(sc.find_sculta()["kind"])


@pytest.mark.skipif(not _real_available(), reason="Sculta CLI not installed locally")
def test_real_engine_flange_all_formats(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("KEVRAI_DATA_ROOT", str(tmp_path))
    r = sc.eval_script({"script": sc.PRESETS[0]["script"], "formats": list(sc.MESH_FORMATS),
                        "render": True, "draw": True, "name": "flange"})
    assert r["ok"] is True, r.get("error")
    sizes = {f["kind"]: f["size_bytes"] for f in r["files"]}
    assert set(sizes) >= {"glb", "stl", "step", "3mf", "obj", "png", "svg"}
    assert all(v > 100 for v in sizes.values())
    assert r["parts"]["flange"]["watertight"] is True
    assert r["lint"]["clean"] is True


@pytest.mark.skipif(not _real_available(), reason="Sculta CLI not installed locally")
def test_real_engine_presets_lint_clean(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("KEVRAI_DATA_ROOT", str(tmp_path))
    for preset in sc.PRESETS:
        r = sc.lint_script({"script": preset["script"], "scene": preset["scene"]})
        assert r["ok"] is True, preset["id"]
        assert r["clean"] is True and r["findings"] == [], preset["id"]


@pytest.mark.skipif(not _real_available(), reason="Sculta CLI not installed locally")
def test_real_engine_bad_script(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("KEVRAI_DATA_ROOT", str(tmp_path))
    r = sc.eval_script({"script": "x = box(1,1,1) | bevel(rubbish)"})
    assert r["ok"] is False and "rubbish" in r["error"]
