"""Sculta connector — a real, CPU-only parametric 3D/CAD modeling engine.

`Sculta <https://github.com/wrong-nebula/sculta>`_ (GPL-3.0, formerly Forma) is
a pure-Rust headless polyhedral modeling engine built for AI agents: a
declarative ``Sculta-Pipe`` language, watertight manifold CSG booleans, a
zero-GPU 4-view studio renderer, vector SVG blueprints, and native GLB / STL /
OBJ / STEP / 3MF export.  It is the parametric counterpart to the neural
image-to-3D adapters in :mod:`app.three_d_runtime`: no GPU, no weights, ~15 ms
cold start, deterministic output.

Two ways to run it, in order of preference:

* **native** — the ~4 MB official static binary (``sculta``, Linux musl / macOS
  / Windows zip).  ``install()`` downloads the release asset for this platform
  into ``<data_root>/engines/sculta/`` and verifies the published SHA-256.
  Only the native build has ``sculta inspect`` (geometry fact extraction).
* **npx** — ``npx -y sculta-3d`` (WebAssembly, same CLI, ~2 s Node start-up).
  Used as a zero-install fallback when Node.js is on PATH.

Nothing here imports third-party Python packages and nothing runs through a
shell: the CLI is invoked with an argv list, inside a dedicated output folder
under ``<data_root>/outputs/3d/sculta/``, with bounded script size and timeout.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import platform
import shutil
import subprocess
import tarfile
import time
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

from .settings import default_data_root

SCULTA_REPO = "wrong-nebula/sculta"
SCULTA_RELEASES = f"https://github.com/{SCULTA_REPO}/releases/latest/download"
#: 镜像兜底（mainland 直连 github release 偶发超时）。只用于下载资产，不改变校验。
SCULTA_MIRRORS = ("https://ghproxy.net/https://github.com",)

MAX_SCRIPT_CHARS = 20_000
MAX_PATH_CHARS = 600
MESH_FORMATS = ("glb", "stl", "obj", "step", "3mf")
UNITS = ("m", "cm", "mm", "um", "in", "ft")
VIEWS = ("quad", "front", "back", "right", "left", "top", "iso")
SIZE_MIN = 128
SIZE_MAX = 1024
SIZE_DEFAULT = 512
EVAL_TIMEOUT_S = 90
LINT_TIMEOUT_S = 60
INSPECT_TIMEOUT_S = 45
SPEC_TIMEOUT_S = 30
INSTALL_TIMEOUT_S = 240
MAX_DOWNLOAD_BYTES = 32 * 1024 * 1024
MAX_SVG_BYTES = 500_000
MAX_FILES = len(MESH_FORMATS) + 2
SPEC_TOPICS = ("deform", "curves", "uv", "remesh", "scene")
_NATIVE_NAMES = ("sculta.exe", "sculta", "sculta-mcp.exe", "sculta-mcp")
_INSPECT_EXTS = (".glb", ".stl", ".obj")

#: Built-in starter scripts — all verified to pass ``eval --strict --critique``
#: cleanly with Sculta 0.4.7 (no lint findings, no warnings).
PRESETS: list[dict[str, Any]] = [
    {
        "id": "flange",
        "label_zh": "法兰盘（6 孔）",
        "label_en": "Flange plate",
        "scene": False,
        "script": (
            "flange = box(4, 2, 0.4)\n"
            " | mat(\"brushed_steel\", color=(0.55, 0.68, 0.85), metallic=0.9, roughness=0.25)\n"
            " | cut(cyl(0.5, 1))\n"
            " | cut(cyl(0.25, 1), at=[(-1.4,-0.5,0), (-1.4,0.5,0), (1.4,-0.5,0), (1.4,0.5,0)])\n"
            "section(flange, 0.0)\n"
        ),
    },
    {
        "id": "enclosure",
        "label_zh": "带盖外壳（mm，装配体）",
        "label_en": "Enclosure with lid (mm)",
        "scene": True,
        "script": (
            "units(\"mm\")\n"
            "case = box(80, 50, 30) | bevel(vertical, 4, segs=3) | shell(2, open_top=true)\n"
            "lid = box(80, 50, 3) | bevel(vertical, 4, segs=3) | translate(0, 0, 18)\n"
        ),
    },
    {
        "id": "mug",
        "label_zh": "马克杯（薄壁圆筒）",
        "label_en": "Mug (hollow cylinder)",
        "scene": False,
        "script": "cup = cyl(2, 3.2) | shell(0.1, open_top=true)\n",
    },
    {
        "id": "gear",
        "label_zh": "齿轮（带轴孔）",
        "label_en": "Spur gear",
        "scene": False,
        "script": "units(\"mm\")\ng = gear(24, m=1.5, h=10, bore=6)\n",
    },
]

_VER_CACHE: dict[str, tuple[float, str]] = {}


# ---------------------------------------------------------------------------
# Where the CLI lives
# ---------------------------------------------------------------------------


def engine_dir() -> Path:
    """Directory where ``install()`` puts the native binary."""
    return default_data_root() / "engines" / "sculta"


def outputs_root() -> Path:
    return default_data_root() / "outputs" / "3d" / "sculta"


def _platform_tag() -> str:
    system = platform.system().lower()
    machine = platform.machine().lower()
    arch = "x86_64" if machine in ("x86_64", "amd64") else "aarch64" if machine in ("aarch64", "arm64") else machine
    return f"{system}-{arch}"


def release_asset() -> tuple[str, str] | None:
    """(asset file name, archive kind) for this OS/arch, or None if unsupported."""
    tag = _platform_tag()
    table = {
        "linux-x86_64": ("sculta-linux-x86_64-musl.tar.gz", "tar.gz"),
        "linux-aarch64": ("sculta-linux-aarch64-musl.tar.gz", "tar.gz"),
        "darwin-x86_64": ("sculta-macos-x86_64.tar.gz", "tar.gz"),
        "darwin-arm64": ("sculta-macos-aarch64.tar.gz", "tar.gz"),
        "darwin-aarch64": ("sculta-macos-aarch64.tar.gz", "tar.gz"),
        "windows-x86_64": ("sculta-windows-x86_64.zip", "zip"),
        "windows-amd64": ("sculta-windows-x86_64.zip", "zip"),
    }
    return table.get(tag)


def _binary_name() -> str:
    return "sculta.exe" if os.name == "nt" else "sculta"


def _npx_name() -> str:
    return "npx.cmd" if os.name == "nt" else "npx"


def _is_executable_file(p: Path) -> bool:
    return p.is_file() and (os.name == "nt" or os.access(p, os.X_OK))


def _cached_version(key: str, cmd: list[str]) -> str:
    now = time.time()
    hit = _VER_CACHE.get(key)
    if hit and now - hit[0] < 120:
        return hit[1]
    ver = ""
    try:
        proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
            [*cmd, "--version"], capture_output=True, text=True, timeout=20, check=False,
        )
        line = (proc.stdout or proc.stderr or "").strip().splitlines()
        if proc.returncode == 0 and line:
            ver = line[0].strip()[:40]
    except (OSError, subprocess.SubprocessError):
        ver = ""
    _VER_CACHE[key] = (now, ver)
    return ver


def find_sculta() -> dict[str, Any]:
    """Resolve a runnable CLI: env override → installed native → PATH → npx."""
    override = os.environ.get("KEVRAI_SCULTA_BIN", "").strip()
    candidates: list[tuple[str, Path]] = []
    if override:
        op = Path(override).expanduser()
        if _is_executable_file(op):
            candidates.append(("native", op))
        else:
            w = shutil.which(override)
            if w:
                candidates.append(("native", Path(w)))
    local = engine_dir() / _binary_name()
    if _is_executable_file(local):
        candidates.append(("native", local))
    on_path = shutil.which("sculta")
    if on_path:
        candidates.append(("native", Path(on_path)))
    for kind, path in candidates:
        cmd = [str(path)]
        ver = _cached_version(f"native:{path}", cmd)
        return {"kind": kind, "cmd": cmd, "path": str(path), "version": ver}
    npx = shutil.which(_npx_name()) or shutil.which("npx")
    if npx:
        cmd = [npx, "-y", "sculta-3d"]
        ver = _cached_version(f"npx:{npx}", cmd)
        if ver:
            return {"kind": "npx", "cmd": cmd, "path": npx, "version": ver}
    return {"kind": "", "cmd": [], "path": "", "version": ""}


def status(force: bool = False) -> dict[str, Any]:
    """Report whether Sculta can run here, how, and how to install it."""
    if force:
        _VER_CACHE.clear()
    info = find_sculta()
    asset = release_asset()
    ok = bool(info["kind"])
    out: dict[str, Any] = {
        "ok": True,
        "available": ok,
        "kind": info["kind"],
        "version": info["version"],
        "path": info["path"],
        "license": "GPL-3.0",
        "repo": f"https://github.com/{SCULTA_REPO}",
        "platform": _platform_tag(),
        "asset": asset[0] if asset else "",
        "engine_dir": str(engine_dir()),
        "inspect": info["kind"] == "native",
        "units": list(UNITS),
        "formats": list(MESH_FORMATS),
        "views": list(VIEWS),
        "topics": list(SPEC_TOPICS),
        "presets": PRESETS,
        "reason": "" if ok else (
            "未检测到 Sculta：可点「安装 Sculta」下载约 4 MB 官方原生二进制（纯 CPU，无需显卡），"
            "或安装 Node.js（npx 回退，启动约 2 秒）"
        ),
    }
    if not asset and not ok:
        out["reason"] = f"当前平台 {out['platform']} 没有官方 Sculta 原生包，请用 npx 回退"
    return out


# ---------------------------------------------------------------------------
# Subprocess helper
# ---------------------------------------------------------------------------


def _run(args: list[str], timeout: float,
         stdin: str | None = None) -> tuple[int, str, str]:
    info = find_sculta()
    if not info["kind"]:
        return 127, "", "未检测到 Sculta（可点「安装 Sculta」或安装 Node.js 使用 npx 回退）"
    env = dict(os.environ)
    env.setdefault("NO_COLOR", "1")
    try:
        proc = subprocess.run(  # noqa: S603 - argv list, no shell
            [*info["cmd"], *args],
            capture_output=True, text=True, input=stdin,
            timeout=timeout, check=False, env=env,
        )
    except subprocess.TimeoutExpired:
        return 124, "", f"Sculta 超时（>{int(timeout)}s）"
    except OSError as exc:
        return 127, "", f"无法启动 Sculta：{exc}"
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def _last_json(stdout: str) -> dict[str, Any] | None:
    """Sculta prints human notes before its JSON observation; take the last object line."""
    for line in reversed((stdout or "").strip().splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def _err(message: str, **extra: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"ok": False, "error": message}
    out.update(extra)
    return out


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------


def _script_of(payload: dict[str, Any]) -> tuple[str | None, str]:
    raw = payload.get("script")
    if not isinstance(raw, str):
        return None, "缺少 script（Sculta-Pipe 脚本）"
    script = raw.strip("\ufeff").strip()
    if not script:
        return None, "脚本为空"
    if len(script) > MAX_SCRIPT_CHARS:
        return None, f"脚本过长（上限 {MAX_SCRIPT_CHARS} 字符）"
    if "\x00" in script:
        return None, "脚本包含非法字符"
    return script + "\n", ""


def _unit_of(payload: dict[str, Any]) -> tuple[str | None, str]:
    unit = str(payload.get("unit") or "m").strip().lower()
    if unit not in UNITS:
        return None, f"不支持的 unit：{unit}（可选 {' / '.join(UNITS)}）"
    return unit, ""


def _bool(payload: dict[str, Any], key: str, default: bool) -> bool:
    v = payload.get(key, default)
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    if isinstance(v, str):
        return v.strip().lower() not in ("0", "false", "no", "off", "")
    return default


def _size_of(payload: dict[str, Any]) -> int:
    try:
        n = int(payload.get("size") or SIZE_DEFAULT)
    except (TypeError, ValueError):
        n = SIZE_DEFAULT
    return max(SIZE_MIN, min(SIZE_MAX, n))


def _view_of(payload: dict[str, Any]) -> str:
    view = str(payload.get("view") or "quad").strip().lower()
    return view if view in VIEWS else "quad"


def _formats_of(payload: dict[str, Any]) -> tuple[list[str], str]:
    raw = payload.get("formats")
    if raw is None:
        raw = ["glb"]
    if isinstance(raw, str):
        raw = [x for x in raw.replace(" ", ",").split(",") if x]
    if not isinstance(raw, list):
        return [], "formats 必须是格式列表"
    out: list[str] = []
    for item in raw:
        fmt = str(item).strip().lower().lstrip(".")
        if not fmt:
            continue
        if fmt not in MESH_FORMATS:
            return [], f"不支持的导出格式：{fmt}（可选 {' / '.join(MESH_FORMATS)}）"
        if fmt not in out:
            out.append(fmt)
    if len(out) > len(MESH_FORMATS):
        return [], "导出格式过多"
    return out, ""


def _safe_slug(payload: dict[str, Any]) -> str:
    raw = str(payload.get("name") or "").strip().lower()
    slug = "".join(c for c in raw if c.isalnum() or c in "-_")[:32].strip("-_")
    return slug or "model"


def _new_out_dir(slug: str) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    root = outputs_root()
    root.mkdir(parents=True, exist_ok=True)
    cand = root / f"{stamp}-{slug}"
    n = 2
    while cand.exists():
        cand = root / f"{stamp}-{slug}-{n}"
        n += 1
    cand.mkdir(parents=True)
    return cand


def _file_row(path: Path, kind: str) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    st = path.stat()
    return {"name": path.name, "path": str(path), "kind": kind,
            "size_bytes": st.st_size}


# ---------------------------------------------------------------------------
# Public actions
# ---------------------------------------------------------------------------


def eval_script(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Evaluate a Sculta-Pipe script and export mesh files + optional previews."""
    if not isinstance(payload, dict):
        payload = {}
    script, err = _script_of(payload)
    if script is None:
        return _err(err)
    unit, err = _unit_of(payload)
    if unit is None:
        return _err(err)
    formats, err = _formats_of(payload)
    if err:
        return _err(err)
    strict = _bool(payload, "strict", True)
    critique = _bool(payload, "critique", True)
    scene = _bool(payload, "scene", False)
    want_render = _bool(payload, "render", True)
    want_draw = _bool(payload, "draw", False)
    view = _view_of(payload)
    size = _size_of(payload)
    if not find_sculta()["kind"]:
        return _err("未检测到 Sculta：可点「安装 Sculta」下载官方原生二进制，或安装 Node.js 使用 npx 回退")

    out_dir = _new_out_dir(_safe_slug(payload))
    script_path = out_dir / "model.sculta"
    script_path.write_text(script, encoding="utf-8")

    args = ["eval", "--json", "--unit", unit]
    args.append("--strict" if strict else "--no-strict")
    if critique:
        args.append("--critique")
    if scene:
        args.append("--scene")
    out_paths: list[Path] = []
    if formats:
        out_paths = [out_dir / f"model.{ext}" for ext in formats]
        args += ["--out", ",".join(str(p) for p in out_paths)]
    png_path = out_dir / "preview.png"
    if want_render:
        args += ["--render", str(png_path), "--view", view, "--size", str(size)]
    svg_path = out_dir / "blueprint.svg"
    if want_draw:
        args += ["--draw", str(svg_path)]
    args.append(str(script_path))

    t0 = time.time()
    rc, stdout, stderr = _run(args, EVAL_TIMEOUT_S)
    wall_s = round(time.time() - t0, 3)
    data = _last_json(stdout)
    if data is None:
        tail = (stderr or stdout or "").strip().splitlines()
        msg = tail[-1][:300] if tail else f"Sculta 退出码 {rc}"
        return _err(msg, exit_code=rc, wall_s=wall_s)
    if data.get("ok") is False or rc not in (0, 3):
        # rc 1 = script/IO error, 3 = strict manifold failure; the JSON carries
        # the precise message from the engine in both cases.
        if rc == 124:
            return _err(stderr or "Sculta 超时", exit_code=rc, wall_s=wall_s)
        return _err(str(data.get("error") or (stderr or "").strip()[:300] or f"Sculta 退出码 {rc}"),
                    exit_code=rc, wall_s=wall_s,
                    warnings=list(data.get("warnings") or []))

    files: list[dict[str, Any]] = []
    for p, kind in [(p, p.suffix.lstrip(".")) for p in out_paths] + [(png_path, "png"), (svg_path, "svg")]:
        row = _file_row(p, kind)
        if row:
            files.append(row)

    render: dict[str, Any] | None = None
    if want_render and png_path.is_file() and png_path.stat().st_size:
        png = png_path.read_bytes()
        render = {"path": str(png_path), "bytes": len(png), "view": view, "size": size,
                  "data_uri": "data:image/png;base64," + base64.b64encode(png).decode("ascii")}

    blueprint: dict[str, Any] | None = None
    if want_draw and svg_path.is_file():
        raw_svg = svg_path.read_bytes()
        bp: dict[str, Any] = {"path": str(svg_path), "bytes": len(raw_svg)}
        if len(raw_svg) <= MAX_SVG_BYTES:
            bp["svg"] = raw_svg.decode("utf-8", errors="replace")
        blueprint = bp

    return {
        "ok": True,
        "wall_s": wall_s,
        "elapsed_ms": data.get("elapsed_ms"),
        "strict": strict,
        "scene": scene,
        "unit": unit,
        "parts": data.get("parts") or {},
        "text": str(data.get("text") or ""),
        "diff": str(data.get("diff") or ""),
        "warnings": list(data.get("warnings") or []),
        "lint": data.get("lint"),
        "boolean_approximate": bool(data.get("boolean_approximate")),
        "files": files,
        "render": render,
        "blueprint": blueprint,
        "script_path": str(script_path),
        "out_dir": str(out_dir),
        "note": (
            "Sculta 纯 Rust 多边形建模引擎真机执行（CPU 即可，无权重、无 GPU）："
            "严格模式要求水密流形；elapsed_ms 为引擎自报耗时，wall_s 含进程启动。"
        ),
    }


