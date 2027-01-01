"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const rt = require("../sidecar-runtime");

test("runtime paths are versioned per runtime, platform and arch", () => {
  const root = rt.runtimeRoot("/data", "4.19.9", "linux", "x64");
  assert.equal(root, path.join("/data", "runtimes", "sidecar", "4.19.9", "linux-x64"));
  assert.equal(rt.runtimeExeName("win32"), "sidecar.exe");
  assert.equal(rt.runtimeExeName("linux"), "sidecar");
  assert.equal(rt.runtimeExePath("/data", "4.19.9", "win32", "x64"),
    path.join("/data", "runtimes", "sidecar", "4.19.9", "win32-x64", "sidecar.exe"));
});

test("manifest candidates include github and both mirrors", () => {
  const bases = rt.manifestCandidates({ version: "4.19.9" });
  assert.equal(bases.length, 3);
  assert.match(bases[0], /^https:\/\/github\.com\/Bullobis\/kevrai-omni\/releases\/download\/v4\.19\.9\/$/);
  assert.match(bases[1], /^https:\/\/gh-proxy\.com\/https:\/\/github\.com\//);
  assert.match(bases[2], /^https:\/\/ghproxy\.net\/https:\/\/github\.com\//);
});

test("custom runtime feed overrides mirrors", () => {
  const bases = rt.manifestCandidates({ version: "4.19.9", feedBase: "https://cdn.example.com/kevrai" });
  assert.deepEqual(bases, ["https://cdn.example.com/kevrai/"]);
});

test("selectRuntimeAsset reads the requested runtime version and platform", () => {
  const manifest = {
    schema: 1,
    runtimes: {
      "4.19.9": {
        platforms: {
          "linux-x64": {
            file: "sidecar-4.19.9-linux-x64.tar.gz",
            sha256: "a".repeat(64),
            size: 12345,
          },
        },
      },
    },
  };
  const asset = rt.selectRuntimeAsset(manifest, "4.19.9", "linux", "x64");
  assert.equal(asset.file, "sidecar-4.19.9-linux-x64.tar.gz");
  assert.equal(asset.key, "linux-x64");
  assert.equal(asset.size, 12345);
  assert.throws(() => rt.selectRuntimeAsset(manifest, "4.20.0", "linux", "x64"), /not listed/);
  assert.throws(() => rt.selectRuntimeAsset(manifest, "4.19.9", "win32", "x64"), /no build/);
});

test("selectRuntimeAsset rejects a malformed sha256", () => {
  const manifest = { runtimes: { "1": { platforms: { "linux-x64": { file: "x.tar.gz", sha256: "nope" } } } } };
  assert.throws(() => rt.selectRuntimeAsset(manifest, "1", "linux", "x64"), /invalid sha256/);
});

test("resolveAssetUrls keeps absolute URLs and prefixes relative ones", () => {
  const bases = ["https://a.example/r/", "https://b.example/r/"];
  assert.deepEqual(rt.resolveAssetUrls({ file: "sidecar.tar.gz" }, bases), [
    "https://a.example/r/sidecar.tar.gz",
    "https://b.example/r/sidecar.tar.gz",
  ]);
  assert.deepEqual(rt.resolveAssetUrls({ file: "https://cdn.example/x.tar.gz" }, bases), [
    "https://cdn.example/x.tar.gz",
  ]);
});

test("tar entry validation blocks traversal and absolute paths", () => {
  assert.equal(rt.validateTarEntries(["./sidecar", "./_internal/lib.so", "."]), true);
  assert.throws(() => rt.validateTarEntries(["./sidecar", "../../etc/passwd"]), /unsafe/);
  assert.throws(() => rt.validateTarEntries(["/etc/passwd"]), /unsafe/);
  assert.throws(() => rt.validateTarEntries(["C:\\Windows\\evil.dll"]), /unsafe/);
});

test("findExtractedRuntimeDir accepts root and single nested folder layouts", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "kevrai-rt-test-"));
  try {
    fs.writeFileSync(path.join(tmp, "sidecar"), "x");
    assert.equal(rt.findExtractedRuntimeDir(tmp, "linux"), tmp);

    const nested = fs.mkdtempSync(path.join(os.tmpdir(), "kevrai-rt-nested-"));
    try {
      fs.mkdirSync(path.join(nested, "sidecar-4.19.9"));
      fs.writeFileSync(path.join(nested, "sidecar-4.19.9", "sidecar.exe"), "x");
      assert.equal(rt.findExtractedRuntimeDir(nested, "win32"), path.join(nested, "sidecar-4.19.9"));
    } finally { fs.rmSync(nested, { recursive: true, force: true }); }
  } finally { fs.rmSync(tmp, { recursive: true, force: true }); }
});

test("sha256File hashes file contents", async () => {
  const f = path.join(os.tmpdir(), `kevrai-sha-${process.pid}.txt`);
  fs.writeFileSync(f, "abc");
  try { assert.equal(await rt.sha256File(f), "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"); }
  finally { fs.rmSync(f, { force: true }); }
});

test('resolveAssetUrls prefers CDN mirrors and keeps release fallbacks', () => {
  const asset = rt.selectRuntimeAsset({
    runtimes: {
      '4.19.9': {
        platforms: {
          'linux-x64': {
            file: 'sidecar-4.19.9-linux-x64.tar.gz',
            urls: ['https://cdn.example.com/sidecar.tar.gz', 'http://insecure.example.com/x'],
            sha256: 'a'.repeat(64),
            size: 123,
          },
        },
      },
    },
  }, '4.19.9', 'linux', 'x64');
  const urls = rt.resolveAssetUrls(asset, ['https://github.com/a/b/releases/download/v4.19.9/']);
  assert.deepEqual(urls, [
    'https://cdn.example.com/sidecar.tar.gz',
    'https://github.com/a/b/releases/download/v4.19.9/sidecar-4.19.9-linux-x64.tar.gz',
  ]);
});
