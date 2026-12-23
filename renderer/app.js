"use strict";
/**
 * Kevrai Omni — renderer entry.
 *
 * Talks only to `window.kevrai` (preload bridge).
 * Coordinates the modules under renderer/modules/.
 */

import { api } from "./modules/api.js";
import { toast } from "./modules/toast.js";
import { initErrorHandler } from "./modules/error-handler.js";
import { escapeHtml } from "./modules/net.js";
import { renderEnvironmentsPage } from "./modules/environments.js";
import { renderHardwarePage } from "./modules/hardware.js";
import { renderMnnPage } from "./modules/mnn.js";
import { initAgent } from "./modules/agent.js";
import { state, setState } from "./modules/state.js";
import { applyTheme, wireThemeListener } from "./modules/theme.js";
import { initSidebarToggle } from "./modules/sidebar.js";
import { initModels, renderModelGrid, populateCategoryFilter,
         wireLogoFallbacks, getVgrid, hideGridSkeleton } from "./modules/models.js";
import { initSearch, runSearch } from "./modules/search.js";
import { initLtx } from "./modules/ltx.js";
import { initAsr } from "./modules/asr.js";
import { initEmbeddings } from "./modules/embeddings.js";
import { initKnowledge } from "./modules/knowledge.js";
import { initSeparation } from "./modules/separation.js";
import { initPiper } from "./modules/piper.js";
import { initCompareAnswers } from "./modules/compare-answers.js";
import { initMultimodal } from "./modules/multimodal.js";
import { initMusic } from "./modules/music.js";
import { initImage } from "./modules/image.js";
import { initThreeD } from "./modules/three-d.js";
import { initOpenWorld, initStreet, initSoundLab, initPlayLab } from "./modules/openworld.js";
import { initTranslate } from "./modules/translate.js";
import { initPlugins } from "./modules/plugins.js";
import { renderEngines, wireEngineUpdates } from "./modules/engines.js";
import { wireSettings, openSettings, closeSettings } from "./modules/settings.js";
import { wireCompare, openCompare } from "./modules/compare.js";
import { wireDownloads, showDownloads } from "./modules/downloads.js";
import { wireDragDrop } from "./modules/dragdrop.js";
import { wireOnboarding } from "./modules/onboarding.js";
import { wireUpdate } from "./modules/update.js";
import { initCommandPalette, registerAction } from "./modules/command-palette.js";
import { initNotificationCenter, togglePanel } from "./modules/notification-center.js";
import { initAppearance, setAccent, setDensity } from "./modules/appearance.js";
import { initI18n, t } from "./modules/i18n.js";
import { createEmptyState } from "./modules/empty-state.js";
import { whenIdle } from "./modules/idle.js";
import { scheduler } from "./modules/scheduler.js";

// Chromium's native file input is an English OS control; use a real button
// label instead and keep the selected filename visible.
function initFilePickers() {
  document.querySelectorAll(".file-picker").forEach((wrap) => {
    const input = wrap.querySelector('input[type="file"]');
    if (!input || input.dataset.pickerWired) return;
    input.dataset.pickerWired = "1";
    const name = wrap.querySelector(".file-picker-name");
    if (name) name.textContent = t("local.noFile");
    input.addEventListener("change", () => {
      if (!name) return;
      const file = input.files && input.files[0];
      name.textContent = file ? file.name : t("local.noFile");
    });
  });
}

const $  = (s) => document.querySelector(s);
const $$ = (s) => Array.from(document.querySelectorAll(s));

// Logo fallback: if the brand image is missing, show the text glyph instead.
// (Wired here instead of an inline onerror="" attribute — inline event
// handlers are blocked by the CSP `script-src 'self'` policy.)
{
  const img = document.getElementById("brand-logo");
  const fallback = document.getElementById("logo-fallback");
  if (img && fallback) {
    img.addEventListener("error", () => {
      img.hidden = true;
      fallback.hidden = false;
    }, { once: true });
  }
}