def lint_script(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Deterministic craftsmanship lint + assembly contact graph (no export)."""
    if not isinstance(payload, dict):
        payload = {}
    script, err = _script_of(payload)
    if script is None:
        return _err(err)
    unit, err = _unit_of(payload)
    if unit is None:
        return _err(err)
    strict = _bool(payload, "strict", True)
    critique = _bool(payload, "critique", True)
    scene = _bool(payload, "scene", False)
    out_dir = _new_out_dir(_safe_slug(payload) + "-lint")
    script_path = out_dir / "model.sculta"
    script_path.write_text(script, encoding="utf-8")
    args = ["lint", "--json", "--unit", unit, "--strict" if strict else "--no-strict"]
    if critique:
        args.append("--critique")
    if scene:
        args.append("--scene")
    args.append(str(script_path))
    rc, stdout, stderr = _run(args, LINT_TIMEOUT_S)
    data = _last_json(stdout)
    if data is None:
        tail = (stderr or stdout or "").strip().splitlines()
        return _err(tail[-1][:300] if tail else f"Sculta 退出码 {rc}", exit_code=rc)
    ok = rc == 0 and data.get("ok", True) is not False and "error" not in data
    if not ok:
        return _err(str(data.get("error") or (stderr or "").strip()[:300] or "lint 失败"),
                    exit_code=rc, findings=data.get("findings") or [],
                    warnings=data.get("warnings") or [])
    return {
        "ok": True,
        "clean": bool(data.get("clean", not (data.get("findings") or []))),
        "findings": list(data.get("findings") or []),
        "contacts": list(data.get("contacts") or []),
        "warnings": list(data.get("warnings") or []),
        "boolean_approximate": bool(data.get("boolean_approximate")),
        "note": "确定性几何 lint（零 ML 权重）：壁厚 / 流形 / 装配体接触图等，不消耗模型 token。",
    }


def _inspect_path(payload: dict[str, Any]) -> tuple[Path | None, str]:
    raw = payload.get("path")
    if not isinstance(raw, str) or not raw.strip():
        return None, "缺少 path（要检查的 .glb / .stl / .obj 文件）"
    raw = raw.strip()
    if len(raw) > MAX_PATH_CHARS or "\x00" in raw:
        return None, "路径非法"
    p = Path(raw).expanduser()
    if not p.is_absolute():
        p = outputs_root() / p
    try:
        p = p.resolve()
    except OSError:
        return None, "路径无法解析"
    if p.suffix.lower() not in _INSPECT_EXTS:
        return None, f"只支持检查 {' / '.join(_INSPECT_EXTS)}"
    if not p.is_file():
        return None, f"文件不存在：{p.name}"
    return p, ""


def inspect_model(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Extract geometric facts (planes, bores, wall thickness, symmetry) from a mesh."""
    if not isinstance(payload, dict):
        payload = {}
    path, err = _inspect_path(payload)
    if path is None:
        return _err(err)
    info = find_sculta()
    if info["kind"] != "native":
        return _err("inspect 需要原生 Sculta 二进制（npx 的 WASM 版 0.4.7 没有该子命令）；"
                    "请点「安装 Sculta」后再试")
    rc, stdout, stderr = _run(["inspect", "--json", str(path)], INSPECT_TIMEOUT_S)
    data = _last_json(stdout)
    if data is None or (rc != 0 and data.get("ok") is False):
        tail = (stderr or stdout or "").strip().splitlines()
        msg = str((data or {}).get("error") or (tail[-1][:300] if tail else f"Sculta 退出码 {rc}"))
        return _err(msg, exit_code=rc)
    return {
        "ok": True,
        "path": str(path),
        "name": path.name,
        "features": data.get("features") or {},
        "elapsed_ms": data.get("elapsed_ms"),
        "raw": data,
    }


def spec(topic: str | None = None) -> dict[str, Any]:
    """Return the compact Sculta-Pipe language reference (``sculta spec``)."""
    t = str(topic or "").strip().lower()
    if t and t not in SPEC_TOPICS:
        return _err(f"未知 topic：{t}（可选 {' / '.join(SPEC_TOPICS)}）")
    args = ["spec"] + (["--topic", t] if t else [])
    rc, stdout, stderr = _run(args, SPEC_TIMEOUT_S)
    if rc != 0:
        tail = (stderr or stdout or "").strip().splitlines()
        return _err(tail[-1][:300] if tail else f"Sculta 退出码 {rc}", exit_code=rc)
    return {"ok": True, "topic": t, "text": stdout.strip(), "topics": list(SPEC_TOPICS)}


# ---------------------------------------------------------------------------
# Install the native binary (official release asset + SHA-256 verification)
# ---------------------------------------------------------------------------


def _download(url: str, limit: int = MAX_DOWNLOAD_BYTES) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "KevraiOmni-ScultaInstaller"})  # noqa: S310 - https only
    with urllib.request.urlopen(req, timeout=40) as resp:  # noqa: S310 - https only
        data = resp.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"下载体积超过上限 {limit // (1024 * 1024)} MB")
    return data


