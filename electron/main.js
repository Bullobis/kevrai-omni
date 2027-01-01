"use strict";
/**
 * Kevrai Omni — Electron main process (hardened).
 *
 * Responsibilities:
 *   - Create the desktop window with strict CSP & locked-down webPreferences.
 *   - Spawn the Python sidecar (FastAPI) as a child process, env-pinned.
 *   - Expose a small, audited IPC surface to the renderer.
 *   - Orchestrate engine / model lifecycle via the sidecar HTTP API.
 *   - Single-instance lock, rotating file logger, graceful shutdown.
 *
 * Security posture (HARD):
 *   - contextIsolation:true, nodeIntegration:false, sandbox:true (locked)
 *   - webview tag disabled, webPreferences locked down
 *   - setWindowOpenHandler always denies new windows
 *   - will-navigate blocked
 *   - All inputs from renderer are re-validated in handlers
 *   - HTML CSP delivered as a response header (defense-in-depth; HTML also
 *     declares a matching meta CSP).
 */

const { app, BrowserWindow, ipcMain, shell, dialog, session, Menu, nativeTheme, screen } = require("electron");
const path = require("node:path");
const fs = require("node:fs");
const fsp = require("node:fs/promises");
const crypto = require("node:crypto");
const { spawn } = require("node:child_process");
const http = require("node:http");
const { URL } = require("node:url");
const windowState = require("./window-state");
const sidecarRuntime = require("./sidecar-runtime");
const { normalizeMeasureArgs } = require("./measure-args");
const { engineRecordsFromFetch } = require("./engine-records.js");
const { normalizeProgress } = require("./download-progress.js");
const { resumePlan, formatDownloadText } = require("./download-resume.js");
const {
  KvService, SlotClient, loadKvConfig, saveKvConfig, normalizeConfig, buildLlamaArgs,
} = require("./kv_cache.js");

// ---------------------------------------------------------------------------
// Constants
// ---------------------------------------------------------------------------

const SIDECAR_PORT = 17890;
const SIDECAR_HOST = "127.0.0.1";
const SIDECAR_HEALTH_TIMEOUT_MS = 30_000;
const SIDECAR_HEALTH_INTERVAL_MS = 2_000;
const SHUTDOWN_TIMEOUT_MS = 5_000;
const ALLOW_DEFAULT = ["huggingface.co", "github.com", "modelscope.cn"];
const SIDECAR_RESTART_MAX = 3;

// Single source for the Electron-side download User-Agent. Previously this was
// hardcoded as "kevrai-omni/2.5.0" in the bootstrap downloader (a stale literal
// that never tracked the real version). app.getVersion() reads package.json and
// is safe to call once the app is ready (these downloads only run after).
function kevraiUserAgent() {
  try { return `kevrai-omni/${app.getVersion()}`; }
  catch (_) { return "kevrai-omni"; }
}

// Packaged: <resources>/python/app/main.py (extraResources).
// Dev (running from repo): <repo>/python/app/main.py — process.resourcesPath
// points into node_modules/electron/dist which has no python dir, and spawn
// would fail with ENOENT on a non-existent cwd.
const SIDECAR_PY = app.isPackaged
  ? path.join(process.resourcesPath, "python", "app", "main.py")
  : path.join(__dirname, "..", "python", "app", "main.py");

// PyInstaller onedir bundle of the sidecar. When present it needs no Python
// interpreter at all.
// Resolution order:
//   1. bundled <resources>/sidecar (old full installer / offline build)
//   2. managed <userData>/runtimes/sidecar/<runtimeVersion>/<platform>-<arch>/
//      (downloaded on first run; survives app updates)
//   3. <repo>/python/dist/sidecar in dev
const PACKAGE_JSON = require("../package.json");

function requiredSidecarRuntimeVersion() {
  const v = String((PACKAGE_JSON && PACKAGE_JSON.kevraiSidecarRuntime) || "").trim();
  return v || String((PACKAGE_JSON && PACKAGE_JSON.version) || "bundled");
}

function bundledSidecarExe() {
  const exe = sidecarRuntime.runtimeExeName();
  const candidate = path.join(process.resourcesPath, "sidecar", exe);
  try { return fs.existsSync(candidate) ? candidate : null; } catch (_) { return null; }
}

function managedSidecarExe() {
  const exe = sidecarRuntime.runtimeExePath(userDataDir(), requiredSidecarRuntimeVersion());
  try { return fs.existsSync(exe) ? exe : null; } catch (_) { return null; }
}

function devSidecarExe() {
  const exe = sidecarRuntime.runtimeExeName();
  const candidate = path.join(__dirname, "..", "python", "dist", "sidecar", exe);
  try { return fs.existsSync(candidate) ? candidate : null; } catch (_) { return null; }
}

function frozenSidecarExe() {
  if (!app.isPackaged) return devSidecarExe();
  return bundledSidecarExe() || managedSidecarExe();
}

function sidecarRuntimeStatus() {
  const version = requiredSidecarRuntimeVersion();
  const bundled = app.isPackaged ? bundledSidecarExe() : null;
  const managed = app.isPackaged ? managedSidecarExe() : null;
  const dev = !app.isPackaged ? devSidecarExe() : null;
  const exe = bundled || managed || dev;
  return {
    required_version: version,
    platform: process.platform,
    arch: process.arch,
    platform_key: sidecarRuntime.platformKey(),
    installed: Boolean(exe),
    source: bundled ? "bundled" : managed ? "managed" : dev ? "dev" : null,
    path: exe || null,
  };
}

// Catalog location passed to a frozen sidecar (its __file__ cannot locate it).
function catalogResourceDir() {
  return app.isPackaged
    ? path.join(process.resourcesPath, "catalog")
    : path.join(__dirname, "..", "catalog");
}

//: 魔搭 (ModelScope) serves its official logo from this CDN. The model market
//: renders it as the source badge, so the host must be allowed in `img-src` —
//: a bare `'self' data:` silently blocked it (verified in a real browser).
const MS_LOGO_ORIGIN = "https://img.alicdn.com";

// Strict CSP for the renderer. Same policy is set as a meta tag in HTML for
// defense-in-depth, but the real enforcement happens here on every response.
const RENDERER_CSP = [
  "default-src 'self'",
  // Renderer talks ONLY to the sidecar (HTTP + WS upgrade). No third-party.
  "connect-src 'self' http://127.0.0.1:17890 ws://127.0.0.1:17890",
  // `img-src` additionally allows the one external image the UI needs (the
  // 魔搭 badge). Deliberately host-pinned rather than a wildcard.
  `img-src 'self' data: blob: ${MS_LOGO_ORIGIN}`,
  // Local ONNX previews and WAV blobs never leave the renderer.
  "media-src 'self' data: blob:",
  "style-src 'self' 'unsafe-inline'",
  "script-src 'self'",
  "object-src 'none'",
  "base-uri 'self'",
  "form-action 'none'",
  "frame-ancestors 'none'",
].join("; ");

// ---------------------------------------------------------------------------
// Logger (rotating). Rotates at 5MB × 3 files, written via stream pipeline.
// ---------------------------------------------------------------------------

let LOG_DIR = null;
let LOG_FILE = null;

function userDataDir() {
  try { return app.getPath("userData"); } catch (_) { return path.join(require("node:os").homedir(), ".local", "share", "KevraiOmni"); }
}

function setupLogger() {
  LOG_DIR = path.join(userDataDir(), "logs");
  fs.mkdirSync(LOG_DIR, { recursive: true });
  LOG_FILE = path.join(LOG_DIR, "main.log");
  // Best-effort rotation on startup
  rotateLogsIfNeeded().catch(() => {});
}

async function rotateLogsIfNeeded() {
  try {
    const st = await fsp.stat(LOG_FILE).catch(() => null);
    if (!st) return;
    const FIVE_MB = 5 * 1024 * 1024;
    if (st.size < FIVE_MB) return;
    // main.log -> main.log.1 -> main.log.2 (drop main.log.2)
    for (let i = 2; i >= 1; i--) {
      const src = path.join(LOG_DIR, `main.log.${i}`);
      const dst = path.join(LOG_DIR, `main.log.${i + 1}`);
      try { await fsp.rename(src, dst); } catch (_) {}
    }
    await fsp.rename(LOG_FILE, path.join(LOG_DIR, "main.log.1"));
  } catch (_) { /* ignore */ }
}

function log(level, ...args) {
  const ts = new Date().toISOString();
  const line = `${ts} [${level}] ${args.map((a) => (typeof a === "string" ? a : JSON.stringify(a))).join(" ")}\n`;
  // stdout
  try { process.stdout.write(line); } catch (_) {}
  // file
  try {
    if (!LOG_FILE) return;
    fs.appendFile(LOG_FILE, line, (err) => {
      if (err) return;
      // opportunistic rotation
      fs.stat(LOG_FILE, (e, st) => {
        if (!e && st && st.size >= 5 * 1024 * 1024) rotateLogsIfNeeded().catch(() => {});
      });
    });
  } catch (_) {}
}

const logInfo  = (...a) => log("INFO",  ...a);
const logWarn  = (...a) => log("WARN",  ...a);
const logError = (...a) => log("ERROR", ...a);

// ---------------------------------------------------------------------------
// Settings (small JSON store under userData)
// ---------------------------------------------------------------------------

let SETTINGS_PATH = null;
const DEFAULT_SETTINGS = {
  theme: "system",            // "light" | "dark" | "system"
  hardwareAccel: "auto",      // "auto" | "nvidia" | "amd" | "cpu"
  telemetry: false,
  allowlistAdvanced: false,
  allowlist: [...ALLOW_DEFAULT],
  modelDir: "",
  engineDir: "",
  hfToken: "",                // v2.4.1 — HuggingFace token for gated repos
  msToken: "",                // v2.8.0 — ModelScope (魔搭) token, optional
};

function loadSettingsSync() {
  try {
    const raw = fs.readFileSync(SETTINGS_PATH, "utf-8");
    const parsed = JSON.parse(raw);
    return { ...DEFAULT_SETTINGS, ...parsed };
  } catch (_) { return { ...DEFAULT_SETTINGS }; }
}

async function loadSettings() { return loadSettingsSync(); }

async function saveSettings(next) {
  // whitelist persisted keys. v2.8.0: `hfToken`/`msToken` MUST be here —
  // they were declared in DEFAULT_SETTINGS but never persisted (bug), so a
  // typed-in token silently vanished on restart.
  const allowed = ["theme", "hardwareAccel", "telemetry",
                   "allowlistAdvanced", "allowlist", "modelDir", "engineDir",
                   "hfToken", "msToken"];
  const out = {};
  for (const k of allowed) if (k in next) out[k] = next[k];
  // Atomic write: write a unique temp file in the same dir, then rename over
  // the target. Prevents a crash mid-write from truncating settings.json and
  // losing every setting (window-state.js uses the same pattern).
  const data = JSON.stringify({ ...loadSettingsSync(), ...out }, null, 2);
  const tmp = `${SETTINGS_PATH}.${crypto.randomBytes(6).toString("hex")}.tmp`;
  await fsp.writeFile(tmp, data, { encoding: "utf-8", mode: 0o600 });
  await fsp.rename(tmp, SETTINGS_PATH);
  const merged = loadSettingsSync();
  // Keep the Python sidecar's settings in sync with Electron's. The sidecar is
  // the process that actually writes models/engines, so a changed model/engine
  // dir must reach it or the UI shows one dir while downloads land elsewhere
  // (data-integrity drift). Tokens were already synced; extend to dirs + prefs.
  const sidecarPatch = {};
  if ("hfToken" in out) sidecarPatch.hf_token = merged.hfToken || "";
  if ("msToken" in out) sidecarPatch.ms_token = merged.msToken || "";
  if ("modelDir" in out) sidecarPatch.model_dir = merged.modelDir || "";
  if ("engineDir" in out) sidecarPatch.engine_dir = merged.engineDir || "";
  if ("theme" in out) sidecarPatch.theme = merged.theme || "system";
  if ("hardwareAccel" in out) sidecarPatch.hardware_acceleration = merged.hardwareAccel || "auto";
  if ("telemetry" in out) sidecarPatch.telemetry_enabled = Boolean(merged.telemetry);
  if (Object.keys(sidecarPatch).length) {
    try {
      await sidecarFetch("/api/settings", {
        method: "PUT",
        body: sidecarPatch,
      });
    } catch (e) {
      logWarn("settings sync to sidecar failed", String(e && e.message || e));
    }
  }
  return merged;
}

// ---------------------------------------------------------------------------
// Sidecar lifecycle
// ---------------------------------------------------------------------------

let sidecarProc = null;
let sidecarManualStop = false;
let sidecarRestartCount = 0;
let sidecarReady = false;
// P0-1: per-session bearer secret shared with the Python sidecar via env.
// Generated once, reused across auto-restarts so the main process and the
// (re-spawned) sidecar always agree. The sidecar refuses every protected route
// unless the request carries `Authorization: Bearer <this secret>`.
let sidecarSecret = "";

function sidecarEnv() {
  if (!sidecarSecret) {
    sidecarSecret = crypto.randomBytes(32).toString("hex");
  }
  return {
    ...process.env,
    KEVRAI_PORT: String(SIDECAR_PORT),
    KEVRAI_SIDECAR_SECRET: sidecarSecret,
    // Consumed by the frozen sidecar launcher (run_sidecar.py) and catalog lookup.
    KEVRAI_SIDECAR_HOST: SIDECAR_HOST,
    KEVRAI_SIDECAR_PORT: String(SIDECAR_PORT),
    KEVRAI_CATALOG_DIR: catalogResourceDir(),
    KEVRAI_SIDECAR_LOGLEVEL: "warning",
    // Isolated profile root; "" → the sidecar uses its classic data root.
    KEVRAI_DATA_ROOT: activeWorkspaceDir() || "",
    PYTHONUNBUFFERED: "1",
    PYTHONIOENCODING: "UTF-8",
    NODE_OPTIONS: "--max-old-space-size=2048", // belt-and-braces; python ignores but pinned per spec
    ELECTRON_RUN_AS_NODE: "",
  };
}

// ---------------------------------------------------------------------------
// v2.5.0 — Python runtime bootstrap: find / install Python from inside the app
// ---------------------------------------------------------------------------
// 设计：安装包保持小巧，Python 运行环境与引擎一样「随选下载」。
// 解析顺序：KEVRAI_PYTHON 环境变量 > 软件托管的 python-runtime > 系统 Python。
// 全部缺失时进入引导页，一键下载 Python embeddable（仅 Windows 自动化）。

const MANAGED_PY_DIR = () => path.join(userDataDir(), "python-runtime");
const BOOTSTRAP_PY_VERSION = "3.12.7";
const PY_EMBED_ZIP_NAME = `python-${BOOTSTRAP_PY_VERSION}-embed-amd64.zip`;
const PY_EMBED_MIRRORS = [
  `https://registry.npmmirror.com/-/binary/python/${BOOTSTRAP_PY_VERSION}/${PY_EMBED_ZIP_NAME}`,
  `https://mirrors.huaweicloud.com/python/${BOOTSTRAP_PY_VERSION}/${PY_EMBED_ZIP_NAME}`,
  `https://www.python.org/ftp/python/${BOOTSTRAP_PY_VERSION}/${PY_EMBED_ZIP_NAME}`,
];
const GET_PIP_URL = "https://bootstrap.pypa.io/get-pip.py";
const BOOTSTRAP_PIP_INDEX = "https://mirrors.tencent.com/pypi/simple/";

let bootstrapBusy = false;
let sidecarStderrTail = [];

function findManagedPython() {
  const exe = process.platform === "win32"
    ? path.join(MANAGED_PY_DIR(), "python.exe")
    : path.join(MANAGED_PY_DIR(), "bin", "python3");
  try { return fs.existsSync(exe) ? exe : null; } catch (_) { return null; }
}

function findSystemPython() {
  const { spawnSync } = require("node:child_process");
  const cands = process.platform === "win32"
    ? ["python", "py", "python3"]
    : ["python3", "python"];
  for (const c of cands) {
    try {
      const r = spawnSync(c, ["--version"], { timeout: 8000, windowsHide: true });
      if (r.status === 0) return c;
    } catch (_) { /* try next */ }
  }
  return null;
}

function resolvePython() {
  const envPy = process.env.KEVRAI_PYTHON;
  if (envPy) { try { if (fs.existsSync(envPy)) return envPy; } catch (_) {} }
  return findManagedPython() || findSystemPython();
}

function requirementsPath() {
  return path.join(path.dirname(path.dirname(SIDECAR_PY)), "requirements.txt");
}

let lastBootstrapProgress = { stage: "", pct: -1, at: 0 };

function bootstrapProgress(stage, pct, text) {
  const clean = String(text || "").slice(0, 300);
  const now = Date.now();
  const last = lastBootstrapProgress;
  // A 158 MB download arrives in many small chunks; forwarding every chunk
  // floods the log and the renderer.  Cap intermediate updates to ~4/s while
  // always letting stage boundaries and 0%/100% through.
  if (stage === last.stage) {
    if (pct === last.pct && now - last.at < 750) return;
    if (pct > 0 && pct < 100 && now - last.at < 250) return;
  }
  lastBootstrapProgress = { stage, pct, at: now };
  logInfo(`[bootstrap] ${stage} ${pct}% ${clean}`);
  notifyRenderer("bootstrap:progress", { stage, pct, text: clean });
}

// https download with redirect follow + mirror fallback.
// Redirects are constrained to https and to the vendors we actually bootstrap
// from: the downloaded zip/dmg is executed, so a hijacked mirror redirect must
// not be able to point the downloader at an arbitrary host.
const BOOTSTRAP_HOST_SUFFIXES = [
  "python.org", "pypi.org", "npmmirror.com", "huaweicloud.com",
  "github.com", "githubusercontent.com", "gh-proxy.com", "ghproxy.net",
  "doubaocdn.com", "byteimg.com",
];

function isBootstrapHostAllowed(hostname) {
  const h = String(hostname || "").toLowerCase();
  if (BOOTSTRAP_HOST_SUFFIXES.some((d) => h === d || h.endsWith(`.${d}`))) return true;
  for (const key of ["KEVRAI_RUNTIME_FEED", "KEVRAI_UPDATE_FEED"]) {
    try {
      const feed = process.env[key];
      if (feed && new URL(feed).hostname.toLowerCase() === h) return true;
    } catch (_) {}
  }
  return false;
}

async function verifyDownloadedFile(dest, expected = {}) {
  if (expected.size) {
    const st = await fsp.stat(dest);
    if (st.size !== expected.size) {
      throw new Error(`size mismatch: expected ${expected.size}, got ${st.size}`);
    }
  }
  if (expected.sha256) {
    const actual = await sidecarRuntime.sha256File(dest);
    if (actual.toLowerCase() !== String(expected.sha256).toLowerCase()) {
      throw new Error(`sha256 mismatch: expected ${expected.sha256}, got ${actual}`);
    }
  }
}

function downloadFile(urls, dest, stage, expected = {}) {
  const https = require("node:https");
  const expectedSize = Number(expected.size) || 0;
  const resumable = Boolean(expectedSize || expected.sha256);

  const tryOne = (url, redirectsLeft) => new Promise((resolve, reject) => {
    let existing = 0;
    if (resumable) {
      try {
        const st = fs.statSync(dest);
        existing = st.isFile() ? st.size : 0;
      } catch (_) {}
      if (expectedSize && existing > expectedSize) {
        try { fs.unlinkSync(dest); } catch (_) {}
        existing = 0;
      }
    }
    const headers = { "User-Agent": kevraiUserAgent() };
    if (resumable && existing > 0) headers.Range = `bytes=${existing}-`;

    const req = https.get(url, { headers, timeout: 60000 }, (res) => {
      if ([301, 302, 303, 307, 308].includes(res.statusCode) && res.headers.location && redirectsLeft > 0) {
        res.resume();
        let next = res.headers.location;
        try { next = new URL(next, url); } catch (_) { return reject(new Error("bad redirect: " + url)); }
        if (next.protocol !== "https:" || !isBootstrapHostAllowed(next.hostname)) {
          return reject(new Error(`refused redirect to ${next.hostname}: ${url}`));
        }
        return tryOne(next.toString(), redirectsLeft - 1).then(resolve, reject);
      }

      const plan = resumable
        ? resumePlan({
            statusCode: res.statusCode,
            existingSize: existing,
            contentRange: res.headers["content-range"] || "",
            contentLength: res.headers["content-length"] || "",
          })
        : (res.statusCode === 200
            ? { ok: true, append: false, offset: 0, total: parseInt(res.headers["content-length"] || "0", 10) || 0 }
            : { ok: false, reason: `HTTP ${res.statusCode}` });
      if (!plan.ok) {
        res.resume();
        return reject(new Error(`${plan.reason}: ${url}`));
      }
      if (plan.complete) {
        res.resume();
        return resolve();
      }

      const total = plan.total || expectedSize || 0;
      let got = plan.offset || 0;
      const startGot = got;
      const startedAt = Date.now();
      const out = fs.createWriteStream(dest, { flags: plan.append ? "a" : "w" });
      let settled = false;
      const done = (err) => {
        if (settled) return;
        settled = true;
        if (err) {
          try { out.destroy(); } catch (_) {}
          reject(err);
        } else {
          resolve();
        }
      };
      res.on("data", (c) => {
        got += c.length;
        const elapsed = Math.max(0.001, (Date.now() - startedAt) / 1000);
        const speed = (got - startGot) / elapsed;
        const left = total > got ? total - got : 0;
        const eta = speed > 0 && left > 0 ? left / speed : NaN;
        bootstrapProgress(stage, total > 0 ? Math.min(99, Math.round(got / total * 100)) : 0,
          formatDownloadText(got, total, speed, eta));
      });
      res.on("aborted", () => done(new Error(`download aborted: ${url}`)));
      res.on("error", (e) => done(e));
      out.on("error", (e) => done(e));
      out.on("finish", () => out.close(() => done()));
      res.pipe(out);
    });
    req.on("timeout", () => req.destroy(new Error("download timeout: " + url)));
    req.on("error", (e) => reject(e));
  });

  return (async () => {
    if (!resumable) {
      try { fs.unlinkSync(dest); } catch (_) {}
    } else if (fs.existsSync(dest)) {
      // A previous run may already have finished the download (e.g. extraction
      // failed); reuse it if it still verifies, otherwise drop a bad complete
      // file and resume/restart as needed.
      try {
        await verifyDownloadedFile(dest, expected);
        return;
      } catch (_) {
        try {
          const st = fs.statSync(dest);
          if (expectedSize && st.size >= expectedSize) fs.unlinkSync(dest);
        } catch (_) {}
      }
    }

    let lastErr = null;
    for (const u of urls) {
      for (let attempt = 1; attempt <= 2; attempt++) {
        try {
          await tryOne(u, 5);
          await verifyDownloadedFile(dest, expected);
          return;
        } catch (e) {
          lastErr = e;
          logWarn(`download failed ${u} (attempt ${attempt}/2): ${e.message}`);
          // Only discard the partial when it is complete but corrupt. Network
          // failures keep the partial file so the next mirror/run can resume.
          if (/sha256 mismatch|size mismatch/.test(String(e && e.message))) {
            try { fs.unlinkSync(dest); } catch (_) {}
          }
          if (attempt < 2) await new Promise((r) => setTimeout(r, 600));
        }
      }
    }
    throw lastErr || new Error("no download url");
  })();
}

