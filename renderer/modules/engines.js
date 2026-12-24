// renderer/modules/engines.js — engine panel rendering + install/uninstall/update.
"use strict";
import { api } from "./api.js";
import { mountVerifierCard } from "./verifier.js";
import { toast } from "./toast.js";
import { state } from "./state.js";
import { escapeHtml } from "./net.js";
import { createEmptyState } from "./empty-state.js";
import { t } from "./i18n.js";

const $ = (s) => document.querySelector(s);

// 安装进度轮询：引擎二进制几百 MB，旧逻辑只把按钮改成"安装中"，
// 用户看不到任何动静，很容易以为卡死直接关窗口。这里每 1.5s 拉一次
// /api/engines，把目标卡片的进度条、已下/总 MB、当前镜像实时刷出来。
let installPollTimer = null;

function fmtMB(bytes) {
  if (!bytes || bytes < 0) return "?";
  if (bytes >= 1024 * 1024 * 1024) return (bytes / 1024 / 1024 / 1024).toFixed(2) + " GB";
  return Math.max(1, Math.round(bytes / 1024 / 1024)) + " MB";
}
function activeHost(url) {
  try { return new URL(url).host; } catch (_) { return url || ""; }
}
function stopInstallPoll() {
  if (installPollTimer) { clearInterval(installPollTimer); installPollTimer = null; }
}
function startInstallPoll(id) {
  stopInstallPoll();
  installPollTimer = setInterval(() => {
    api.engines().then((r) => {
      const list = (r && (r.body ? r.body.engines : r.engines)) || [];
      const st = list.find((x) => x.id === id);
      const card = document.querySelector(`.engine-card[data-engine-id="${CSS.escape(id)}"]`);
      if (!st || !card) return;
      const bar = card.querySelector(".engine-progress");
      if (!bar) return;
      const dl = st.downloaded_bytes || 0;
      const total = st.total_bytes || 0;
      const prog = (typeof st.progress === "number") ? st.progress : 0;
      const pct = total > 0 ? Math.round((dl / total) * 100)
        : (prog >= 0 ? Math.round(prog * 100) : -1);
      bar.hidden = false;
      bar.querySelector(".ep-bar-fill").style.width = (pct >= 0 ? pct : 2) + "%";
      const label = (pct >= 0 ? pct + "% · " : "") + fmtMB(dl)
        + (total > 0 ? " / " + fmtMB(total) : "");
      bar.querySelector(".ep-label").textContent = label;
      const host = activeHost(st.active_url);
      bar.querySelector(".ep-host").textContent = host ? t("engines.dlFrom", { host }) : "";
    }).catch(() => {});
  }, 1500);
}


export function renderEngines() {
  const el = $(".engine-grid");
  if (!el) return;
  const engines = state.engines || [];
  if (!engines.length) {
    const es = createEmptyState({
      icon: "cpu",
      title: t("engines.emptyTitle"),
      hint: t("engines.emptyHint"),
      actionLabel: t("header.refresh"),
    });
    es.querySelector(".es-action")?.addEventListener("click", () => renderEngines());
    el.replaceChildren(es);
    return;
  }
  el.replaceChildren(...engines.map(engineRow));
  el.querySelectorAll("button[data-action=install]").forEach((b) =>
    b.addEventListener("click", async () => {
      const id = b.dataset.id;
      b.disabled = true; b.textContent = t("engines.installing");
      startInstallPoll(id);
      try {
        await api.installEngine(id);
        stopInstallPoll();
        // Optimistic local flip; full reload happens via main.js's loadAll
        const e = (state.engines || []).find((x) => x.id === id);
        if (e) e.installed = true;
        toast(t("engines.installDone", { id }), { kind: "ok" });
        renderEngines();
      } catch (_) { /* toast shown */ stopInstallPoll(); }
      b.disabled = false;
      b.textContent = t("market.reinstall");
    })
  );
  mountExternalRuntimeCard();
  mountMagnitudeCard();
  mountHybridCard();
  mountVerifierCard();
  el.querySelectorAll("button[data-action=uninstall]").forEach((b) =>
    b.addEventListener("click", async () => {
      const id = b.dataset.id;
      b.disabled = true;
      try {
        await api.uninstallEngine(id);
        const e = (state.engines || []).find((x) => x.id === id);
        if (e) e.installed = false;
        toast(t("engines.uninstallDone", { id }), { kind: "ok" });
        renderEngines();
      } catch (e) {
        toast(`${t("engines.uninstallFailed", { id })}：${e.message || e}`, { kind: "err" });
      }
      b.disabled = false;
    })
  );
  // 外部服务引擎：安装只能拿到源码/依赖，真正"能用"是连上已启动的服务。
  // 所以主按钮直接把人带到外部服务卡片并预填官方默认地址，不让人猜端口。
  el.querySelectorAll("button[data-action=connect]").forEach((b) =>
    b.addEventListener("click", () => {
      const id = b.dataset.id;
      const row = (state.engines || []).find((x) => x.id === id) || {};
      const av = row.availability || {};
      const card = document.querySelector("#external-runtime-card");
      const urlInput = card && card.querySelector("#external-runtime-url");
      const target = av.local_url || av.default_url || "";
      if (card && urlInput) {
        if (target) urlInput.value = target;
        card.scrollIntoView({ behavior: "smooth", block: "center" });
        urlInput.focus();
      }
      toast(t("engines.externalConnectHint", { service: av.service || id }), { kind: "ok" });
    })
  );

  // v2.4.1 — one-click update to the newest GitHub release.
  el.querySelectorAll("button[data-action=update]").forEach((b) =>
    b.addEventListener("click", async () => {
      const id = b.dataset.id;
      b.disabled = true; b.textContent = t("engines.updating");
      try {
        await api.updateEngine(id);
        const e = (state.engines || []).find((x) => x.id === id);
        if (e) {
          e.version = e.latest_tag || e.version;
          e.update_available = false;
        }
        toast(e && e.latest_tag ? t("engines.updateDone", { id, v: e.latest_tag }) : t("engines.updateDoneNoVer", { id }), { kind: "ok" });
        renderEngines();
      } catch (_) { /* toast shown */ }
      b.disabled = false;
      b.textContent = t("engines.update");
    })
  );
}

// v2.4.1 — toolbar: explicit update check against GitHub releases.
// Idempotent: deferred to idle at startup, but safe to re-invoke.
let engineUpdatesWired = false;
export function wireEngineUpdates() {
  if (engineUpdatesWired) return;
  engineUpdatesWired = true;
  const btn = $("#btn-engines-check-updates");
  if (!btn) return;
  btn.addEventListener("click", async () => {
    const hint = $("#engines-update-hint");
    btn.disabled = true;
    if (hint) hint.textContent = t("engines.checking");
    try {
      const r = await api.checkEngineUpdates({ force: true });
      const results = (r && (r.body ? r.body.results : r.results)) || [];
      const errs = results.filter((x) => x.error);
      const ups = results.filter((x) => x.update_available);
      // Refresh the panel with the new cache-backed flags.
      try {
        const list = await api.engines();
        state.engines = (list && (list.body ? list.body.engines : list.engines)) || state.engines;
      } catch (_) {}
      renderEngines();
      if (hint) {
        hint.textContent = ups.length
          ? t("engines.checkFound", { n: ups.length })
          : errs.length
            ? t("engines.checkOkWithErrs", { n: results.length, errs: errs.length })
            : t("engines.checkOk", { n: results.length });
      }
    } catch (_) {
      if (hint) hint.textContent = t("engines.checkFailed");
    }
    btn.disabled = false;
  });
}