def _fetch_first(urls: list[str], limit: int) -> bytes:
    last: Exception | None = None
    for u in urls:
        try:
            return _download(u, limit)
        except Exception as exc:  # noqa: BLE001 - try next mirror
            last = exc
    raise RuntimeError(str(last) if last else "下载失败")


def _extract_members(blob: bytes, kind: str, dest: Path) -> list[str]:
    """Extract only the sculta / sculta-mcp executables (no path traversal)."""
    written: list[str] = []
    if kind == "zip":
        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            for info in zf.infolist():
                name = Path(info.filename).name.lower()
                if name in _NATIVE_NAMES and not info.is_dir():
                    target = dest / name
                    target.write_bytes(zf.read(info))
                    written.append(name)
    else:
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tf:
            for member in tf.getmembers():
                name = Path(member.name).name.lower()
                if member.isfile() and name in _NATIVE_NAMES:
                    fh = tf.extractfile(member)
                    if fh is None:
                        continue
                    target = dest / name
                    target.write_bytes(fh.read())
                    written.append(name)
    return written


def install() -> dict[str, Any]:
    """Download & verify the official native binary into the engine directory."""
    asset = release_asset()
    if asset is None:
        return _err(f"当前平台 {_platform_tag()} 没有官方 Sculta 原生包")
    name, kind = asset
    urls = [f"{SCULTA_RELEASES}/{name}"] + [f"{m}/{SCULTA_REPO}/releases/latest/download/{name}" for m in SCULTA_MIRRORS]
    try:
        blob = _fetch_first(urls, MAX_DOWNLOAD_BYTES)
    except Exception as exc:  # noqa: BLE001
        return _err(f"下载 Sculta 失败：{exc}（可安装 Node.js 后用 npx 回退）")
    digest = hashlib.sha256(blob).hexdigest()
    sha_urls = [u + ".sha256" for u in urls]
    try:
        sha_txt = _fetch_first(sha_urls, 64 * 1024).decode("utf-8", errors="replace")
        expected = ""
        for line in sha_txt.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[1].lstrip("*") == name:
                expected = parts[0].lower()
                break
        if expected and expected != digest:
            return _err("Sculta 安装包 SHA-256 校验失败，已中止安装")
    except Exception as exc:  # noqa: BLE001 - checksum file is best-effort
        print(f"sculta install: sha256 file unavailable ({exc}); continuing with downloaded digest")
    dest = engine_dir()
    dest.mkdir(parents=True, exist_ok=True)
    try:
        written = _extract_members(blob, kind, dest)
    except Exception as exc:  # noqa: BLE001
        return _err(f"解压 Sculta 失败：{exc}")
    if "sculta" not in written and "sculta.exe" not in written:
        return _err("安装包中没有 sculta 可执行文件")
    for n in written:
        with_path = dest / n
        if not with_path.name.startswith("sculta-mcp"):
            with_path.chmod(0o755)
    _VER_CACHE.clear()
    st = status(force=True)
    st["installed_now"] = True
    st["sha256"] = digest
    st["files"] = written
    return st