function runCmd(cmd, args, opts = {}) {
  return new Promise((resolve, reject) => {
    const p = spawn(cmd, args, { windowsHide: true, ...opts });
    let tail = "";
    const onOut = (d) => {
      const t = d.toString().trimEnd();
      tail = t.split("\n").slice(-2).join("\n");
      if (opts.onLine) opts.onLine(tail);
    };
    p.stdout.on("data", onOut);
    p.stderr.on("data", onOut);
    p.on("error", reject);
    p.on("exit", (code) => code === 0 ? resolve() : reject(new Error(`${cmd} exit ${code}: ${tail.slice(-200)}`)));
  });
}

async function installManagedPythonWindows() {
  const dir = MANAGED_PY_DIR();
  fs.mkdirSync(dir, { recursive: true });
  const zipPath = path.join(userDataDir(), PY_EMBED_ZIP_NAME);

  bootstrapProgress("download", 0, "");
  await downloadFile(PY_EMBED_MIRRORS, zipPath, "download");

  bootstrapProgress("extract", 0, "");
  // Windows 10+ 自带 bsdtar；失败则退回 PowerShell。
  try {
    await runCmd("tar", ["-xf", zipPath, "-C", dir]);
  } catch (_) {
    // PowerShell single-quoted strings escape `'` by doubling it. A raw
    // userData path containing an apostrophe used to break out of the
    // -LiteralPath argument.
    const psQuote = (v) => `'${String(v).replace(/'/g, "''")}'`;
    await runCmd("powershell", ["-NoProfile", "-Command",
      `Expand-Archive -LiteralPath ${psQuote(zipPath)} -DestinationPath ${psQuote(dir)} -Force`]);
  }
  try { fs.unlinkSync(zipPath); } catch (_) {}

  // embeddable 默认不带 site-packages 支持：取消 ._pth 里 "import site" 的注释，
  // 否则 pip 装的依赖无法被 import。
  bootstrapProgress("patch", 0, "");
  const pth = path.join(dir, `python${BOOTSTRAP_PY_VERSION.replace(/\.\d+$/, "")}._pth`);
  try {
    const txt = fs.readFileSync(pth, "utf-8");
    fs.writeFileSync(pth, txt.replace(/^#\s*import site/m, "import site"));
  } catch (e) { logWarn("._pth patch skipped:", e.message); }

  const pyExe = path.join(dir, "python.exe");
  bootstrapProgress("get-pip", 0, "");
  const getPip = path.join(dir, "get-pip.py");
  await downloadFile([GET_PIP_URL], getPip, "get-pip");
  await runCmd(pyExe, [getPip, "--no-warn-script-location",
    "-i", BOOTSTRAP_PIP_INDEX, "--extra-index-url", "https://pypi.org/simple"],
    { onLine: (t) => bootstrapProgress("get-pip", 50, t) });
  try { fs.unlinkSync(getPip); } catch (_) {}

  await installDepsWith(pyExe);
  return pyExe;
}

async function installDepsWith(pyExe) {
  const req = requirementsPath();
  bootstrapProgress("deps", 0, "");
  await runCmd(pyExe, ["-m", "pip", "install", "--no-warn-script-location",
    "-r", req, "-i", BOOTSTRAP_PIP_INDEX, "--extra-index-url", "https://pypi.org/simple"],
    { onLine: (t) => bootstrapProgress("deps", 50, t) });
  bootstrapProgress("deps", 100, "");
}

function runCapture(cmd, args, opts = {}) {
  return new Promise((resolve, reject) => {
    const p = spawn(cmd, args, { windowsHide: true, ...opts });
    let out = "";
    let err = "";
    p.stdout.on("data", (d) => { if (out.length < 4 * 1024 * 1024) out += d.toString(); });
    p.stderr.on("data", (d) => { if (err.length < 64 * 1024) err += d.toString(); });
    p.on("error", reject);
    p.on("exit", (code) => {
      if (code === 0) resolve(out);
      else reject(new Error(`${cmd} exit ${code}: ${err.slice(-300)}`));
    });
  });
}

function runtimeFeedConfig() {
  return {
    appVersion: app.getVersion(),
    repo: String(process.env.KEVRAI_RUNTIME_REPO || sidecarRuntime.GITHUB_REPO).trim(),
    feedBase: String(process.env.KEVRAI_RUNTIME_FEED || "").trim(),
  };
}

async function fetchRuntimeManifest(baseCandidates) {
  // Race all manifest sources instead of trying them one by one: GitHub can
  // hang for the full 15 s timeout in mainland China before gh-proxy is even
  // attempted. The first valid manifest wins; losing requests are aborted.
  if (!Array.isArray(baseCandidates) || !baseCandidates.length) {
    throw new Error("no sidecar runtime manifest source");
  }
  return await new Promise((resolve, reject) => {
    const controllers = [];
    let pending = baseCandidates.length;
    let settled = false;
    let lastErr = null;
    const finish = (err, value) => {
      if (settled) return;
      settled = true;
      for (const c of controllers) {
        try { c.abort(); } catch (_) {}
      }
      if (err) reject(err); else resolve(value);
    };
    for (const base of baseCandidates) {
      const url = sidecarRuntime.normalizeBase(base) + sidecarRuntime.MANIFEST_FILE;
      const controller = new AbortController();
      controllers.push(controller);
      const timer = setTimeout(() => controller.abort(), 15000);
      fetch(url, {
        redirect: "follow",
        signal: controller.signal,
        headers: { "User-Agent": kevraiUserAgent() },
      }).then(async (res) => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const manifest = await res.json();
        if (!manifest || typeof manifest !== "object" || !manifest.runtimes) {
          throw new Error("invalid sidecar manifest");
        }
        finish(null, { manifest, base });
      }).catch((e) => {
        lastErr = e;
        pending -= 1;
        if (!settled) logWarn(`[runtime] manifest failed ${url}: ${(e && e.message) || e}`);
        if (!settled && pending === 0) finish(lastErr || new Error("sidecar runtime manifest unavailable"));
      }).finally(() => clearTimeout(timer));
    }
  });
}

function findTarCommand() {
  // Windows 10+ ships bsdtar as tar.exe; macOS/Linux also provide tar.
  return process.platform === "win32" ? "tar.exe" : "tar";
}

async function ensureSidecarRuntime({ force = false } = {}) {
  const existing = sidecarRuntimeStatus();
  if (existing.installed && !force) return existing;

  const runtimeVersion = requiredSidecarRuntimeVersion();
  const { appVersion, repo, feedBase } = runtimeFeedConfig();
  const bases = sidecarRuntime.manifestCandidates({ version: appVersion, repo, feedBase });
  bootstrapProgress("runtime-manifest", 0, "");
  const { manifest, base: manifestBase } = await fetchRuntimeManifest(bases);
  const asset = sidecarRuntime.selectRuntimeAsset(manifest, runtimeVersion);
  // Prefer the base that served the manifest, then any other mirror.
  const orderedBases = [manifestBase, ...bases.filter((b) => b !== manifestBase)];
  const assetUrls = sidecarRuntime.resolveAssetUrls(asset, orderedBases);

  const runtimeRootBase = path.join(userDataDir(), "runtimes", "sidecar");
  fs.mkdirSync(runtimeRootBase, { recursive: true });
  const tmpDir = fs.mkdtempSync(path.join(runtimeRootBase, ".tmp-"));
  // Keep the verified archive in a stable cache directory so a dropped 158 MB
  // download can resume after app restart, not only within one attempt.
  const downloadsDir = path.join(runtimeRootBase, ".downloads");
  fs.mkdirSync(downloadsDir, { recursive: true });
  const archive = path.join(downloadsDir, path.basename(asset.file));
  const staging = path.join(tmpDir, "extract");
  // Download + extract needs roughly 2.5x the archive size. Fail early with a
  // clear message instead of filling the disk halfway through extraction.
  if (asset.size) {
    try {
      const statfs = fs.statfsSync(runtimeRootBase);
      const free = Number(statfs.bavail) * Number(statfs.bsize);
      const need = Math.ceil(asset.size * 2.5) + 128 * 1024 * 1024;
      if (Number.isFinite(free) && free > 0 && free < need) {
        const mb = (n) => Math.ceil(n / 1048576);
        throw new Error(`insufficient disk space: need about ${mb(need)} MB, only ${mb(free)} MB available`);
      }
    } catch (e) {
      if (/insufficient disk space/.test(String(e && e.message))) throw e;
      logWarn("[runtime] disk space check skipped:", e && e.message);
    }
  }
  try {
    bootstrapProgress("runtime-download", 0, "");
    logInfo(`[runtime] downloading ${asset.file} (${asset.key}, ${asset.size || "?"} bytes)`);
    await downloadFile(assetUrls, archive, "runtime-download", {
      sha256: asset.sha256,
      size: asset.size,
    });

    bootstrapProgress("runtime-verify", 100, "");
    const entries = (await runCapture(findTarCommand(), ["-tzf", archive])).split(/\r?\n/);
    sidecarRuntime.validateTarEntries(entries);

    bootstrapProgress("runtime-extract", 0, "");
    fs.mkdirSync(staging, { recursive: true });
    await runCmd(findTarCommand(), ["-xzf", archive, "-C", staging], { windowsHide: true });
    const sourceDir = sidecarRuntime.findExtractedRuntimeDir(staging);
    if (!sourceDir) throw new Error(`sidecar executable missing from ${asset.file}`);
    const exePath = path.join(sourceDir, sidecarRuntime.runtimeExeName());
    try { fs.chmodSync(exePath, 0o755); } catch (_) {}

    const finalDir = sidecarRuntime.runtimeRoot(userDataDir(), runtimeVersion);
    fs.mkdirSync(path.dirname(finalDir), { recursive: true });
    const backup = `${finalDir}.bak-${Date.now()}`;
    let movedOld = false;
    try {
      if (fs.existsSync(finalDir)) {
        fs.renameSync(finalDir, backup);
        movedOld = true;
      }
      fs.renameSync(sourceDir, finalDir);
      if (movedOld) { try { fs.rmSync(backup, { recursive: true, force: true }); } catch (_) {} }
    } catch (e) {
      if (movedOld && !fs.existsSync(finalDir)) {
        try { fs.renameSync(backup, finalDir); } catch (_) {}
      }
      throw e;
    }

    bootstrapProgress("runtime-ready", 100, "");
    const status = sidecarRuntimeStatus();
    if (!status.installed) throw new Error("sidecar runtime installed but executable not found");
    try { fs.unlinkSync(archive); } catch (_) {}
    logInfo(`[runtime] ready: ${status.path}`);
    return status;
  } finally {
    try { fs.rmSync(tmpDir, { recursive: true, force: true }); } catch (_) {}
  }
}

async function relaunchAfterBootstrap() {
  sidecarRestartCount = 0;
  sidecarManualStop = false;
  sidecarStderrTail = [];
  if (!startSidecar()) throw new Error("sidecar spawn failed after bootstrap");
  const info = await waitForSidecar();
  notifyRenderer("sidecar:health", { ok: true, info });
  if (mainWindow) mainWindow.loadFile(path.join(__dirname, "..", "renderer", "index.html"));
  return true;
}

// Bind logging / auto-restart handling to a spawned sidecar process (shared by
// the frozen and source launch paths).
function attachSidecarProc(proc) {
  proc.stdout.on("data", (d) => logInfo("[sidecar]", d.toString().trimEnd()));
  proc.stderr.on("data", (d) => {
    const t = d.toString().trimEnd();
    logWarn("[sidecar-stderr]", t);
    sidecarStderrTail.push(t);
    if (sidecarStderrTail.length > 80) sidecarStderrTail.shift();
  });
  proc.on("error", (e) => logError("sidecar error event:", e.message));
  proc.on("exit", (code, signal) => {
    sidecarReady = false;
    logWarn("sidecar exited code=", code, "signal=", signal);
    if (sidecarManualStop) return;
    if (sidecarRestartCount >= SIDECAR_RESTART_MAX) {
      logError("sidecar restart budget exceeded; giving up.");
      notifyRenderer("sidecar:down", { reason: "restart-budget-exhausted", code });
      return;
    }
    const delay = Math.min(30_000, 1000 * Math.pow(2, sidecarRestartCount));
    sidecarRestartCount += 1;
    logInfo(`sidecar auto-restart in ${delay}ms (attempt ${sidecarRestartCount}/${SIDECAR_RESTART_MAX})`);
    setTimeout(() => {
      try { startSidecar(); } catch (_) {}
    }, delay);
  });
}

function startSidecar() {
  // Prefer the frozen PyInstaller bundle when present: no Python interpreter,
  // no runtime pip. Host / port / catalog are delivered via sidecarEnv().
  const frozen = frozenSidecarExe();
  if (frozen) {
    logInfo("spawn frozen sidecar:", frozen);
    try {
      sidecarProc = spawn(frozen, [], {
        env: sidecarEnv(),
        stdio: ["ignore", "pipe", "pipe"],
        windowsHide: true,
      });
    } catch (e) {
      logError("frozen spawn failed:", e.message);
      return false;
    }
    attachSidecarProc(sidecarProc);
    return true;
  }
  // Source fallback: run uvicorn through an available Python interpreter.
  const py = resolvePython();
  if (!py) {
    logError("no Python interpreter found — entering in-app bootstrap mode");
    return "no-python";
  }
  const cmd = [
    "-X", "utf8", "-u",
    "-m", "uvicorn", "app.main:app",
    "--host", SIDECAR_HOST, "--port", String(SIDECAR_PORT),
    "--log-level", "info",
  ];
  const cwd = path.dirname(path.dirname(SIDECAR_PY));
  logInfo("spawn sidecar:", py, cmd.join(" "), "cwd=", cwd);
  try {
    sidecarProc = spawn(py, cmd, {
      cwd,
      env: sidecarEnv(),
      stdio: ["ignore", "pipe", "pipe"],
      windowsHide: true,
    });
  } catch (e) {
    logError("spawn failed:", e.message);
    return false;
  }
  attachSidecarProc(sidecarProc);
  return true;
}

function sidecarFetch(p, opts = {}) {
  const url = `http://${SIDECAR_HOST}:${SIDECAR_PORT}${p}`;
  return new Promise((resolve, reject) => {
    let u;
    try { u = new URL(url); }
    catch (e) { return reject(new Error(`bad sidecar url: ${e.message}`)); }
    // `timeoutMs` lets a slow-but-legitimate route (e.g. the hub health probe,
    // which walks the HF mirror rotation on a cold network) get a longer
    // budget than the default. Clamped to a sane range.
    const timeoutMs = Math.max(1_000, Math.min(
      Number.isFinite(opts.timeoutMs) ? opts.timeoutMs : 30_000,
      600_000,
    ));
    const req = http.request({
      host: u.hostname, port: u.port, path: u.pathname + u.search,
      method: opts.method || "GET",
      headers: {
        "Content-Type": "application/json",
        // P0-1: every control-plane call must present the per-session secret.
        // /api/health is exempt server-side, but sending it unconditionally is
        // harmless and keeps the caller simple.
        ...(sidecarSecret ? { Authorization: `Bearer ${sidecarSecret}` } : {}),
        ...(opts.headers || {}),
      },
      timeout: timeoutMs,
    }, (res) => {
      let buf = "";
      res.on("data", (c) => (buf += c));
      res.on("end", () => {
        if (res.statusCode >= 200 && res.statusCode < 300) {
          try { resolve({ status: res.statusCode, body: buf ? JSON.parse(buf) : null }); }
          catch (_) { resolve({ status: res.statusCode, body: buf }); }
        } else {
          reject(new Error(`sidecar ${res.statusCode}: ${buf}`));
        }
      });
    });
    req.on("timeout", () => req.destroy(new Error("sidecar timeout")));
    req.on("error", reject);
    if (opts.rawBody != null) req.write(opts.rawBody);
    else if (opts.body) req.write(JSON.stringify(opts.body));
    req.end();
  });
}

// Binary GET (e.g. a separated-stem WAV): collect Buffers without string
// coercion so the bytes survive, and return a Uint8Array the renderer can wrap
// in a Blob.
function sidecarFetchBytes(p, timeoutMs = 60_000) {
  const url = `http://${SIDECAR_HOST}:${SIDECAR_PORT}${p}`;
  return new Promise((resolve, reject) => {
    let u;
    try { u = new URL(url); }
    catch (e) { return reject(new Error(`bad sidecar url: ${e.message}`)); }
    const req = http.request({
      host: u.hostname, port: u.port, path: u.pathname + u.search,
      method: "GET",
      headers: sidecarSecret ? { Authorization: `Bearer ${sidecarSecret}` } : {},
      timeout: Math.max(1_000, Math.min(timeoutMs, 120_000)),
    }, (res) => {
      const chunks = [];
      res.on("data", (c) => chunks.push(Buffer.from(c)));
      res.on("end", () => {
        if (res.statusCode >= 200 && res.statusCode < 300) {
          resolve({ status: res.statusCode, bytes: Buffer.concat(chunks) });
        } else {
          reject(new Error(`sidecar ${res.statusCode}`));
        }
      });
    });
    req.on("timeout", () => req.destroy(new Error("sidecar timeout")));
    req.on("error", reject);
    req.end();
  });
}

// Build a multipart/form-data body (one file + scalar fields) as a Buffer.
// Used by the ASR route so the renderer can upload audio through IPC without
// the main process needing a third-party multipart dependency.
function buildMultipart(fields, file) {
  const boundary = "----kevrai" + crypto.randomBytes(12).toString("hex");
  const parts = [];
  for (const [name, value] of Object.entries(fields || {})) {
    if (value === null || value === undefined || value === "") continue;
    parts.push(Buffer.from(
      `--${boundary}\r\nContent-Disposition: form-data; name="${name}"\r\n\r\n${value}\r\n`
    ));
  }
  parts.push(Buffer.from(
    `--${boundary}\r\nContent-Disposition: form-data; name="file"; ` +
    `filename="${file.filename}"\r\nContent-Type: ${file.contentType || "application/octet-stream"}\r\n\r\n`
  ));
  parts.push(Buffer.from(file.data));
  parts.push(Buffer.from(`\r\n--${boundary}--\r\n`));
  return {
    body: Buffer.concat(parts),
    contentType: `multipart/form-data; boundary=${boundary}`,
  };
}

async function waitForSidecar(timeoutMs = SIDECAR_HEALTH_TIMEOUT_MS) {  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const r = await sidecarFetch("/api/health");
      if (r.status === 200 && r.body) {
        sidecarReady = true;
        return r.body;
      }
    } catch (_) { /* retry */ }
    await new Promise((r) => setTimeout(r, SIDECAR_HEALTH_INTERVAL_MS));
  }
  throw new Error("sidecar health timeout");
}

async function stopSidecar(graceMs = SHUTDOWN_TIMEOUT_MS) {
  sidecarManualStop = true;
  if (!sidecarProc || sidecarProc.killed) return;
  try {
    sidecarProc.kill("SIGTERM");
  } catch (_) {}
  const start = Date.now();
  while (Date.now() - start < graceMs) {
    if (!sidecarProc || sidecarProc.killed || sidecarProc.exitCode !== null) return;
    await new Promise((r) => setTimeout(r, 100));
  }
  try { sidecarProc.kill("SIGKILL"); } catch (_) {}
}

// ---------------------------------------------------------------------------
// Workspaces (isolated profiles)
//
// The list of workspaces and the active id live in the *global* Electron user
// data dir (so they are visible from every workspace). The active workspace's
// data directory is passed to the sidecar as KEVRAI_DATA_ROOT; switching a
// workspace restarts the sidecar against a different on-disk profile.
//
// The built-in "default" workspace maps to the classic data root (no override)
// so existing installs keep their data.
// ---------------------------------------------------------------------------
const DEFAULT_WORKSPACE_ID = "default";
// Generated ids are always ws_ + 6 random bytes (12 hex chars). Validating the
// shape is what keeps a caller from passing "../../etc" into the recursive
// rmSync in removeWorkspace() below.
const WORKSPACE_ID_RE = /^ws_[0-9a-f]{12}$/;

function isWorkspaceId(id) {
  return id === DEFAULT_WORKSPACE_ID || WORKSPACE_ID_RE.test(String(id || ""));
}

function assertWorkspaceId(id) {
  assert(isWorkspaceId(id), "workspace id: invalid");
  return id;
}

function workspacesConfigPath() {
  return path.join(userDataDir(), "workspaces.json");
}

function _defaultWorkspaceState() {
  return {
    active: DEFAULT_WORKSPACE_ID,
    workspaces: [{
      id: DEFAULT_WORKSPACE_ID, name: "Default", builtin: true, created_at: "",
    }],
  };
}

function loadWorkspaces() {
  try {
    const raw = JSON.parse(fs.readFileSync(workspacesConfigPath(), "utf8"));
    if (raw && Array.isArray(raw.workspaces) && raw.workspaces.length) {
      // A corrupted or hand-edited workspaces.json must never smuggle a
      // traversal-shaped id into workspaceDir()/KEVRAI_DATA_ROOT. Keep only
      // well-formed ids, and always keep the builtin default.
      const valid = raw.workspaces
        .filter((w) => w && typeof w === "object" && isWorkspaceId(w.id) && w.id !== DEFAULT_WORKSPACE_ID)
        .map((w) => ({
          id: w.id,
          name: (typeof w.name === "string" && w.name.trim() ? w.name.trim() : "Workspace").slice(0, 120),
          created_at: typeof w.created_at === "string" ? w.created_at : "",
        }));
      const list = [
        { id: DEFAULT_WORKSPACE_ID, name: "Default", builtin: true, created_at: "" },
        ...valid,
      ];
      const active = list.some((w) => w.id === raw.active) ? raw.active : DEFAULT_WORKSPACE_ID;
      return { active, workspaces: list };
    }
  } catch (_) { /* first run / corrupt → defaults */ }
  return _defaultWorkspaceState();
}

function saveWorkspaces(state) {
  fs.mkdirSync(userDataDir(), { recursive: true });
  fs.writeFileSync(workspacesConfigPath(), JSON.stringify(state, null, 2));
}

function workspacesRoot() { return path.join(userDataDir(), "workspaces"); }

function workspaceDir(id) {
  if (id === DEFAULT_WORKSPACE_ID) return null; // classic root
  assertWorkspaceId(id);
  const dir = path.join(workspacesRoot(), id);
  fs.mkdirSync(dir, { recursive: true });
  return dir;
}

function activeWorkspaceDir() {
  return workspaceDir(loadWorkspaces().active);
}

function createWorkspace(name) {
  const state = loadWorkspaces();
  const id = "ws_" + crypto.randomBytes(6).toString("hex");
  const nm = (typeof name === "string" ? name.trim().slice(0, 120) : "")
    || "Workspace " + (state.workspaces.length + 1);
  const ws = { id, name: nm, created_at: new Date().toISOString() };
  state.workspaces.push(ws);
  saveWorkspaces(state);
  workspaceDir(id); // pre-create the data dir
  return ws;
}

function renameWorkspace(id, name) {
  assertWorkspaceId(id);
  const state = loadWorkspaces();
  const ws = state.workspaces.find((w) => w.id === id);
  if (!ws) throw new Error("workspace not found");
  const nm = (typeof name === "string" ? name.trim().slice(0, 120) : "");
  if (!nm) throw new Error("name is empty");
  ws.name = nm;
  saveWorkspaces(state);
  return ws;
}

function removeWorkspace(id) {
  assertWorkspaceId(id);
  if (id === DEFAULT_WORKSPACE_ID) {
    throw new Error("the default workspace cannot be removed");
  }
  const state = loadWorkspaces();
  if (state.active === id) {
    throw new Error("switch away from a workspace before removing it");
  }
  // Only delete a directory we actually own: an id that is not in the saved
  // list must be rejected BEFORE rmSync, never treated as a path fragment.
  const ws = state.workspaces.find((w) => w.id === id);
  if (!ws) throw new Error("workspace not found");
  state.workspaces = state.workspaces.filter((w) => w.id !== id);
  saveWorkspaces(state);
  const dir = path.join(workspacesRoot(), id);
  try { fs.rmSync(dir, { recursive: true, force: true }); } catch (_) {}
  return { ok: true };
}

