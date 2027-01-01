// renderer/bootstrap.js — first-run environment bootstrap page (v4.19.0).
"use strict";

const $ = (s) => document.querySelector(s);
const EN = String((navigator.languages && navigator.languages[0]) || navigator.language || "")
  .toLowerCase().startsWith("en");

const L = EN ? {
  title: "Welcome to Kevrai Omni",
  sub: "Preparing the runtime (one-time download, about 1–5 minutes)",
  checking: "Checking the runtime…",
  installRuntime: "Download runtime",
  reinstallRuntime: "Re-download runtime",
  runtimeFound: "Runtime: <b class=\"ok\">installed</b> ({version})",
  runtimeNotFound: "Runtime: <b class=\"err\">not installed</b> (requires {version})",
  runtimeStarting: "Downloading the runtime…",
  installPython: "Install Python (Windows only)",
  installDeps: "Install runtime dependencies",
  retry: "Retry startup",
  tip: "Kevrai Omni's local backend needs a runtime. To keep the installer small, the runtime downloads on first launch and lives in your user data directory. Later app updates reuse it unless the runtime version changes, so it is not downloaded again.",
  found: "Python interpreter: <b class=\"ok\">found</b> ({path})",
  notFound: "Python interpreter: <b class=\"err\">not found</b>",
  depsMissing: "Runtime dependencies: <b class=\"warn\">missing</b> (the backend reports ModuleNotFoundError on startup)",
  depsVerify: "Runtime dependencies: <b>not verified</b> (use the button below to install or verify)",
  stageDownload: "Downloading the Python runtime",
  stageRuntimeManifest: "Fetching runtime manifest",
  stageRuntimeDownload: "Downloading the runtime",
  stageRuntimeVerify: "Verifying the runtime",
  stageRuntimeExtract: "Extracting the runtime",
  stageRuntimeReady: "Finalizing the runtime",
  stageExtract: "Extracting",
  stagePatch: "Configuring",
  stagePip: "Installing pip",
  stageDeps: "Installing runtime dependencies",
  installDepsBtn: "Install runtime dependencies",
  reinstallDepsBtn: "Install / reinstall runtime dependencies",
  statusFail: "Status check failed: {err}",
  tipLinux: "Linux / macOS: a system Python 3.10+ is required. If it is missing, install Python first, for example <code>sudo apt install python3 python3-pip</code> or <code>brew install python</code>.",
  tipWindows: "Windows: click “Install Python” above. The official 3.12 portable build is downloaded into your user directory without touching the system.",
  starting: "Starting installation…",
  done: "Installation complete. Opening the app…",
  installFailed: "Installation failed: {err}",
  installFailedStage: "Installation failed. Check the log below and retry.",
  depsStarting: "Installing runtime dependencies…",
  retryStarting: "Restarting the backend…",
  retryDone: "Backend started. Opening the app…",
  retryFailed: "Startup failed: {err}",
  retryStillFailed: "Still failing: finish the environment setup first",
} : {
  title: "欢迎使用 Kevrai Omni",
  sub: "准备运行环境（首次一次性下载，约 1–5 分钟）",
  checking: "正在检测运行环境…",
  installRuntime: "下载运行环境",
  reinstallRuntime: "重新下载运行环境",
  runtimeFound: "运行环境：<b class=\"ok\">已安装</b>（{version}）",
  runtimeNotFound: "运行环境：<b class=\"err\">未安装</b>（需要 {version}）",
  runtimeStarting: "正在下载运行环境…",
  installPython: "一键安装 Python 环境（仅 Windows）",
  installDeps: "一键安装运行依赖",
  retry: "重试启动",
  tip: "Kevrai Omni 的本地后端需要运行环境。为了保持安装包小巧，运行环境在首次启动时下载并保存到用户数据目录；后续应用更新只要运行环境版本没变就会直接复用，不会重复下载。",
  found: "Python 解释器：<b class=\"ok\">已找到</b>（{path}）",
  notFound: "Python 解释器：<b class=\"err\">未找到</b>",
  depsMissing: "运行依赖：<b class=\"warn\">缺失</b>（后端启动时报 ModuleNotFoundError）",
  depsVerify: "运行依赖：<b>待验证</b>（点下方按钮自动安装/验证）",
  stageDownload: "下载 Python 运行环境",
  stageRuntimeManifest: "获取运行环境清单",
  stageRuntimeDownload: "下载运行环境",
  stageRuntimeVerify: "校验运行环境",
  stageRuntimeExtract: "解压运行环境",
  stageRuntimeReady: "完成运行环境安装",
  stageExtract: "解压",
  stagePatch: "配置",
  stagePip: "安装 pip",
  stageDeps: "安装运行依赖",
  installDepsBtn: "一键安装运行依赖",
  reinstallDepsBtn: "安装/重装运行依赖",
  statusFail: "状态检测失败：{err}",
  tipLinux: "Linux / macOS：需要系统自带的 Python 3.10+。如果没有，请先安装 Python，<br/>命令：<code>sudo apt install python3 python3-pip</code> 或 <code>brew install python</code>",
  tipWindows: "Windows：点上方「一键安装 Python 环境」，我们下载官方 3.12 便携版到用户目录，不污染系统。",
  starting: "开始安装…",
  done: "安装完成，正在进入软件…",
  installFailed: "安装失败：{err}",
  installFailedStage: "安装失败，可查看下方日志后重试",
  depsStarting: "正在安装运行依赖…",
  retryStarting: "正在重新启动后端…",
  retryDone: "启动成功，正在进入软件…",
  retryFailed: "启动失败：{err}",
  retryStillFailed: "启动仍失败：请先完成环境安装",
};

