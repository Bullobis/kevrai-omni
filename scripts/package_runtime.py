#!/usr/bin/env python3
"""Package the downloadable sidecar runtime for one platform/arch.

The release workflow builds a fresh PyInstaller sidecar, but files in Doubao
Cloud / other CDNs must match the exact archive listed in sidecar-manifest.json.
If runtime-mirrors.json marks a platform archive as ``canonical`` and provides
URLs + sha256 + size, download and verify that archive first and publish it as
the release asset; otherwise build a fresh tar.gz and only attach mirror URLs
whose recorded size/sha256 matches the freshly built archive.

Pure stdlib so it runs on Linux, Windows (Git Bash) and macOS runners.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MIRRORS_FILE = ROOT / "runtime-mirrors.json"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def download(url: str, dest: Path, expected_size: int = 0, timeout: int = 45, attempts: int = 6) -> None:
    """Download ``url`` to ``dest``, resuming partial files and retrying drops.

    GitHub-hosted macOS runners occasionally time out during the TLS handshake
    or receive an early EOF from the domestic CDN.  The client already resumes
    downloads with HTTP Range, so the release builder must do the same instead
    of trusting a single ``urlopen().read()`` stream.
    """
    import time
    last_err = None
    for attempt in range(1, attempts + 1):
        existing = dest.stat().st_size if dest.exists() else 0
        if expected_size and existing == expected_size:
            return
        headers = {"User-Agent": "kevrai-omni-release-builder"}
        mode = "wb"
        if existing > 0:
            headers["Range"] = f"bytes={existing}-"
            mode = "ab"
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as res:
                status = getattr(res, "status", 200)
                if existing > 0 and status != 206:
                    # Server ignored Range and sent the whole file again.
                    existing = 0
                    mode = "wb"
                with dest.open(mode) as out:
                    while True:
                        chunk = res.read(1024 * 1024)
                        if not chunk:
                            break
                        out.write(chunk)
            got = dest.stat().st_size if dest.exists() else 0
            if not expected_size or got == expected_size:
                return
            raise IOError(f"incomplete download: got {got} of {expected_size} bytes")
        except Exception as e:  # noqa: BLE001 - retry transient TLS/EOF failures
            last_err = e
            print(f"canonical runtime download attempt {attempt}/{attempts} failed: {e}", file=sys.stderr)
            if attempt < attempts:
                time.sleep(min(2 * attempt, 8))
    raise IOError(f"download failed after {attempts} attempts: {last_err}")


def mirror_entry(version: str, key: str) -> dict:
    if not MIRRORS_FILE.exists():
        return {}
    data = json.loads(MIRRORS_FILE.read_text(encoding="utf-8"))
    entry = ((data.get("runtimes") or {}).get(version) or {}).get(key) or {}
    if not isinstance(entry, dict):
        return {}
    return entry


def valid_urls(entry: dict) -> list[str]:
    return [str(u).strip() for u in (entry.get("urls") or [])
            if str(u).strip().startswith("https://")]


def verify(path: Path, sha256: str, size: int) -> None:
    actual_size = path.stat().st_size
    if size and actual_size != size:
        raise ValueError(f"size mismatch: expected {size}, got {actual_size}")
    actual_sha = sha256_file(path)
    if sha256 and actual_sha.lower() != str(sha256).lower():
        raise ValueError(f"sha256 mismatch: expected {sha256}, got {actual_sha}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--platform", required=True, choices=["win32", "linux", "darwin"])
    ap.add_argument("--arch", required=True, choices=["x64", "arm64"])
    ap.add_argument("--output-dir", default="runtime-asset")
    args = ap.parse_args()

    pkg = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
    version = str(pkg.get("kevraiSidecarRuntime") or pkg["version"])
    key = f"{args.platform}-{args.arch}"
    asset_name = f"sidecar-{version}-{key}.tar.gz"
    out_dir = (ROOT / args.output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    asset = out_dir / asset_name

    entry = mirror_entry(version, key)
    urls = valid_urls(entry)
    entry_sha = str(entry.get("sha256") or "").strip().lower()
    entry_size = int(entry.get("size") or 0)

    canonical_ok = False
    if entry.get("canonical") and urls and entry_sha and entry_size:
        last_err = None
        for url in urls:
            tmp = asset.with_suffix(asset.suffix + ".part")
            try:
                print(f"downloading canonical runtime from {url}")
                download(url, tmp, expected_size=entry_size)
                verify(tmp, entry_sha, entry_size)
                tmp.replace(asset)
                canonical_ok = True
                print(f"canonical runtime verified: {asset_name} ({entry_size} bytes)")
                break
            except Exception as e:  # noqa: BLE001 - try next mirror
                last_err = e
                try:
                    tmp.unlink()
                except OSError:
                    pass
                print(f"canonical runtime download failed: {url}: {e}", file=sys.stderr)
        if not canonical_ok:
            raise SystemExit(f"canonical runtime unavailable for {key}: {last_err}")

    if not canonical_ok:
        src = ROOT / "python" / "dist" / "sidecar"
        if not src.is_dir():
            raise SystemExit(f"missing frozen sidecar directory: {src}")
        subprocess.run(["tar", "-C", str(src), "-czf", str(asset), "."], check=True)
        print(f"packaged fresh runtime: {asset_name}")

    sha = sha256_file(asset)
    size = asset.stat().st_size
    mirror_urls: list[str] = []
    if urls and entry_sha == sha and entry_size == size:
        mirror_urls = urls
    elif urls:
        print(f"warning: mirror URLs skipped for {key}: recorded sha/size do not match built archive", file=sys.stderr)

    entry_out = {
        "version": version,
        "platform": args.platform,
        "arch": args.arch,
        "file": asset_name,
        "sha256": sha,
        "size": size,
    }
    if mirror_urls:
        entry_out["urls"] = mirror_urls
    (out_dir / "runtime-entry.json").write_text(
        json.dumps(entry_out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(entry_out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