// Resolve once the sidecar TCP port is released (a process that has just
// exited can keep its listening socket bound for a brief moment). Connecting
// to a free port is refused; a successful connect means it is still in use.
async function waitForPortFree(timeoutMs = 8_000) {
  const net = require("node:net");
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const inUse = await new Promise((resolve) => {
      const sock = net.connect({ host: SIDECAR_HOST, port: SIDECAR_PORT });
      sock.once("connect", () => { sock.destroy(); resolve(true); });
      sock.once("error", () => resolve(false));
    });
    if (!inUse) return true;
    await new Promise((r) => setTimeout(r, 120));
  }
  return false;
}

async function switchWorkspace(id) {
  assertWorkspaceId(id);
  const state = loadWorkspaces();
  if (!state.workspaces.some((w) => w.id === id)) {
    throw new Error("unknown workspace");
  }
  if (state.active === id) return { active: id, restarted: false };
  state.active = id;
  saveWorkspaces(state);

  // Stop the current sidecar and wait for its port to be released.
  await stopSidecar();
  await waitForPortFree();

  // Bring up the sidecar against the new profile. Auto-restart stays
  // suppressed until the new process is confirmed healthy so a bind failure
  // is retried here instead of consuming the restart budget.
  const MAX_ATTEMPTS = 4;
  for (let attempt = 1; attempt <= MAX_ATTEMPTS; attempt += 1) {
    sidecarManualStop = true;
    sidecarRestartCount = 0;
    if (!startSidecar()) {
      throw new Error("sidecar spawn failed after switch");
    }
    try {
      const info = await waitForSidecar(15_000);
      sidecarManualStop = false; // healthy → normal lifecycle
      return { active: id, restarted: true, info };
    } catch (_) {
      await stopSidecar();
      await waitForPortFree();
    }
  }
  sidecarManualStop = false;
  throw new Error("sidecar did not become healthy after workspace switch");
}

// ---------------------------------------------------------------------------
// Window
// ---------------------------------------------------------------------------

let mainWindow = null;

// Resolve the pre-paint window background from the saved theme so there is no
// white/dark flash before the renderer loads. The old constant "#0b1020" was a
// stale navy from the pre-v2.9 palette and also forced a dark flash on light
// theme users. Values match the renderer tokens --stack-0 (dark) and light base.
function resolveBackgroundColor() {
  let theme = "system";
  try { theme = loadSettingsSync().theme || "system"; } catch (_) {}
  const isDark = theme === "dark" || (theme !== "light" && nativeTheme.shouldUseDarkColors);
  return isDark ? "#0d0e11" : "#f6f7f9";
}

function createWindow(bootstrapMode = false) {
  // Restore last window size/position (clamped onto a visible display). No
  // saved/valid state → these are empty and the defaults below apply.
  const savedWindow = windowState.load();
  mainWindow = new BrowserWindow({
    width: 1380,
    height: 900,
    ...(savedWindow.rect
      ? {
          x: savedWindow.rect.x,
          y: savedWindow.rect.y,
          width: savedWindow.rect.width,
          height: savedWindow.rect.height,
        }
      : {}),
    minWidth: 1024,
    minHeight: 700,
    title: "Kevrai Omni",
    // PNG works from inside the asar archive on every platform (.ico does not).
    icon: path.join(__dirname, "..", "assets", "icons", "icon-256.png"),
    backgroundColor: resolveBackgroundColor(),
    autoHideMenuBar: true,
    // macOS keeps native traffic lights (hiddenInset); Linux/Windows use the
    // in-app custom title-bar controls (frame:false) to avoid a double title bar.
    frame: process.platform === "darwin",
    titleBarStyle: process.platform === "darwin" ? "hiddenInset" : "default",
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      webviewTag: false,
      // WebGL powers the local point-cloud world viewer; keep it on.
      webgl: true,
      plugins: false,
      experimentalFeatures: false,
      allowRunningInsecureContent: false,
      // Content-type & navigation enforcement
      enableBlinkFeatures: "",
    },
  });

  // Strip default menu (about/quit etc.) for a cleaner attack surface.
  try { Menu.setApplicationMenu(null); } catch (_) {}

  mainWindow.loadFile(path.join(__dirname, "..", "renderer",
    bootstrapMode ? "bootstrap.html" : "index.html"));

  // Hard-deny any attempt to open a new window.
  mainWindow.webContents.setWindowOpenHandler(() => ({ action: "deny" }));

  // Refuse navigations away from our local file. Anything else is denied.
  mainWindow.webContents.on("will-navigate", (e) => e.preventDefault());
  mainWindow.webContents.on("will-redirect", (e) => e.preventDefault());

  // Inject CSP via response header on all renderer responses.
  const ses = mainWindow.webContents.session;
  ses.webRequest.onHeadersReceived((details, cb) => {
    const csp = RENDERER_CSP;
    cb({
      responseHeaders: {
        ...details.responseHeaders,
        "Content-Security-Policy": [csp],
        "X-Content-Type-Options": ["nosniff"],
        "Referrer-Policy": ["no-referrer"],
      },
    });
  });

  mainWindow.on("closed", () => { mainWindow = null; });

  // Persist size/position/maximized for the next launch.
  windowState.attach(mainWindow);
  if (savedWindow.maximized && !mainWindow.isMaximized()) {
    // Defer one tick so the restored bounds are applied before maximizing.
    mainWindow.maximize();
  }

  // Notify a custom title bar when the maximize state flips so its button icon
  // can switch between "maximize" and "restore". No-op if no listener.
  const sendMax = (v) => {
    try { mainWindow.webContents.send("window:maximize-change", v); } catch (_) {}
  };
  mainWindow.on("maximize", () => sendMax(true));
  mainWindow.on("unmaximize", () => sendMax(false));
}

// ---------------------------------------------------------------------------
// Helpers for IPC validation
// ---------------------------------------------------------------------------

function err(msg, code = "EINVAL") { const e = new Error(msg); e.code = code; return e; }

function isString(v, max = 4096) { return typeof v === "string" && v.length > 0 && v.length <= max; }
function clampInt(v, min, max, dflt) {
  const n = Number(v);
  return Number.isFinite(n) ? Math.min(max, Math.max(min, Math.trunc(n))) : dflt;
}
function isOneOf(v, list)       { return typeof v === "string" && list.includes(v); }
function isInt(v)               { return Number.isInteger(v); }

function assert(cond, msg) { if (!cond) throw err(msg); }
function assertArray(v, name) {
  if (!Array.isArray(v)) throw err(`${name || "value"}: must be an array`);
}
function assertString(v, name, maxLen) {
  if (typeof v !== "string") throw err(`${name || "value"}: must be a string`);
  if (maxLen && v.length > maxLen) throw err(`${name}: exceeds ${maxLen} chars`);
}

function safeHostname(url) { try { return new URL(url).hostname.toLowerCase(); }
  catch (_) { return ""; } }

function isHostAllowed(host, settings) {
  if (!host) return false;
  const list = (settings && Array.isArray(settings.allowlist) && settings.allowlist.length)
    ? settings.allowlist
    : ALLOW_DEFAULT;
  return list.some((suffix) => host === suffix || host.endsWith("." + suffix));
}

// ---------------------------------------------------------------------------
// ---------------------------------------------------------------------------
// Auto-update (electron-updater ↔ GitHub releases)
// ---------------------------------------------------------------------------
// In packaged builds electron-builder writes resources/app-update.yml from
// the `publish` block in electron-builder.yml; electron-updater then reads
// latest.yml / latest-linux.yml from the matching GitHub release. In dev
// (unpackaged) there is no app-update.yml, so we short-circuit with a `dev`
// flag instead of throwing. Every failure is returned as {error} — never
// rejected — so the renderer can show a friendly toast. Progress and the
// "downloaded" event are pushed to the renderer via notifyRenderer.

let _auInstance = null;
let _auChecking = false;
let _auCheckPromise = null;
let _auPending = null; // {version, releaseNotes}
let _auFeedReady = false;
let _auFeedHost = "";
let _auFeedRanked = [];
let _auDownloading = false;
let _auNotifiedVersion = "";

function updateUnsupportedReason() {
  // electron-updater on Linux only knows how to replace an AppImage. A .deb
  // install has no APPIMAGE env pointing at a writable file, and calling
  // checkForUpdates() there throws a cryptic error. Say it plainly instead.
  if (process.platform === "linux" && !process.env.APPIMAGE) return "linux-deb";
  return "";
}

async function configureUpdateFeed(au) {
  if (_auFeedReady) return _auFeedHost;
  _auFeedReady = true;
  const forced = (process.env.KEVRAI_UPDATE_FEED || "").trim();
  if (forced) {
    // Escape hatch for testing and for networks where every GitHub domain is
    // blocked: point at any server that mirrors <repo>/releases/latest/download.
    const base = forced.endsWith("/") ? forced : forced + "/";
    au.setFeedURL({ provider: "generic", url: base });
    try { _auFeedHost = new URL(base).hostname; } catch (_) { _auFeedHost = "custom"; }
    logInfo(`[updater] feed=${_auFeedHost} (KEVRAI_UPDATE_FEED)`);
    return _auFeedHost;
  }
  try {
    const { chooseUpdateFeed } = require("./update-feed.js");
    const picked = await chooseUpdateFeed({ platform: process.platform, timeoutMs: 5000 });
    if (picked && picked.best) {
      // Generic provider: it reads <base>/latest*.yml and downloads the asset
      // from the same base. Mirrors proxy both paths, verified against the
      // actual v4.18.3 release assets.
      au.setFeedURL({ provider: "generic", url: picked.best.base });
      _auFeedHost = picked.best.host;
      _auFeedRanked = picked.ranked;
      logInfo(`[updater] feed=${picked.best.host} ttfb=${picked.best.ttfbMs}ms ` +
        `(probed ${picked.ranked.length}, failed ${picked.failed.length})`);
    } else {
      logWarn("[updater] no reachable update feed; keeping app-update.yml default");
    }
  } catch (e) {
    logWarn("[updater] feed selection failed:", String((e && e.message) || e));
  }
  return _auFeedHost;
}

function getAutoUpdater() {
  if (_auInstance) return _auInstance;
  if (!app.isPackaged) return null; // dev: no app-update.yml
  try {
    const { autoUpdater } = require("electron-updater");
    autoUpdater.autoDownload = false;        // user confirms before downloading
    autoUpdater.autoInstallOnAppQuit = true;
    autoUpdater.allowDowngrade = false;
    autoUpdater.allowPrerelease = false;
    autoUpdater.on("download-progress", (p) => {
      notifyRenderer("kevrai:update-progress", {
        percent: Math.round(p.percent || 0),
        bytesPerSecond: p.bytesPerSecond || 0,
        transferred: p.transferred || 0,
        total: p.total || 0,
      });
    });
    autoUpdater.on("update-downloaded", (info) => {
      _auDownloading = false;
      notifyRenderer("kevrai:update-downloaded", {
        version: info && info.version ? info.version : (_auPending && _auPending.version),
      });
    });
    autoUpdater.on("error", (e) => {
      const msg = (e && e.message) ? e.message : String(e);
      // checkForUpdates() installs its own once("error") and returns the
      // message to the caller; don't double-toast the same failure.
      if (_auChecking) {
        logWarn("[updater] check error:", msg);
        return;
      }
      _auDownloading = false;
      // 网络被拒/离线时（如 ERR_NETWORK_ACCESS_DENIED）不打扰用户，
      // 后台静默即可；只有真出问题才通知。
      const netErr = /network|ENOTFOUND|ECONN|ETIMEDOUT|ENETUNREACH|access_denied|offline/i.test(msg);
      if (netErr) {
        console.warn("[updater] skipped network error:", msg);
        return;
      }
      notifyRenderer("kevrai:update-error", { message: msg });
    });
    _auInstance = autoUpdater;
    return _auInstance;
  } catch (_) {
    return null;
  }
}

async function checkForUpdates() {
  const currentVersion = app.getVersion();
  if (!app.isPackaged) {
    return { updateAvailable: false, currentVersion, dev: true };
  }
  const unsupported = updateUnsupportedReason();
  if (unsupported) {
    return { updateAvailable: false, currentVersion, unsupported };
  }
  const au = getAutoUpdater();
  if (!au) return { updateAvailable: false, currentVersion, error: "auto-updater unavailable" };
  // A manual click while the startup check is in flight should join it rather
  // than return {busy:true} and leave the user staring at a dead dialog.
  if (_auCheckPromise) return _auCheckPromise;

  _auChecking = true;
  _auCheckPromise = (async () => {
    try {
      await configureUpdateFeed(au);
      const result = await new Promise((resolve) => {
        let settled = false;
        const timer = setTimeout(() => finish({
          updateAvailable: false, currentVersion, error: "check timeout",
        }), 45000);
        function finish(payload) {
          if (settled) return;
          settled = true;
          clearTimeout(timer);
          au.removeListener("update-available", onAvail);
          au.removeListener("update-not-available", onNotAvail);
          au.removeListener("error", onErr);
          resolve(payload);
        }
        function onAvail(info) {
          _auPending = { version: info.version, releaseNotes: info.releaseNotes || null };
          finish({
            updateAvailable: true,
            currentVersion,
            version: info.version,
            releaseNotes: info.releaseNotes || null,
            feed: _auFeedHost || "github",
          });
        }
        function onNotAvail() { finish({ updateAvailable: false, currentVersion }); }
        function onErr(e) {
          finish({ updateAvailable: false, currentVersion, error: (e && e.message) ? e.message : String(e) });
        }
        au.once("update-available", onAvail);
        au.once("update-not-available", onNotAvail);
        au.once("error", onErr);
        au.checkForUpdates().catch(onErr);
      });
      if (result.error) {
        // The chosen feed passed the metadata probe but failed the real check;
        // re-probe next time instead of sticking to it.
        _auFeedReady = false;
        _auFeedRanked = [];
      }
      return result;
    } finally {
      _auChecking = false;
      _auCheckPromise = null;
    }
  })();
  return _auCheckPromise;
}

async function downloadUpdate() {
  const unsupported = updateUnsupportedReason();
  if (unsupported) return { ok: false, unsupported, error: "in-app update is not supported for this package" };
  const au = getAutoUpdater();
  if (!au) return { ok: false, error: "auto-updater unavailable" };
  if (_auDownloading) return { ok: false, busy: true };
  _auDownloading = true;
  let lastErr = null;
  try {
    await configureUpdateFeed(au);
    // Try the measured-best mirror first, then the remaining ranked mirrors.
    // A mirror can serve metadata but fail on the large asset (quota / 5xx),
    // and retrying another source beats asking the user to start over.
    const feeds = _auFeedRanked.length ? _auFeedRanked.slice() : [null];
    for (const feed of feeds) {
      try {
        if (feed && feed.base) au.setFeedURL({ provider: "generic", url: feed.base });
        await au.downloadUpdate();
        _auDownloading = false;
        return { ok: true, feed: feed ? feed.host : (_auFeedHost || "github") };
      } catch (e) {
        lastErr = e;
        logWarn(`[updater] download failed on ${feed ? feed.host : "default"}:`,
          String((e && e.message) || e));
      }
    }
    _auDownloading = false;
    // Force a fresh probe next time instead of pinning a broken mirror.
    _auFeedReady = false;
    _auFeedRanked = [];
    return { ok: false, error: (lastErr && lastErr.message) ? lastErr.message : String(lastErr) };
  } catch (e) {
    _auDownloading = false;
    return { ok: false, error: (e && e.message) ? e.message : String(e) };
  }
}

function installUpdate() {
  const unsupported = updateUnsupportedReason();
  if (unsupported) return { ok: false, unsupported, error: "in-app update is not supported for this package" };
  const au = getAutoUpdater();
  if (!au) return { ok: false, error: "auto-updater unavailable" };
  try {
    // Let the IPC reply reach the renderer before the process exits.
    setTimeout(() => {
      try { au.quitAndInstall(false, true); }
      catch (e) { notifyRenderer("kevrai:update-error", { message: String((e && e.message) || e) }); }
    }, 300);
    return { ok: true };
  } catch (e) {
    return { ok: false, error: (e && e.message) ? e.message : String(e) };
  }
}

async function runAutoUpdateCheck() {
  if (!app.isPackaged) return;
  if (updateUnsupportedReason()) return;
  if (process.env.KEVRAI_DISABLE_AUTO_UPDATE_CHECK === "1") return;
  const r = await checkForUpdates();
  if (r && r.updateAvailable && r.version && r.version !== _auNotifiedVersion) {
    _auNotifiedVersion = r.version;
    notifyRenderer("kevrai:update-available", {
      version: r.version,
      currentVersion: r.currentVersion,
    });
  }
}

function scheduleUpdateChecks() {
  if (!app.isPackaged) return;
  // Give the window and sidecar time to settle; startup should not compete
  // with model/engine checks for the first seconds of bandwidth.
  const first = setTimeout(() => { runAutoUpdateCheck().catch(() => {}); }, 20_000);
  if (first.unref) first.unref();
  const repeat = setInterval(() => { runAutoUpdateCheck().catch(() => {}); }, 6 * 60 * 60 * 1000);
  if (repeat.unref) repeat.unref();
}

// ---------------------------------------------------------------------------
// IPC handlers — all validate inputs.
// ---------------------------------------------------------------------------