export async function loadAll() {
  try {
    const [settings, cats, ms, ens, locs, h] = await Promise.all([
      api.getSettings(),
      api.categories(),
      api.models({}),
      api.engines(),
      api.localModels(),
      api.health().catch(() => ({ body: { version: "?", app_root: "unreachable" } })),
    ]);
    setState({
      settings: settings || {},
      categories: cats?.body?.categories || cats?.categories || [],
      models:     ms?.body?.models     || ms?.models     || [],
      engines:    ens?.body?.engines   || ens?.engines   || [],
      local:      locs?.body?.local    || locs?.local    || [],
    });
    // GGUF 枚举需要触网，不阻塞首屏：后台加载，就绪后单独渲染。
    api.ggufRepos()
      .then((r) => { setState({ ggufRepos: r?.body?.repos || r?.repos || [] }); renderGGUF(); })
      .catch(() => {});
    populateCategoryFilter();
    // 首屏关键路径：只铺市场外壳（更新计数 + 收起 HTML 骨架）。虚拟网格的
    // 卡片窗口由下方 runSearch() 唯一挂载——这里再 setItems 一次会在搜索结果
    // 到达后立即被重挂，白白多一次布局+渲染。
    renderModelGrid();
    applyTheme();
    setHealthOk(`sidecar v${h?.body?.version || "?"}`);
    // 非首屏面板（引擎 / 本地模型 / GGUF / 待开源）在空闲期渲染，让出主线程给
    // 首屏可交互；这些面板默认隐藏，用户切过去之前渲染即可。
    whenIdle(() => { renderEngines(); renderLocal(); renderGGUF(); });
    // v4.18.0 hotfix — paint the 259 local catalog cards first, then let the
    // hub fan-out replace them in the background. The old path waited for
    // ModelScope/HF before mounting any card, which is why the market was
    // blank for ~18.8 s on the release deb.
    runSearch({
      resetPage: true,
      seedItems: state.models || [],
      background: true,
    }).catch(() => {});
  } catch (e) {
    setHealthErr(String(e?.message || e));
    // Don't leave the market stuck on the skeleton if loading failed.
    hideGridSkeleton();
  }
}

function setHealthOk(msg) {
  const dot = $("#health-dot"), text = $("#health-text");
  dot.className = "dot ok"; text.textContent = msg;
  // Keep the sidebar version line in sync with the sidecar version.
  const v = /v(\d+\.\d+\.\d+)/.exec(msg || "");
  const vline = $("#version-line");
  if (vline) vline.textContent = v ? `v${v[1]}` : "v?";
}
function setHealthErr(msg) {
  const dot = $("#health-dot"), text = $("#health-text");
  dot.className = "dot err"; text.textContent = "sidecar: ✗ " + msg;
}

function renderGGUF() {
  const el = $("#gguf-repos");
  if (!el) return;
  const repos = state.ggufRepos || [];
  if (!repos.length) {
    const es = createEmptyState({
      icon: "packageOpen",
      title: t("gguf.emptyTitle"),
      hint: t("gguf.emptyHint"),
      actionLabel: t("header.refresh"),
    });
    es.querySelector(".es-action")?.addEventListener("click", () => loadAll());
    el.replaceChildren(es);
    return;
  }
  el.innerHTML = repos.map((r) => {
    if (r.error) {
      return `
    <div class="row">
      <div class="grow">
        <div class="name">${escapeHtml(r.name || r.owner_repo)}</div>
        <div class="sub">${escapeHtml(r.owner_repo || "")}</div>
        <div class="sub">${t("gguf.cannotConnect", { err: escapeHtml(r.error) })}</div>
      </div>
      <span class="pill">${t("gguf.offline")}</span>
    </div>`;
    }
    const files = (r.files || []).slice(0, 8).map((f) => `
      <div class="sub">· ${escapeHtml(f.path)} (${((f.size || 0) / 1e9).toFixed(2)} GB)</div>`).join("");
    const more = (r.files || []).length > 8
      ? `<div class="sub mut">${t("gguf.moreFiles", { n: r.count || (r.files || []).length })}</div>` : "";
    return `
    <div class="row">
      <div class="grow">
        <div class="name">${escapeHtml(r.name || r.owner_repo)}</div>
        <div class="sub">${escapeHtml(r.owner_repo || "")}</div>
        ${files}${more}
      </div>
      <span class="pill ok">${t("gguf.filesCount", { n: r.count || (r.files || []).length })}</span>
    </div>`;
  }).join("");
}

function _localOverlay(html) {
  const old = document.getElementById("local-result-overlay");
  if (old) old.remove();
  const div = document.createElement("div");
  div.id = "local-result-overlay";
  div.style.cssText = "position:fixed;inset:0;z-index:9999;background:rgba(0,0,0,.72);"
    + "display:flex;align-items:center;justify-content:center;padding:24px";
  div.innerHTML = `<div style="max-width:860px;max-height:90vh;overflow:auto;background:var(--bg,#fff);"
    + "color:var(--fg,#111);border-radius:12px;padding:20px;box-shadow:0 20px 60px rgba(0,0,0,.4)">`
    + `${html}<p style="text-align:right;margin:12px 0 0">`
    + `<button type="button" class="secondary small" data-close-local>${t("app.close")}</button></p></div>`;
  div.addEventListener("click", (e) => {
    if (e.target === div || e.target.closest("[data-close-local]")) div.remove();
  });
  document.body.appendChild(div);
}

function showLocalText(text) {
  _localOverlay(`<pre style="white-space:pre-wrap;word-break:break-word;margin:0">${escapeHtml(text)}</pre>`);
}

function showLocalImage(name, dataUrl) {
  _localOverlay(`<h3 style="margin:0 0 12px">${escapeHtml(name)}</h3>`
    + `<img src="${escapeHtml(dataUrl)}" alt="${escapeHtml(name)}" `
    + `style="max-width:100%;max-height:70vh;border-radius:8px" />`);
}