// v4.18.0 — 外部 OpenAI 兼容服务（vLLM / SGLang / Ollama）。
// 这些模型在目录里标 external 是正确的：应用不负责拉起服务，但至少要给
// 用户一个配置和连通性检测入口，否则“有适配器”只停留在后端代码里。
let externalRuntimeMounted = false;
function mountExternalRuntimeCard() {
  if (externalRuntimeMounted) return;
  const pane = document.querySelector("#pane-engines");
  if (!pane) return;
  externalRuntimeMounted = true;

  const card = document.createElement("section");
  card.className = "card external-runtime-card";
  card.id = "external-runtime-card";
  card.innerHTML = `
    <div class="card-head">
      <div>
        <div class="card-title">${t("engines.externalTitle")}</div>
        <p class="hint">${t("engines.externalHint")}</p>
      </div>
      <span class="pill" id="external-runtime-state">${t("app.detecting")}</span>
    </div>
    <div class="form-grid">
      <div class="form-row">
        <label for="external-runtime-url">${t("engines.externalUrl")}</label>
        <input id="external-runtime-url" type="text" placeholder="http://127.0.0.1:8000">
      </div>
      <div class="form-row">
        <label for="external-runtime-model">${t("engines.externalModel")}</label>
        <input id="external-runtime-model" type="text" placeholder="Qwen/Qwen3-32B">
      </div>
      <div class="form-row">
        <label for="external-runtime-key">${t("engines.externalKey")}</label>
        <input id="external-runtime-key" type="password" autocomplete="off" placeholder="sk-...">
      </div>
    </div>
    <div class="form-actions">
      <button class="secondary" id="external-runtime-scan" type="button">${t("engines.externalScan")}</button>
      <button class="secondary" id="external-runtime-test" type="button">${t("engines.externalTest")}</button>
      <button class="primary" id="external-runtime-save" type="button">${t("engines.externalSave")}</button>
    </div>
    <p class="mut tiny" id="external-runtime-detail" aria-live="polite"></p>
    <ul class="external-runtime-found" id="external-runtime-found" hidden></ul>
  `;
  const grid = pane.querySelector(".engine-grid");
  // Keep the service card OUT of the engine grid: as a grid child it stretches
  // the whole row (and all engine cards) to its height, leaving large blank
  // areas in short cards.
  if (grid) grid.insertAdjacentElement("afterend", card);
  else pane.appendChild(card);

  const url = card.querySelector("#external-runtime-url");
  const model = card.querySelector("#external-runtime-model");
  const key = card.querySelector("#external-runtime-key");
  const statePill = card.querySelector("#external-runtime-state");
  const detail = card.querySelector("#external-runtime-detail");

  function paint(status) {
    if (!status) return;
    if (!url.value) url.value = status.base_url || "";
    if (!model.value) model.value = status.model || "";
    const ok = !!status.reachable;
    statePill.textContent = ok ? t("engines.externalOnline") : t("engines.externalOffline");
    statePill.className = "pill " + (ok ? "ok" : "warn");
    const items = Array.isArray(status.models) ? status.models : [];
    const raw = String(status.error || status.note || "");
    const friendly = /ConnectError|Connection refused|Errno 111|timed out|Name or service not known/i.test(raw)
      ? t("engines.externalUnreachable")
      : raw;
    detail.textContent = items.length
      ? t("engines.externalModels", { n: items.length, list: items.slice(0, 4).join(" / ") })
      : friendly;
  }

  async function save() {
    const payload = {
      base_url: url.value.trim(),
      model: model.value.trim(),
      api_key: key.value,
    };
    try {
      const r = await api.vllmConfig(payload);
      const body = (r && r.body) || r || {};
      paint(body);
      toast(t("engines.externalSaved"), { kind: "ok" });
    } catch (e) {
      detail.textContent = String((e && e.message) || e);
      toast(t("engines.externalSaveFailed"), { kind: "err" });
    }
  }

  card.querySelector("#external-runtime-save").addEventListener("click", save);
  card.querySelector("#external-runtime-test").addEventListener("click", async () => {
    try {
      const r = await api.vllmModels(url.value.trim());
      const body = (r && r.body) || r || {};
      paint({ base_url: url.value.trim(), model: model.value.trim(), ...body });
    } catch (e) {
      detail.textContent = String((e && e.message) || e);
    }
  });

  // 本机服务扫描：只探各项目官方默认端口，把"已经在跑"的服务列出来一键填入。
  // 不给用户猜端口，也不假装扫描到不存在的服务。
  const scanBtn = card.querySelector("#external-runtime-scan");
  const foundList = card.querySelector("#external-runtime-found");
  if (scanBtn && foundList) {
    scanBtn.addEventListener("click", async () => {
      scanBtn.disabled = true;
      const label = scanBtn.textContent;
      scanBtn.textContent = t("engines.externalScanning");
      try {
        const r = await api.externalScan(true);
        const body = (r && r.body) || r || {};
        const found = Array.isArray(body.found) ? body.found : [];
        foundList.replaceChildren();
        if (!found.length) {
          foundList.hidden = true;
          detail.textContent = t("engines.externalScanNone");
          return;
        }
        foundList.hidden = false;
        for (const hit of found) {
          const li = document.createElement("li");
          const models = Array.isArray(hit.models) ? hit.models : [];
          li.innerHTML = `<span class="erf-engine">${escapeHtml(hit.engine)}</span>` +
            `<span class="erf-url">${escapeHtml(hit.url)}</span>` +
            (models.length ? `<span class="erf-models">${escapeHtml(models.slice(0, 3).join(" / "))}</span>` : "");
          const use = document.createElement("button");
          use.type = "button";
          use.className = "secondary small";
          use.textContent = t("engines.externalUse");
          use.addEventListener("click", () => {
            url.value = hit.url;
            if (models.length && !model.value.trim()) model.value = models[0];
            save();
          });
          li.appendChild(use);
          foundList.appendChild(li);
        }
        detail.textContent = t("engines.externalScanFound", { n: found.length });
        // 列表里的"需外部服务"标签应当跟着变成"本机已检测到"，
        // 否则刚连上的服务在卡片上还是显示未就绪，用户会以为没生效。
        try {
          const fresh = await api.engines();
          const rows = (fresh && (fresh.body ? fresh.body.engines : fresh.engines)) || [];
          if (rows.length) {
            state.engines = rows;
            renderEngines();
          }
        } catch (_) { /* 刷新失败不影响扫描结果展示 */ }
      } catch (e) {
        detail.textContent = String((e && e.message) || e);
      } finally {
        scanBtn.disabled = false;
        scanBtn.textContent = label;
      }
    });
  }

  api.vllmStatus().then((r) => paint((r && r.body) || r)).catch(() => {});
}


// 4.19.x — Magnitude: weights on GPU/RAM/SSD, KV owned by its runtime.
// The card is detection + a capacity planner, not an installer: Magnitude is a
// separate Apache-2.0 project and must be installed by the user.
let magnitudeMounted = false;
function mountMagnitudeCard() {
  if (magnitudeMounted) return;
  const pane = document.querySelector("#pane-engines");
  if (!pane) return;
  magnitudeMounted = true;

  const card = document.createElement("section");
  card.className = "card external-runtime-card";
  card.id = "magnitude-runtime-card";
  card.innerHTML = `
    <div class="card-head">
      <div>
        <div class="card-title">${t("engines.magnitudeTitle")}</div>
        <p class="hint">${t("engines.magnitudeHint")}</p>
      </div>
      <span class="pill" id="magnitude-state">${t("app.detecting")}</span>
    </div>
    <div class="form-grid">
      <div class="form-row">
        <label for="magnitude-url">${t("engines.magnitudeUrl")}</label>
        <input id="magnitude-url" type="text" placeholder="http://127.0.0.1:10100/inference">
      </div>
    </div>
    <div class="form-actions">
      <button class="secondary" id="magnitude-test" type="button">${t("engines.magnitudeTest")}</button>
      <button class="primary" id="magnitude-use-external" type="button">${t("engines.magnitudeUseExternal")}</button>
    </div>
    <p class="mut tiny" id="magnitude-detail" aria-live="polite"></p>
    <details class="magnitude-plan">
      <summary>${t("engines.magnitudePlanTitle")}</summary>
      <p class="hint">${t("engines.magnitudePlanHint")}</p>
      <div class="form-grid">
        <div class="form-row"><label for="mag-total">${t("engines.magnitudeTotal")}</label><input id="mag-total" type="number" min="0" step="0.1" value="138"></div>
        <div class="form-row"><label for="mag-active">${t("engines.magnitudeActive")}</label><input id="mag-active" type="number" min="0" step="0.1" value="4"></div>
        <div class="form-row"><label for="mag-vram">${t("engines.magnitudeVram")}</label><input id="mag-vram" type="number" min="0" step="1" value="24"></div>
        <div class="form-row"><label for="mag-ram">${t("engines.magnitudeRam")}</label><input id="mag-ram" type="number" min="0" step="1" value="64"></div>
        <div class="form-row"><label for="mag-ssd">${t("engines.magnitudeSsd")}</label><input id="mag-ssd" type="number" min="0" step="1" value="400"></div>
        <div class="form-row"><label for="mag-kv">${t("engines.magnitudeKv")}</label><input id="mag-kv" type="number" min="0" step="0.5" value="0"></div>
      </div>
      <div class="form-actions">
        <button class="secondary" id="magnitude-plan-btn" type="button">${t("engines.magnitudePlan")}</button>
      </div>
      <p class="mut tiny" id="magnitude-plan-out" aria-live="polite"></p>
    </details>
  `;
  const grid = pane.querySelector(".engine-grid");
  if (grid) grid.insertAdjacentElement("afterend", card);
  else pane.appendChild(card);

  const url = card.querySelector("#magnitude-url");
  const statePill = card.querySelector("#magnitude-state");
  const detail = card.querySelector("#magnitude-detail");
  const planOut = card.querySelector("#magnitude-plan-out");

  function paint(status) {
    if (!status) return;
    if (!url.value) url.value = status.base_url || "";
    statePill.textContent = status.running
      ? t("engines.magnitudeOnline")
      : status.installed ? t("engines.magnitudeInstalled") : t("engines.magnitudeMissing");
    statePill.className = "pill " + (status.running ? "ok" : "warn");
    const models = Array.isArray(status.models) ? status.models : [];
    detail.textContent = models.length
      ? t("engines.magnitudeModels", { n: models.length, list: models.slice(0, 4).map((m) => m.id || m).join(" / ") })
      : status.running ? t("engines.magnitudeNoModels") : t("engines.magnitudeUnreachable");
  }

  function paintError(e) {
    statePill.textContent = t("engines.magnitudeMissing");
    statePill.className = "pill warn";
    detail.textContent = String((e && e.message) || e);
  }

  async function probe() {
    try {
      const r = await api.magnitudeStatus(url.value.trim());
      paint((r && r.body) || r);
    } catch (e) {
      paintError(e);
    }
  }

  card.querySelector("#magnitude-test").addEventListener("click", probe);
  card.querySelector("#magnitude-use-external").addEventListener("click", async () => {
    try {
      const base = url.value.trim().replace(/\/v1\/?$/, "").replace(/\/$/, "");
      await api.magnitudeConfig({ base_url: base });
      const r = await api.vllmConfig({ base_url: base });
      const body = (r && r.body) || r || {};
      const first = (body.models && body.models[0]) || "";
      if (first) await api.vllmConfig({ base_url: base, model: first });
      toast(first ? t("engines.magnitudeApplied") : `${t("engines.magnitudeApplied")}（${t("engines.magnitudeNoModels")}）`, { kind: "ok" });
    } catch (e) {
      toast(`${t("engines.magnitudeApplyFailed")}：${e.message || e}`, { kind: "err" });
    }
  });

  card.querySelector("#magnitude-plan-btn").addEventListener("click", async () => {
    const payload = {
      total_weights_gb: Number(card.querySelector("#mag-total").value) || 0,
      active_weights_gb: Number(card.querySelector("#mag-active").value) || 0,
      vram_gb: Number(card.querySelector("#mag-vram").value) || 0,
      ram_gb: Number(card.querySelector("#mag-ram").value) || 0,
      ssd_free_gb: Number(card.querySelector("#mag-ssd").value) || 0,
      kv_gb: Number(card.querySelector("#mag-kv").value) || 0,
      is_moe: true,
    };
    try {
      const r = await api.magnitudePlan(payload);
      const p = (r && r.body) || r || {};
      planOut.textContent = t("engines.magnitudePlanResult", {
        engine: p.engine || "?",
        vram: p.weights?.vram_gb ?? 0,
        ram: p.weights?.ram_gb ?? 0,
        ssd: p.weights?.ssd_gb ?? 0,
        kvv: p.kv?.vram_gb ?? 0,
        kvs: p.kv?.ssd_gb ?? 0,
        ssdTotal: p.ssd_total_gb ?? 0,
      }) + ` ${p.fits ? t("engines.magnitudeFits") : t("engines.magnitudeNoFit")}。`
        + (Array.isArray(p.notes) && p.notes.length ? " " + p.notes.join(" ") : "");
    } catch (e) {
      planOut.textContent = `${t("engines.magnitudePlanFailed")}：${e.message || e}`;
    }
  });

  api.magnitudeStatus().then((r) => paint((r && r.body) || r)).catch(paintError);
}