function fill(key, params) {
  let s = L[key] || key;
  if (params) for (const k of Object.keys(params)) s = s.replaceAll(`{${k}}`, String(params[k]));
  return s;
}

function applyStaticText() {
  document.documentElement.lang = EN ? "en" : "zh-CN";
  document.title = EN ? "Kevrai Omni — Environment setup" : "Kevrai Omni — 环境准备";
  const set = (sel, key) => { const el = $(sel); if (el) el.textContent = fill(key); };
  set("#bs-title", "title");
  set("#bs-sub", "sub");
  set("#bs-status", "checking");
  set("#btn-runtime", "installRuntime");
  set("#btn-install", "installPython");
  set("#btn-deps", "installDeps");
  set("#btn-retry", "retry");
  const tip = $("#bs-tip"); if (tip) tip.innerHTML = fill("tip");
}

function setBusy(busy) {
  document.querySelectorAll(".btn").forEach((b) => (b.disabled = busy));
}

function appendLog(text) {
  const log = $("#bs-log");
  if (!text) return;
  log.hidden = false;
  log.textContent = (log.textContent + "\n" + text).split("\n").slice(-30).join("\n");
  log.scrollTop = log.scrollHeight;
}

function stageText(stage) {
  return ({
    download: fill("stageDownload"),
    "runtime-manifest": fill("stageRuntimeManifest"),
    "runtime-download": fill("stageRuntimeDownload"),
    "runtime-verify": fill("stageRuntimeVerify"),
    "runtime-extract": fill("stageRuntimeExtract"),
    "runtime-ready": fill("stageRuntimeReady"),
    extract: fill("stageExtract"),
    patch: fill("stagePatch"),
    "get-pip": fill("stagePip"),
    deps: fill("stageDeps"),
  })[stage] || stage;
}

// The main process used to send Chinese status sentences.  Static stages are
// now localised here; only numeric details (e.g. "11.2 / 11.4 MB") and tool
// output are forwarded.  Never splice a Chinese sentence into the English UI.
function progressDetail(p) {
  const raw = String((p && p.text) || "");
  if (EN && /[\u4e00-\u9fff]/.test(raw)) return "";
  return raw;
}