function renderLocal() {
  const el = $("#local-list");
  if (!el) return;
  const list = state.local || [];
  if (!list.length) {
    const es = createEmptyState({
      icon: "hardDrive",
      title: t("local.emptyTitle"),
      hint: t("local.emptyHint"),
      actionLabel: t("local.pickFile"),
    });
    es.querySelector(".es-action")?.addEventListener("click", () => $("#btn-import-file")?.click());
    el.replaceChildren(es);
    return;
  }
  el.innerHTML = list.map((m) => {
    // v2.8.0 DIY: compatible_engines comes from /api/models/local (read-time
    // detection) — .gguf → llama.cpp, config.json+*.mnn → mnn, HF dir →
    // transformers/diffusers. GGUF models get a one-click llama-server start.
    const es = m.compatible_engines || [];
    const canLlm = es.includes("llama.cpp");
    const canMnn = es.includes("mnn");
    const canChat = es.includes("transformers");
    const canImage = es.includes("diffusers") && (!m.category || m.category === "image");
    const canVideo = es.includes("diffusers") && m.category === "video";
    const canAudio = es.includes("diffusers") && m.category === "audio";
    const canTts = m.category === "tts";
    const running = state.llm && state.llm.running && state.llm.model_path === m.path;
    const engLine = es.length ? `<div class="sub">${t("local.availableEngines", { list: escapeHtml(es.join("、")) })}</div>` : "";
    return `
    <div class="row">
      <div class="grow">
        <div class="name">${escapeHtml(m.name)}</div>
        <div class="sub" title="${escapeHtml(m.path || "")}">${escapeHtml(m.path || "")}</div>
        <div class="sub">${((m.size_bytes || 0) / 1e9).toFixed(2)} GB</div>
        ${engLine}
      </div>
      ${running ? `<span class="pill ok">${t("local.running", { port: state.llm.port })}</span>
        <button class="secondary small" data-action="llm-stop">${t("local.stop")}</button>` :
        canLlm ? `<button class="secondary small" data-action="llm-start"
              data-path="${escapeHtml(m.path || "")}" aria-label="${t("local.startLlamaAria")}">${t("local.start")}</button>` : ""}
      ${canMnn ? `<span class="pill">${t("local.mnnLoadable")}</span>` : ""}
      ${canChat ? `<button class="secondary small" data-action="local-chat"
            data-path="${escapeHtml(m.path || "")}" data-name="${escapeHtml(m.name || "")}">${t("local.chat")}</button>` : ""}
      ${canImage ? `<button class="secondary small" data-action="local-image"
            data-path="${escapeHtml(m.path || "")}" data-name="${escapeHtml(m.name || "")}">${t("local.image")}</button>` : ""}
      ${canVideo ? `<button class="secondary small" data-action="local-video"
            data-path="${escapeHtml(m.path || "")}" data-name="${escapeHtml(m.name || "")}">${t("local.video")}</button>` : ""}
      ${canAudio ? `<button class="secondary small" data-action="local-audio"
            data-path="${escapeHtml(m.path || "")}" data-name="${escapeHtml(m.name || "")}">${t("local.audio")}</button>` : ""}
      ${canTts ? `<button class="secondary small" data-action="local-tts"
            data-path="${escapeHtml(m.path || "")}" data-name="${escapeHtml(m.name || "")}">${t("local.tts")}</button>` : ""}
      <span class="pill ok">${t("local.localBadge")}</span>
      ${m.path ? `<button class="secondary small" data-action="reveal-local"
              data-path="${escapeHtml(m.path)}" aria-label="${t("local.revealAria")}">${t("local.locate")}</button>` : ""}
    </div>`;
  }).join("");
}