// 4.19.x — hybrid-engine has two halves since v1.0.0, and the card keeps them
// apart on purpose:
//   runtime/        real weights, real pread, real token loop -> emits tokens
//   hybrid_engine/  policy simulator -> answers "would this schedule work"
// The two tok/s figures are not comparable (2.6M params vs a 230B shape), so
// the real block says "实测" and the simulator block says "仿真".
let hybridMounted = false;
function mountHybridCard() {
  if (hybridMounted) return;
  const pane = document.querySelector("#pane-engines");
  if (!pane) return;
  hybridMounted = true;

  const card = document.createElement("section");
  card.className = "card external-runtime-card";
  card.id = "hybrid-runtime-card";
  card.innerHTML = `
    <div class="card-head">
      <div>
        <div class="card-title">${t("engines.hybridTitle")}</div>
        <p class="hint">${t("engines.hybridHint")}</p>
      </div>
      <span class="pill" id="hybrid-state">${t("app.detecting")}</span>
    </div>
    <div class="form-grid">
      <div class="form-row wide">
        <label for="hybrid-dir">${t("engines.hybridDir")}</label>
        <input id="hybrid-dir" type="text" placeholder="/path/to/hybrid-engine">
      </div>
    </div>
    <div class="form-actions">
      <button class="secondary" id="hybrid-save-dir" type="button">${t("engines.hybridSaveDir")}</button>
      <button class="primary" id="hybrid-simulate" type="button">${t("engines.hybridRun")}</button>
      <button class="secondary" id="hybrid-sweep" type="button">${t("engines.hybridSweep")}</button>
      <button class="secondary" id="hybrid-recommend" type="button">${t("engines.hybridRecommend")}</button>
    </div>
    <p class="mut tiny" id="hybrid-detail" aria-live="polite"></p>

    <div class="hybrid-real">
      <div class="hybrid-subhead">
        <strong>${t("engines.hybridRealTitle")}</strong>
        <span class="pill" id="hybrid-rt-state">${t("app.detecting")}</span>
      </div>
      <p class="hint">${t("engines.hybridRealHint")}</p>
      <div class="form-grid">
        <div class="form-row"><label for="hyb-model">${t("engines.hybridModel")}</label><select id="hyb-model"></select></div>
        <div class="form-row"><label for="hyb-n" id="hyb-n-label">${t("engines.hybridN")}</label><input id="hyb-n" type="number" min="1" max="256" value="64"></div>
        <div class="form-row hyb-tiny-only"><label for="hyb-spec">${t("engines.hybridSpec")}</label><input id="hyb-spec" type="number" min="0" max="8" value="0"></div>
        <div class="form-row hyb-tiny-only"><label for="hyb-dev">${t("engines.hybridDev")}</label><input id="hyb-dev" type="number" min="1" max="4096" value="24"></div>
        <div class="form-row hyb-chat-only" hidden><label for="hyb-devlayers">${t("engines.hybridDevLayers")}</label><input id="hyb-devlayers" type="number" min="1" max="64" value="24"></div>
        <div class="form-row hyb-chat-only" hidden><label for="hyb-maxpos">${t("engines.hybridMaxPos")}</label><input id="hyb-maxpos" type="number" min="256" max="8192" step="256" value="2048"></div>
        <div class="form-row hyb-chat-only" hidden><label for="hyb-lookup">${t("engines.hybridLookup")}</label><input id="hyb-lookup" type="number" min="0" max="8" value="0"></div>
      </div>
      <div class="form-row wide">
        <label for="hyb-prompt" id="hyb-prompt-label">${t("engines.hybridPrompt")}</label>
        <input id="hyb-prompt" type="text" maxlength="200" value="static int ">
      </div>
      <div class="form-actions">
        <button class="primary" id="hybrid-generate" type="button">${t("engines.hybridGenerate")}</button>
        <button class="secondary" id="hybrid-bench" type="button">${t("engines.hybridBench")}</button>
      </div>
      <pre class="hybrid-gen" id="hybrid-gen-out" aria-live="polite"></pre>

      <!-- v1.5.0 多模态：Whisper 转写 / Piper 语音合成 / sd-turbo 文生图 -->
      <div class="hybrid-modalities" id="hybrid-modalities">
        <div class="hybrid-subhead">
          <strong>${t("engines.hybridModalityTitle")}</strong>
          <span class="pill" id="hybrid-mod-state">${t("app.detecting")}</span>
        </div>
        <p class="hint">${t("engines.hybridModalityHint")}</p>

        <div class="hybrid-modality" id="hyb-asr-box">
          <div class="hybrid-subhead"><strong>${t("engines.hybridAsrTitle")}</strong><span class="pill" id="hyb-asr-pill">—</span></div>
          <div class="form-row"><label for="hyb-asr-file">${t("engines.hybridAsrFile")}</label><input id="hyb-asr-file" type="file" accept="audio/*,.wav,.flac,.ogg,.mp3"></div>
          <div class="form-row"><label for="hyb-asr-lang">${t("engines.hybridAsrLang")}</label><select id="hyb-asr-lang"><option value="">${t("engines.hybridAsrAuto")}</option><option value="zh">中文</option><option value="en">English</option></select></div>
          <button class="primary small" id="hyb-asr-run" type="button">${t("engines.hybridAsrRun")}</button>
          <pre class="hybrid-gen" id="hyb-asr-out" aria-live="polite"></pre>
        </div>

        <div class="hybrid-modality" id="hyb-tts-box">
          <div class="hybrid-subhead"><strong>${t("engines.hybridTtsTitle")}</strong><span class="pill" id="hyb-tts-pill">—</span></div>
          <div class="form-row"><label for="hyb-tts-text">${t("engines.hybridTtsText")}</label><input id="hyb-tts-text" type="text" maxlength="500" value="你好，我是 Kevrai 的本地语音。"></div>
          <div class="form-row"><label for="hyb-tts-lang">${t("engines.hybridTtsLang")}</label><select id="hyb-tts-lang"><option value="zh">中文（huayan）</option><option value="en">English（lessac）</option></select></div>
          <div class="form-row"><label for="hyb-tts-speed">${t("engines.hybridTtsSpeed")}</label><input id="hyb-tts-speed" type="number" min="0.5" max="2" step="0.1" value="1"></div>
          <button class="primary small" id="hyb-tts-run" type="button">${t("engines.hybridTtsRun")}</button>
          <audio id="hyb-tts-audio" controls hidden style="width:100%;margin-top:6px"></audio>
          <p class="mut tiny" id="hyb-tts-out" aria-live="polite"></p>
        </div>

        <div class="hybrid-modality" id="hyb-img-box">
          <div class="hybrid-subhead"><strong>${t("engines.hybridImgTitle")}</strong><span class="pill" id="hyb-img-pill">—</span></div>
          <div class="form-row"><label for="hyb-img-prompt">${t("engines.hybridImgPrompt")}</label><input id="hyb-img-prompt" type="text" maxlength="400" value="a red fox sitting in snow, photo"></div>
          <div class="form-row"><label for="hyb-img-steps">${t("engines.hybridImgSteps")}</label><input id="hyb-img-steps" type="number" min="1" max="4" value="2"></div>
          <div class="form-row"><label for="hyb-img-seed">${t("engines.hybridImgSeed")}</label><input id="hyb-img-seed" type="number" min="0" value="0"></div>
          <button class="primary small" id="hyb-img-run" type="button">${t("engines.hybridImgRun")}</button>
          <img id="hyb-img-out" alt="" hidden style="max-width:100%;border-radius:8px;margin-top:6px">
          <p class="mut tiny" id="hyb-img-info" aria-live="polite"></p>
        </div>
      </div>

      <!-- v1.6.0–v1.10.0 35B MoE：Qwen3.5-35B-A3B / Qwen4-35B-A3B（权重自备） -->
      <div class="hybrid-modalities" id="hybrid-moe35">
        <div class="hybrid-subhead">
          <strong>${t("engines.hybridMoeTitle")}</strong>
          <span class="pill" id="hybrid-moe-state">${t("app.detecting")}</span>
        </div>
        <p class="hint">${t("engines.hybridMoeHint")}</p>
        <div class="hybrid-modality" id="hyb-moe-q35-box">
          <div class="hybrid-subhead"><strong>Qwen3.5-35B-A3B</strong><span class="pill" id="hyb-moe-q35-pill">—</span></div>
          <p class="mut tiny" id="hyb-moe-q35-info"></p>
        </div>
        <div class="hybrid-modality" id="hyb-moe-q4-box">
          <div class="hybrid-subhead"><strong>Qwen4-35B-A3B</strong><span class="pill" id="hyb-moe-q4-pill">—</span></div>
          <p class="mut tiny" id="hyb-moe-q4-info"></p>
        </div>
        <div id="hyb-moe-chat" hidden>
          <div class="form-grid">
            <div class="form-row"><label for="hyb-moe-engine">${t("engines.hybridMoeEngine")}</label><select id="hyb-moe-engine"></select></div>
            <div class="form-row"><label for="hyb-moe-n">${t("engines.hybridMoeN")}</label><input id="hyb-moe-n" type="number" min="1" max="96" value="8"></div>
            <div class="form-row"><label for="hyb-moe-threads">${t("engines.hybridMoeThreads")}</label><input id="hyb-moe-threads" type="number" min="1" max="64" value="2"></div>
            <div class="form-row"><label for="hyb-moe-pos">${t("engines.hybridMaxPos")}</label><input id="hyb-moe-pos" type="number" min="256" max="32768" step="256" value="2048"></div>
            <div class="form-row" id="hyb-moe-act8-row" hidden><label for="hyb-moe-act8">${t("engines.hybridMoeAct8")}</label><input id="hyb-moe-act8" type="checkbox"></div>
            <div class="form-row" id="hyb-moe-mtp-row" hidden><label for="hyb-moe-mtp">${t("engines.hybridMoeMtp")}</label><input id="hyb-moe-mtp" type="number" min="0" max="8" value="0"></div>
          </div>
          <div class="form-row wide">
            <label for="hyb-moe-prompt">${t("engines.hybridChatPrompt")}</label>
            <input id="hyb-moe-prompt" type="text" maxlength="2000" value="The capital of France is">
          </div>
          <div class="form-actions">
            <button class="primary small" id="hyb-moe-run" type="button">${t("engines.hybridMoeRun")}</button>
          </div>
          <pre class="hybrid-gen" id="hyb-moe-out" aria-live="polite"></pre>
        </div>
      </div>

      <div class="hybrid-serve">
        <div class="hybrid-subhead">
          <strong>${t("engines.hybridServeTitle")}</strong>
          <span class="pill" id="hybrid-serve-state">${t("engines.hybridServeUnknown")}</span>
        </div>
        <p class="hint">${t("engines.hybridServeHint")}</p>
        <div class="form-grid">
          <div class="form-row wide">
            <label for="hyb-serve-url">${t("engines.hybridServeUrl")}</label>
            <input id="hyb-serve-url" type="text" value="http://127.0.0.1:8080">
          </div>
        </div>
        <div class="form-actions">
          <button class="secondary" id="hybrid-serve-probe" type="button">${t("engines.hybridServeProbe")}</button>
          <button class="secondary" id="hybrid-serve-use" type="button">${t("engines.hybridServeUse")}</button>
        </div>
        <p class="mut tiny" id="hybrid-serve-out" aria-live="polite"></p>
      </div>
    </div>

    <details class="magnitude-plan">
      <summary>${t("engines.hybridParams")}</summary>
      <p class="hint">${t("engines.hybridParamsHint")}</p>
      <div class="form-grid">
        <div class="form-row"><label for="hyb-tokens">${t("engines.hybridTokens")}</label><input id="hyb-tokens" type="number" min="4" max="400" value="40"></div>
        <div class="form-row"><label for="hyb-k">${t("engines.hybridK")}</label><input id="hyb-k" type="number" min="0" max="6" value="2"></div>
        <div class="form-row"><label for="hyb-w">${t("engines.hybridW")}</label><input id="hyb-w" type="number" min="1" max="8" value="1"></div>
        <div class="form-row"><label for="hyb-acc">${t("engines.hybridAcc")}</label><input id="hyb-acc" type="number" min="0" max="1" step="0.01" value="0.85"></div>
        <div class="form-row"><label for="hyb-inertia">${t("engines.hybridInertia")}</label><input id="hyb-inertia" type="number" min="0" max="1" step="0.01" value="0.55"></div>
        <div class="form-row"><label for="hyb-bw">${t("engines.hybridSsdBw")}</label><input id="hyb-bw" type="number" min="0.1" max="100" step="0.1" value="3.5"></div>
        <div class="form-row"><label for="hyb-vram">${t("engines.hybridVramRecords")}</label><input id="hyb-vram" type="number" min="1" value="768"></div>
        <div class="form-row"><label for="hyb-ram">${t("engines.hybridRamRecords")}</label><input id="hyb-ram" type="number" min="0" value="4096"></div>
        <div class="form-row"><label for="hyb-expert">${t("engines.hybridExpertMib")}</label><input id="hyb-expert" type="number" min="0.1" step="0.1" value="8"></div>
      </div>
      <div class="form-grid">
        <div class="form-row"><label for="hyb-total">${t("engines.magnitudeTotal")}</label><input id="hyb-total" type="number" min="0" step="0.1" value="138"></div>
        <div class="form-row"><label for="hyb-active">${t("engines.magnitudeActive")}</label><input id="hyb-active" type="number" min="0" step="0.1" value="4"></div>
        <div class="form-row"><label for="hyb-vramgb">${t("engines.magnitudeVram")}</label><input id="hyb-vramgb" type="number" min="0" step="1" value="24"></div>
        <div class="form-row"><label for="hyb-ramgb">${t("engines.magnitudeRam")}</label><input id="hyb-ramgb" type="number" min="0" step="1" value="64"></div>
        <div class="form-row"><label for="hyb-ssd">${t("engines.magnitudeSsd")}</label><input id="hyb-ssd" type="number" min="0" step="1" value="400"></div>
      </div>
      <p class="hint">${t("engines.hybridRecommendHint")}</p>
    </details>
    <p class="mut tiny hybrid-out" id="hybrid-out" aria-live="polite"></p>
  `;
  const grid = pane.querySelector(".engine-grid");
  if (grid) grid.insertAdjacentElement("afterend", card);
  else pane.appendChild(card);

  const dir = card.querySelector("#hybrid-dir");
  const statePill = card.querySelector("#hybrid-state");
  const detail = card.querySelector("#hybrid-detail");
  const out = card.querySelector("#hybrid-out");
  const rtPill = card.querySelector("#hybrid-rt-state");
  const modelSel = card.querySelector("#hyb-model");
  const genOut = card.querySelector("#hybrid-gen-out");
  const genBtn = card.querySelector("#hybrid-generate");
  const benchBtn = card.querySelector("#hybrid-bench");
  const promptInput = card.querySelector("#hyb-prompt");
  const promptLabel = card.querySelector("#hyb-prompt-label");
  const nInput = card.querySelector("#hyb-n");
  const nLabel = card.querySelector("#hyb-n-label");
  const serveState = card.querySelector("#hybrid-serve-state");
  const serveUrl = card.querySelector("#hyb-serve-url");
  const serveOut = card.querySelector("#hybrid-serve-out");
  const num = (sel) => Number(card.querySelector(sel).value) || 0;
  // hybrid-engine v1.2.0 fixed the float64 leak: with all 24 layers resident
  // Qwen2.5-0.5B runs at 12-16 tok/s and peaks near 2.3 GB RSS (measured on
  // the 2-core / 4 GB box), whereas partial residency (8-18 layers) still
  // re-reads layers every token and stays near 1 tok/s.  So 24 is the useful
  // default again; an OOM-killed child reports the dev_layers hint instead.
  const devLayersInput = card.querySelector("#hyb-devlayers");
  if (devLayersInput && Number(navigator.deviceMemory) > 0 && Number(navigator.deviceMemory) <= 4) {
    devLayersInput.value = "24";
  }
  modelSel.addEventListener("change", applyMode);

  function paint(status) {
    if (!status) return;
    if (!dir.value && status.engine_dir) dir.value = status.engine_dir;
    // Release version comes first: v1.1.0 never bumped runtime/__version__
    // (still 1.0.0), so the CHANGELOG file name is the only up-to-date signal.
    // The policy package stayed at 0.2.0 on purpose, which reads as "outdated".
    const rel = status.release || status.runtime_version || status.version;
    const feats = status.features || {};
    statePill.textContent = status.available
      ? `${t("engines.hybridFound")}${rel ? " v" + rel : ""}`
      : t("engines.hybridMissing");
    statePill.className = "pill " + (status.available ? "ok" : "warn");
    detail.textContent = status.available
      ? `${status.engine_dir}${status.python ? " · " + status.python : ""}` +
        (status.release ? ` · 发布 v${status.release}` : "") +
        (status.runtime_version ? ` · 真引擎包 ${status.runtime_version}` : "") +
        (status.version ? ` · 仿真层 ${status.version}` : "") +
        (feats.qwen ? ` · Qwen 对话可用` : "") +
        (feats.serve ? ` · OpenAI 兼容服务可用` : "") +
        (feats.kv_cache ? ` · KV 预分配` : "") +
        (feats.lookup ? ` · lookup 投机解码` : "") +
        (feats.max_pos ? ` · 上下文上限可调` : "") +
        (feats.fast ? ` · AVX-512 C 内核` : "") +
        (feats.q35 ? ` · Qwen3.5 文本+图像` : "") +
        (feats.whisper ? ` · Whisper 转写` : "") +
        (feats.tts ? ` · Piper 语音` : "") +
        (feats.diffusion ? ` · sd-turbo 文生图` : "") +
        (feats.q35moe || feats.qwen4moe ? ` · 35B MoE 运行时` : "") +
        (feats.kernels ? ` · 35B 内核` : "")
      : (status.missing || []).join("；") || t("engines.hybridMissing");

    // Real half: only claim "engine ready" when runtime/ is actually there.
    const models = Array.isArray(status.models) ? status.models : [];
    const usable = models.filter((m) => m.usable);
    if (status.runtime) {
      rtPill.textContent = `${t("engines.hybridRealOn")}${(status.release || status.runtime_version) ? " v" + (status.release || status.runtime_version) : ""}`;
      rtPill.className = "pill ok";
    } else {
      rtPill.textContent = status.available ? t("engines.hybridRealMissing") : t("engines.hybridMissing");
      rtPill.className = "pill warn";
    }
    statusRuntime = !!status.runtime;
    usableAny = usable.length > 0;
    const keep = modelSel.value;
    const kindLabel = (m) => {
      if (m.kind === "qwen35") return t("engines.hybridKindQ35");
      if (m.kind === "asr") return t("engines.hybridKindAsr");
      if (m.kind === "chat") return t("engines.hybridKindChat");
      return t("engines.hybridKindChar");
    };
    modelSel.innerHTML = usable.length
      ? usable.map((m) => `<option value="${escapeHtml(m.name)}" data-chat="${m.chat ? "1" : "0"}" data-asr="${m.asr ? "1" : "0"}">${escapeHtml(m.name)} · ${m.size_mb} MB · ${kindLabel(m)}</option>`).join("")
      : `<option value="">${t("engines.hybridNoModels")}</option>`;
    if (keep && usable.some((m) => m.name === keep)) modelSel.value = keep;
    applyMode();
    paintModalities(status);
    paintMoe35(status);
  }

  // v1.6.0–v1.10.0 35B MoE：代码与权重分开判断；权重（24.5 GB / 67 GB GPTQ-Int4）
  // 不随仓库分发，找不到时只显示原因，不显示会必然失败的按钮。
  const moeState = card.querySelector("#hybrid-moe-state");
  const moeEngineSel = card.querySelector("#hyb-moe-engine");
  const moeChatBox = card.querySelector("#hyb-moe-chat");
  const moeAct8Row = card.querySelector("#hyb-moe-act8-row");
  const moeMtpRow = card.querySelector("#hyb-moe-mtp-row");
  function paintMoe35(status) {
    const m = ((status && status.modalities && status.modalities.moe35) || {});
    const rows = [["q35moe", "#hyb-moe-q35-pill", "#hyb-moe-q35-info"],
                  ["qwen4moe", "#hyb-moe-q4-pill", "#hyb-moe-q4-info"]];
    let ready = 0;
    const keep = moeEngineSel.value;
    const opts = [];
    for (const [key, pillSel, infoSel] of rows) {
      const info = m[key] || {};
      const pill = card.querySelector(pillSel);
      const infoEl = card.querySelector(infoSel);
      const ok = !!info.available;
      if (ok) ready += 1;
      pill.textContent = ok ? t("engines.hybridModReady") : t("engines.hybridModMissing");
      pill.className = "pill " + (ok ? "ok" : "warn");
      pill.title = ok ? "" : (info.reason || "");
      infoEl.textContent = ok ? info.weights : (info.reason || "");
      if (ok) opts.push([key, info.label || key]);
    }
    moeState.textContent = t("engines.hybridMoeCount", { n: ready });
    moeState.className = "pill " + (ready ? "ok" : "warn");
    if (status && status.runtime && ready) {
      moeChatBox.hidden = false;
      moeEngineSel.innerHTML = opts.map(([k, label]) =>
        `<option value="${escapeHtml(k)}">${escapeHtml(label)}</option>`).join("");
      if (keep && opts.some(([k]) => k === keep)) moeEngineSel.value = keep;
      syncMoeMode();
    } else {
      moeChatBox.hidden = true;
    }
  }
  function syncMoeMode() {
    const k = moeEngineSel.value;
    moeAct8Row.hidden = k !== "qwen4moe";
    moeMtpRow.hidden = k !== "qwen4moe";
  }
  moeEngineSel.addEventListener("change", syncMoeMode);

  // v1.5.0 多模态区：按钮只在运行时真的能跑时可用，否则写明缺什么。
  const modState = card.querySelector("#hybrid-mod-state");
  function paintModalities(status) {
    const m = (status && status.modalities) || {};
    const set = (pillSel, btnSel, info, label) => {
      const pill = card.querySelector(pillSel);
      const btn = card.querySelector(btnSel);
      const ok = !!(info && info.available);
      pill.textContent = ok ? t("engines.hybridModReady") : t("engines.hybridModMissing");
      pill.className = "pill " + (ok ? "ok" : "warn");
      pill.title = ok ? "" : (info && info.reason) || "";
      btn.disabled = !ok;
      return ok;
    };
    const asrOk = set("#hyb-asr-pill", "#hyb-asr-run", m.asr);
    const ttsOk = set("#hyb-tts-pill", "#hyb-tts-run", m.tts);
    const imgOk = set("#hyb-img-pill", "#hyb-img-run", m.image);
    if (m.tts && Array.isArray(m.tts.langs)) {
      const sel = card.querySelector("#hyb-tts-lang");
      [...sel.options].forEach((o) => { o.disabled = !m.tts.langs.includes(o.value); });
      if (!m.tts.langs.includes(sel.value) && m.tts.langs.length) sel.value = m.tts.langs[0];
    }
    const n = [asrOk, ttsOk, imgOk].filter(Boolean).length;
    if (status && status.runtime) {
      modState.textContent = `${t("engines.hybridModCount", { n })}`;
      modState.className = "pill " + (n ? "ok" : "warn");
    } else {
      modState.textContent = t("engines.hybridRealMissing");
      modState.className = "pill warn";
    }
    card.querySelector("#hyb-asr-pill").title = (m.asr && m.asr.reason) || "";
    card.querySelector("#hyb-tts-pill").title = (m.tts && m.tts.reason) || "";
    card.querySelector("#hyb-img-pill").title = (m.image && m.image.reason) || "";
  }

  // A chat container (Qwen, .tokenizer.json) and the char-level MoE share the
  // card but not the controls: K / dev_records / bench only mean something for
  // the tiny MoE; dev_layers / question only for Qwen.
  let chatMode = false;
  let statusRuntime = false;
  let usableAny = false;
  function applyMode() {
    const opt = modelSel.options[modelSel.selectedIndex];
    const asrMode = !!(opt && opt.dataset.asr === "1");
    chatMode = !!(opt && opt.dataset.chat === "1");
    if (statusRuntime && usableAny && !asrMode) genBtn.disabled = false;
    if (asrMode) {
      genBtn.disabled = true;
      genBtn.textContent = t("engines.hybridKindAsr");
      promptLabel.textContent = t("engines.hybridAsrHint");
      ["#hyb-maxpos", "#hyb-lookup", "#hyb-devlayers"].forEach((sel) => { const el = card.querySelector(sel); if (el) el.closest(".form-row").hidden = true; });
      genOut.textContent = "";
      return;
    }
    card.querySelectorAll(".hyb-tiny-only").forEach((el) => { el.hidden = chatMode; });
    card.querySelectorAll(".hyb-chat-only").forEach((el) => { el.hidden = !chatMode; });
    benchBtn.hidden = chatMode;
    genBtn.textContent = chatMode ? t("engines.hybridChatBtn") : t("engines.hybridGenerate");
    promptLabel.textContent = chatMode ? t("engines.hybridChatPrompt") : t("engines.hybridPrompt");
    nLabel.textContent = chatMode ? t("engines.hybridChatN") : t("engines.hybridN");
    promptInput.maxLength = chatMode ? 2000 : 200;
    nInput.max = chatMode ? "96" : "256";
    // Swap the placeholder text when the field still holds the other mode's default.
    if (chatMode && promptInput.value === "static int ") promptInput.value = "你好，请用一句话介绍你自己。";
    if (!chatMode && promptInput.value === "你好，请用一句话介绍你自己。") promptInput.value = "static int ";
    // 64 is the tiny default, 24 the chat default: swap them when the field
    // still holds the other mode's default (a 96-token answer is ~90 s on CPU).
    if (chatMode && (nInput.value === "64" || Number(nInput.value) > 96)) nInput.value = "24";
    if (!chatMode && nInput.value === "24") nInput.value = "64";
  }

  function paintError(e) {
    statePill.textContent = t("engines.hybridMissing");
    statePill.className = "pill warn";
    detail.textContent = String((e && e.message) || e);
  }

  function payload() {
    return {
      engine_dir: dir.value.trim(),
      tokens: num("#hyb-tokens"),
      draft_len: num("#hyb-k"),
      prefetch_steps: num("#hyb-w"),
      predict_accuracy: num("#hyb-acc"),
      route_inertia: num("#hyb-inertia"),
      ssd_bw_gbs: num("#hyb-bw"),
      vram_records: num("#hyb-vram"),
      ram_records: num("#hyb-ram"),
      expert_bytes: Math.round(num("#hyb-expert") * 1024 * 1024),
    };
  }

  async function probe(path) {
    const r = await api.hybridStatus(path || "");
    paint((r && r.body) || r);
  }

  card.querySelector("#hybrid-save-dir").addEventListener("click", async () => {
    try {
      const r = await api.hybridConfig({ engine_dir: dir.value.trim() });
      paint((r && r.body) || r);
      toast(t("engines.hybridSaved"), { kind: "ok" });
    } catch (e) {
      toast(`${t("engines.hybridSaveFailed")}：${e.message || e}`, { kind: "err" });
    }
  });

  card.querySelector("#hybrid-simulate").addEventListener("click", async (ev) => {
    const b = ev.currentTarget;
    b.disabled = true;
    out.textContent = t("engines.hybridRunning");
    try {
      const r = await api.hybridSimulate(payload());
      const p = (r && r.body) || r || {};
      if (!p.ok) { out.textContent = `${t("engines.hybridFailed")}：${p.error || "?"}`; return; }
      const cfg = p.config || {};
      out.textContent = t("engines.hybridSimResult", {
        toks: p.toks_per_s, hit: (Number(p.hit_rate) * 100).toFixed(1),
        ssd: p.ssd_gb_per_token, k: cfg.draft_len, w: cfg.prefetch_steps,
        best: p.worst_case_toks_per_s,
      }) + (p.cached ? ` ${t("engines.hybridCached")}` : "");
    } catch (e) {
      out.textContent = `${t("engines.hybridFailed")}：${e.message || e}`;
    } finally {
      b.disabled = false;
    }
  });

  card.querySelector("#hybrid-sweep").addEventListener("click", async (ev) => {
    const b = ev.currentTarget;
    b.disabled = true;
    out.textContent = t("engines.hybridSweepRunning");
    try {
      const r = await api.hybridSweep({ ...payload(), drafts: [0, 1, 2, 3], windows: [1] });
      const p = (r && r.body) || r || {};
      if (!p.ok) { out.textContent = `${t("engines.hybridFailed")}：${p.error || "?"}`; return; }
      const lines = p.rows.map((r2) =>
        `K=${r2.draft_len} W=${r2.prefetch_steps} → ${r2.toks_per_s} tok/s · ` +
        `${t("engines.hybridHit")} ${(Number(r2.hit_rate) * 100).toFixed(1)}% · ` +
        `${r2.ssd_gb_per_token} GB/token`);
      const verdict = p.mtp_pays_off
        ? t("engines.hybridMtpYes", { x: p.mtp_gain })
        : t("engines.hybridMtpNo", { x: p.mtp_gain || 1 });
      out.textContent = `${lines.join("\n")}\n${t("engines.hybridBest", {
        k: p.best.draft_len, w: p.best.prefetch_steps, toks: p.best.toks_per_s,
      })}\n${verdict}`;
    } catch (e) {
      out.textContent = `${t("engines.hybridFailed")}：${e.message || e}`;
    } finally {
      b.disabled = false;
    }
  });

  card.querySelector("#hybrid-recommend").addEventListener("click", async (ev) => {
    const b = ev.currentTarget;
    b.disabled = true;
    out.textContent = t("engines.hybridRunning");
    try {
      const r = await api.hybridRecommend({
        engine_dir: dir.value.trim(),
        total_weights_gb: num("#hyb-total"),
        active_weights_gb: num("#hyb-active"),
        vram_gb: num("#hyb-vramgb"),
        ram_gb: num("#hyb-ramgb"),
        ssd_free_gb: num("#hyb-ssd"),
        tokens: num("#hyb-tokens"),
        draft_len: num("#hyb-k"),
        prefetch_steps: num("#hyb-w"),
        ssd_bw_gbs: num("#hyb-bw"),
        predict_accuracy: num("#hyb-acc"),
        route_inertia: num("#hyb-inertia"),
      });
      const p = (r && r.body) || r || {};
      const plan = p.plan || {};
      const d = p.derived || {};
      const v = p.preview || null;
      const head = t("engines.hybridRecommendHead", {
        engine: plan.engine || "?", vram: plan.weights?.vram_gb ?? 0,
        ram: plan.weights?.ram_gb ?? 0, ssd: plan.weights?.ssd_gb ?? 0,
      });
      const body = v
        ? t("engines.hybridSimResult", {
            toks: v.toks_per_s, hit: (Number(v.hit_rate) * 100).toFixed(1),
            ssd: v.ssd_gb_per_token, k: v.config?.draft_len ?? 0,
            w: v.config?.prefetch_steps ?? 1, best: v.worst_case_toks_per_s,
          }) + ` · ${t("engines.hybridExpert", { mib: d.expert_mib ?? 0, n: d.vram_records ?? 0 })}`
        : (p.note || "");
      out.textContent = `${head}\n${body}`;
    } catch (e) {
      out.textContent = `${t("engines.hybridFailed")}：${e.message || e}`;
    } finally {
      b.disabled = false;
    }
  });

  function realPayload() {
    return {
      engine_dir: dir.value.trim(),
      model: modelSel.value,
      prompt: genOut.dataset.prompt || card.querySelector("#hyb-prompt").value,
      n: num("#hyb-n"),
      spec: num("#hyb-spec"),
      dev_records: num("#hyb-dev") || 24,
    };
  }

  genBtn.addEventListener("click", async () => {
    genBtn.disabled = true;
    if (chatMode) {
      genOut.textContent = t("engines.hybridChatRunning");
      try {
        const p = (await api.hybridChat({
          engine_dir: dir.value.trim(),
          model: modelSel.value,
          prompt: promptInput.value,
          n: Math.min(Math.max(num("#hyb-n") || 24, 1), 96),
          dev_layers: Math.min(Math.max(num("#hyb-devlayers") || 24, 1), 64),
          max_pos: Math.min(Math.max(num("#hyb-maxpos") || 2048, 256), 8192),
          lookup: Math.min(Math.max(num("#hyb-lookup") || 0, 0), 8),
          threads: 2,
          backend: "auto",
        })).body || {};
        if (!p.ok) { genOut.textContent = `${t("engines.hybridFailed")}：${p.error || "?"}`; return; }
        if (p.engine_kind === "qwen35") {
          // Qwen3.5（v1.4.0）：stats 字段与 Qwen2 不同，没有 residency/read_mb。
          const q = t("engines.hybridQ35Stats", {
            toks: Number(p.tok_per_s || 0).toFixed(2),
            prefill: Number(p.prefill_s || 0).toFixed(1),
            n: p.new_tokens ?? p.completion_tokens ?? 0,
            pt: p.prompt_tokens ?? 0,
            backend: p.backend || "auto",
          });
          genOut.textContent = `${p.text || ""}\n\n${q}${p.finish_reason ? ` · ${p.finish_reason}` : ""}\n${p.note || ""}`;
          return;
        }
        const res = p.residency || {};
        const line = t("engines.hybridChatStats", {
          toks: Number(p.tok_per_s || 0).toFixed(2),
          prefill: Number(p.prefill_s || 0).toFixed(1),
          n: p.completion_tokens ?? 0,
          pt: p.prompt_tokens ?? 0,
          mb: res.read_mb ?? 0,
          layers: p.dev_layers ?? 0,
        });
        const extra = p.finish_reason ? ` · ${p.finish_reason}` : "";
        genOut.textContent = `${p.text || ""}\n\n${line}${extra}`;
      } catch (e) {
        genOut.textContent = `${t("engines.hybridFailed")}：${e.message || e}`;
      } finally {
        genBtn.disabled = false;
      }
      return;
    }
    genOut.textContent = t("engines.hybridGenerating");
    try {
      const prompt = card.querySelector("#hyb-prompt").value;
      const p = (await api.hybridGenerate({ ...realPayload(), prompt })).body || {};
      if (!p.ok) { genOut.textContent = `${t("engines.hybridFailed")}：${p.error || "?"}`; return; }
      genOut.dataset.prompt = p.prompt || "";
      // Text first, numbers under it: the tokens are the point, tok/s is the receipt.
      const head = String(p.text || "").slice(0, 2000);
      const line = t("engines.hybridGenStats", {
        toks: Math.round(p.tok_per_s || 0), mode: p.mode || "-",
        acc: p.accept_rate ? (p.accept_rate * 100).toFixed(0) + "%" : "—",
        mb: ((p.residency && p.residency.ssd_bytes) || 0) / 1e6,
        preads: (p.residency && p.residency.preads) || 0,
      });
      genOut.textContent = `${head}\n\n${line}`;
    } catch (e) {
      genOut.textContent = `${t("engines.hybridFailed")}：${e.message || e}`;
    } finally {
      genBtn.disabled = false;
    }
  });

  benchBtn.addEventListener("click", async () => {
    benchBtn.disabled = true;
    genOut.textContent = t("engines.hybridBenchRunning");
    try {
      const p = (await api.hybridBench({
        engine_dir: dir.value.trim(), model: modelSel.value,
        prompt: card.querySelector("#hyb-prompt").value,
        n: Math.min(num("#hyb-n") || 64, 128),
        dev_records: num("#hyb-dev") || 24,
      })).body || {};
      if (!p.ok) { genOut.textContent = `${t("engines.hybridFailed")}：${p.error || "?"}`; return; }
      const lines = p.rows.map((r) =>
        `${r.label.padEnd(15)} ${Math.round(r.tok_per_s)} tok/s` +
        (r.accept_rate ? ` · ${t("engines.hybridHit")} ${(r.accept_rate * 100).toFixed(0)}%` : "") +
        ` · ${r.ssd_MB} MB`);
      const verdict = !p.best
        ? ""
        : p.pays_off
          ? t("engines.hybridBenchBest", { label: p.best, x: p.spec_gain })
          : t("engines.hybridBenchNoGain", { label: p.best, x: p.spec_gain });
      genOut.textContent = `${lines.join("\n")}\n${verdict}`;
    } catch (e) {
      genOut.textContent = `${t("engines.hybridFailed")}：${e.message || e}`;
    } finally {
      benchBtn.disabled = false;
    }
  });

  // Kevrai's external-runtime convention is a base URL WITHOUT /v1 (the
  // backend appends /v1/models itself), so accept both spellings and normalise.
  function serveBase() {
    return serveUrl.value.trim().replace(/\/v1\/?$/, "").replace(/\/$/, "");
  }

  async function probeServe() {
    const url = serveBase();
    try {
      const r = await api.vllmModels(url);
      const body = (r && r.body) || r || {};
      const models = Array.isArray(body.models) ? body.models : [];
      if (body.ok && models.length) {
        serveState.textContent = t("engines.hybridServeOk", { model: models[0] });
        serveState.className = "pill ok";
        serveOut.textContent = t("engines.hybridServeModels", { list: models.join(", ") });
        return { ok: true, models };
      }
      serveState.textContent = t("engines.hybridServeDown");
      serveState.className = "pill warn";
      serveOut.textContent = body.error || t("engines.hybridServeDown");
      return { ok: false, models: [] };
    } catch (e) {
      serveState.textContent = t("engines.hybridServeDown");
      serveState.className = "pill warn";
      serveOut.textContent = String((e && e.message) || e);
      return { ok: false, models: [] };
    }
  }

  card.querySelector("#hybrid-serve-probe").addEventListener("click", probeServe);
  card.querySelector("#hybrid-serve-use").addEventListener("click", async (ev) => {
    const b = ev.currentTarget;
    b.disabled = true;
    try {
      // Same contract as the Magnitude card: base_url without /v1, then the
      // first model the service reports becomes the external runtime model.
      const base = serveBase();
      const probe = await probeServe();
      const r = await api.vllmConfig({ base_url: base });
      const body = (r && r.body) || r || {};
      const first = probe.models[0] || (Array.isArray(body.models) && body.models[0]) || "";
      if (first) await api.vllmConfig({ base_url: base, model: first });
      toast(first ? t("engines.hybridServeUsed") : `${t("engines.hybridServeUsed")}（${t("engines.hybridServeDown")}）`, { kind: "ok" });
    } catch (e) {
      toast(`${t("engines.hybridServeUseFailed")}：${e.message || e}`, { kind: "err" });
    } finally {
      b.disabled = false;
    }
  });

  // ---- v1.5.0 多模态事件 ----
  function readAsBase64(file) {
    return new Promise((resolve, reject) => {
      const fr = new FileReader();
      fr.onload = () => resolve(String(fr.result || ""));
      fr.onerror = () => reject(new Error("读取文件失败"));
      fr.readAsDataURL(file);
    });
  }

  card.querySelector("#hyb-asr-run").addEventListener("click", async (ev) => {
    const b = ev.currentTarget;
    const file = card.querySelector("#hyb-asr-file").files[0];
    const asrOut = card.querySelector("#hyb-asr-out");
    if (!file) { asrOut.textContent = t("engines.hybridAsrNoFile"); return; }
    if (file.size > 25 * 1024 * 1024) { asrOut.textContent = t("engines.hybridAsrTooBig"); return; }
    b.disabled = true;
    asrOut.textContent = t("engines.hybridAsrRunning");
    try {
      const dataUrl = await readAsBase64(file);
      const p = (await api.hybridTranscribe({
        engine_dir: dir.value.trim(), audio: dataUrl, filename: file.name,
        lang: card.querySelector("#hyb-asr-lang").value || undefined,
      })).body || {};
      if (!p.ok) { asrOut.textContent = `${t("engines.hybridFailed")}：${p.error || "?"}`; return; }
      asrOut.textContent = `${p.text || ""}\n\n${t("engines.hybridAsrStats", {
        sec: Number(p.seconds || 0).toFixed(1), tok: p.tokens ?? "—", model: p.model || "",
      })}`;
    } catch (e) {
      asrOut.textContent = `${t("engines.hybridFailed")}：${e.message || e}`;
    } finally {
      b.disabled = false;
    }
  });

  card.querySelector("#hyb-tts-run").addEventListener("click", async (ev) => {
    const b = ev.currentTarget;
    const ttsOut = card.querySelector("#hyb-tts-out");
    const audio = card.querySelector("#hyb-tts-audio");
    const text = card.querySelector("#hyb-tts-text").value.trim();
    if (!text) { ttsOut.textContent = t("engines.hybridTtsEmpty"); return; }
    b.disabled = true;
    ttsOut.textContent = t("engines.hybridTtsRunning");
    try {
      const p = (await api.hybridTts({
        engine_dir: dir.value.trim(), text,
        lang: card.querySelector("#hyb-tts-lang").value,
        speed: Math.min(Math.max(num("#hyb-tts-speed") || 1, 0.5), 2),
      })).body || {};
      if (!p.ok) { ttsOut.textContent = `${t("engines.hybridFailed")}：${p.error || "?"}`; return; }
      audio.src = p.audio;
      audio.hidden = false;
      ttsOut.textContent = `${t("engines.hybridTtsStats", { kb: (Number(p.bytes || 0) / 1024).toFixed(1), lang: p.lang || "" })}\n${p.info || ""}`;
    } catch (e) {
      ttsOut.textContent = `${t("engines.hybridFailed")}：${e.message || e}`;
    } finally {
      b.disabled = false;
    }
  });

  card.querySelector("#hyb-img-run").addEventListener("click", async (ev) => {
    const b = ev.currentTarget;
    const imgOut = card.querySelector("#hyb-img-out");
    const imgInfo = card.querySelector("#hyb-img-info");
    const prompt = card.querySelector("#hyb-img-prompt").value.trim();
    if (!prompt) { imgInfo.textContent = t("engines.hybridImgEmpty"); return; }
    b.disabled = true;
    imgInfo.textContent = t("engines.hybridImgRunning");
    try {
      const t0 = Date.now();
      const p = (await api.hybridImage({
        engine_dir: dir.value.trim(), prompt,
        steps: Math.min(Math.max(num("#hyb-img-steps") || 2, 1), 4),
        seed: Math.max(num("#hyb-img-seed") || 0, 0),
        width: 512, height: 512,
      })).body || {};
      if (!p.ok) { imgInfo.textContent = `${t("engines.hybridFailed")}：${p.error || "?"}`; return; }
      imgOut.src = p.image;
      imgOut.hidden = false;
      imgInfo.textContent = `${t("engines.hybridImgStats", {
        w: p.width, h: p.height, steps: p.steps, seed: p.seed,
        sec: ((Date.now() - t0) / 1000).toFixed(0),
      })}\n${p.note || ""}`;
    } catch (e) {
      imgInfo.textContent = `${t("engines.hybridFailed")}：${e.message || e}`;
    } finally {
      b.disabled = false;
    }
  });

  card.querySelector("#hyb-moe-run").addEventListener("click", async (ev) => {
    const b = ev.currentTarget;
    const moeOut = card.querySelector("#hyb-moe-out");
    const prompt = card.querySelector("#hyb-moe-prompt").value.trim();
    if (!prompt) { moeOut.textContent = t("engines.hybridMoeEmpty"); return; }
    const kind = moeEngineSel.value;
    b.disabled = true;
    moeOut.textContent = t("engines.hybridMoeRunning");
    try {
      const p = (await api.hybridMoeChat({
        engine_dir: dir.value.trim(),
        engine_kind: kind,
        prompt,
        n: Math.min(Math.max(num("#hyb-moe-n") || 8, 1), 96),
        threads: Math.min(Math.max(num("#hyb-moe-threads") || 2, 1), 64),
        max_pos: Math.min(Math.max(num("#hyb-moe-pos") || 2048, 256), 32768),
        act8: kind === "qwen4moe" && card.querySelector("#hyb-moe-act8").checked,
        mtp: kind === "qwen4moe"
          ? Math.min(Math.max(num("#hyb-moe-mtp") || 0, 0), 8)
          : 0,
        backend: "auto",
        packed: "auto",
        prefetch: true,
      })).body || {};
      if (!p.ok) { moeOut.textContent = `${t("engines.hybridFailed")}：${p.error || "?"}`; return; }
      const st = p.stats || {};
      const line = t("engines.hybridMoeStats", {
        toks: st.tok_per_s == null ? "—" : Number(st.tok_per_s).toFixed(2),
        prefill: Number(st.prefill_s || 0).toFixed(1),
        n: st.new_tokens ?? 0,
        sec: Number(p.elapsed_s || 0).toFixed(0),
        backend: st.backend || "auto",
      });
      moeOut.textContent = `${p.text || ""}\n\n${line}\n${p.note || ""}`;
    } catch (e) {
      moeOut.textContent = `${t("engines.hybridFailed")}：${e.message || e}`;
    } finally {
      b.disabled = false;
    }
  });

  api.hybridStatus().then((r) => paint((r && r.body) || r)).catch(paintError);
}

