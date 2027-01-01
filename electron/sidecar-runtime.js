// electron/sidecar-runtime.js — locate and verify downloadable sidecar runtimes.
//
// The default installer stays small: Electron + renderer + catalog only.  The
// Python sidecar (PyInstaller onedir bundle) is published per platform/arch as
// a release asset and downloaded on first run into
// <userData>/runtimes/sidecar/<runtimeVersion>/<platform>-<arch>/.
//
// Runtime versions are intentionally independent from the app version: an app
// update reuses the already-installed runtime unless the required runtime
// version changes.  This module is pure Node (no electron imports) so it can be
// unit-tested.

"use strict";

const fs = require("node:fs");
const path = require("node:path");
const crypto = require("node:crypto");

const MANIFEST_FILE = "sidecar-manifest.json";
const GITHUB_REPO = "Bullobis/kevrai-omni";
const MIRROR_PREFIXES = ["", "https://gh-proxy.com/", "https://ghproxy.net/"];

function platformKey(platform = process.platform, arch = process.arch) {
  return `${platform}-${arch}`;
}

function runtimeExeName(platform = process.platform) {
  return platform === "win32" ? "sidecar.exe" : "sidecar";
}

function runtimeRoot(userDataDir, version, platform = process.platform, arch = process.arch) {
  return path.join(userDataDir, "runtimes", "sidecar", String(version), platformKey(platform, arch));
}

function runtimeExePath(userDataDir, version, platform = process.platform, arch = process.arch) {
  return path.join(runtimeRoot(userDataDir, version, platform, arch), runtimeExeName(platform));
}

function releaseTag(version) {
  const v = String(version || "").replace(/^v/, "");
  return `v${v}`;
}

function releaseBase(version, repo = GITHUB_REPO) {
  return `https://github.com/${repo}/releases/download/${releaseTag(version)}/`;
}

function normalizeBase(base) {
  const s = String(base || "").trim();
  return s.endsWith("/") ? s : s + "/";
}

function manifestCandidates({ version, repo = GITHUB_REPO, mirrorPrefixes = MIRROR_PREFIXES, feedBase = "" }) {
  if (feedBase) return [normalizeBase(feedBase)];
  const base = releaseBase(version, repo);
  const seen = new Set();
  const out = [];
  for (const prefix of mirrorPrefixes) {
    const full = `${prefix}${base}`.replace(/([^:])\/{2,}/g, "$1/");
    if (seen.has(full)) continue;
    seen.add(full);
    out.push(full);
  }
  return out;
}

function selectRuntimeAsset(manifest, version, platform = process.platform, arch = process.arch) {
  const key = platformKey(platform, arch);
  const runtimes = manifest && typeof manifest === "object" ? manifest.runtimes : null;
  const runtime = runtimes && runtimes[String(version)];
  if (!runtime) throw new Error(`sidecar runtime ${version} is not listed in ${MANIFEST_FILE}`);
  const asset = runtime.platforms && runtime.platforms[key];
  if (!asset) throw new Error(`sidecar runtime ${version} has no build for ${key}`);
  const file = String(asset.file || asset.url || "").trim();
  const sha256 = String(asset.sha256 || "").trim().toLowerCase();
  if (!file) throw new Error(`sidecar runtime ${version} ${key}: missing file`);
  if (!/^[0-9a-f]{64}$/.test(sha256)) throw new Error(`sidecar runtime ${version} ${key}: invalid sha256`);
  const size = Number(asset.size);
  const extra = [];
  for (const raw of [].concat(asset.urls || [], asset.mirrors || [])) {
    const u = String(raw || "").trim();
    if (/^https:\/\//i.test(u) && !extra.includes(u)) extra.push(u);
  }
  return {
    version: String(version),
    key,
    file,
    urls: extra,
    sha256,
    size: Number.isFinite(size) && size > 0 ? size : null,
  };
}

function resolveAssetUrls(asset, baseCandidates) {
  const out = [];
  const add = (u) => { if (u && !out.includes(u)) out.push(u); };
  for (const u of Array.isArray(asset.urls) ? asset.urls : []) {
    if (/^https:\/\//i.test(u)) add(u);
  }
  if (/^https:\/\//i.test(asset.file)) {
    add(asset.file);
  } else {
    for (const base of baseCandidates) add(normalizeBase(base) + asset.file);
  }
  return out;
}

function isSafeTarEntry(entry) {
  const raw = String(entry || "").replace(/\0/g, "");
  if (!raw) return false;
  const normalized = raw.replace(/\\/g, "/");
  if (normalized.startsWith("/")) return false;
  if (/^[A-Za-z]:/.test(normalized)) return false;
  const parts = normalized.split("/");
  if (parts.some((p) => p === "..")) return false;
  return true;
}

function validateTarEntries(entries) {
  const bad = [];
  for (const entry of entries) {
    const line = String(entry || "").replace(/^\r$/, "");
    if (!line) continue;
    if (!isSafeTarEntry(line)) bad.push(line);
  }
  if (bad.length) {
    throw new Error(`unsafe sidecar archive entry: ${bad.slice(0, 3).join(", ")}`);
  }
  return true;
}

function sha256File(file) {
  return new Promise((resolve, reject) => {
    const hash = crypto.createHash("sha256");
    const stream = fs.createReadStream(file);
    stream.on("error", reject);
    stream.on("data", (chunk) => hash.update(chunk));
    stream.on("end", () => resolve(hash.digest("hex")));
  });
}

function fileSize(file) {
  try { return fs.statSync(file).size; } catch (_) { return -1; }
}

function findExtractedRuntimeDir(stagingDir, platform = process.platform) {
  const exe = runtimeExeName(platform);
  const rootExe = path.join(stagingDir, exe);
  try {
    if (fs.existsSync(rootExe) && fs.statSync(rootExe).isFile()) return stagingDir;
  } catch (_) {}
  let entries = [];
  try { entries = fs.readdirSync(stagingDir, { withFileTypes: true }); } catch (_) { return null; }
  for (const ent of entries) {
    if (!ent.isDirectory()) continue;
    const child = path.join(stagingDir, ent.name);
    const candidate = path.join(child, exe);
    try {
      if (fs.existsSync(candidate) && fs.statSync(candidate).isFile()) return child;
    } catch (_) {}
  }
  return null;
}

module.exports = {
  MANIFEST_FILE,
  GITHUB_REPO,
  MIRROR_PREFIXES,
  platformKey,
  runtimeExeName,
  runtimeRoot,
  runtimeExePath,
  releaseTag,
  releaseBase,
  normalizeBase,
  manifestCandidates,
  selectRuntimeAsset,
  resolveAssetUrls,
  isSafeTarEntry,
  validateTarEntries,
  sha256File,
  fileSize,
  findExtractedRuntimeDir,
};
