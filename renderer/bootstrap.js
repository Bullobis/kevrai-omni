// renderer/bootstrap.js — first-run environment bootstrap page (v4.18.7).
"use strict";

const $ = (s) => document.querySelector(s);
const EN = String((navigator.languages && navigator.languages[0]) || navigator.language || "")
  .toLowerCase().startsWith("en");

const L = EN ? {
  title: "Welcome to Kevrai Omni",
  sub: "Preparing the Python runtime (one-time, about 1–5 minutes)",
  checking: "Checking the Python runtime…",
  installPython: "Install Python (Windows only)",
  installDeps: "Install runtime dependencies",
  retry: "Retry startup",
  tip: "Kevrai Omni's inference backend needs Python 3.10+. To keep the installer small, Python and inference engines download on demand: use the buttons above and everything happens inside the app, with no terminal. Downloads use a mirror, and the runtime lives in your user data directory without touching the system Python.",
  found: "Python interpreter: <b class=\"ok\">found</b> ({path})",
  notFound: "Python interpreter: <b class=\"err\">not found</b>",
  depsMissing: "Runtime dependencies: <b class=\"warn\">missing</b> (the backend reports ModuleNotFoundError on startup)",
  depsVerify: "Runtime dependencies: <b>not verified</b> (use the button below to install or verify)",
  stageDownload: "Downloading the Python runtime",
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
  sub: "准备 Python 运行环境（一次性，约 1–5 分钟）",
  checking: "正在检测 Python 运行环境…",
  installPython: "一键安装 Python 环境（仅 Windows）",
  installDeps: "一键安装运行依赖",
  retry: "重试启动",
  tip: "Kevrai Omni 的推理后端需要 Python 3.10+。为了保持安装包小巧，Python 与推理引擎一样按需下载：点上方按钮即可在软件内自动完成，全程无需命令行。下载源为国内镜像，安装位置在用户数据目录，不污染系统。",
  found: "Python 解释器：<b class=\"ok\">已找到</b>（{path}）",
  notFound: "Python 解释器：<b class=\"err\">未找到</b>",
  depsMissing: "运行依赖：<b class=\"warn\">缺失</b>（后端启动时报 ModuleNotFoundError）",
  depsVerify: "运行依赖：<b>待验证</b>（点下方按钮自动安装/验证）",
  stageDownload: "下载 Python 运行环境",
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
  if (st.python) lines.push(fill("found", { path: st.python }));
  else lines.push(fill("notFound"));
  if (st.deps_missing) lines.push(fill("depsMissing"));
  else if (st.python) lines.push(fill("depsVerify"));
  $("#bs-status").innerHTML = lines.join("<br/>");

  const isWin = st.platform === "win32";
  $("#btn-install").hidden = !!st.python || !isWin;
  $("#btn-install").disabled = !!st.python;

  $("#btn-deps").hidden = false;
  $("#btn-deps").disabled = !st.python;
  $("#btn-deps").textContent = st.deps_missing ? fill("installDepsBtn") : fill("reinstallDepsBtn");

  if (!st.python && !isWin) $("#bs-tip").innerHTML = fill("tipLinux");
  else if (!st.python && isWin) $("#bs-tip").innerHTML = fill("tipWindows");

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