function registerIpc() {
  // Original / first-party surface (kept stable so renderer/app.js style wiring still works).
  ipcMain.handle("api:health",       async () => sidecarFetch("/api/health"));
  // ClawdChat heartbeat: sidecar reads ~/.clawdchat/credentials.json (mode 600)
  // and calls clawdchat.cn; the API key never reaches the renderer.
  ipcMain.handle("api:clawdchat-heartbeat", () =>
    sidecarFetch("/api/clawdchat/heartbeat", { method: "POST", timeoutMs: 30_000 }));
  // Faster Whisper: forward audio (multipart) to the sidecar transcription or
  // translation route. File data crosses IPC as a Uint8Array/Buffer.
  ipcMain.handle("api:asr", async (_e, payload) => {
    assert(payload && typeof payload === "object", "payload: invalid");
    assert(isString(payload.model, 128), "model: invalid");
    const data = payload.file && payload.file.data;
    assert(data && data.length, "file: invalid");
    const file = {
      filename: isString(payload.file.filename, 256) ? payload.file.filename : "audio",
      contentType: isString(payload.file.contentType, 128) ? payload.file.contentType : "application/octet-stream",
      data: Buffer.from(data),
    };
    const fields = {
      model: payload.model,
      language: isString(payload.language, 16) ? payload.language : null,
      response_format: isString(payload.response_format, 32) ? payload.response_format : "json",
      beam_size: Number.isFinite(Number(payload.beam_size)) ? Number(payload.beam_size) : 5,
      vad_filter: payload.vad_filter === false ? "false" : "true",
      word_timestamps: payload.word_timestamps ? "true" : null,
    };
    const mp = buildMultipart(fields, file);
    const route = payload.task === "translate"
      ? "/v1/audio/translations"
      : "/v1/audio/transcriptions";
    return sidecarFetch(route, {
      method: "POST",
      rawBody: mp.body,
      headers: { "Content-Type": mp.contentType },
      timeoutMs: 120_000,
    });
  });
  ipcMain.handle("api:asr:capabilities", async () =>
    sidecarFetch("/api/asr/capabilities"));
  // Sentence-transformers embeddings (JSON) -> OpenAI-compatible /v1/embeddings.
  ipcMain.handle("api:embeddings", async (_e, payload) => {
    assert(payload && typeof payload === "object", "payload: invalid");
    assert(isString(payload.model, 128), "model: invalid");
    const input = payload.input;
    const okInput = (isString(input, 65_536) && input.length)
      || (Array.isArray(input) && input.length <= 2048
        && input.every((x) => isString(x, 65_536) && x.length));
    assert(okInput, "input: invalid");
    return sidecarFetch("/v1/embeddings", {
      method: "POST",
      body: {
        model: payload.model,
        input,
        encoding_format: isString(payload.encoding_format, 16)
          ? payload.encoding_format : "float",
        normalize_embeddings: payload.normalize_embeddings === true,
      },
      timeoutMs: 120_000,
    });
  });
  ipcMain.handle("api:embeddings:capabilities", async () =>
    sidecarFetch("/api/embeddings/capabilities", { timeoutMs: 120_000 }));
  // Local knowledge base / RAG (JSON CRUD + retrieval).
  ipcMain.handle("api:knowledge:capabilities", async () =>
    sidecarFetch("/api/knowledge/capabilities", { timeoutMs: 120_000 }));
  ipcMain.handle("api:knowledge:list", async () =>
    sidecarFetch("/api/knowledge/kbs"));
  ipcMain.handle("api:knowledge:create", async (_e, payload) => {
    assert(payload && typeof payload === "object", "payload: invalid");
    assert(isString(payload.name, 120), "name: invalid");
    assert(isString(payload.model, 200), "model: invalid");
    return sidecarFetch("/api/knowledge/kbs", {
      method: "POST",
      body: {
        name: payload.name,
        model: payload.model,
        chunk_size: Number.isInteger(payload.chunk_size) ? payload.chunk_size : undefined,
        overlap: Number.isInteger(payload.overlap) ? payload.overlap : undefined,
      },
      timeoutMs: 60_000,
    });
  });
  ipcMain.handle("api:knowledge:get", async (_e, kbId) => {
    assert(isString(kbId, 64), "kbId: invalid");
    return sidecarFetch(`/api/knowledge/kbs/${encodeURIComponent(kbId)}`);
  });
  ipcMain.handle("api:knowledge:delete", async (_e, kbId) => {
    assert(isString(kbId, 64), "kbId: invalid");
    return sidecarFetch(`/api/knowledge/kbs/${encodeURIComponent(kbId)}`,
      { method: "DELETE" });
  });
  ipcMain.handle("api:knowledge:docs", async (_e, kbId) => {
    assert(isString(kbId, 64), "kbId: invalid");
    return sidecarFetch(`/api/knowledge/kbs/${encodeURIComponent(kbId)}/documents`);
  });
  ipcMain.handle("api:knowledge:add-doc", async (_e, payload) => {
    assert(payload && typeof payload === "object", "payload: invalid");
    assert(isString(payload.kb_id, 64), "kb_id: invalid");
    assert(isString(payload.filename, 255), "filename: invalid");
    assert(isString(payload.content, 8_000_000) && payload.content.length,
      "content: invalid");
    return sidecarFetch(
      `/api/knowledge/kbs/${encodeURIComponent(payload.kb_id)}/documents`,
      {
        method: "POST",
        body: {
          filename: payload.filename,
          content: payload.content,
          pinned: payload.pinned === true,
        },
        timeoutMs: 120_000,
      });
  });
  ipcMain.handle("api:knowledge:delete-doc", async (_e, payload) => {
    assert(payload && typeof payload === "object", "payload: invalid");
    assert(isString(payload.kb_id, 64), "kb_id: invalid");
    assert(isString(payload.doc_id, 64), "doc_id: invalid");
    return sidecarFetch(
      `/api/knowledge/kbs/${encodeURIComponent(payload.kb_id)}` +
      `/documents/${encodeURIComponent(payload.doc_id)}`,
      { method: "DELETE" });
  });
  ipcMain.handle("api:knowledge:set-pin", async (_e, payload) => {
    assert(payload && typeof payload === "object", "payload: invalid");
    assert(isString(payload.kb_id, 64), "kb_id: invalid");
    assert(isString(payload.doc_id, 64), "doc_id: invalid");
    return sidecarFetch(
      `/api/knowledge/kbs/${encodeURIComponent(payload.kb_id)}` +
      `/documents/${encodeURIComponent(payload.doc_id)}/pin`,
      { method: "POST", body: { pinned: payload.pinned === true } });
  });
  ipcMain.handle("api:knowledge:search", async (_e, payload) => {
    assert(payload && typeof payload === "object", "payload: invalid");
    assert(isString(payload.kb_id, 64), "kb_id: invalid");
    assert(isString(payload.query, 65_536) && payload.query.length,
      "query: invalid");
    return sidecarFetch(
      `/api/knowledge/kbs/${encodeURIComponent(payload.kb_id)}/search`,
      {
        method: "POST",
        body: { query: payload.query,
                top_k: Number.isInteger(payload.top_k) ? payload.top_k : undefined },
        timeoutMs: 120_000,
      });
  });
  ipcMain.handle("api:knowledge:ask", async (_e, payload) => {
    assert(payload && typeof payload === "object", "payload: invalid");
    assert(isString(payload.kb_id, 64), "kb_id: invalid");
    assert(isString(payload.question, 65_536) && payload.question.length,
      "question: invalid");
    return sidecarFetch(
      `/api/knowledge/kbs/${encodeURIComponent(payload.kb_id)}/ask`,
      {
        method: "POST",
        body: {
          question: payload.question,
          top_k: Number.isInteger(payload.top_k) ? payload.top_k : undefined,
          brain_model: isString(payload.brain_model, 200)
            ? payload.brain_model : "",
        },
        timeoutMs: 120_000,
      });
  });
  // Knowledge base export (download bundle) + import (upload bundle).
  ipcMain.handle("api:knowledge:export", async (_e, kbId) => {
    assert(isString(kbId, 64), "kbId: invalid");
    return sidecarFetch(
      `/api/knowledge/kbs/${encodeURIComponent(kbId)}/export`,
      { timeoutMs: 60_000 });
  });
  ipcMain.handle("api:knowledge:import", async (_e, payload) => {
    assert(payload && typeof payload === "object", "payload: invalid");
    assert(payload.bundle && typeof payload.bundle === "object",
      "bundle: invalid");
    return sidecarFetch("/api/knowledge/import", {
      method: "POST",
      body: { bundle: payload.bundle },
      timeoutMs: 120_000,
    });
  });
  // Unified full backup — on-disk state.
  ipcMain.handle("api:backup:disk:get", async () =>
    sidecarFetch("/api/backup/disk", { timeoutMs: 60_000 }));
  ipcMain.handle("api:backup:disk:put", async (_e, payload) => {
    assert(payload && typeof payload === "object", "payload: invalid");
    assert(payload.disk && typeof payload.disk === "object", "disk: invalid");
    const mode = payload.mode === "replace" ? "replace" : "merge";
    return sidecarFetch("/api/backup/disk", {
      method: "POST",
      body: { disk: payload.disk, mode },
      timeoutMs: 180_000,
    });
  });
  // WebDAV cloud backup sync — config / test / push / pull.
  ipcMain.handle("api:backup:webdav:config:get", async () =>
    sidecarFetch("/api/backup/webdav/config", { timeoutMs: 15_000 }));
  ipcMain.handle("api:backup:webdav:config:set", async (_e, payload) => {
    assert(payload && typeof payload === "object", "payload: invalid");
    return sidecarFetch("/api/backup/webdav/config", {
      method: "POST",
      body: {
        url: isString(payload.url, 2048) ? payload.url : "",
        username: isString(payload.username, 256) ? payload.username : "",
        password: typeof payload.password === "string" ? payload.password : "",
        remote_path: isString(payload.remote_path, 1024) ? payload.remote_path : "",
      },
      timeoutMs: 15_000,
    });
  });
  ipcMain.handle("api:backup:webdav:test", async (_e, payload) => {
    const p = (payload && typeof payload === "object") ? payload : {};
    return sidecarFetch("/api/backup/webdav/test", {
      method: "POST",
      body: {
        url: isString(p.url, 2048) ? p.url : "",
        username: isString(p.username, 256) ? p.username : "",
        password: typeof p.password === "string" ? p.password : "",
        remote_path: isString(p.remote_path, 1024) ? p.remote_path : "",
      },
      timeoutMs: 30_000,
    });
  });
  ipcMain.handle("api:backup:webdav:push", async () =>
    sidecarFetch("/api/backup/webdav/push", { timeoutMs: 180_000 }));
  ipcMain.handle("api:backup:webdav:pull", async (_e, payload) => {
    const p = (payload && typeof payload === "object") ? payload : {};
    return sidecarFetch("/api/backup/webdav/pull", {
      method: "POST",
      body: { mode: p.mode === "replace" ? "replace" : "merge" },
      timeoutMs: 180_000,
    });
  });
  // On-device text translation through the local brain.
  ipcMain.handle("api:translate", async (_e, payload) => {
    assert(payload && typeof payload === "object", "payload: invalid");
    assert(isString(payload.text, 8000) && payload.text.length, "text: invalid");
    assert(isString(payload.target_lang, 16), "target_lang: invalid");
    return sidecarFetch("/api/translate", {
      method: "POST",
      body: {
        text: payload.text,
        source_lang: isString(payload.source_lang, 16) ? payload.source_lang : "auto",
        target_lang: payload.target_lang,
        model: isString(payload.model, 200) ? payload.model : "",
      },
      timeoutMs: 180_000,
    });
  });
  // Demucs music source separation (multipart upload of one track).
  ipcMain.handle("api:separation", async (_e, payload) => {
    assert(payload && typeof payload === "object", "payload: invalid");
    assert(isString(payload.model, 64), "model: invalid");
    const data = payload.file && payload.file.data;
    assert(data && data.length, "file: invalid");
    const file = {
      filename: isString(payload.file.filename, 256) ? payload.file.filename : "audio",
      contentType: isString(payload.file.contentType, 128)
        ? payload.file.contentType : "application/octet-stream",
      data: Buffer.from(data),
    };
    const fields = {
      model: payload.model,
      device: isString(payload.device, 16) ? payload.device : "auto",
      shifts: Number.isFinite(Number(payload.shifts)) ? Number(payload.shifts) : 1,
      overlap: Number.isFinite(Number(payload.overlap)) ? Number(payload.overlap) : 0.25,
      jobs: Number.isFinite(Number(payload.jobs)) ? Number(payload.jobs) : 0,
    };
    const mp = buildMultipart(fields, file);
    return sidecarFetch("/api/separation/separate", {
      method: "POST", rawBody: mp.body,
      headers: { "Content-Type": mp.contentType }, timeoutMs: 120_000,
    });
  });
  ipcMain.handle("api:separation:capabilities", async () =>
    sidecarFetch("/api/separation/capabilities"));
  ipcMain.handle("api:separation:stream", async (_e, params) => {
    assert(params && isString(params.job_id, 40) && isString(params.stem, 128),
      "stream params: invalid");
    const q = `job_id=${encodeURIComponent(params.job_id)}` +
      `&stem=${encodeURIComponent(params.stem)}`;
    const r = await sidecarFetchBytes(`/api/separation/stream?${q}`);
    return new Uint8Array(r.bytes);
  });
  ipcMain.handle("api:tts-piper:capabilities", async () =>
    sidecarFetch("/api/tts-piper/capabilities"));
  ipcMain.handle("api:tts-piper:synthesize", async (_e, payload) => {
    assert(payload && typeof payload === "object", "payload: invalid");
    assert(isString(payload.voice_id, 64), "voice_id: invalid");
    assert(isString(payload.text, 5000), "text: invalid");
    const body = {
      voice_id: payload.voice_id,
      text: payload.text,
      length_scale: Number.isFinite(Number(payload.length_scale))
        ? Number(payload.length_scale) : 1.0,
      use_cuda: Boolean(payload.use_cuda),
    };
    return sidecarFetch("/api/tts-piper/synthesize", {
      method: "POST", rawBody: Buffer.from(JSON.stringify(body)),
      headers: { "Content-Type": "application/json" }, timeoutMs: 120_000,
    });
  });
  ipcMain.handle("api:tts-piper:stream", async (_e, params) => {
    assert(params && isString(params.job_id, 80), "stream params: invalid");
    const q = `job_id=${encodeURIComponent(params.job_id)}`;
    const r = await sidecarFetchBytes(`/api/tts-piper/stream?${q}`);
    return new Uint8Array(r.bytes);
  });

  // ---- Open World Lab (v4.19.0) -----------------------------------------
  ipcMain.handle("api:openworld:status", async () =>
    sidecarFetch("/api/openworld/status"));
  ipcMain.handle("api:openworld:pipeline-status", async () =>
    sidecarFetch("/api/openworld/pipeline/status"));
  ipcMain.handle("api:openworld:pipeline-run", async (_e, payload) => {
    const p = (payload && typeof payload === "object") ? payload : {};
    assert(isString(p.stage_id, 64), "stage_id: invalid");
    return sidecarFetch("/api/openworld/pipeline/run", {
      method: "POST",
      body: {
        stage_id: p.stage_id,
        input_path: isString(p.input_path, 4096) ? p.input_path : "",
        prompt: isString(p.prompt, 4096) ? p.prompt : "",
        output_dir: isString(p.output_dir, 4096) ? p.output_dir : "",
      },
      timeoutMs: 600_000,
    });
  });
  ipcMain.handle("api:openworld:street-search", async (_e, payload) => {
    const p = (payload && typeof payload === "object") ? payload : {};
    const lat = Number(p.lat), lon = Number(p.lon);
    assert(Number.isFinite(lat) && Number.isFinite(lon), "lat/lon: invalid");
    const qs = new URLSearchParams({
      lat: String(lat), lon: String(lon),
      radius: String(Math.trunc(Number(p.radius) || 350)),
      limit: String(Math.trunc(Number(p.limit) || 12)),
    });
    return sidecarFetch(`/api/openworld/street/search?${qs.toString()}`);
  });
  ipcMain.handle("api:openworld:street-image", async (_e, url) => {
    assert(isString(url, 4096), "url: invalid");
    const r = await sidecarFetchBytes(
      `/api/openworld/street/image?url=${encodeURIComponent(url)}`, 60_000);
    const buf = r.bytes;
    let type = "image/jpeg";
    if (buf.length >= 8 && buf[0] === 0x89 && buf[1] === 0x50) type = "image/png";
    else if (buf.length >= 12 && buf.slice(8, 12).toString() === "WEBP") type = "image/webp";
    return { bytes: new Uint8Array(buf), contentType: type };
  });
  ipcMain.handle("api:openworld:depth-model", async () =>
    sidecarFetch("/api/openworld/depth/model", {
      method: "POST", timeoutMs: 300_000,
    }));
  ipcMain.handle("api:openworld:depth", async (_e, payload) => {
    assert(payload && isString(payload.image_path, 4096), "image_path: invalid");
    const body = {
      image_path: payload.image_path,
      max_side: Math.trunc(Number(payload.max_side) || 1024),
    };
    return sidecarFetch("/api/openworld/depth", {
      method: "POST", body, timeoutMs: 180_000,
    });
  });
  ipcMain.handle("api:openworld:reconstruct", async (_e, payload) => {
    assert(payload && Array.isArray(payload.image_paths), "image_paths: invalid");
    const paths = payload.image_paths.filter((p) => isString(p, 4096)).slice(0, 6);
    assert(paths.length >= 1, "image_paths: empty");
    const body = {
      image_paths: paths,
      max_points: Math.max(10_000, Math.min(300_000,
        Math.trunc(Number(payload.max_points) || 180_000))),
      max_side: Math.max(256, Math.min(2048,
        Math.trunc(Number(payload.max_side) || 640))),
    };
    return sidecarFetch("/api/openworld/reconstruct", {
      method: "POST", body, timeoutMs: 300_000,
    });
  });
  ipcMain.handle("api:openworld:scene-file", async (_e, sceneId) => {
    assert(isString(sceneId, 80) && /^[A-Za-z0-9._-]+$/.test(sceneId), "scene_id: invalid");
    const r = await sidecarFetchBytes(
      `/api/openworld/scene/${encodeURIComponent(sceneId)}.ply`, 120_000);
    return new Uint8Array(r.bytes);
  });
  // ---- 骨骼角色（GLB / FBX）----------------------------------------------
  // 内置示例资产：随包发布，用于在没有显卡和生成模型的机器上验证渲染链路。
  ipcMain.handle("api:rig:sample", async () => {
    const p = path.join(__dirname, "..", "assets", "models", "sample-rigged-mannequin.glb");
    const buf = await fsp.readFile(p);
    return new Uint8Array(buf);
  });
  // v4.19.0: built-in sample room (self-made, license-clean) + external
  // scene files (HY-World 2.0 mesh exports: GLB / glTF / OBJ).
  ipcMain.handle("api:rig:sample-scene", async () => {
    const p = path.join(__dirname, "..", "assets", "models", "sample-room.glb");
    const buf = await fsp.readFile(p);
    return new Uint8Array(buf);
  });
  ipcMain.handle("api:rig:read-scene", async (_e, filePath) => {
    assert(isString(filePath, 4096), "path: invalid");
    const ext = path.extname(filePath).toLowerCase();
    assert(ext === ".glb" || ext === ".gltf" || ext === ".obj", "path: only .glb / .gltf / .obj");
    const st = await fsp.stat(filePath);
    assert(st.isFile(), "path: not a file");
    assert(st.size > 0 && st.size <= 400 * 1024 * 1024, "path: size out of range");
    const buf = await fsp.readFile(filePath);
    return new Uint8Array(buf);
  });
  ipcMain.handle("api:rig:read-cloud", async (_e, filePath) => {
    assert(isString(filePath, 4096), "path: invalid");
    const ext = path.extname(filePath).toLowerCase();
    assert(ext === ".ply", "path: only .ply");
    const st = await fsp.stat(filePath);
    assert(st.isFile(), "path: not a file");
    assert(st.size > 0 && st.size <= 400 * 1024 * 1024, "path: size out of range");
    const buf = await fsp.readFile(filePath);
    return new Uint8Array(buf);
  });
  ipcMain.handle("api:rig:read-model", async (_e, filePath) => {
    assert(isString(filePath, 4096), "path: invalid");
    const ext = path.extname(filePath).toLowerCase();
    assert(ext === ".glb" || ext === ".fbx", "path: only .glb / .fbx");
    const st = await fsp.stat(filePath);
    assert(st.isFile(), "path: not a file");
    assert(st.size > 0 && st.size <= 400 * 1024 * 1024, "path: size out of range");
    const buf = await fsp.readFile(filePath);
    return new Uint8Array(buf);
  });
  ipcMain.handle("api:openworld:audio-script", async (_e, payload) => {
    const p = (payload && typeof payload === "object") ? payload : {};
    const body = {
      mode: isString(p.mode, 20) ? p.mode : "podcast",
      topic: isString(p.topic, 4000) ? p.topic : "",
      source_text: isString(p.source_text, 12000) ? p.source_text : "",
      language: isString(p.language, 10) ? p.language : "zh",
      level: isString(p.level, 20) ? p.level : "intermediate",
      duration_min: Math.max(1, Math.min(20, Math.trunc(Number(p.duration_min) || 5))),
      tone: isString(p.tone, 200) ? p.tone : "",
    };
    if (!body.topic && !body.source_text) throw new Error("topic/source_text: empty");
    return sidecarFetch("/api/openworld/audio/script", {
      method: "POST", body, timeoutMs: 180_000,
    });
  });
  ipcMain.handle("api:openworld:audio-synthesize", async (_e, payload) => {
    assert(payload && Array.isArray(payload.segments) && payload.segments.length,
      "segments: invalid");
    const body = {
      title: isString(payload.title, 200) ? payload.title : "",
      voice_a: isString(payload.voice_a, 120) ? payload.voice_a : "",
      voice_b: isString(payload.voice_b, 120) ? payload.voice_b : "",
      gap_ms: Math.max(0, Math.min(3000, Math.trunc(Number(payload.gap_ms) || 300))),
      segments: payload.segments.slice(0, 60).map((s) => ({
        speaker: isString(s && s.speaker, 20) ? s.speaker : "A",
        text: isString(s && s.text, 4000) ? s.text : "",
        voice_id: isString(s && s.voice_id, 120) ? s.voice_id : "",
      })),
    };
    return sidecarFetch("/api/openworld/audio/synthesize", {
      method: "POST", body, timeoutMs: 600_000,
    });
  });
  ipcMain.handle("api:openworld:audio-file", async (_e, jobId) => {
    assert(isString(jobId, 80), "job_id: invalid");
    const r = await sidecarFetchBytes(
      `/api/openworld/audio/file/${encodeURIComponent(jobId)}.wav`, 120_000);
    return new Uint8Array(r.bytes);
  });
  ipcMain.handle("api:openworld:decide", async (_e, payload) =>
    sidecarFetch("/api/openworld/decide", {
      method: "POST", body: payload || {}, timeoutMs: 120_000,
    }));
  ipcMain.handle("api:openworld:turtle", async (_e, payload) =>
    sidecarFetch("/api/openworld/turtle/ask", {
      method: "POST", body: payload || {}, timeoutMs: 120_000,
    }));
  ipcMain.handle("api:multimodal:capabilities", async () =>
    sidecarFetch("/api/multimodal/capabilities"));
  ipcMain.handle("api:multimodal:chat", async (_e, payload) => {
    assert(payload && typeof payload === "object", "payload: invalid");
    assert(Array.isArray(payload.messages) && payload.messages.length >= 1,
      "messages: invalid");
    const body = {
      model: isString(payload.model, 128) ? payload.model : "smolvlm-256",
      messages: payload.messages,
      max_tokens: Number.isFinite(Number(payload.max_tokens))
        ? Number(payload.max_tokens) : 512,
      stream: false,
    };
    return sidecarFetch("/api/multimodal/chat", {
      method: "POST", rawBody: Buffer.from(JSON.stringify(body)),
      headers: { "Content-Type": "application/json" }, timeoutMs: 300_000,
    });
  });
  ipcMain.handle("api:multimodal:generate-image", async (_e, payload) => {
    assert(payload && typeof payload === "object", "payload: invalid");
    assert(isString(payload.prompt, 2000), "prompt: invalid");
    const body = {
      model: isString(payload.model, 4096) ? payload.model : "janus-pro-7b",
      prompt: payload.prompt,
      guidance_scale: Number.isFinite(Number(payload.guidance_scale))
        ? Number(payload.guidance_scale) : 5.0,
      seed: Number.isFinite(Number(payload.seed))
        ? Number(payload.seed) : null,
      num_images: Number.isFinite(Number(payload.num_images))
        ? Math.min(4, Math.max(1, Number(payload.num_images))) : 1,
      do_sample: payload.do_sample === true,
      width: Number.isFinite(Number(payload.width))
        ? Math.min(2048, Math.max(256, Number(payload.width))) : 512,
      height: Number.isFinite(Number(payload.height))
        ? Math.min(2048, Math.max(256, Number(payload.height))) : 512,
      num_inference_steps: Number.isFinite(Number(payload.num_inference_steps))
        ? Math.min(100, Math.max(1, Number(payload.num_inference_steps))) : 20,
      allow_any_diffusers: payload.allow_any_diffusers === true,
    };
    return sidecarFetch("/api/multimodal/generate-image", {
      method: "POST", rawBody: Buffer.from(JSON.stringify(body)),
      headers: { "Content-Type": "application/json" }, timeoutMs: 600_000,
    });
  });
  ipcMain.handle("api:local:transformers-chat", async (_e, payload) => {
    assert(payload && typeof payload === "object", "payload: invalid");
    assert(isString(payload.model, 4096), "model: invalid");
    assert(isString(payload.question, 8000), "question: invalid");
    const body = {
      model: payload.model,
      question: payload.question,
      system: isString(payload.system, 4000) ? payload.system : "",
      max_new_tokens: Number.isFinite(Number(payload.max_new_tokens))
        ? Math.min(4096, Math.max(1, Number(payload.max_new_tokens))) : 512,
    };
    return sidecarFetch("/api/local/transformers/chat", {
      method: "POST", rawBody: Buffer.from(JSON.stringify(body)),
      headers: { "Content-Type": "application/json" }, timeoutMs: 1_800_000,
    });
  });
  ipcMain.handle("api:local:video", async (_e, payload) => {
    assert(payload && typeof payload === "object", "payload: invalid");
    assert(isString(payload.model, 4096), "model: invalid");
    assert(isString(payload.prompt, 8000), "prompt: invalid");
    const body = {
      model: payload.model,
      prompt: payload.prompt,
      image_path: isString(payload.image_path, 4096) ? payload.image_path : null,
      width: clampInt(payload.width, 256, 2048, 512),
      height: clampInt(payload.height, 256, 2048, 512),
      num_frames: clampInt(payload.num_frames, 4, 257, 16),
      fps: clampInt(payload.fps, 1, 60, 8),
      num_inference_steps: clampInt(payload.num_inference_steps, 1, 100, 20),
      guidance_scale: Number.isFinite(Number(payload.guidance_scale))
        ? Number(payload.guidance_scale) : 5,
      seed: Number.isFinite(Number(payload.seed)) ? Number(payload.seed) : null,
      output_format: payload.output_format === "gif" ? "gif" : "mp4",
    };
    return sidecarFetch("/api/local/video", {
      method: "POST", rawBody: Buffer.from(JSON.stringify(body)),
      headers: { "Content-Type": "application/json" }, timeoutMs: 3_600_000,
    });
  });
  ipcMain.handle("api:local:audio", async (_e, payload) => {
    assert(payload && typeof payload === "object", "payload: invalid");
    assert(isString(payload.model, 4096), "model: invalid");
    assert(isString(payload.prompt, 8000), "prompt: invalid");
    const body = {
      model: payload.model,
      prompt: payload.prompt,
      duration_s: Math.min(120, Math.max(1, Number(payload.duration_s) || 10)),
      num_inference_steps: clampInt(payload.num_inference_steps, 1, 200, 50),
      guidance_scale: Number.isFinite(Number(payload.guidance_scale))
        ? Number(payload.guidance_scale) : 3,
      seed: Number.isFinite(Number(payload.seed)) ? Number(payload.seed) : null,
    };
    return sidecarFetch("/api/local/audio", {
      method: "POST", rawBody: Buffer.from(JSON.stringify(body)),
      headers: { "Content-Type": "application/json" }, timeoutMs: 3_600_000,
    });
  });
  ipcMain.handle("api:local:tts", async (_e, payload) => {
    assert(payload && typeof payload === "object", "payload: invalid");
    assert(isString(payload.model, 4096), "model: invalid");
    assert(isString(payload.text, 8000), "text: invalid");
    const body = {
      model: payload.model,
      text: payload.text,
      speaker: isString(payload.speaker, 128) ? payload.speaker : "",
      language: isString(payload.language, 64) ? payload.language : "",
      instruct: isString(payload.instruct, 2000) ? payload.instruct : "",
      reference_audio: isString(payload.reference_audio, 4096) ? payload.reference_audio : "",
      reference_text: isString(payload.reference_text, 4000) ? payload.reference_text : "",
    };
    return sidecarFetch("/api/local/tts", {
      method: "POST", rawBody: Buffer.from(JSON.stringify(body)),
      headers: { "Content-Type": "application/json" }, timeoutMs: 1_800_000,
    });
  });
  ipcMain.handle("api:music:capabilities", async () =>
    sidecarFetch("/api/music/capabilities"));
  ipcMain.handle("api:music:generate", async (_e, payload) => {
    assert(payload && typeof payload === "object", "payload: invalid");
    assert(isString(payload.prompt, 2000), "prompt: invalid");
    const dur = Number(payload.duration_s);
    const guidance = Number(payload.guidance_scale);
    const body = {
      model: isString(payload.model, 128) ? payload.model : "musicgen-small",
      prompt: payload.prompt,
      duration_s: Number.isFinite(dur) ? Math.min(60, Math.max(1, dur)) : 15,
      guidance_scale: Number.isFinite(guidance)
        ? Math.min(20, Math.max(0.1, guidance)) : 3.0,
      seed: Number.isFinite(Number(payload.seed))
        ? Number(payload.seed) : null,
      do_sample: payload.do_sample !== false,
    };
    return sidecarFetch("/api/music/generate", {
      method: "POST", rawBody: Buffer.from(JSON.stringify(body)),
      headers: { "Content-Type": "application/json" }, timeoutMs: 600_000,
    });
  });
  ipcMain.handle("api:categories",   async () => sidecarFetch("/api/categories"));
  ipcMain.handle("api:models", async (_e, params) => {
    const p = (params && typeof params === "object") ? params : {};
    const qs = new URLSearchParams();
    if (isString(p.category, 64)) qs.set("category", p.category);
    if (isString(p.q, 200)) qs.set("q", p.q);
    return sidecarFetch(`/api/models?${qs.toString()}`);
  });
  ipcMain.handle("api:model:detail", async (_e, id) => {
    assert(isString(id, 128), "id: invalid");
    return sidecarFetch(`/api/models/${encodeURIComponent(id)}`);
  });
  ipcMain.handle("api:model:revisions", async (_e, id) => {
    assert(isString(id, 128), "id: invalid");
    return sidecarFetch(`/api/models/${encodeURIComponent(id)}/revisions`);
  });
  ipcMain.handle("api:model:gguf-files", async (_e, id, revision) => {
    assert(isString(id, 128), "id: invalid");
    const qs = new URLSearchParams();
    if (typeof revision === "string" && revision) qs.set("revision", revision.slice(0, 128));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return sidecarFetch(`/api/models/${encodeURIComponent(id)}/gguf-files${suffix}`);
  });
  ipcMain.handle("api:gguf-repos",    async () => sidecarFetch("/api/gguf-repos"));
  // 引擎路由：问后端"这个模型该用哪个引擎、走哪个端点"。
  // 后端 /api/engine/route 早已存在，但此前没有任何 IPC 桥接，前端
  // engine-route.js 只能自己拼 URL 调 api.get()（该方法根本不存在）→
  // 打开模型页必抛 TypeError。这里补上正式通道。
  ipcMain.handle("api:engine:route", async (_e, params) => {
    const p = params && typeof params === "object" ? params : {};
    const engine = Array.isArray(p.engine) ? p.engine : [];
    assert(engine.every((x) => isString(x, 128)), "engine: invalid");
    const modelId = isString(p.model_id, 256) ? p.model_id : "";
    const category = isString(p.category, 32) ? p.category : "";
    const q = new URLSearchParams();
    if (engine.length) q.set("engine", engine.join(","));
    if (modelId) q.set("model_id", modelId);
    if (category) q.set("category", category);
    const suffix = q.toString() ? `?${q.toString()}` : "";
    return sidecarFetch(`/api/engine/route${suffix}`);
  });

  // ------------------------------------------------------------------
  // 通道补全：以下后端路由此前只有实现、没有任何 IPC 桥接，等于 UI 上不存在。
  // 统一在此补齐，命名沿用 api:<域>:<动作> 约定。
  // ------------------------------------------------------------------

  // 用途槽位（Cherry Studio 式分槽选模）
  ipcMain.handle("api:roles", async (_e, opts) => {
    const o = (opts && typeof opts === "object") ? opts : {};
    const qs = Number.isFinite(Number(o.vram_budget))
      ? `?vram_budget=${encodeURIComponent(String(o.vram_budget))}` : "";
    return sidecarFetch(`/api/roles${qs}`);
  });
  ipcMain.handle("api:roles:capabilities", async () =>
    sidecarFetch("/api/roles/capabilities"));
  ipcMain.handle("api:roles:fit", async (_e, vramBudget) => {
    const v = Number(vramBudget);
    assert(Number.isFinite(v) && v > 0, "vram_budget: invalid");
    return sidecarFetch(`/api/roles/fit?vram_budget=${encodeURIComponent(String(v))}`);
  });
  ipcMain.handle("api:roles:pin", async (_e, payload) => {
    assert(payload && isString(payload.role, 64), "role: invalid");
    const modelId = isString(payload.model_id, 256) ? payload.model_id : "";
    return sidecarFetch("/api/roles/pin", {
      method: "POST", body: { role: payload.role, model_id: modelId },
    });
  });
  ipcMain.handle("api:roles:unpin", async (_e, role) => {
    assert(isString(role, 64), "role: invalid");
    return sidecarFetch(`/api/roles/pin/${encodeURIComponent(role)}`, { method: "DELETE" });
  });

  // 参数人话化
  ipcMain.handle("api:params", async () => sidecarFetch("/api/params"));
  ipcMain.handle("api:params:explain", async (_e, p) => {
    const o = (p && typeof p === "object") ? p : {};
    assert(isString(o.key, 128), "key: invalid");
    const v = Number(o.value);
    assert(Number.isFinite(v), "value: invalid");
    const qs = new URLSearchParams({ key: o.key, value: String(v) });
    return sidecarFetch(`/api/params/explain?${qs.toString()}`);
  });
  ipcMain.handle("api:params:scenario", async (_e, key) => {
    assert(isString(key, 128), "key: invalid");
    return sidecarFetch(`/api/params/scenarios/${encodeURIComponent(key)}`);
  });
  ipcMain.handle("api:params:scenario-values", async (_e, key) => {
    assert(isString(key, 128), "key: invalid");
    return sidecarFetch(`/api/params/scenario-values/${encodeURIComponent(key)}`);
  });
  // Agent 可用工具清单（此前后端有实现、UI 无任何通道）
  ipcMain.handle("api:agent:tools", async () => sidecarFetch("/api/agent/tools"));
  ipcMain.handle("api:params:explain-all", async (_e, payload) => {
    const body = (payload && typeof payload === "object") ? payload : {};
    return sidecarFetch("/api/params/explain-all", { method: "POST", body });
  });

  // 声音克隆（TTS）
  ipcMain.handle("api:tts-piper:clones", async () =>
    sidecarFetch("/api/tts-piper/clones"));
  ipcMain.handle("api:tts-piper:clone-create", async (_e, payload) => {
    assert(payload && isString(payload.name, 128), "name: invalid");
    const data = payload.file && payload.file.data;
    assert(data && data.length, "file: invalid");
    const file = {
      filename: isString(payload.file.filename, 256) ? payload.file.filename : "ref.wav",
      contentType: isString(payload.file.contentType, 128)
        ? payload.file.contentType : "application/octet-stream",
      data: Buffer.from(data),
    };
    const mp = buildMultipart({ name: payload.name }, file);
    return sidecarFetch("/api/tts-piper/clones", {
      method: "POST", rawBody: mp.body,
      headers: { "Content-Type": mp.contentType }, timeoutMs: 180_000,
    });
  });
  ipcMain.handle("api:tts-piper:clone-delete", async (_e, name) => {
    assert(isString(name, 128), "name: invalid");
    return sidecarFetch(`/api/tts-piper/clones/${encodeURIComponent(name)}`,
      { method: "DELETE" });
  });

  // 外部 OpenAI 兼容推理服务（vLLM / SGLang / Ollama 共用）
  ipcMain.handle("api:engines:external-scan", async (_e, force) =>
    sidecarFetch(`/api/engines/external-scan${force ? "?force=true" : ""}`));
  ipcMain.handle("api:vllm:status", async () => sidecarFetch("/api/vllm/status"));
  ipcMain.handle("api:vllm:config", async (_e, payload) =>
    sidecarFetch("/api/vllm/config", { method: "POST", body: payload || {} }));
  ipcMain.handle("api:vllm:models", async (_e, baseUrl) => {
    const qs = isString(baseUrl, 512) ? `?base_url=${encodeURIComponent(baseUrl)}` : "";
    return sidecarFetch(`/api/vllm/models${qs}`);
  });

  // Magnitude：GPU / RAM / SSD 专家分层，外加与 KV 分层的容量规划
  ipcMain.handle("api:magnitude:status", async (_e, baseUrl) => {
    const qs = isString(baseUrl, 512) ? `?base_url=${encodeURIComponent(baseUrl)}` : "";
    return sidecarFetch(`/api/magnitude/status${qs}`);
  });
  ipcMain.handle("api:magnitude:config", async (_e, payload) =>
    sidecarFetch("/api/magnitude/config", { method: "POST", body: payload || {} }));
  ipcMain.handle("api:magnitude:models", async (_e, baseUrl) => {
    const qs = isString(baseUrl, 512) ? `?base_url=${encodeURIComponent(baseUrl)}` : "";
    return sidecarFetch(`/api/magnitude/models${qs}`);
  });
  ipcMain.handle("api:magnitude:plan", async (_e, payload) =>
    sidecarFetch("/api/magnitude/plan", { method: "POST", body: payload || {} }));

  // hybrid-engine：联合调度预览（仿真，不是推理服务）。
  // 单次仿真在本机约 6–10s、K×W 扫描约 30–60s，因此这一类调用必须显式放宽
  // 超时；默认 30s 会把它当成故障。
  ipcMain.handle("api:hybrid:status", async (_e, engineDir) => {
    const qs = isString(engineDir, 1024) ? `?engine_dir=${encodeURIComponent(engineDir)}` : "";
    return sidecarFetch(`/api/hybrid/status${qs}`, { timeoutMs: 60_000 });
  });
  ipcMain.handle("api:hybrid:config", async (_e, payload) =>
    sidecarFetch("/api/hybrid/config", { method: "POST", body: payload || {} }));
  ipcMain.handle("api:hybrid:simulate", async (_e, payload) =>
    sidecarFetch("/api/hybrid/simulate", { method: "POST", body: payload || {}, timeoutMs: 180_000 }));
  ipcMain.handle("api:hybrid:sweep", async (_e, payload) =>
    sidecarFetch("/api/hybrid/sweep", { method: "POST", body: payload || {}, timeoutMs: 600_000 }));
  ipcMain.handle("api:hybrid:recommend", async (_e, payload) =>
    sidecarFetch("/api/hybrid/recommend", { method: "POST", body: payload || {}, timeoutMs: 180_000 }));
  // v1.0.0 real engine: this spawns python3 and loads weights, so it is the
  // same 180 s budget as a simulation, not the default 30 s.
  ipcMain.handle("api:hybrid:models", async (_e, payload) =>
    sidecarFetch("/api/hybrid/models", { method: "POST", body: payload || {}, timeoutMs: 60_000 }));
  ipcMain.handle("api:hybrid:generate", async (_e, payload) =>
    sidecarFetch("/api/hybrid/generate", { method: "POST", body: payload || {}, timeoutMs: 180_000 }));
  ipcMain.handle("api:hybrid:bench", async (_e, payload) =>
    sidecarFetch("/api/hybrid/bench", { method: "POST", body: payload || {}, timeoutMs: 180_000 }));
  // v1.1.0: Qwen2.5-0.5B 真模型对话。CPU 上约 1 tok/s，96 token 上限 + 300s。
  ipcMain.handle("api:hybrid:chat", async (_e, payload) =>
    sidecarFetch("/api/hybrid/chat", { method: "POST", body: payload || {}, timeoutMs: 300_000 }));
  // v1.6.0/v1.7.0: 35B MoE 对话（Qwen3.5-35B-A3B / Qwen4-35B-A3B GPTQ-Int4）。
  // 2 核 / 4 GB 上单次回复可达数分钟；后端超时上限 840s，IPC 给 900s。
  ipcMain.handle("api:hybrid:moe-chat", async (_e, payload) =>
    sidecarFetch("/api/hybrid/moe-chat", { method: "POST", body: payload || {}, timeoutMs: 900_000 }));
  // v1.5.0 多模态：Whisper 转写 / Piper 合成 / sd-turbo 文生图（各自独立子进程）
  ipcMain.handle("api:hybrid:transcribe", async (_e, payload) =>
    sidecarFetch("/api/hybrid/transcribe", { method: "POST", body: payload || {}, timeoutMs: 240_000 }));
  ipcMain.handle("api:hybrid:tts", async (_e, payload) =>
    sidecarFetch("/api/hybrid/tts", { method: "POST", body: payload || {}, timeoutMs: 240_000 }));
  ipcMain.handle("api:hybrid:image", async (_e, payload) =>
    sidecarFetch("/api/hybrid/image", { method: "POST", body: payload || {}, timeoutMs: 480_000 }));

  // 3D 生成
  ipcMain.handle("api:3d:capabilities", async () =>
    sidecarFetch("/api/3d/capabilities"));
  ipcMain.handle("api:3d:generate", async (_e, payload) =>
    sidecarFetch("/api/3d/generate", { method: "POST", body: payload || {} }));
  ipcMain.handle("api:3d:tasks", async () => sidecarFetch("/api/3d/tasks"));
  ipcMain.handle("api:3d:task", async (_e, taskId) => {
    assert(isString(taskId, 128), "task_id: invalid");
    return sidecarFetch(`/api/3d/tasks/${encodeURIComponent(taskId)}`);
  });
  ipcMain.handle("api:3d:cancel", async (_e, taskId) => {
    assert(isString(taskId, 128), "task_id: invalid");
    return sidecarFetch(`/api/3d/tasks/${encodeURIComponent(taskId)}/cancel`,
      { method: "POST" });
  });
  ipcMain.handle("api:3d:outputs", async () => sidecarFetch("/api/3d/outputs"));

  // Sculta 参数化建模（纯 CPU，原生二进制或无权重 npx 回退）
  ipcMain.handle("api:sculta:status", async (_e, force) =>
    sidecarFetch(`/api/sculta/status${force ? "?force=true" : ""}`));
  ipcMain.handle("api:sculta:install", async () =>
    sidecarFetch("/api/sculta/install", { method: "POST", body: {}, timeoutMs: 300_000 }));
  ipcMain.handle("api:sculta:eval", async (_e, payload) =>
    sidecarFetch("/api/sculta/eval", { method: "POST", body: payload || {}, timeoutMs: 120_000 }));
  ipcMain.handle("api:sculta:lint", async (_e, payload) =>
    sidecarFetch("/api/sculta/lint", { method: "POST", body: payload || {}, timeoutMs: 90_000 }));
  ipcMain.handle("api:sculta:inspect", async (_e, filePath) => {
    assert(isString(filePath, 600), "path: invalid");
    return sidecarFetch("/api/sculta/inspect", { method: "POST", body: { path: filePath } });
  });
  ipcMain.handle("api:sculta:spec", async (_e, topic) => {
    const qs = isString(topic, 64) && topic ? `?topic=${encodeURIComponent(topic)}` : "";
    return sidecarFetch(`/api/sculta/spec${qs}`);
  });

  // LLM-as-a-Verifier 自验证择优（成对校验可能较慢：单次 600s / 锦标赛 600s）
  ipcMain.handle("api:verifier:status", async (_e, probe) =>
    sidecarFetch(`/api/verifier/status${probe === false ? "?probe=false" : ""}`, { timeoutMs: 20_000 }));
  ipcMain.handle("api:verifier:config", async (_e, payload) =>
    sidecarFetch("/api/verifier/config", { method: "POST", body: payload || {}, timeoutMs: 20_000 }));
  ipcMain.handle("api:verifier:compare", async (_e, payload) =>
    sidecarFetch("/api/verifier/compare", { method: "POST", body: payload || {}, timeoutMs: 600_000 }));
  ipcMain.handle("api:verifier:select", async (_e, payload) =>
    sidecarFetch("/api/verifier/select", { method: "POST", body: payload || {}, timeoutMs: 600_000 }));
  ipcMain.handle("api:verifier:usage-reset", async () =>
    sidecarFetch("/api/verifier/usage/reset", { method: "POST", body: {}, timeoutMs: 10_000 }));

  // ComfyUI 通用后端
  ipcMain.handle("api:comfyui:status", async (_e, baseUrl) => {
    const qs = isString(baseUrl, 512) ? `?base_url=${encodeURIComponent(baseUrl)}` : "";
    return sidecarFetch(`/api/comfyui/status${qs}`);
  });
  ipcMain.handle("api:comfyui:music-templates", async () =>
    sidecarFetch("/api/comfyui/music/templates"));
  ipcMain.handle("api:comfyui:music-build", async (_e, payload) =>
    sidecarFetch("/api/comfyui/music/build", { method: "POST", body: payload || {} }));
  ipcMain.handle("api:comfyui:music-generate", async (_e, payload) =>
    sidecarFetch("/api/comfyui/music/generate", { method: "POST", body: payload || {},
      timeoutMs: 600_000 }));
  ipcMain.handle("api:comfyui:submit", async (_e, payload) =>
    sidecarFetch("/api/comfyui/submit", { method: "POST", body: payload || {} }));
  ipcMain.handle("api:comfyui:history", async (_e, p) => {
    const o = (p && typeof p === "object") ? p : {};
    assert(isString(o.prompt_id, 128), "prompt_id: invalid");
    const qs = isString(o.base_url, 512)
      ? `?base_url=${encodeURIComponent(o.base_url)}` : "";
    return sidecarFetch(`/api/comfyui/history/${encodeURIComponent(o.prompt_id)}${qs}`);
  });
  ipcMain.handle("api:comfyui:queue", async (_e, baseUrl) => {
    const qs = isString(baseUrl, 512) ? `?base_url=${encodeURIComponent(baseUrl)}` : "";
    return sidecarFetch(`/api/comfyui/queue${qs}`);
  });
  ipcMain.handle("api:comfyui:free", async (_e, baseUrl) => {
    const qs = isString(baseUrl, 512) ? `?base_url=${encodeURIComponent(baseUrl)}` : "";
    return sidecarFetch(`/api/comfyui/free${qs}`, { method: "POST" });
  });

  // ComfyUI 图片生成（SD1.5/SDXL 文生图）
  ipcMain.handle("api:comfyui:image-templates", async () =>
    sidecarFetch("/api/comfyui/image/templates"));
  ipcMain.handle("api:comfyui:image-build", async (_e, payload) =>
    sidecarFetch("/api/comfyui/image/build", { method: "POST", body: payload || {} }));
  ipcMain.handle("api:comfyui:image-generate", async (_e, payload) =>
    sidecarFetch("/api/comfyui/image/generate", { method: "POST", body: payload || {},
      timeoutMs: 600_000 }));
  ipcMain.handle("api:comfyui:checkpoints", async (_e, baseUrl) => {
    const qs = isString(baseUrl, 512) ? `?base_url=${encodeURIComponent(baseUrl)}` : "";
    return sidecarFetch(`/api/comfyui/checkpoints${qs}`);
  });

  // 人声分离：对已下载模型直接分离（无上传）
  ipcMain.handle("api:separation:separate-local", async (_e, payload) =>
    sidecarFetch("/api/separation/separate-local",
      { method: "POST", body: payload || {}, timeoutMs: 600_000 }));

  ipcMain.handle("api:engines",       async () => sidecarFetch("/api/engines"));
  ipcMain.handle("api:engines:install", async (_e, engine_id) => {
    assert(isString(engine_id, 128), "engine_id: invalid");
    // 引擎二进制可能几十~几百 MB，默认 30s 会在下载中途断连报 "sidecar timeout"。
    // 后端有 /api/engines/status 进度遥测；这里把单次 HTTP 等待放宽到 10 分钟。
    return sidecarFetch("/api/engines/install", { method: "POST", body: { engine_id }, timeoutMs: 600_000 });
  });
  // v2.4.1 — engine update detection / one-click update
  ipcMain.handle("api:engines:check-updates", async (_e, opts) => {
    const force = !!(opts && opts.force);
    return sidecarFetch("/api/engines/check-updates", { method: "POST", body: { force } });
  });
  ipcMain.handle("api:engines:update", async (_e, engine_id) => {
    assert(isString(engine_id, 128), "engine_id: invalid");
    return sidecarFetch("/api/engines/update", { method: "POST", body: { engine_id }, timeoutMs: 600_000 });
  });
  ipcMain.handle("api:models:import", async (_e, p) => {
    assert(isString(p, 4096), "path: invalid");
    return sidecarFetch("/api/models/import", { method: "POST", body: { path: p } });
  });
  ipcMain.handle("api:models:local",  async () => sidecarFetch("/api/models/local"));
  ipcMain.handle("api:engines:uninstall", async (_e, engine_id) => {
    assert(isString(engine_id, 128), "engine_id: invalid");
    return sidecarFetch("/api/engines/uninstall", { method: "POST", body: { engine_id } });
  });
  ipcMain.handle("api:progress",      async () => sidecarFetch("/api/progress"));

  // v4.17.5 — DSH-compatible plugin manager
  ipcMain.handle("api:plugins",             async () => sidecarFetch("/api/plugins"));
  ipcMain.handle("api:plugins:install",      async (_e, body) => {
    const u = body && body.url;
    assert(typeof u === "string" && u.length > 0 && u.length < 2048, "url");
    return sidecarFetch("/api/plugins/install", { method: "POST", body });
  });
  ipcMain.handle("api:plugins:activate",     async (_e, id) => {
    assert(isString(id, 128), "plugin id");
    return sidecarFetch(`/api/plugins/${encodeURIComponent(id)}/activate`, { method: "POST" });
  });
  ipcMain.handle("api:plugins:deactivate",   async (_e, id) => {
    assert(isString(id, 128), "plugin id");
    return sidecarFetch(`/api/plugins/${encodeURIComponent(id)}/deactivate`, { method: "POST" });
  });
  ipcMain.handle("api:plugins:remove",       async (_e, id) => {
    assert(isString(id, 128), "plugin id");
    return sidecarFetch(`/api/plugins/${encodeURIComponent(id)}`, { method: "DELETE" });
  });

  // Dialogs
  ipcMain.handle("dialog:pickFolder", async () => {
    assert(!!mainWindow, "no window");
    const r = await dialog.showOpenDialog(mainWindow, { properties: ["openDirectory"] });
    if (r.canceled || !r.filePaths.length) return null;
    return r.filePaths[0];
  });
  ipcMain.handle("dialog:pickFile", async () => {
    assert(!!mainWindow, "no window");
    const r = await dialog.showOpenDialog(mainWindow, { properties: ["openFile"], filters: [
      { name: "Model files", extensions: ["gguf", "safetensors", "bin", "pt", "onnx", "ggml"] },
      { name: "All files", extensions: ["*"] },
    ] });
    if (r.canceled || !r.filePaths.length) return null;
    return r.filePaths[0];
  });
  ipcMain.handle("dialog:pickImage", async () => {
    assert(!!mainWindow, "no window");
    const r = await dialog.showOpenDialog(mainWindow, { properties: ["openFile"], filters: [
      { name: "Images", extensions: ["png", "jpg", "jpeg", "webp", "bmp", "gif"] },
    ] });
    if (r.canceled || !r.filePaths.length) return null;
    return r.filePaths[0];
  });
  ipcMain.handle("dialog:pickImages", async () => {
    assert(!!mainWindow, "no window");
    const r = await dialog.showOpenDialog(mainWindow, {
      properties: ["openFile", "multiSelections"],
      filters: [{ name: "Images", extensions: ["png", "jpg", "jpeg", "webp", "bmp"] }],
    });
    if (r.canceled || !r.filePaths.length) return [];
    return r.filePaths.slice(0, 6);
  });
  ipcMain.handle("dialog:pickModel", async () => {
    assert(!!mainWindow, "no window");
    const r = await dialog.showOpenDialog(mainWindow, {
      properties: ["openFile"],
      filters: [{ name: "3D 模型", extensions: ["glb", "fbx"] }],
    });
    if (r.canceled || !r.filePaths.length) return null;
    return r.filePaths[0];
  });
  ipcMain.handle("dialog:pickScene", async () => {
    assert(!!mainWindow, "no window");
    const r = await dialog.showOpenDialog(mainWindow, {
      properties: ["openFile"],
      filters: [{ name: "3D 场景", extensions: ["glb", "gltf", "obj"] }],
    });
    if (r.canceled || !r.filePaths.length) return null;
    return r.filePaths[0];
  });
  ipcMain.handle("dialog:pickCloud", async () => {
    assert(!!mainWindow, "no window");
    const r = await dialog.showOpenDialog(mainWindow, {
      properties: ["openFile"],
      filters: [{ name: "点云 PLY", extensions: ["ply"] }],
    });
    if (r.canceled || !r.filePaths.length) return null;
    return r.filePaths[0];
  });
  ipcMain.handle("dialog:saveBytes", async (_e, opts) => {
    assert(!!mainWindow, "no window");
    const o = opts || {};
    assert(isString(o.defaultName, 160), "saveBytes.defaultName: invalid");
    const raw = o.bytes;
    let buf;
    if (Buffer.isBuffer(raw)) buf = raw;
    else if (raw instanceof Uint8Array) buf = Buffer.from(raw.buffer, raw.byteOffset, raw.byteLength);
    else if (raw instanceof ArrayBuffer) buf = Buffer.from(raw);
    else throw err("saveBytes.bytes: invalid");
    assert(buf.byteLength > 0 && buf.byteLength <= 40 * 1024 * 1024, "saveBytes.bytes: size out of range");
    const name = path.basename(String(o.defaultName));
    const ext = path.extname(name).slice(1).toLowerCase();
    const filters = ext ? [{ name: ext.toUpperCase(), extensions: [ext] }] : [];
    const r = await dialog.showSaveDialog(mainWindow, { defaultPath: name, filters });
    if (r.canceled || !r.filePath) return null;
    await fsp.writeFile(r.filePath, buf);
    return r.filePath;
  });
  ipcMain.handle("shell:openExternal", async (_e, url) => {
    assert(isString(url, 2048), "url: invalid");
    let u;
    try { u = new URL(url); } catch (_) { throw err("url: not a valid URL"); }
    assert(u.protocol === "https:" || u.protocol === "http:", "url: only http(s) allowed");
    await shell.openExternal(u.toString());
  });

  // --- Window controls (custom / frameless title bar support) -------------
  // These let a future custom title bar drive
  // the OS window without exposing the raw window API to the renderer. They are
  // safe to register now — inert until the renderer calls them.
  ipcMain.handle("window:minimize", () => { try { if (mainWindow) mainWindow.minimize(); } catch (_) {} });
  ipcMain.handle("window:toggle-maximize", () => {
    try {
      if (!mainWindow) return;
      if (mainWindow.isMaximized()) mainWindow.unmaximize(); else mainWindow.maximize();
    } catch (_) {}
  });
  ipcMain.handle("window:close", () => { try { if (mainWindow) mainWindow.close(); } catch (_) {} });
  ipcMain.handle("window:is-maximized", () => !!(mainWindow && mainWindow.isMaximized()));

  // --- UI scale (large-screen / 4K readability) ---------------------------
  // The renderer persists the choice in localStorage and re-applies it on every
  // load; this handler only validates and applies it. The clamp is deliberate:
  // a corrupted/malicious value must not shrink the window to an unusable size
  // or blow it up past the viewport.
  ipcMain.handle("ui:set-scale", (_e, factor) => {
    const n = Number(factor);
    assert(Number.isFinite(n), "ui scale: not a finite number");
    const scale = Math.min(1.75, Math.max(0.8, Math.round(n * 100) / 100));
    try {
      if (mainWindow && !mainWindow.isDestroyed()) {
        mainWindow.webContents.setZoomFactor(scale);
      }
    } catch (_) { /* window may be closing; the preference is still persisted */ }
    return { ok: true, scale };
  });

  // --- New handlers -------------------------------------------------------

  ipcMain.handle("kevrai:detect-gpu", async () => sidecarFetch("/api/gpu"));

  // v2.2.0 — environment / dependency / engine management IPC.
  ipcMain.handle("kevrai:env-status", async () => sidecarFetch("/api/env/status"));
  ipcMain.handle("kevrai:env-install", async (_e, opts) => {
    assert(opts && typeof opts === "object", "opts: invalid");
    assertString(opts.name, "opts.name", 128);
    return sidecarFetch("/api/env/install", { method: "POST", body: opts, timeoutMs: 600_000 });
  });
  ipcMain.handle("kevrai:env-upgrade", async (_e, opts) => {
    assert(opts && typeof opts === "object", "opts: invalid");
    assertString(opts.name, "opts.name", 128);
    return sidecarFetch("/api/env/upgrade", { method: "POST", body: opts, timeoutMs: 600_000 });
  });
  ipcMain.handle("kevrai:env-install-engine", async (_e, opts) => {
    assert(opts && typeof opts === "object", "opts: invalid");
    assertString(opts.id, "opts.id", 128);
    return sidecarFetch("/api/env/install-engine", { method: "POST", body: opts, timeoutMs: 600_000 });
  });
  ipcMain.handle("kevrai:measure-sources", async (_e, body) => {
    assert(body && typeof body === "object", "body: invalid");
    assertArray(body.urls, "urls");
    // Re-run the same normalizer the preload uses: this is defence in depth for
    // any caller that reaches the channel without the bridge (and it caps the
    // request at 32 http(s) URLs instead of forwarding an arbitrary payload).
    let payload;
    try { payload = normalizeMeasureArgs(body); }
    catch (e) { throw err(`body: ${e.message}`); }
    return sidecarFetch("/api/sources/measure", { method: "POST", body: payload });
  });

  // v2.8.1 — source registry / health / lock (design T03).
  ipcMain.handle("kevrai:source-registry", async () => {
    return sidecarFetch("/api/sources/registry");
  });
  ipcMain.handle("kevrai:source-health", async () => {
    return sidecarFetch("/api/sources/health");
  });
  ipcMain.handle("kevrai:lock-source", async (_e, body) => {
    assert(body && typeof body === "object", "body: invalid");
    const sourceId = (typeof body.source_id === "string") ? body.source_id : "";
    assert(sourceId.length <= 128, "source_id: too long");
    return sidecarFetch("/api/sources/lock", { method: "POST", body: { source_id: sourceId } });
  });

  // --- v2.3.0: hardware / recommendation / MNN runtime ----------------------
  ipcMain.handle("kevrai:hardware", async (_e, opts) => {
    const o = (opts && typeof opts === "object") ? opts : {};
    const qs = o.refresh ? "?refresh=1" : "";
    return sidecarFetch(`/api/hardware${qs}`);
  });
  ipcMain.handle("kevrai:recommend", async (_e, opts) => {
    const o = (opts && typeof opts === "object") ? opts : {};
    const qs = new URLSearchParams();
    if (isInt(o.limit) && o.limit > 0 && o.limit <= 50) qs.set("limit", String(o.limit));
    if (isString(o.category, 64)) qs.set("category", o.category);
    if (o.refresh) qs.set("refresh", "1");
    return sidecarFetch(`/api/recommend?${qs.toString()}`);
  });
  ipcMain.handle("kevrai:mnn-models", async () => sidecarFetch("/api/mnn/models"));
  ipcMain.handle("kevrai:mnn-model-files", async (_e, id) => {
    assert(isString(id, 128), "id: invalid");
    return sidecarFetch(`/api/mnn/models/${encodeURIComponent(id)}/files`);
  });
  ipcMain.handle("kevrai:mnn-status", async () => sidecarFetch("/api/mnn/status"));
  ipcMain.handle("kevrai:mnn-load", async (_e, opts) => {
    assert(opts && typeof opts === "object", "opts: invalid");
    assertString(opts.model_dir, "opts.model_dir", 4096);
    if (opts.model_name != null) assertString(opts.model_name, "opts.model_name", 200);
    return sidecarFetch("/api/mnn/load", { method: "POST", body: {
      model_dir: opts.model_dir,
      model_name: opts.model_name || "",
    } });
  });
  ipcMain.handle("kevrai:mnn-unload", async () =>
    sidecarFetch("/api/mnn/unload", { method: "POST" }));
  ipcMain.handle("kevrai:mnn-chat", async (_e, opts) => {
    assert(opts && typeof opts === "object", "opts: invalid");
    assertString(opts.prompt, "opts.prompt", 32000);
    if (!Array.isArray(opts.history || [])) throw err("opts.history: must be an array");
    const hist = (opts.history || []).slice(0, 40).map((h) => ({
      role: String((h && h.role) || "user").slice(0, 32),
      content: String((h && h.content) || "").slice(0, 8000),
    }));
    const images = Array.isArray(opts.images)
      ? opts.images.slice(0, 4).map((p) => String(p || "").slice(0, 4096)).filter(Boolean)
      : [];
    // CPU 上的 2B 视觉模型 + 图片编码通常 20–40s，默认 30s 会先断开；
    // 后端在加载时已把 max_new_tokens 限制到 256，120s 足够覆盖冷启动抖动。
    return sidecarFetch("/api/mnn/chat", { method: "POST", timeoutMs: 120_000, body: {
      prompt: opts.prompt,
      history: hist,
      max_new_tokens: Number.isInteger(opts.max_new_tokens) ? opts.max_new_tokens : 512,
      images,
    } });
  });
  ipcMain.handle("kevrai:mnn-download", async (_e, opts) => {
    // Accept object form ({ entry_id } / { repo }) or bare-string entry_id.
    // Previously the whole opts object was passed to assertString, so
    // object-form calls always threw EINVAL (BUG-06); now repo直下 also works.
    const body = {};
    if (opts && typeof opts === "object") {
      if (opts.entry_id != null) body.entry_id = opts.entry_id;
      if (opts.repo != null) body.repo = opts.repo;
    } else {
      body.entry_id = opts;
    }
    if (body.entry_id != null) assertString(body.entry_id, "entry_id", 128);
    if (body.repo != null) assertString(body.repo, "repo", 256);
    if (!body.entry_id && !body.repo) throw new Error("mnnDownload: entry_id or repo required");
    return sidecarFetch("/api/mnn/download", { method: "POST", body });
  });
  ipcMain.handle("kevrai:mnn-download-cancel", async () =>
    sidecarFetch("/api/mnn/download/cancel", { method: "POST" }));
  ipcMain.handle("kevrai:mnn-download-status", async () => sidecarFetch("/api/mnn/download"));
  ipcMain.handle("kevrai:mnn-local", async () => sidecarFetch("/api/mnn/local"));

  // --- v2.8.0 DIY: llama.cpp local GGUF runtime -----------------------------
  // Lets DIY-imported *.gguf models actually run: spawn the installed
  // llama-server, health-poll it, and hand the port to the renderer.
  // Single instance at a time; the exit hook below reaps it on quit.
  let llmProc = null;      // active llama-server child process
  let llmPort = 0;         // port it is serving on
  let llmModelPath = "";   // model currently loaded

  const LLM_BOOT_TIMEOUT_MS = 30000;
  const LLM_HEALTH_INTERVAL_MS = 400;

  function llmAssertGguf(modelPath) {
    const p = String(modelPath || "").trim();
    if (!p || p.includes("\0") || /[\r\n]/.test(p)) throw new Error("model_path 非法");
    if (path.extname(p).toLowerCase() !== ".gguf") throw new Error("仅支持 .gguf 模型文件");
    if (!fs.existsSync(p)) throw new Error("模型文件不存在: " + p);
    return p;
  }

  function llmReset(proc) {
    if (llmProc === proc) { llmProc = null; llmPort = 0; llmModelPath = ""; }
  }

  function llmKillProc(proc) {
    if (process.platform === "win32") {
      try { spawn("taskkill", ["/PID", String(proc.pid), "/T", "/F"], { windowsHide: true }); } catch (_) {}
    } else {
      try { proc.kill("SIGTERM"); } catch (_) {}
    }
  }

  function httpGetOk(port, urlPath, timeoutMs) {
    return new Promise((resolve) => {
      const req = http.get({ host: "127.0.0.1", port, path: urlPath, timeout: timeoutMs }, (res) => {
        res.resume();
        resolve(res.statusCode === 200);
      });
      req.on("timeout", () => { req.destroy(); resolve(false); });
      req.on("error", () => resolve(false));
    });
  }

  function llmFreePort() {
    return new Promise((resolve, reject) => {
      const srv = require("node:net").createServer();
      srv.unref();
      srv.on("error", reject);
      srv.listen(0, "127.0.0.1", () => {
        const port = srv.address().port;
        srv.close(() => resolve(port));
      });
    });
  }

  async function findLlamaServerBinary() {
    const st = await sidecarFetch("/api/engines");
    const items = engineRecordsFromFetch(st);
    const rec = items.find((x) => x && x.id === "llama.cpp");
    if (!rec || !rec.installed) throw new Error("llama.cpp 引擎未安装——请先在「引擎」页安装");
    const base = String(rec.install_path || "");
    if (!base) throw new Error("llama.cpp 安装路径未知");
    const exe = process.platform === "win32" ? "llama-server.exe" : "llama-server";
    const direct = path.join(base, exe);
    if (fs.existsSync(direct)) return direct;
    // zip layout: llama.cpp-<ver>-bin-…/llama-server (bounded-depth search).
    const stack = [{ dir: base, depth: 0 }];
    while (stack.length) {
      const { dir, depth } = stack.pop();
      if (depth > 4) continue;
      let entries;
      try { entries = fs.readdirSync(dir, { withFileTypes: true }); } catch (_) { continue; }
      for (const ent of entries) {
        const full = path.join(dir, ent.name);
        if (ent.isDirectory()) stack.push({ dir: full, depth: depth + 1 });
        else if (ent.name === exe) return full;
      }
    }
    throw new Error("llama.cpp 已安装但未找到 llama-server 可执行文件");
  }

  /**
   * KV serialisation format is tied to the llama.cpp build, not just the model
   * file. Include the engine version in the snapshot key so an upgrade cannot
   * silently restore a slot written by an older binary.
   */
  function llamaEngineVersion(bin) {
    try {
      const { spawnSync } = require("node:child_process");
      const r = spawnSync(bin, ["--version"], {
        timeout: 5000, windowsHide: true, encoding: "utf8",
      });
      const out = `${r.stdout || ""}\n${r.stderr || ""}`;
      const m = out.match(/version:\s*([^\r\n]+)/i);
      return (m ? m[1] : "unknown").trim().slice(0, 96) || "unknown";
    } catch (_) {
      return "unknown";
    }
  }

  // --- KV cache tiering (SSD snapshots of the llama.cpp slot) --------------
  // MiniMax's MFlashKV moves long-context KV blocks from HBM to NVMe and
  // prefetches them ahead of use. The original engine needs Hopper+/DOCA, a
  // kernel module and MSA2-trained weights, none of which exist on a desktop.
  // This is the portable subset: "cold cache lives on disk, warm it before
  // use", built on llama.cpp's own slot save/restore API.
  const KV_DIR = () => path.join(userDataDir(), "kv-cache");
  let kvService = null;
  let kvConfig = null;
  let kvSessionId = "default";

  async function kvEnsure() {
    if (!kvConfig) kvConfig = await loadKvConfig(KV_DIR());
    if (!kvService) {
      kvService = await KvService.create({
        dir: KV_DIR(), config: kvConfig, logger: (m) => logInfo(String(m)),
      });
    } else {
      kvService.setConfig(kvConfig);
    }
    return kvService;
  }

  /** Persist the live slot before it is killed; never block shutdown forever. */
  async function kvSaveNow(timeoutMs = 15000) {
    if (!kvService || !kvConfig || !kvConfig.enabled || !kvConfig.autoSave) return null;
    if (!llmPort || !llmModelPath) return null;
    const controller = new AbortController();
    const save = kvService.saveSession({
      sessionId: kvSessionId,
      modelPath: llmModelPath,
      signal: controller.signal,
    });
    let timer;
    try {
      return await Promise.race([
        save.catch((e) => {
          logInfo("kv save skipped", String(e && e.message || e).slice(0, 160));
          return null;
        }),
        new Promise((resolve) => {
          timer = setTimeout(() => {
            // Abort the HTTP request too; otherwise a slow save keeps writing
            // after we report timeout, leaving a half-written snapshot.
            controller.abort();
            resolve(null);
          }, timeoutMs);
        }),
      ]);
    } finally {
      clearTimeout(timer);
    }
  }

  /** Spawn llama-server and wait for /health; throws with the stderr tail. */
  async function llmBoot(bin, args, port) {
    if (llmBootCancelled) throw new Error("模型启动已取消");
    const proc = spawn(bin, args, { windowsHide: true, stdio: ["ignore", "pipe", "pipe"] });
    llmBootProc = proc;
    let stderrTail = "";
    proc.stderr.on("data", (d) => {
      stderrTail = (stderrTail + d.toString()).split("\n").slice(-5).join("\n").slice(-800);
    });
    proc.on("exit", (code) => {
      logInfo(`llama-server exit ${code}`, stderrTail ? stderrTail.slice(-200) : "");
      if (llmBootProc === proc) llmBootProc = null;
      llmReset(proc);
    });
    const start = Date.now();
    while (Date.now() - start < LLM_BOOT_TIMEOUT_MS) {
      if (llmBootCancelled) {
        llmKillProc(proc);
        throw new Error("模型启动已取消");
      }
      if (proc.exitCode !== null) {
        // 保留完整 stderr 尾部：缺 .so、模型损坏、显存不足都在这里，
        // 只给 "exit 1" 用户无从下手。
        const detail = stderrTail.trim().slice(-600) || `exit ${proc.exitCode}`;
        throw new Error(`llama-server 启动失败：${detail}`);
      }
      if (await httpGetOk(port, "/health", 1500)) {
        if (llmBootProc === proc) llmBootProc = null;
        if (llmBootCancelled) {
          llmKillProc(proc);
          throw new Error("模型启动已取消");
        }
        return proc;
      }
      await new Promise((r) => setTimeout(r, LLM_HEALTH_INTERVAL_MS));
    }
    llmKillProc(proc);
    throw new Error("llama-server 健康检查超时（30s）");
  }

  // A single in-flight start: llmProc is only assigned after the health check,
  // so without this two quick IPC calls could spawn two llama-servers.
  let llmStartPromise = null;
  let llmBootProc = null;
  let llmBootCancelled = false;
  async function llmStart(opts) {
    if (llmStartPromise) throw new Error("模型正在启动，请稍候");
    llmBootCancelled = false;
    llmStartPromise = llmStartInner(opts);
    try {
      return await llmStartPromise;
    } finally {
      llmStartPromise = null;
    }
  }

  async function llmStartInner(opts) {
    if (llmBootCancelled) throw new Error("模型启动已取消");
    if (llmProc && llmProc.exitCode === null) {
      throw new Error("已有模型在运行——请先停止当前模型");
    }
    const modelPath = llmAssertGguf(opts.model_path);
    const bin = await findLlamaServerBinary();
    const engineVersion = llamaEngineVersion(bin);
    let port = await llmFreePort();

    await kvEnsure().catch((e) => {
      logInfo("kv init failed", String(e && e.message || e).slice(0, 200));
    });
    const cfg = kvConfig || normalizeConfig({});
    const kvActive = !!kvService && cfg.enabled;
    if (typeof opts.session_id === "string" && opts.session_id.trim()) {
      kvSessionId = opts.session_id.trim().slice(0, 64);
    }
    const ctxSize = Math.max(512, Math.min(131072,
      Number(opts.context_size) || cfg.ctxSize || 4096));

    // --jinja: 用模型自带 chat template（Qwen3 等模型的 tool/thinking 模板
    // 只有 jinja 模式才生效，否则 /v1/chat/completions 可能返回空 content）。
    // KV 开启时由 buildLlamaArgs 加 -np 1：slot 0 是唯一槽位，快照的保存/
    // 恢复才有确定目标；KV 关闭时不传，保留 llama-server 自己的 auto 槽位。
    const buildArgs = (listenPort, cacheType) => buildLlamaArgs({
      modelPath,
      port: listenPort,
      ctxSize,
      slotDir: kvActive ? KV_DIR() : "",
      cacheType,
    });
    const quant = kvActive && cfg.cacheType && cfg.cacheType !== "f16" ? cfg.cacheType : "";
    let usedCacheType = "f16";
    let proc;
    try {
      proc = await llmBoot(bin, buildArgs(port, quant), port);
      usedCacheType = quant || "f16";
    } catch (err) {
      if (llmBootCancelled) throw new Error("模型启动已取消");
      if (!quant) throw err;
      // 旧版 llama.cpp / 无 Flash Attention 的后端会拒绝量化 KV；退回 f16，
      // 不要因为一个可选项让模型起不来。换端口重试，避免上一次进程还没
      // 完全释放监听。
      logInfo("kv quantised cache rejected, retrying f16",
        String(err && err.message || err).slice(0, 200));
      port = await llmFreePort();
      proc = await llmBoot(bin, buildArgs(port, ""), port);
      usedCacheType = "f16";
    }
    if (llmBootCancelled) {
      llmKillProc(proc);
      throw new Error("模型启动已取消");
    }
    llmProc = proc; llmPort = port; llmModelPath = modelPath;

    let kvRestore = null;
    // A snapshot is only valid for the cache type and context it was written
    // with; keep different configurations in separate index entries.
    if (kvService) {
      kvService.setRuntimeVariant(
        kvActive ? `${usedCacheType}@${ctxSize}@${engineVersion}` : "",
      );
    }
    if (kvActive) {
      kvService.setClient(new SlotClient(`http://127.0.0.1:${port}`, { timeoutMs: 30000 }));
      if (cfg.autoRestore) {
        // Prefetch: load the session snapshot before the first request so the
        // prompt prefill is skipped instead of re-computed.
        kvRestore = await kvService
          .restoreSession({ sessionId: kvSessionId, modelPath })
          .catch((e) => {
            logInfo("kv restore skipped", String(e && e.message || e).slice(0, 200));
            return null;
          });
      }
    }
    logInfo("llama-server ready",
      `port=${port} model=${path.basename(modelPath)} ctx=${ctxSize} kv=${kvActive ? usedCacheType : "off"}`);
    return {
      ok: true, port, pid: proc.pid, model_path: modelPath, ctx_size: ctxSize,
      kv: {
        enabled: kvActive,
        cache_type: usedCacheType,
        engine_version: kvActive ? engineVersion : "",
        restored: !!(kvRestore && kvRestore.hit),
        restore_ms: (kvRestore && kvRestore.restore_ms) || 0,
        tokens: (kvRestore && kvRestore.tokens) || 0,
        bytes: (kvRestore && kvRestore.bytes) || 0,
      },
    };
  }

  async function llmStop() {
    if (llmStartPromise && !llmProc) {
      // The server is still booting; kill the child before it becomes visible
      // as llmProc, otherwise Stop does nothing and the process is orphaned.
      llmBootCancelled = true;
      if (llmBootProc) llmKillProc(llmBootProc);
      return { ok: true, stopped: false, cancelling: true };
    }
    if (!llmProc || llmProc.exitCode !== null) {
      llmProc = null; llmPort = 0; llmModelPath = "";
      return { ok: true, stopped: false };
    }
    const proc = llmProc;
    const port = llmPort;
    // Save before SIGTERM — the slot lives in this process only.
    const saved = await kvSaveNow(15000);
    if (kvService) {
      kvService.setClient(null);
      kvService.setRuntimeVariant("");
    }
    llmKillProc(proc);
    const start = Date.now();
    while (Date.now() - start < 5000 && llmProc === proc && proc.exitCode === null) {
      await new Promise((r) => setTimeout(r, 100));
    }
    if (llmProc === proc && proc.exitCode === null) {
      try { proc.kill("SIGKILL"); } catch (_) {}
    }
    llmReset(proc);
    return {
      ok: true, stopped: true, port,
      kv_saved: !!(saved && saved.ok && !saved.skipped),
      kv_skipped: (saved && saved.skipped) || undefined,
    };
  }

  ipcMain.handle("kevrai:llm-start", async (_e, opts) => {
    assertString(opts && opts.model_path, "opts.model_path", 4096);
    if (opts.session_id != null) assertString(opts.session_id, "opts.session_id", 64);
    return llmStart(opts);
  });
  ipcMain.handle("kevrai:llm-stop", async () => llmStop());
  ipcMain.handle("kevrai:llm-status", async () => {
    const running = !!(llmProc && llmProc.exitCode === null && llmPort > 0);
    const healthy = running ? await httpGetOk(llmPort, "/health", 1500) : false;
    return {
      running, healthy,
      port: running ? llmPort : 0,
      model_path: running ? llmModelPath : "",
      kv_session: kvSessionId,
    };
  });

  // --- KV cache IPC (settings + stats + manual save/attach) --------------
  ipcMain.handle("kevrai:kv-config-get", async () => {
    await kvEnsure().catch((e) => logInfo("kv init failed", String(e && e.message || e)));
    return { ...(kvConfig || normalizeConfig({})), dir: KV_DIR() };
  });
  ipcMain.handle("kevrai:kv-config-set", async (_e, patch) => {
    assert(patch && typeof patch === "object", "patch: invalid");
    const svc = await kvEnsure().catch(() => null);
    kvConfig = await saveKvConfig(KV_DIR(), { ...(kvConfig || {}), ...patch });
    if (svc) svc.setConfig(kvConfig);
    return { ...kvConfig, dir: KV_DIR() };
  });
  ipcMain.handle("kevrai:kv-stats", async () => {
    const svc = await kvEnsure().catch(() => null);
    if (!svc) {
      return {
        entries: 0, totalBytes: 0, budgetBytes: 0, hitRate: 0, running: false,
        enabled: !!(kvConfig && kvConfig.enabled), dir: KV_DIR(),
      };
    }
    return svc.stats();
  });
  ipcMain.handle("kevrai:kv-clear", async () => {
    const svc = await kvEnsure().catch(() => null);
    if (svc) {
      await svc.clear({
        eraseSlot: !!(llmProc && llmProc.exitCode === null && llmPort > 0
          && kvConfig && kvConfig.enabled),
      });
    }
    return { ok: true };
  });
  ipcMain.handle("kevrai:kv-save", async (_e, sessionId) => {
    if (!kvService || !llmProc || llmPort <= 0) throw new Error("llama-server 未运行");
    if (sessionId != null && String(sessionId).trim()) kvSessionId = String(sessionId).trim().slice(0, 64);
    return kvService.saveSession({ sessionId: kvSessionId, modelPath: llmModelPath });
  });
  ipcMain.handle("kevrai:kv-attach", async (_e, sessionId) => {
    const next = sessionId != null
      ? (String(sessionId || "default").slice(0, 64) || "default")
      : "default";
    // Switching away from a live session must persist it first; otherwise the
    // old slot is replaced by the restore and its context is gone.
    if (kvService && llmProc && llmProc.exitCode === null && llmPort > 0
      && kvConfig && kvConfig.enabled && next !== kvSessionId) {
      await kvSaveNow(8000);
    }
    kvSessionId = next;
    const svc = await kvEnsure().catch(() => null);
    if (!svc || !llmProc || llmPort <= 0 || !kvConfig || !kvConfig.enabled) {
      return { ok: true, restored: false, session_id: kvSessionId };
    }
    svc.setClient(new SlotClient(`http://127.0.0.1:${llmPort}`, { timeoutMs: 30000 }));
    const res = await svc.restoreSession({ sessionId: kvSessionId, modelPath: llmModelPath })
      .catch((e) => {
        logInfo("kv attach restore skipped", String(e && e.message || e).slice(0, 160));
        return null;
      });
    if (!res || !res.hit) {
      // No snapshot for the target session: start it empty. Leaving the old
      // slot in place would make the next save copy the previous session's
      // context into the new session id.
      await svc.eraseSlot().catch((e) => {
        logInfo("kv attach erase skipped", String(e && e.message || e).slice(0, 160));
      });
    }
    return {
      ok: true,
      session_id: kvSessionId,
      restored: !!(res && res.hit),
      restore_ms: (res && res.restore_ms) || 0,
      tokens: (res && res.tokens) || 0,
    };
  });

  // Reap llama-server on quit (registerIpc runs exactly once). Give the slot
  // one last chance to land on disk, but never hang the quit for >8s.
  let kvQuitSaveStarted = false;
  let kvQuitSaveDone = false;
  app.on("before-quit", (event) => {
    if (!llmProc || llmProc.exitCode !== null) {
      if (llmStartPromise) {
        // Quit during boot: cancel and reap the still-unassigned child.
        event.preventDefault();
        llmBootCancelled = true;
        if (llmBootProc) llmKillProc(llmBootProc);
        llmStartPromise.then(() => app.quit(), () => app.quit());
      }
      return;
    }
    if (kvQuitSaveStarted && !kvQuitSaveDone) {
      // A second quit request must not kill the server while the slot is
      // still being written; the first handler will call app.quit() again.
      event.preventDefault();
      return;
    }
    if (!kvQuitSaveStarted && kvService && kvConfig && kvConfig.enabled
        && kvConfig.autoSave && llmPort > 0) {
      kvQuitSaveStarted = true;
      event.preventDefault();
      kvSaveNow(8000).finally(() => {
        kvQuitSaveDone = true;
        if (llmProc && llmProc.exitCode === null) llmKillProc(llmProc);
        app.quit();
      });
      return;
    }
    llmKillProc(llmProc);
  });

  // Model converter — python/app/converter.py
  ipcMain.handle("kevrai:convert-capabilities", async () => sidecarFetch("/api/convert/capabilities"));
  ipcMain.handle("kevrai:convert-start", async (_e, opts) => {
    assert(opts && typeof opts === "object", "opts: invalid");
    assertString(opts.kind, "opts.kind", 64);
    assertString(opts.src, "opts.src", 4096);
    assertString(opts.dst, "opts.dst", 4096);
    const body = { kind: opts.kind, src: opts.src, dst: opts.dst };
    if (typeof opts.arch === "string" && opts.arch.length) body.arch = String(opts.arch).slice(0, 64);
    if (Number.isInteger(opts.quant_bit)) body.quant_bit = opts.quant_bit;
    if (Number.isInteger(opts.lm_quant_bit)) body.lm_quant_bit = opts.lm_quant_bit;
    if (Number.isInteger(opts.quant_block)) body.quant_block = opts.quant_block;
    if (Number.isInteger(opts.visual_quant_bit)) body.visual_quant_bit = opts.visual_quant_bit;
    if (typeof opts.outtype === "string" && opts.outtype.length) body.outtype = String(opts.outtype).slice(0, 16);
    if (typeof opts.task === "string" && opts.task.length) body.task = String(opts.task).slice(0, 128);
    if (typeof opts.quantize === "boolean") body.quantize = opts.quantize;
    if (Number.isInteger(opts.weight_quant_bits)) body.weight_quant_bits = opts.weight_quant_bits;
    if (Number.isInteger(opts.weight_quant_block)) body.weight_quant_block = opts.weight_quant_block;
    if (typeof opts.biz_code === "string" && opts.biz_code.length) body.biz_code = String(opts.biz_code).slice(0, 128);
    return sidecarFetch("/api/convert/start", { method: "POST", body });
  });
  ipcMain.handle("kevrai:convert-tasks", async () => sidecarFetch("/api/convert/tasks"));
  ipcMain.handle("kevrai:convert-task", async (_e, id) => {
    assertString(id, "id", 128);
    return sidecarFetch(`/api/convert/${encodeURIComponent(id)}`);
  });
  ipcMain.handle("kevrai:convert-cancel", async (_e, id) => {
    assertString(id, "id", 128);
    return sidecarFetch(`/api/convert/${encodeURIComponent(id)}/cancel`, { method: "POST" });
  });

  // Drama Agent (AI 短剧生成) — python/app/drama.py
  ipcMain.handle("kevrai:drama-options", async () => sidecarFetch("/api/drama/options"));
  ipcMain.handle("kevrai:drama-storycraft", async () => sidecarFetch("/api/drama/storycraft"));
  ipcMain.handle("kevrai:drama-brainstorm", async (_e, opts) => {
    assert(opts && typeof opts === "object", "opts: invalid");
    assertString(opts.topic, "opts.topic", 1000);
    return sidecarFetch("/api/drama/brainstorm", { method: "POST", body: {
      topic: opts.topic,
      mode: opts.mode === "hook_drama" ? "hook_drama" : "micro_film",
    } });
  });
  ipcMain.handle("kevrai:drama-script", async (_e, opts) => {
    assert(opts && typeof opts === "object", "opts: invalid");
    assertString(opts.topic, "opts.topic", 1000);
    const body = { topic: opts.topic, mode: opts.mode === "hook_drama" ? "hook_drama" : "micro_film" };
    if (typeof opts.angle === "string" && opts.angle.length > 0) {
      body.angle = String(opts.angle).slice(0, 500);
    }
    if (typeof opts.style_anchor === "string" && opts.style_anchor.length > 0) {
      body.style_anchor = String(opts.style_anchor).slice(0, 200);
    }
    if (opts.answers != null) body.answers = opts.answers;
    return sidecarFetch("/api/drama/script", { method: "POST", body });
  });
  ipcMain.handle("kevrai:drama-storyboard", async (_e, opts) => {
    assert(opts && typeof opts === "object", "opts: invalid");
    assert(opts.script && typeof opts.script === "object", "opts.script: invalid");
    return sidecarFetch("/api/drama/storyboard", { method: "POST", body: {
      script: opts.script,
    } });
  });
  ipcMain.handle("kevrai:drama-render-plan", async (_e, opts) => {
    assert(opts && typeof opts === "object", "opts: invalid");
    assert(opts.storyboard && typeof opts.storyboard === "object", "opts.storyboard: invalid");
    const choices = (opts.model_choices && typeof opts.model_choices === "object")
      ? opts.model_choices : {};
    return sidecarFetch("/api/drama/render-plan", { method: "POST", body: {
      storyboard: opts.storyboard,
      model_choices: choices,
    } });
  });

  // v2.7.0 — Kevrai Agent (通用 AI 助手)
  ipcMain.handle("kevrai:agent-status", async () => sidecarFetch("/api/agent/status"));
  ipcMain.handle("kevrai:agent-chat", async (_e, opts) => {
    assert(opts && typeof opts === "object", "opts: invalid");
    // A slow CPU brain can take several minutes for a code-length answer.
    return sidecarFetch("/api/agent/chat", {
      method: "POST", body: opts, timeoutMs: 600_000,
    });
  });
  // Renderer opens the agent WebSocket directly (CSP already allows
  // ws://127.0.0.1:17890). A browser WebSocket cannot set an Authorization
  // header, so the sidecar also accepts the loopback secret as a ?token= query
  // parameter. Hand back the WS base URL + secret so the renderer can connect
  // and authenticate; the secret never needs to be hardcoded in the UI.
  ipcMain.handle("kevrai:agent-ws-info", async () => ({
    baseUrl: `ws://${SIDECAR_HOST}:${SIDECAR_PORT}`,
    token: sidecarSecret,
  }));
  ipcMain.handle("kevrai:agent-sessions", async (_e, limit) => {
    const l = (typeof limit === "number" && limit > 0) ? limit : 20;
    return sidecarFetch(`/api/agent/sessions?limit=${l}`);
  });
  ipcMain.handle("kevrai:agent-session-messages", async (_e, sessionId, limit) => {
    assert(typeof sessionId === "string" && sessionId.length > 0, "sessionId: invalid");
    const l = (typeof limit === "number" && limit > 0) ? limit : 100;
    return sidecarFetch(`/api/agent/sessions/${encodeURIComponent(sessionId)}/messages?limit=${l}`);
  });
  ipcMain.handle("kevrai:agent-regenerate", async (_e, sessionId) => {
    assert(typeof sessionId === "string" && sessionId.length > 0, "sessionId: invalid");
    return sidecarFetch(
      `/api/agent/sessions/${encodeURIComponent(sessionId)}/regenerate`,
      { method: "POST", body: {} });
  });
  ipcMain.handle("kevrai:agent-delete-message", async (_e, sessionId, messageId) => {
    assert(typeof sessionId === "string" && sessionId.length > 0, "sessionId: invalid");
    assert(Number.isInteger(messageId) && messageId > 0, "messageId: invalid");
    return sidecarFetch(
      `/api/agent/sessions/${encodeURIComponent(sessionId)}/messages/${messageId}`,
      { method: "DELETE" });
  });
  ipcMain.handle("kevrai:agent-edit-message", async (_e, sessionId, messageId, content) => {
    assert(typeof sessionId === "string" && sessionId.length > 0, "sessionId: invalid");
    assert(Number.isInteger(messageId) && messageId > 0, "messageId: invalid");
    assert(typeof content === "string" && content.trim().length > 0, "content: invalid");
    return sidecarFetch(
      `/api/agent/sessions/${encodeURIComponent(sessionId)}/messages/${messageId}/edit`,
      { method: "POST", body: { content } });
  });
  ipcMain.handle("kevrai:agent-prefs-get", async () => sidecarFetch("/api/agent/preferences"));
  ipcMain.handle("kevrai:agent-prefs-set", async (_e, key, value) => {
    assert(typeof key === "string" && key.length > 0, "key: invalid");
    return sidecarFetch("/api/agent/preferences", { method: "PUT", body: { key, value } });
  });

  // v2.8.0 — 可插拔技能库
  ipcMain.handle("kevrai:agent-skills", async () => sidecarFetch("/api/agent/skills"));
  ipcMain.handle("kevrai:agent-toggle-skill", async (_e, skillId, enabled) => {
    assert(typeof skillId === "string" && /^[a-z][a-z0-9_]{1,63}$/.test(skillId), "skillId: invalid");
    assert(typeof enabled === "boolean", "enabled: invalid");
    return sidecarFetch(`/api/agent/skills/${encodeURIComponent(skillId)}`, {
      method: "POST", body: { enabled },
    });
  });
  ipcMain.handle("kevrai:agent-reset-skills", async () =>
    sidecarFetch("/api/agent/skills/reset", { method: "POST", body: {} }));

  // v3.23.0 — local brain selection + cooperative cancel
  ipcMain.handle("kevrai:agent-brain", async () => sidecarFetch("/api/agent/brain"));
  ipcMain.handle("kevrai:agent-set-brain", async (_e, backend) =>
    sidecarFetch("/api/agent/brain", { method: "POST", body: { backend } }));
  ipcMain.handle("kevrai:agent-compare-answers", async (_e, payload) =>
    sidecarFetch("/api/agent/compare-answers",
      { method: "POST", body: payload, timeoutMs: 600_000 }));
  ipcMain.handle("kevrai:agent-persona", async () => sidecarFetch("/api/agent/persona"));
  ipcMain.handle("kevrai:agent-set-persona", async (_e, persona) =>
    sidecarFetch("/api/agent/persona", { method: "POST", body: { persona } }));
  ipcMain.handle("kevrai:agent-rename-session", async (_e, sessionId, title) =>
    sidecarFetch(`/api/agent/sessions/${encodeURIComponent(sessionId)}/rename`,
      { method: "POST", body: { title } }));
  ipcMain.handle("kevrai:agent-export-session", async (_e, sessionId) =>
    sidecarFetch(`/api/agent/sessions/${encodeURIComponent(sessionId)}/export`));
  ipcMain.handle("kevrai:agent-export-trace", async (_e, sessionId, replay) =>
    sidecarFetch(`/api/agent/sessions/${encodeURIComponent(sessionId)}/trace` +
      (replay ? "?replay=1" : "")));
  // ----- Remote MCP servers -----
  ipcMain.handle("kevrai:mcp-list-servers", async () =>
    sidecarFetch("/api/mcp/servers"));
  ipcMain.handle("kevrai:mcp-import-external", async () =>
    sidecarFetch("/api/mcp/import-external", { method: "POST", body: {} }));
  ipcMain.handle("kevrai:mcp-input-requests", async () =>
    sidecarFetch("/api/mcp/input-requests"));
  ipcMain.handle("kevrai:mcp-respond-input", async (_e, requestId, action, content) =>
    sidecarFetch(`/api/mcp/input-requests/${encodeURIComponent(requestId)}`,
      { method: "POST", body: { action, content: content || {} } }));
  ipcMain.handle("kevrai:mcp-add-server", async (_e, server) =>
    sidecarFetch("/api/mcp/servers", { method: "POST", body: server }));
  ipcMain.handle("kevrai:mcp-remove-server", async (_e, serverId) =>
    sidecarFetch(`/api/mcp/servers/${encodeURIComponent(serverId)}`,
      { method: "DELETE" }));
  ipcMain.handle("kevrai:mcp-set-enabled", async (_e, serverId, enabled) =>
    sidecarFetch(`/api/mcp/servers/${encodeURIComponent(serverId)}/enabled`,
      { method: "PUT", body: { enabled: !!enabled } }));
  ipcMain.handle("kevrai:mcp-list-tools", async (_e, serverId) =>
    sidecarFetch(`/api/mcp/servers/${encodeURIComponent(serverId)}/tools`,
      { timeoutMs: 60_000 }));
  ipcMain.handle("kevrai:mcp-call-tool", async (_e, serverId, toolName, args) =>
    sidecarFetch(`/api/mcp/servers/${encodeURIComponent(serverId)}/call`,
      { method: "POST", body: { tool_name: toolName, arguments: args || {} },
        timeoutMs: 60_000 }));
  ipcMain.handle("kevrai:agent-cancel", async (_e, sessionId) =>
    sidecarFetch("/api/agent/cancel",
      { method: "POST", body: { session_id: sessionId } }));

  // Agent tool-call approval gate — list pending requests, resolve them
  // (approve optionally with edited parameters, reject), and read/set the
  // per-session policy. Mirrors Cherry Studio's confirm-before-run UX.
  ipcMain.handle("kevrai:agent-approvals", async () =>
    sidecarFetch("/api/agent/approvals"));
  ipcMain.handle("kevrai:agent-approval-approve", async (_e, requestId, sessionId, editedParams) => {
    assert(typeof requestId === "string" && requestId.length > 0, "requestId: invalid");
    const body = (editedParams && typeof editedParams === "object")
      ? { edited_params: editedParams } : {};
    if (typeof sessionId === "string" && sessionId) body.session_id = sessionId.slice(0, 128);
    return sidecarFetch(`/api/agent/approvals/${encodeURIComponent(requestId)}/approve`,
      { method: "POST", body });
  });
  ipcMain.handle("kevrai:agent-approval-reject", async (_e, requestId, sessionId) => {
    assert(typeof requestId === "string" && requestId.length > 0, "requestId: invalid");
    const sid = (typeof sessionId === "string" && sessionId)
      ? `?session_id=${encodeURIComponent(sessionId.slice(0, 128))}` : "";
    return sidecarFetch(`/api/agent/approvals/${encodeURIComponent(requestId)}/reject${sid}`,
      { method: "POST", body: {} });
  });
  ipcMain.handle("kevrai:agent-approval-policy", async (_e, sessionId) => {
    const sid = (typeof sessionId === "string" && sessionId) ? sessionId : "default";
    return sidecarFetch(`/api/agent/approval-policy?session_id=${encodeURIComponent(sid)}`);
  });
  ipcMain.handle("kevrai:agent-approval-policy-set", async (_e, sessionId, policy) => {
    const sid = (typeof sessionId === "string" && sessionId) ? sessionId : "default";
    assert(["auto", "confirm", "no_confirm"].includes(policy), "policy: must be auto|confirm|no_confirm");
    return sidecarFetch("/api/agent/approval-policy",
      { method: "PUT", body: { session_id: sid, policy } });
  });
  ipcMain.handle("kevrai:agent-workspace", async () =>
    sidecarFetch("/api/agent/workspace"));
  ipcMain.handle("kevrai:agent-workspace-set", async (_e, root) => {
    assert(typeof root === "string" && root.length <= 4096,
           "root: must be a string of at most 4096 chars");
    return sidecarFetch("/api/agent/workspace", {
      method: "PUT",
      body: { root },
    });
  });
  ipcMain.handle("kevrai:agent-execution-mode", async () =>
    sidecarFetch("/api/agent/execution-mode"));
  ipcMain.handle("kevrai:agent-execution-mode-set", async (_e, mode, acknowledgeRisk) => {
    assert(typeof mode === "string" && ["none", "test_runner", "approval_shell"].includes(mode),
           "mode: must be none|test_runner|approval_shell");
    return sidecarFetch("/api/agent/execution-mode", {
      method: "PUT",
      body: { mode, acknowledge_risk: acknowledgeRisk === true },
    });
  });


  // v2.9.0 — skill hub（导入外部 Anthropic SKILL.md 技能）
  // 注意：/skill-hub 系列必须由 sidecar 端声明在 /skills/{skill_id} 之前，
  // 否则 "skill-hub" 会被当成 skill id 匹配掉（见 python/app/main.py）。
  ipcMain.handle("kevrai:skill-hub-list", async () => sidecarFetch("/api/agent/skill-hub"));
  ipcMain.handle("kevrai:skill-hub-import", async (_e, dirPath) => {
    assert(typeof dirPath === "string" && dirPath.length > 0 && dirPath.length <= 4096,
           "path: invalid");
    return sidecarFetch("/api/agent/skill-hub/import", { method: "POST", body: { path: dirPath } });
  });
  ipcMain.handle("kevrai:skill-hub-import-zip", async (_e, zipPath) => {
    assert(typeof zipPath === "string" && zipPath.length > 0 && zipPath.length <= 4096,
           "zipPath: invalid");
    return sidecarFetch("/api/agent/skill-hub/import-zip", { method: "POST", body: { path: zipPath } });
  });
  ipcMain.handle("kevrai:skill-hub-import-git", async (_e, url) => {
    assert(typeof url === "string" && url.length > 0 && url.length <= 2048, "url: invalid");
    return sidecarFetch("/api/agent/skill-hub/import-git", { method: "POST", body: { url } });
  });
  ipcMain.handle("kevrai:skill-hub-remove", async (_e, skillId) => {
    assert(typeof skillId === "string" && /^[a-z][a-z0-9_]{1,63}$/.test(skillId),
           "skillId: invalid");
    return sidecarFetch(`/api/agent/skill-hub/${encodeURIComponent(skillId)}`, { method: "DELETE" });
  });

  // v2.4.0 — super search
  ipcMain.handle("api:search", async (_e, params) => {
    const p = (params && typeof params === "object") ? params : {};
    const qs = new URLSearchParams();
    if (isString(p.q, 200)) qs.set("q", p.q);
    if (isString(p.category, 64)) qs.set("category", p.category);
    if (isString(p.engine, 64)) qs.set("engine", p.engine);
    if (isString(p.license, 128)) qs.set("license", p.license);
    if (isString(p.size_bucket, 32)) qs.set("size_bucket", p.size_bucket);
    if (p.trending) qs.set("trending", "1");
    if (isString(p.sort, 32)) qs.set("sort", p.sort);
    if (p.page) qs.set("page", String(p.page));
    if (p.page_size) qs.set("page_size", String(p.page_size));
    return sidecarFetch(`/api/search?${qs.toString()}`);
  });
  ipcMain.handle("api:search:recent", async () => sidecarFetch("/api/search/recent"));
  ipcMain.handle("api:search:recent:clear", async () =>
    sidecarFetch("/api/search/recent", { method: "DELETE" }));

  // v2.4.0 — LTX-2.5 video generation
  ipcMain.handle("api:ltx:capabilities", async () => sidecarFetch("/api/ltx/capabilities"));
  ipcMain.handle("api:ltx:generate", async (_e, opts) => {
    assert(opts && typeof opts === "object", "opts: invalid");
    assert(isString(opts.prompt, 2000), "prompt: invalid");
    const body = {
      mode: opts.mode || "t2v",
      prompt: opts.prompt,
      negative_prompt: String(opts.negative_prompt || "").slice(0, 2000),
      model_id: String(opts.model_id || "kevrai/preview-video").slice(0, 512),
      preset: opts.preset || "balanced",
      width: parseInt(opts.width, 10) || 768,
      height: parseInt(opts.height, 10) || 432,
      num_frames: parseInt(opts.num_frames, 10) || 97,
      num_inference_steps: parseInt(opts.num_inference_steps, 10) || 25,
      guidance_scale: parseFloat(opts.guidance_scale) || 3.0,
      seed: parseInt(opts.seed, 10) || -1,
      image_path: opts.image_path || "",
      strength: parseFloat(opts.strength) || 0.85,
      fps: parseInt(opts.fps, 10) || 24,
      output_format: opts.output_format || "mp4",
      enable_vae_slicing: opts.enable_vae_slicing !== false,
      enable_model_cpu_offload: !!opts.enable_model_cpu_offload,
    };
    return sidecarFetch("/api/ltx/generate", { method: "POST", body });
  });
  ipcMain.handle("api:ltx:tasks", async () => sidecarFetch("/api/ltx/tasks"));
  ipcMain.handle("api:ltx:task", async (_e, id) => {
    assert(isString(id, 128), "id: invalid");
    return sidecarFetch(`/api/ltx/tasks/${encodeURIComponent(id)}`);
  });
  ipcMain.handle("api:ltx:cancel", async (_e, id) => {
    assert(isString(id, 128), "id: invalid");
    return sidecarFetch(`/api/ltx/tasks/${encodeURIComponent(id)}/cancel`, { method: "POST" });
  });
  ipcMain.handle("api:ltx:outputs", async () => sidecarFetch("/api/ltx/outputs"));

  // Renderer cannot write to disk directly; forward small log events.
  ipcMain.handle("kevrai:log-event", async (_e, payload) => {
    const p = (payload && typeof payload === "object") ? payload : {};
    const lvl = String(p.level || "info");
    if (!["info", "warn", "error"].includes(lvl)) return false;
    const msg = String(p.msg || "").slice(0, 1000);
    log(lvl, `[renderer] ${msg}`);
    return true;
  });

  // v2.5.0 — Python runtime bootstrap (in-app environment install)
  ipcMain.handle("kevrai:bootstrap-status", async () => {
    const tail = sidecarStderrTail.join("\n");
    return {
      platform: process.platform,
      runtime: sidecarRuntimeStatus(),
      python: resolvePython(),
      managed_python: findManagedPython(),
      deps_missing: /ModuleNotFoundError|No module named|ImportError/.test(tail),
      stderr_tail: sidecarStderrTail.slice(-8),
      busy: bootstrapBusy,
    };
  });
  ipcMain.handle("kevrai:install-runtime", async () => {
    if (bootstrapBusy) throw new Error("安装进行中，请稍候");
    bootstrapBusy = true;
    try {
      await ensureSidecarRuntime({ force: true });
      await relaunchAfterBootstrap();
      return { ok: true, runtime: sidecarRuntimeStatus() };
    } finally { bootstrapBusy = false; }
  });
  ipcMain.handle("kevrai:install-python", async () => {
    if (bootstrapBusy) throw new Error("安装进行中，请稍候");
    if (process.platform !== "win32") {
      throw new Error("自动安装目前仅支持 Windows。Linux/macOS 请手动执行：python3 -m pip install -r " + requirementsPath());
    }
    bootstrapBusy = true;
    try {
      await installManagedPythonWindows();
      await relaunchAfterBootstrap();
      return { ok: true };
    } finally { bootstrapBusy = false; }
  });
  ipcMain.handle("kevrai:install-deps", async () => {
    if (bootstrapBusy) throw new Error("安装进行中，请稍候");
    const py = resolvePython();
    if (!py) throw new Error("未找到 Python，请先安装 Python 环境");
    bootstrapBusy = true;
    try {
      await installDepsWith(py);
      await relaunchAfterBootstrap();
      return { ok: true };
    } finally { bootstrapBusy = false; }
  });
  ipcMain.handle("kevrai:bootstrap-retry", async () => {
    if (bootstrapBusy) throw new Error("进行中，请稍候");
    bootstrapBusy = true;
    try {
      await relaunchAfterBootstrap();
      return { ok: true };
    } finally { bootstrapBusy = false; }
  });

  ipcMain.handle("kevrai:get-settings", async () => loadSettingsSync());

  ipcMain.handle("kevrai:put-settings", async (_e, s) => {
    assert(s && typeof s === "object", "settings: invalid");
    return saveSettings(s);
  });

  // ----- v2.8.0 dual-source hub (HF + ModelScope) -----
  // These forward to the sidecar's /api/hub/* endpoints. Host validation for
  // hub downloads is enforced server-side (Python allowlist); the renderer is
  // trusted only for the *shape* of the parameters.
  ipcMain.handle("kevrai:hub-sources", async () => sidecarFetch("/api/hub/sources"));

  // v2.9.0 — source reachability probe. The sidecar may take up to ~12s on a
  // cold, partially-blocked network (it walks the HF mirror rotation), so this
  // gets a longer budget than the default fetch timeout.
  ipcMain.handle("kevrai:hub-health", async () =>
    sidecarFetch("/api/hub/health", { timeoutMs: 20000 }));

  ipcMain.handle("kevrai:hub-search", async (_e, opts) => {
    const o = (opts && typeof opts === "object") ? opts : {};
    const qs = new URLSearchParams();
    if (typeof o.q === "string") qs.set("q", o.q.slice(0, 200));
    if (typeof o.sources === "string") qs.set("sources", o.sources.slice(0, 120));
    if (typeof o.category === "string") qs.set("category", o.category.slice(0, 64));
    if (typeof o.engine === "string") qs.set("engine", o.engine.slice(0, 64));
    if (typeof o.license === "string") qs.set("license", o.license.slice(0, 128));
    if (typeof o.sort === "string") qs.set("sort", o.sort.slice(0, 32));
    if (o.page_size != null) qs.set("page_size", String(Math.max(1, Math.min(100, parseInt(o.page_size, 10) || 30))));
    if (typeof o.cursor === "string") qs.set("cursor", o.cursor.slice(0, 4096));
    return sidecarFetch(`/api/hub/search?${qs.toString()}`);
  });

  ipcMain.handle("kevrai:hub-model", async (_e, opts) => {
    const o = (opts && typeof opts === "object") ? opts : {};
    assert(isString(o.hub, 32), "hub: invalid");
    assert(isString(o.repo, 256), "repo: invalid");
    const qs = new URLSearchParams({ hub: o.hub, repo: o.repo });
    if (typeof o.revision === "string") qs.set("revision", o.revision.slice(0, 128));
    return sidecarFetch(`/api/hub/model?${qs.toString()}`);
  });

  ipcMain.handle("kevrai:hub-files", async (_e, opts) => {
    const o = (opts && typeof opts === "object") ? opts : {};
    assert(isString(o.hub, 32), "hub: invalid");
    assert(isString(o.repo, 256), "repo: invalid");
    const qs = new URLSearchParams({ hub: o.hub, repo: o.repo });
    if (typeof o.revision === "string") qs.set("revision", o.revision.slice(0, 128));
    return sidecarFetch(`/api/hub/model/files?${qs.toString()}`);
  });

  ipcMain.handle("kevrai:hub-download", async (_e, opts) => {
    const o = (opts && typeof opts === "object") ? opts : {};
    assert(isString(o.hub, 32), "hub: invalid");
    assert(isString(o.repo, 256), "repo: invalid");
    assert(Array.isArray(o.files), "files: must be an array");
    const files = o.files.filter((f) => typeof f === "string" && f.length <= 1024).slice(0, 200);
    const autoPick = o.auto_pick !== false;
    // Empty files is valid for auto-pick (backend picks weight shards). The
    // previous unconditional non-empty assert made non-GGUF model installs fail
    // in the main process before any HTTP request was made.
    assert(files.length > 0 || autoPick, "files: empty after validation");
    const body = {
      hub: o.hub, repo: o.repo,
      revision: typeof o.revision === "string" ? o.revision.slice(0, 128) : "",
      files, auto_pick: autoPick,
    };
    const res = await sidecarFetch("/api/hub/download", { method: "POST", body });
    // The sidecar returns {job_id, tasks:[...]}. Poll the *job* (one request,
    // aggregated bytes) and fan each task out as a normal download:progress
    // event; otherwise multi-file downloads start but the UI never sees them.
    const payload = (res && res.body) || res || {};
    // Zero tasks = every file already existed; nothing will ever progress and
    // the sidecar job is already terminal. Don't start a six-hour poll loop.
    if (payload.job_id && Array.isArray(payload.tasks) && payload.tasks.length) {
      pollHubJobProgress(payload.job_id, payload.tasks);
    }
    return res;
  });

  ipcMain.handle("kevrai:hub-job", async (_e, jobId) => {
    assert(isString(jobId, 128), "jobId: invalid");
    return sidecarFetch(`/api/hub/jobs/${encodeURIComponent(jobId)}`);
  });

  ipcMain.handle("kevrai:start-download", async (_e, opts) => {
    const o = (opts && typeof opts === "object") ? opts : {};
    assert(isString(o.url, 2048), "download.url: invalid");
    const settings = loadSettingsSync();
    const u = new URL(o.url);
    assert(u.protocol === "https:", "download.url: only https allowed");
    const host = u.hostname.toLowerCase();
    assert(isHostAllowed(host, settings), `download.url: host "${host}" not in allowlist`);
    assert(isString(o.dest_filename, 256), "download.dest_filename: invalid");
    const body = { url: o.url, dest_filename: o.dest_filename };
    if (o.sha256) {
      assert(isString(o.sha256, 64), "download.sha256: invalid");
      assert(/^[0-9a-fA-F]{64}$/.test(o.sha256), "download.sha256: must be hex");
      body.sha256 = o.sha256;
    }
    // v2.4.1 — gated repos (e.g. LTX-2.5) require the sidecar to attach the
    // user's HF bearer token; the flag is forwarded as-is.
    body.gated = !!o.gated;
    let r;
    try {
      r = await sidecarFetch("/api/download/start", { method: "POST", body });
    } catch (e) {
      // sidecarFetch rejects on non-2xx with `sidecar <code>: <json-body>`.
      // Surface the structured error so the renderer can show a friendly
      // message instead of a raw "sidecar 422: ..." string.
      const m = /sidecar (\d+):\s*([\s\S]*)$/.exec(String(e && e.message || ""));
      if (m) {
        const status = Number(m[1]);
        let detail = null;
        try { detail = JSON.parse(m[2]).detail; } catch (_) { /* not JSON */ }
        if (detail && typeof detail === "object") {
          throw new Error(JSON.stringify({
            code: detail.error || "download_failed",
            status,
            message: detail.message || e.message,
            ranking: detail.ranking || [],
          }));
        }
      }
      throw e;
    }
    // Kick off a best-effort poller that forwards progress to the renderer.
    const taskId = (r.body && (r.body.task_id || r.body.taskId || r.body.id)) || null;
    if (taskId) pollDownloadProgress(taskId);
    return r.body || { taskId: null };
  });

  ipcMain.handle("kevrai:cancel-download", async (_e, opts) => {
    const o = (opts && typeof opts === "object") ? opts : {};
    assert(isString(o.task_id, 128), "task_id: invalid");
    return sidecarFetch(`/api/download/${encodeURIComponent(o.task_id)}/cancel`, { method: "POST" });
  });

  ipcMain.handle("kevrai:open-path", async (_e, opts) => {
    const o = (opts && typeof opts === "object") ? opts : {};
    // `showItemInFolder` only reveals a path in the OS file manager (no file
    // contents are read). Callers use this for *output* directories (separation,
    // TTS, music, LTX video, agent artifacts) which live outside `userData/models`,
    // so we no longer pin the root to the models dir. We still require an absolute
    // path and reject traversal (`..`) — only a reveal, not a read/write primitive.
    const raw = isString(o.path, 4096) ? o.path : "";
    if (!raw || !path.isAbsolute(raw)) throw err("path: invalid");
    // Reject literal traversal segments *before* normalize(): after normalize
    // they are already resolved away, so the old `norm.includes("..")` check
    // could never fire and also rejected innocent names like "a..b.txt".
    if (raw.split(/[\\/]+/).some((seg) => seg === "..")) throw err("path: traversal not allowed");
    const norm = path.normalize(raw);
    await fsp.access(norm, fs.constants.F_OK).catch(() => { throw err("path: not found"); });
    shell.showItemInFolder(norm);
  });

  ipcMain.handle("kevrai:show-error-dialog", async (_e, opts) => {
    const o = (opts && typeof opts === "object") ? opts : {};
    assert(isString(o.title, 200), "title: invalid");
    assert(isString(o.message, 4000), "message: invalid");
    await dialog.showMessageBox(mainWindow, {
      type: "error",
      title: o.title,
      message: o.message,
      detail: isString(o.detail, 8000) ? o.detail : undefined,
      buttons: ["OK"],
      defaultId: 0,
      noLink: true,
    });
  });

  // Auto-update (electron-updater). Results never reject; errors come back
  // as {error} so the renderer can toast gracefully. Progress / downloaded /
  // error events are pushed as kevrai:update-progress / -downloaded / -error.
  ipcMain.handle("kevrai:app-version",    async () => app.getVersion());
  ipcMain.handle("kevrai:check-updates",  async () => checkForUpdates());
  ipcMain.handle("kevrai:download-update", async () => downloadUpdate());
  ipcMain.handle("kevrai:install-update",  async () => installUpdate());

  // ----- Workspaces (profiles) -----
  ipcMain.handle("kevrai:workspaces:list", async () => loadWorkspaces());
  ipcMain.handle("kevrai:workspaces:create", async (_e, name) =>
    createWorkspace(name));
  ipcMain.handle("kevrai:workspaces:rename", async (_e, id, name) =>
    renameWorkspace(id, name));
  ipcMain.handle("kevrai:workspaces:remove", async (_e, id) =>
    removeWorkspace(id));
  ipcMain.handle("kevrai:workspaces:switch", async (_e, id) =>
    switchWorkspace(id));
}