function switchView(name) {
  $$(".pane-tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  $$(".pane").forEach((s) => s.classList.toggle("active", s.id === "pane-" + name));
  // Lazy-render the environments page the first time it's opened.
  if (name === "environments") {
    const root = document.getElementById("env-root");
    if (root && !root.dataset.rendered) {
      root.dataset.rendered = "1";
      renderEnvironmentsPage(root).catch((e) => toast(t("toast.envPageFailed", { err: e.message }), { kind: "err" }));
    }
  }
  // v4.17.5 — DSH-compatible plugin manager page (init once, refresh every visit).
  if (name === "plugins") {
    const root = document.getElementById("pane-plugins");
    if (root && !root.dataset.rendered) {
      root.dataset.rendered = "1";
      initPlugins();
    } else if (root) {
      // Already rendered; refresh the grid to reflect activate/deactivate/remove.
      const g = root.querySelector("#plugins-grid");
      if (g && window.__pluginsModule?.refreshPlugins) window.__pluginsModule.refreshPlugins();
    }
  }
  // v2.3.0 — hardware recommendation page (re-render on every visit; data is cheap & cached).
  if (name === "hardware") {
    const root = document.getElementById("hw-root");
    if (root && !root.dataset.rendered) {
      root.dataset.rendered = "1";
      renderHardwarePage(root).catch((e) => toast(t("toast.hwPageFailed", { err: e.message }), { kind: "err" }));
    }
  }
  // v2.3.0 — MNN engine page (re-render on every visit to refresh statuses).
  if (name === "mnn") {
    const root = document.getElementById("mnn-root");
    if (root) {
      root.dataset.rendered = "1";
      renderMnnPage(root).catch((e) => toast(t("toast.mnnPageFailed", { err: e.message }), { kind: "err" }));
    }
  }
  // v2.4.0 — LTX-2.5 video generation page (init once).
  if (name === "ltx") {
    const root = document.getElementById("pane-ltx");
    if (root && !root.dataset.rendered) {
      root.dataset.rendered = "1";
      initLtx().catch((e) => toast(t("toast.ltxPageFailed", { err: e.message }), { kind: "err" }));
    }
  }
  // v3.16.0 — Faster Whisper speech recognition page (init once).
  if (name === "asr") {
    const root = document.getElementById("pane-asr");
    if (root && !root.dataset.rendered) {
      root.dataset.rendered = "1";
      initAsr().catch((e) => toast(t("asr.failed", { err: e.message }), { kind: "err" }));
    }
  }
  if (name === "embeddings") {
    const root = document.getElementById("pane-embeddings");
    if (root && !root.dataset.rendered) {
      root.dataset.rendered = "1";
      initEmbeddings().catch((e) => toast(t("embeddings.failed", { err: e.message }), { kind: "err" }));
    }
  }
  // v4.29.0 — Local knowledge base (RAG) page (init once).
  if (name === "knowledge") {
    const root = document.getElementById("pane-knowledge");
    if (root && !root.dataset.rendered) {
      root.dataset.rendered = "1";
      initKnowledge().catch((e) => toast(t("knowledge.failed", { err: e.message }), { kind: "err" }));
    }
  }
  if (name === "separation") {
    const root = document.getElementById("pane-separation");
    if (root && !root.dataset.rendered) {
      root.dataset.rendered = "1";
      initSeparation().catch((e) => toast(t("separation.failed", { err: e.message }), { kind: "err" }));
    }
  }
  if (name === "piper") {
    const root = document.getElementById("pane-piper");
    if (root && !root.dataset.rendered) {
      root.dataset.rendered = "1";
      initPiper().catch((e) => toast(t("piper.failed", { err: e.message }), { kind: "err" }));
    }
  }
  if (name === "compare-answers") {
    const root = document.getElementById("pane-compare-answers");
    if (root && !root.dataset.rendered) {
      root.dataset.rendered = "1";
      initCompareAnswers().catch((e) => toast(t("compareAnswers.failed", { err: e.message }), { kind: "err" }));
    }
  }
  if (name === "multimodal") {
    const root = document.getElementById("pane-multimodal");
    if (root && !root.dataset.rendered) {
      root.dataset.rendered = "1";
      initMultimodal().catch((e) => toast(t("multimodal.failed", { err: e.message }), { kind: "err" }));
    }
  }
  if (name === "music") {
    const root = document.getElementById("pane-music");
    if (root && !root.dataset.rendered) {
      root.dataset.rendered = "1";
      initMusic().catch((e) => toast(t("music.failed", { err: e.message }), { kind: "err" }));
    }
  }
  if (name === "translate") {
    const root = document.getElementById("pane-translate");
    if (root && !root.dataset.rendered) {
      root.dataset.rendered = "1";
      initTranslate().catch((e) => toast(t("translate.failed", { err: e.message }), { kind: "err" }));
    }
  }
  if (name === "image") {
    const root = document.getElementById("pane-image");
    if (root && !root.dataset.rendered) {
      root.dataset.rendered = "1";
      initImage().catch((e) => toast(t("image.failed", { err: e.message }), { kind: "err" }));
    }
  }
  if (name === "3d") {
    const root = document.getElementById("pane-3d");
    if (root && !root.dataset.rendered) {
      root.dataset.rendered = "1";
      initThreeD().catch((e) => toast(t("threed.failed", { err: e.message }), { kind: "err" }));
    }
  }
  // v4.19.0 — Open World Lab: open street imagery, DA3 point cloud, audio, games.
  if (name === "openworld") {
    const root = document.getElementById("pane-openworld");
    if (root && !root.dataset.rendered) {
      root.dataset.rendered = "1";
      initOpenWorld().catch((e) => toast(t("openworld.failed", { err: e.message }), { kind: "err" }));
    }
    initStreet();
  }
  if (name === "soundlab") {
    const root = document.getElementById("pane-soundlab");
    if (root && !root.dataset.rendered) {
      root.dataset.rendered = "1";
      initSoundLab().catch((e) => toast(t("soundlab.failed", { err: e.message }), { kind: "err" }));
    }
  }
  if (name === "playlab") {
    const root = document.getElementById("pane-playlab");
    if (root && !root.dataset.rendered) {
      root.dataset.rendered = "1";
      initPlayLab();
    }
  }
  // v2.7.0 — Kevrai Agent page (init once).
  if (name === "agent") {
    const root = document.getElementById("pane-agent");
    if (root && !root.dataset.rendered) {
      root.dataset.rendered = "1";
      initAgent().catch((e) => toast(t("toast.agentPageFailed", { err: e.message }), { kind: "err" }));
    }
  }
  // R4 — 统一派发视图切换事件。后台轮询型模块（LTX / MNN）通过
  // modules/view-visibility.js 订阅，在自己的视图隐藏时暂停网络请求，
  // 切回时恢复并立即刷新一次。放在所有 lazy-render 之后，确保订阅者
  // 回调触发时 DOM / 模块状态已就绪。
  window.dispatchEvent(new CustomEvent("kevrai:view-change", { detail: { view: name } }));
}

// ---------------------------------------------------------------------------

// Frameless title bar: wire custom minimize / maximize-restore / close controls.
function wireWindowControls() {
  const k = window.kevrai;
  if (!k) return;
  document.body.classList.toggle("is-mac", k.platform === "darwin");
  const btnMin = document.getElementById("win-btn-min");
  const btnMax = document.getElementById("win-btn-max");
  const btnClose = document.getElementById("win-btn-close");
  const ico = document.getElementById("win-ico-max");
  if (btnMin) btnMin.addEventListener("click", () => { k.winMinimize(); });
  if (btnClose) btnClose.addEventListener("click", () => { k.winClose(); });
  const setMax = (isMax) => {
    if (btnMax) {
      btnMax.setAttribute("aria-label", isMax ? t("app.winRestore") : t("app.winMaximize"));
      btnMax.title = isMax ? t("app.winRestore") : t("app.winMaximize");
    }
    if (ico) {
      ico.innerHTML = isMax
        ? '<path d="M8 3v3a2 2 0 0 1-2 2H3"/><path d="M21 8h-3a2 2 0 0 1-2-2V3"/><path d="M3 16h3a2 2 0 0 1 2 2v3"/><path d="M16 21v-3a2 2 0 0 1 2-2h3"/>'
        : '<rect x="5" y="5" width="14" height="14" rx="1"/>';
    }
  };
  if (btnMax) btnMax.addEventListener("click", () => { k.winToggleMaximize(); });
  if (k.onWinMaxChange) k.onWinMaxChange((v) => setMax(!!v));
  if (k.winIsMaximized) k.winIsMaximized().then((v) => setMax(!!v)).catch(() => {});
}

function wireGlobalUI() {
  // Sidebar category buttons
  document.addEventListener("click", (e) => {
    const tab = e.target.closest("[data-tab]");
    if (tab && tab.closest(".sidebar")) {
      switchView(tab.dataset.tab);
    }
    // open downloads overlay (anywhere)
    const dl = e.target.closest("[data-action=open-downloads]");
    if (dl) { e.preventDefault(); showDownloads(); }
    // reveal a local model in the OS file manager (restored from v1)
    const reveal = e.target.closest("[data-action=reveal-local]");
    if (reveal) {
      e.preventDefault();
      const p = reveal.dataset.path;
      if (p) api.openPath(p).then(() => toast(t("toast.located"), { kind: "ok" })).catch(() => {});
    }
    // DIY: start llama.cpp for a local .gguf model (v2.8.0)
    const llmStartBtn = e.target.closest("[data-action=llm-start]");
    if (llmStartBtn) {
      e.preventDefault();
      const p = llmStartBtn.dataset.path;
      if (!p) return;
      llmStartBtn.disabled = true;
      toast(t("toast.llmStarting"));
      api.llmStart({ model_path: p })
        .then((r) => {
          state.llm = { running: true, port: r.port, model_path: p };
          toast(t("toast.llmStarted", { port: r.port }), { kind: "ok" });
          if (r.kv && r.kv.restored) {
            toast(t("toast.kvRestored", { ms: Math.round(r.kv.restore_ms || 0) }), { kind: "ok" });
          }
          renderLocal();
        })
        .catch((err) => {
          toast(t("toast.llmStartFailed", { err: err.message }), { kind: "err" });
          llmStartBtn.disabled = false;
        });
    }
    // Local Transformers chat: downloaded HF causal-LM directory.
    const chatBtn = e.target.closest("[data-action=local-chat]");
    if (chatBtn) {
      e.preventDefault();
      const modelPath = chatBtn.dataset.path;
      if (!modelPath) return;
      const question = window.prompt(t("local.chatPrompt", { name: chatBtn.dataset.name || "" }));
      if (!question || !question.trim()) return;
      chatBtn.disabled = true;
      toast(t("local.chatRunning"));
      api.localTransformersChat({ model: modelPath, question })
        .then((r) => {
          const body = (r && r.body) || r || {};
          showLocalText(body.answer || t("local.chatEmpty"));
        })
        .catch((err) => toast(String(err.message || err), { kind: "err" }))
        .finally(() => { chatBtn.disabled = false; });
    }
    // Local Diffusers image: any downloaded pipeline with model_index.json.
    const imageBtn = e.target.closest("[data-action=local-image]");
    if (imageBtn) {
      e.preventDefault();
      const modelPath = imageBtn.dataset.path;
      if (!modelPath) return;
      const prompt = window.prompt(t("local.imagePrompt", { name: imageBtn.dataset.name || "" }));
      if (!prompt || !prompt.trim()) return;
      imageBtn.disabled = true;
      toast(t("local.imageRunning"));
      api.multimodalGenerateImage({
        model: modelPath, prompt, allow_any_diffusers: true,
        width: 512, height: 512, num_inference_steps: 20,
      })
        .then((r) => {
          const body = (r && r.body) || r || {};
          const img = (body.images || [])[0];
          if (!img || !img.data_url) throw new Error(t("local.imageEmpty"));
          showLocalImage(imageBtn.dataset.name || "", img.data_url);
        })
        .catch((err) => toast(String(err.message || err), { kind: "err" }))
        .finally(() => { imageBtn.disabled = false; });
    }
    // Local Diffusers video / audio: generic DiffusionPipeline adapters.
    const videoBtn = e.target.closest("[data-action=local-video]");
    if (videoBtn) {
      e.preventDefault();
      const modelPath = videoBtn.dataset.path;
      if (!modelPath) return;
      const prompt = window.prompt(t("local.videoPrompt", { name: videoBtn.dataset.name || "" }));
      if (!prompt || !prompt.trim()) return;
      videoBtn.disabled = true;
      toast(t("local.videoRunning"));
      api.localVideo({ model: modelPath, prompt, num_frames: 16, fps: 8 })
        .then((r) => {
          const body = (r && r.body) || r || {};
          if (!body.output_path) throw new Error(t("local.videoEmpty"));
          showLocalText(t("local.videoDone", { path: body.output_path }));
        })
        .catch((err) => toast(String(err.message || err), { kind: "err" }))
        .finally(() => { videoBtn.disabled = false; });
    }
    const audioBtn = e.target.closest("[data-action=local-audio]");
    if (audioBtn) {
      e.preventDefault();
      const modelPath = audioBtn.dataset.path;
      if (!modelPath) return;
      const prompt = window.prompt(t("local.audioPrompt", { name: audioBtn.dataset.name || "" }));
      if (!prompt || !prompt.trim()) return;
      audioBtn.disabled = true;
      toast(t("local.audioRunning"));
      api.localAudio({ model: modelPath, prompt, duration_s: 10 })
        .then((r) => {
          const body = (r && r.body) || r || {};
          if (!body.output_path) throw new Error(t("local.audioEmpty"));
          showLocalText(t("local.audioDone", { path: body.output_path }));
        })
        .catch((err) => toast(String(err.message || err), { kind: "err" }))
        .finally(() => { audioBtn.disabled = false; });
    }
    const ttsBtn = e.target.closest("[data-action=local-tts]");
    if (ttsBtn) {
      e.preventDefault();
      const modelPath = ttsBtn.dataset.path;
      if (!modelPath) return;
      const text = window.prompt(t("local.ttsPrompt", { name: ttsBtn.dataset.name || "" }));
      if (!text || !text.trim()) return;
      ttsBtn.disabled = true;
      toast(t("local.ttsRunning"));
      api.localTTS({ model: modelPath, text })
        .then((r) => {
          const body = (r && r.body) || r || {};
          if (!body.output_path) throw new Error(t("local.ttsEmpty"));
          showLocalText(t("local.ttsDone", { path: body.output_path }));
        })
        .catch((err) => toast(String(err.message || err), { kind: "err" }))
        .finally(() => { ttsBtn.disabled = false; });
    }
    const llmStopBtn = e.target.closest("[data-action=llm-stop]");
    if (llmStopBtn) {
      e.preventDefault();
      api.llmStop()
        .then(() => { state.llm = null; renderLocal(); toast(t("toast.llmStopped"), { kind: "ok" }); })
        .catch((err) => toast(t("toast.llmStopFailed", { err: err.message }), { kind: "err" }));
    }
  });

  // Header buttons
  const refresh = $("[data-action=refresh]");
  if (refresh) refresh.addEventListener("click", () => loadAll());
  // check-updates button is owned by modules/update.js (wireUpdate) — full
  // check -> download -> install flow with progress overlay.
  const detect = $("[data-action=detect-gpu]");
  if (detect) detect.addEventListener("click", async () => {
    try {
      const r = await api.detectGPU();
      toast(t("toast.gpuDetected", { n: (r?.body || r || []).length || 0 }), { kind: "ok" });
    } catch (_) {}
  });

  // Import buttons
  const impFolder = $("#btn-import-folder");
  if (impFolder) impFolder.addEventListener("click", async () => {
    const p = await api.pickFolder();
    if (!p) return;
    try { await api.importModel({ path: p, mode: "copy" }); toast(t("toast.imported"), { kind: "ok" }); loadAll(); }
    catch (_) {}
  });
  const impFile = $("#btn-import-file");
  if (impFile) impFile.addEventListener("click", async () => {
    const p = await api.pickFile();
    if (!p) return;
    try { await api.importModel({ path: p, mode: "copy" }); toast(t("toast.imported"), { kind: "ok" }); loadAll(); }
    catch (_) {}
  });

  // Reload event from dragdrop
  window.addEventListener("kevrai:models-changed", () => loadAll());

  // ── 统一周期性任务调度（renderer/modules/scheduler.js）──────────────────
  // 原先这里是独立的 healthTimer setInterval；现在健康检查与虾聊心跳都注册进
  // 同一个调度器，由单一主 tick 按 nextRunAt 触发，不再各自 setInterval。
  // 周期/开关在「设置 → 计划任务」里可改，持久化到 localStorage。
  const sched = scheduler();

  // sidecar 健康检查（默认 15s）：轮询 /api/health，刷新状态点与版本行。
  // label 存 i18n key，由设置面板渲染时 t() 解析（注册可能早于字典加载）。
  sched.register({
    id: "sidecarHealth",
    label: "scheduler.tasks.sidecarHealth",
    intervalMs: 15_000,
    enabled: true,
    run: () => {
      api.health().then((h) => setHealthOk(`sidecar v${h?.body?.version || "?"}`))
                   .catch((e) => setHealthErr(String(e?.message || e)));
    },
  });

  // 虾聊（ClawdChat）心跳（默认 2h）：保持社区活跃。
  // 凭证在 sidecar 侧的 ~/.clawdchat/credentials.json（权限 600），renderer 不接触；
  // 这里只触发 sidecar 的 POST /api/clawdchat/heartbeat。老 preload 没有该桥接方法时静默跳过。
  sched.register({
    id: "clawdchatHeartbeat",
    label: "scheduler.tasks.clawdchatHeartbeat",
    intervalMs: 2 * 60 * 60 * 1000,
    enabled: true,
    run: async () => {
      const bridge = window.kevrai;
      if (!bridge || typeof bridge.clawdchatHeartbeat !== "function") return;
      try { await api.clawdchatHeartbeat(); } catch (_) { /* 下一个周期再试 */ }
    },
  });

  sched.start();
}

function wirePaletteEvents() {
  // a11y — 「跳到正文」：锚点跳转不会把焦点给到 #main（它是 tabindex=-1 的
  // 容器），这里手动 focus()，否则读屏/键盘用户焦点仍停在 skip-link 上。
  const skip = document.querySelector(".skip-link");
  if (skip) {
    skip.addEventListener("click", (e) => {
      e.preventDefault();
      const main = document.getElementById("main");
      if (main) main.focus();
    });
  }
  // The i18n command palette (Ctrl/⌘+K) is decoupled and talks via window events.
  window.addEventListener("kevrai:navigate", (e) => {
    const tab = e.detail && e.detail.tab;
    if (tab) switchView(tab);
  });
  window.addEventListener("kevrai:open-downloads", () => {
    try { showDownloads(); } catch (_) {}
  });
  window.addEventListener("kevrai:detect-gpu", () => {
    const b = document.querySelector("[data-action=detect-gpu]");
    if (b) b.click();
  });
  window.addEventListener("kevrai:refresh", () => loadAll());
  window.addEventListener("kevrai:check-updates", () => {
    const b = document.querySelector("[data-action=check-updates]");
    if (b) b.click();
  });
  // v3.1.0 — persist theme chosen from the command palette.
  window.addEventListener("kevrai:set-theme", (e) => {
    const theme = e.detail && e.detail.theme;
    if (!theme) return;
    (async () => {
      try {
        const cur = await api.getSettings();
        const s = (cur && (cur.body || cur)) || {};
        s.theme = theme;
        await api.putSettings(s);
      } catch (_) {}
    })();
  });
  // v3.1.0 — reveal the app data folder in the OS file manager.
  window.addEventListener("kevrai:open-data", () => {
    (async () => {
      try {
        const h = await api.health();
        const p = h.app_root || (h.body && h.body.app_root);
        if (p) await api.openPath(p);
      } catch (_) {}
    })();
  });
}

async function bootstrap() {
  // R6: arm the global error net FIRST, so any error thrown by the module
  // initializers below (and any later runtime/async failure) has a window
  // listener already in place. Additive — it never swallows or wraps calls.
  initErrorHandler();
  initModels();
  initSearch(getVgrid());
  wireSettings();
  wireCompare();
  wireDownloads();
  wireDragDrop();
  wireGlobalUI();
  wireWindowControls();
  wireThemeListener();
  initAppearance();
  const i18nReady = initI18n();
  wirePaletteEvents();
  // 命令面板构建时会读取占位文案，须在字典加载完成后再初始化，避免占位符显示原始 key。
  i18nReady.then(() => {
    initCommandPalette();
    initNotificationCenter();
    initFilePickers();
    registerAction("openCompare", () => t("compare.title"),
      () => { try { openCompare(); } catch (_) {} },
      ["compare", "对比", "比较", "models"], "columns", "操作");
    registerAction("openNotifications", () => t("notif.title"),
      () => { try { togglePanel(); } catch (_) {} },
      ["notifications", "通知", "铃铛", "消息"], "bell", "操作");
    // 外观：密度切换（rows 图标）
    registerAction("densityComfortable", () => t("cmdpal.actions.densityComfortable"),
      () => setDensity("comfortable"), ["comfortable", "舒适", "density", "密度"], "rows", "主题");
    registerAction("densityCompact", () => t("cmdpal.actions.densityCompact"),
      () => setDensity("compact"), ["compact", "紧凑", "density", "密度"], "rows", "主题");
    // 外观：强调色（droplet 图标）
    const ACCENT_CMDS = [
      ["Green", "green", ["green", "绿色", "accent", "强调色"]],
      ["Blue", "blue", ["blue", "蓝色", "accent", "强调色"]],
      ["Violet", "violet", ["violet", "紫色", "accent", "强调色"]],
      ["Orange", "orange", ["orange", "橙色", "accent", "强调色"]],
      ["Pink", "pink", ["pink", "粉色", "accent", "强调色"]],
      ["Cyan", "cyan", ["cyan", "青色", "accent", "强调色"]],
    ];
    ACCENT_CMDS.forEach(([cap, id, kws]) =>
      registerAction("accent" + cap, () => t("cmdpal.actions.accent" + cap),
        () => setAccent(id), kws, "droplet", "主题"));
  });
  // logo / 头像的加载失败降级（替代此前被 CSP 拦截的内联 onerror）
  wireLogoFallbacks();

  // 非关键初始化延迟到空闲期：首启引导、引擎更新按钮、应用更新检查。
  // 它们不在 DOMContentLoaded → 首屏可交互 的关键路径上；rIC（无则 setTimeout 0）
  // 会在首帧绘制后立即执行。三个 wire 函数均已幂等。
  whenIdle(() => { wireOnboarding(); wireEngineUpdates(); wireUpdate(); });
  // 防御：若用户在 idle 跑起来之前就点了 header 的「检查更新」按钮，在捕获阶段
  // 立即补接线（wireUpdate 幂等，且派发过程中新增的监听器会对本次点击生效）。
  document.addEventListener("click", (e) => {
    if (e.target.closest && e.target.closest("[data-action=check-updates]")) {
      wireUpdate();
    }
  }, true);

  // Initial settings fetch (for theme)
  try {
    const s = await api.getSettings();
    setState({ settings: s || {} });
    applyTheme();
  } catch (_) {}

  // Pre-fill settings form with current settings too.
  document.addEventListener("kevrai:open-settings", () => openSettings().catch(() => {}));

  // Sidebar settings
  const settingsBtn = document.querySelector("[data-action=open-settings]");
  if (settingsBtn) settingsBtn.addEventListener("click", (e) => { e.preventDefault(); openSettings().catch(() => {}); });

  // v3.0.0 — Sidebar expand/collapse toggle (persisted in localStorage).
  // Logic lives in modules/sidebar.js so it can be unit-tested; app.js is a
  // side-effecting bootstrap that tests cannot import.
  initSidebarToggle(t);

  // v4.11.0 — 侧边栏分组折叠 + 按项隐藏。必须在 initSidebarToggle 之后：
  // 分组状态写入 data-* 属性，折叠态样式依赖它们，两者共用同一棵 DOM。
  try {
    const { applySidebarGroups, wireSidebarGroups, openSidebarManager } =
      await import("./modules/sidebar-groups.js");
    applySidebarGroups(document);
    wireSidebarGroups(document);
    document.addEventListener("click", (e) => {
      if (e.target.closest("[data-action=manage-sidebar]")) {
        e.preventDefault();
        openSidebarManager({ t }).then(() => applySidebarGroups(document));
      }
    });
  } catch (_) { /* 分组是渐进增强，失败不影响主流程 */ }

  // v4.19.7 — MRTR 交互输入：轮询待处理的 MCP input_required 请求并弹表单
  try {
    const { startMcpInputPolling } = await import("./modules/mcp-input.js");
    startMcpInputPolling();
  } catch (_) { /* 轮询是渐进增强，失败不影响主流程 */ }

  // v3.0.0 — Token field show/hide toggle
  document.querySelectorAll(".token-toggle").forEach((btn) => {
    btn.addEventListener("click", () => {
      const wrap = btn.closest(".token-field-wrap");
      if (!wrap) return;
      const input = wrap.querySelector("input");
      if (!input) return;
      const isPwd = input.type === "password";
      input.type = isPwd ? "text" : "password";
      btn.textContent = isPwd ? "🙈" : "👁";
      btn.setAttribute("aria-label", isPwd ? "隐藏 Token" : "显示 Token");
    });
  });


  // First render
  loadAll().catch((e) => toast(t("toast.loadFailed", { err: e?.message || e }), { kind: "err" }));
}

document.addEventListener("DOMContentLoaded", () => {
  bootstrap().catch((e) => toast(t("toast.initFailed", { err: e?.message || e }), { kind: "err" }));
});