async function refreshStatus() {
  let st;
  try { st = await window.kevrai.bootstrapStatus(); }
  catch (e) { $("#bs-status").innerHTML = `<span class="err">${fill("statusFail", { err: e.message })}</span>`; return; }

  const lines = [];
  const runtime = st.runtime || {};
  if (runtime.installed) lines.push(fill("runtimeFound", { version: runtime.required_version || "" }));
  else lines.push(fill("runtimeNotFound", { version: runtime.required_version || "" }));
  $("#bs-status").innerHTML = lines.join("<br/>");

  const runtimeBtn = $("#btn-runtime");
  if (runtimeBtn) {
    runtimeBtn.hidden = false;
    runtimeBtn.disabled = !!st.busy;
    runtimeBtn.textContent = runtime.installed ? fill("reinstallRuntime") : fill("installRuntime");
  }
  // The legacy Python/pip path stays available in main for development and
  // emergencies, but normal users only see the frozen-runtime download.
  $("#btn-install").hidden = true;
  $("#btn-deps").hidden = true;
  // "Retry startup" is only meaningful once a runtime is present; showing it
  // before the first download just produces a confusing "still failing" error.
  const retryBtn = $("#btn-retry");
  if (retryBtn) {
    retryBtn.hidden = !runtime.installed;
    retryBtn.disabled = !!st.busy;
  }
  $("#bs-tip").innerHTML = fill("tip");

  if (st.stderr_tail && st.stderr_tail.length) {
    appendLog("--- sidecar stderr (last " + st.stderr_tail.length + " lines) ---");
    appendLog(st.stderr_tail.join("\n"));
  }
}

function wire() {
  window.kevrai.onBootstrapProgress((p) => {
    if (!p || typeof p !== "object") return;
    $("#bs-bar").hidden = false;
    $("#bs-bar-fill").style.width = `${Math.max(0, Math.min(100, p.pct || 0))}%`;
    const detail = progressDetail(p);
    $("#bs-stage").textContent = detail
      ? `${stageText(p.stage)}… ${detail}`
      : `${stageText(p.stage)}…`;
    appendLog(p.text);
  });

  $("#btn-runtime").addEventListener("click", async () => {
    setBusy(true);
    $("#bs-stage").textContent = fill("runtimeStarting");
    try {
      await window.kevrai.installSidecarRuntime();
      $("#bs-stage").textContent = fill("done");
    } catch (e) {
      appendLog(fill("installFailed", { err: e.message }));
      $("#bs-stage").textContent = fill("installFailedStage");
      setBusy(false);
    }
  });

  $("#btn-install").addEventListener("click", async () => {
    setBusy(true);
    $("#bs-stage").textContent = fill("starting");
    try {
      await window.kevrai.installPythonRuntime();
      $("#bs-stage").textContent = fill("done");
    } catch (e) {
      appendLog(fill("installFailed", { err: e.message }));
      $("#bs-stage").textContent = fill("installFailedStage");
      setBusy(false);
    }
  });

  $("#btn-deps").addEventListener("click", async () => {
    setBusy(true);
    $("#bs-stage").textContent = fill("depsStarting");
    try {
      await window.kevrai.installPythonDeps();
      $("#bs-stage").textContent = fill("done");
    } catch (e) {
      appendLog(fill("installFailed", { err: e.message }));
      $("#bs-stage").textContent = fill("installFailedStage");
      setBusy(false);
    }
  });

  $("#btn-retry").addEventListener("click", async () => {
    setBusy(true);
    $("#bs-stage").textContent = fill("retryStarting");
    try {
      await window.kevrai.bootstrapRetry();
      $("#bs-stage").textContent = fill("retryDone");
    } catch (e) {
      appendLog(fill("retryFailed", { err: e.message }));
      $("#bs-stage").textContent = fill("retryStillFailed");
      setBusy(false);
      refreshStatus().catch(() => {});
    }
  });
}

document.addEventListener("DOMContentLoaded", () => {
  applyStaticText();
  wire();
  refreshStatus().catch(() => {});
});