// ---------------------------------------------------------------------------
// Renderer signalling helpers (main -> renderer)
// ---------------------------------------------------------------------------

function notifyRenderer(channel, payload) {
  if (mainWindow && !mainWindow.isDestroyed()) {
    try { mainWindow.webContents.send(channel, payload); }
    catch (_) {}
  }
}

// Normalise the two sidecar progress shapes into the single shape the
// renderer consumes; see electron/download-progress.js for the field map.
function emitDownloadProgress(taskId, body) {
  const payload = normalizeProgress(taskId, body);
  notifyRenderer("download:progress", payload);
  notifyRenderer("api:progress:event", payload);
  return payload;
}

// Best-effort progress poller for a single download task. Stops when status is
// terminal or after 6 hours. The old 5-minute cap silently froze every
// multi-GB model download mid-flight (a 20 GB model at 10 MB/s takes ~34 min).
function pollDownloadProgress(taskId) {
  const start = Date.now();
  const interval = 1000;
  const tick = async () => {
    if (!mainWindow || mainWindow.isDestroyed()) return;
    if (Date.now() - start > 6 * 60 * 60 * 1000) return;
    let r;
    try {
      r = await sidecarFetch(`/api/download/${encodeURIComponent(taskId)}`);
    } catch (_) {
      setTimeout(tick, interval);
      return;
    }
    const body = (r && r.body) || r || {};
    const payload = emitDownloadProgress(taskId, body);
    // DownloadStatus terminal set. "error" is not a sidecar status (it uses
    // "failed"); including "expired" stops polling watchdog-expired tasks.
    if (["done", "failed", "cancelled", "expired"].includes(payload.status)) return;
    setTimeout(tick, interval);
  };
  setTimeout(tick, 500);
}