function engineRow(e) {
  const card = document.createElement("div");
  card.className = "engine-card";
  card.dataset.engineId = e.id;
  const sizeLabel = e.size_mb
    ? (Number(e.size_mb) >= 1024 ? `${(Number(e.size_mb) / 1024).toFixed(1)} GB` : `${Math.round(Number(e.size_mb))} MB`)
    : "";
  const av = e.availability || null;
  const availPill = !av ? "" : av.status === "native"
    ? `<span class="pill ok" title="${escapeHtml(av.label || av.route || "")}">${t("engines.engineAvailNative")}</span>`
    : av.status === "external"
      ? (av.local_url
        ? `<span class="pill ok" title="${escapeHtml(av.local_url)}">${t("engines.engineAvailLocal", { service: escapeHtml(av.service || "") })}</span>`
        : `<span class="pill warn" title="${escapeHtml(av.reason || "")}">${t("engines.engineAvailExternal", { service: escapeHtml(av.service || "") })}</span>`)
      : `<span class="pill warn" title="${escapeHtml(av.reason || "")}">${t("engines.engineAvailUnsupported")}</span>`;
  const meta = [
    e.category ? `<span class="pill">${escapeHtml(e.category)}</span>` : "",
    availPill,
    sizeLabel ? `<span class="pill">${escapeHtml(sizeLabel)}</span>` : "",
    e.license ? `<span class="pill">${escapeHtml(e.license)}</span>` : "",
    e.installed && e.update_available
      ? `<span class="pill warn">${t("engines.hasNewVersion", { v: escapeHtml(e.latest_tag || "") })}</span>`
      : "",
  ].join("");
  card.innerHTML = `
    <div class="engine-card-head">
      <div class="engine-title-wrap">
        <div class="card-title">${escapeHtml(e.name || e.id)}</div>
        ${e.github ? `<div class="engine-repo">github.com/${escapeHtml(e.github)}</div>` : ""}
      </div>
      <span class="pill ${e.installed ? "ok" : ""}">${e.installed ? t("market.installed") : t("market.notInstalled")}</span>
    </div>
    <p class="engine-desc">${escapeHtml(e.description || "")}</p>
    ${meta ? `<div class="engine-meta">${meta}</div>` : ""}
    ${av && av.status === "external" && av.local_url
      ? `<p class="mut tiny engine-avail-hint">${escapeHtml(t("engines.engineAvailLocalHint", {
          service: av.service || "", url: av.local_url,
        }))}</p>`
      : av && av.status !== "native" && av.reason
        ? `<p class="mut tiny engine-avail-hint">${escapeHtml(av.reason)}</p>`
        : ""}
    <div class="engine-progress" hidden>
      <div class="ep-bar"><div class="ep-bar-fill"></div></div>
      <div class="ep-label muted"></div>
      <div class="ep-host muted"></div>
    </div>
    <div class="engine-foot">
      <span class="engine-version">${e.installed && e.version ? escapeHtml(e.version) : ""}</span>
      <div class="engine-actions">
        ${av && av.status === "external"
          ? `<button class="primary small" data-action="connect" data-id="${escapeHtml(e.id)}">${t("engines.externalConnect")}</button>`
          : ""}
        <button class="${av && av.status === "external" ? "secondary" : "primary"} small" data-action="install" data-id="${escapeHtml(e.id)}">
          ${av && av.status === "external"
            ? t("engines.installExternal")
            : (e.installed ? t("market.reinstall") : t("market.install"))}
        </button>
        ${e.installed && e.update_available
          ? `<button class="secondary small" data-action="update" data-id="${escapeHtml(e.id)}">${t("engines.update")}</button>`
          : ""}
        ${e.installed
          ? `<button class="danger small" data-action="uninstall" data-id="${escapeHtml(e.id)}">${t("market.uninstall")}</button>`
          : ""}
      </div>
    </div>
  `;
  return card;
}