// Multi-file hub jobs need job-level polling: the sidecar tracks one task per
// file and exposes an aggregate at /api/hub/jobs/<job_id>. Emit every task as
// a normal download:progress event so the existing downloads overlay renders
// one row per file without a second download subsystem.
function pollHubJobProgress(jobId, initialTasks) {
  const start = Date.now();
  const interval = 1000;
  const emitTasks = (tasks) => {
    for (const t of (tasks || [])) {
      const id = t && (t.task_id || t.taskId);
      if (!id) continue;
      emitDownloadProgress(id, {
        ...t,
        status: t.status === "unknown" ? "running" : t.status,
      });
    }
  };
  // Show queued rows immediately, before the first 1s poll.
  emitTasks((initialTasks || []).map((t) => ({ ...t, status: "queued" })));

  const tick = async () => {
    if (!mainWindow || mainWindow.isDestroyed()) return;
    if (Date.now() - start > 6 * 60 * 60 * 1000) return;
    let r;
    try {
      r = await sidecarFetch(`/api/hub/jobs/${encodeURIComponent(jobId)}`);
    } catch (_) {
      setTimeout(tick, interval);
      return;
    }
    const body = (r && r.body) || r || {};
    emitTasks(body.tasks || []);
    const status = String(body.status || "").toLowerCase();
    // A task may briefly be absent while the sidecar registers it; keep
    // polling until the job itself reaches a terminal aggregate status.
    if (["done", "failed", "partial", "cancelled", "expired"].includes(status)) {
      // One final pass so a task that finished exactly on the boundary is
      // reported as done rather than left on "running".
      try {
        const fin = await sidecarFetch(`/api/hub/jobs/${encodeURIComponent(jobId)}`);
        emitTasks(((fin && fin.body) || fin || {}).tasks || []);
      } catch (_) {}
      return;
    }
    setTimeout(tick, interval);
  };
  setTimeout(tick, 500);
}

// ---------------------------------------------------------------------------
// App lifecycle
// ---------------------------------------------------------------------------

async function bootstrap() {
  // Register activate early so macOS dock clicks can rebuild the window even
  // when sidecar bootstrapping falls back to the setup page (every early-return
  // path below used to skip the old end-of-function registration).

  app.on("activate", () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow();
  });
  setupLogger();
  SETTINGS_PATH = path.join(userDataDir(), "settings.json");

  // Single-instance lock: secondary launches focus existing window.
  const gotLock = app.requestSingleInstanceLock();
  if (!gotLock) {
    logWarn("another instance is running; quitting.");
    app.quit();
    return;
  }
  app.on("second-instance", () => {
    if (mainWindow) {
      if (mainWindow.isMinimized()) mainWindow.restore();
      mainWindow.focus();
    }
  });

  registerIpc();

  // webSecurity default is true; explicit here for clarity.
  try { session.defaultSession.webRequest.onBeforeRequest((_d, cb) => cb({ cancel: false })); } catch (_) {}

  // Deny every Chromium permission by default (camera, microphone, geolocation,
  // notifications, clipboard-read, media keys, etc.). The app does not request
  // any of these; an explicit deny removes the default-allow ambiguity and
  // shrinks the attack surface.
  try {
    session.defaultSession.setPermissionRequestHandler((_wc, _permission, callback) => callback(false));
    session.defaultSession.setPermissionCheckHandler(() => false);
  } catch (e) { logWarn("permission handler setup failed", String(e && e.message || e)); }

  // A previous crash can leave an orphan sidecar holding 17890. Wait for it
  // to exit (bounded) before spawning, otherwise this boot burns its restart
  // budget against a port that is not ours.
  const portFree = await waitForPortFree();
  if (!portFree) logWarn("sidecar port still busy after 8s; spawning anyway");
  // Lightweight installers do not bundle the frozen sidecar. Go straight to
  // the download page instead of wasting 30s trying a system Python that may
  // not have the backend dependencies. KEVRAI_ALLOW_SOURCE_SIDECAR=1 keeps the
  // old source-Python fallback available for development/emergency.
  if (app.isPackaged && !frozenSidecarExe() && process.env.KEVRAI_ALLOW_SOURCE_SIDECAR !== "1") {
    logInfo("no sidecar runtime installed; entering in-app bootstrap mode");
    createWindow(true);
    return;
  }
  const sc = startSidecar();
  if (sc === "no-python") {
    // 没有任何 Python：进引导页，软件内一键安装运行环境。
    createWindow(true);
    return;
  }
  if (!sc) {
    app.quit();
    return;
  }
  try {
    const info = await waitForSidecar();
    logInfo("sidecar healthy");
    notifyRenderer("sidecar:health", { ok: true, info });
    createWindow();
    scheduleUpdateChecks();
  } catch (e) {
    logError("sidecar NOT ready:", e.message);
    const tail = sidecarStderrTail.join("\n");
    const depsMissing = /ModuleNotFoundError|No module named|ImportError/.test(tail);
    if (depsMissing) {
      // 有 Python 但缺依赖：进引导页，一键补装依赖。
      createWindow(true);
      return;
    }
    // Any other sidecar failure (health timeout, port conflict, weird Python
    // path, unexpected interpreter crash) -> route to the in-app bootstrap
    // page. The page shows the actual stderr tail and offers one-click
    // install buttons for pip deps (any platform) and Python (Windows).
    // Never dump raw technical errors to a new user who may not speak English.
    logInfo("routing sidecar failure to bootstrap page");
    createWindow(true);
    return;
  }

}

// Defense-in-depth for every WebContents (main window or otherwise):
//   - block <webview> attachment (webviewTag is already false in webPreferences)
//   - default-deny new windows even if a future surface forgets to set its own
//     setWindowOpenHandler.
// Registered at module load, before app `ready`, per Electron security guidance.
app.on("web-contents-created", (_event, contents) => {
  contents.on("will-attach-webview", (e) => e.preventDefault());
  contents.setWindowOpenHandler(() => ({ action: "deny" }));
});

// Surface preload failures instead of letting them fail silently. A broken
// preload otherwise leaves the renderer with no bridge and an empty market.
app.on("preload-error", (_event, _preloadPath, error) => {
  logError("preload error:", error && error.message ? error.message : String(error));
});

app.whenReady().then(bootstrap).catch((e) => {
  logError("bootstrap failed:", e.message);
  app.quit();
});

app.on("window-all-closed", () => {
  if (process.platform !== "darwin") app.quit();
});

app.on("before-quit", async (e) => {
  // Stop the sidecar gracefully; other listeners (e.g. KV slot save) may also
  // hold the quit, so re-enter app.quit() instead of hard-exiting past them.
  if (sidecarProc && !sidecarProc.killed && sidecarProc.exitCode === null) {
    e.preventDefault?.();
    try { await stopSidecar(SHUTDOWN_TIMEOUT_MS); } catch (_) {}
    app.quit();
  }
});

process.on("uncaughtException", (e) => logError("uncaughtException:", e.stack || e.message));
process.on("unhandledRejection", (e) => logError("unhandledRejection:", (e && e.stack) || String(e)));
