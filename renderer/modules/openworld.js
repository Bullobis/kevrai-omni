// renderer/modules/openworld.js — Open World Lab UI (v4.19.0)
"use strict";

import { api } from "./api.js";
import { toast } from "./toast.js";
import { t } from "./i18n.js";
import { escapeHtml } from "./net.js";
import { parseBinaryPly } from "./openworld-ply.js";
import {
  TURTLE_PUZZLES, VERDICT_LABEL, buildAvatarPoints, characterSummary,
  chooseSnakeAction, createSnakeGame, parseCharacterSpec, parseScriptLines,
  ruleTurtleAnswer, scriptToText, stepPlayer, stepSnake,
} from "./openworld-logic.js";

const $ = (s, root = document) => root.querySelector(s);
const $$ = (s, root = document) => Array.from(root.querySelectorAll(s));

let statusCache = null;
let statusPromise = null;

async function getStatus(force = false) {
  if (force) { statusCache = null; statusPromise = null; }
  if (statusCache) return statusCache;
  if (!statusPromise) {
    statusPromise = api.openworldStatus().then((s) => {
      statusCache = s;
      return s;
    }).catch((e) => {
      statusPromise = null;
      throw e;
    });
  }
  return statusPromise;
}

function errText(e) {
  return String((e && e.message) || e || "unknown error");
}

function setBusy(btn, busy, label) {
  if (!btn) return;
  if (busy) {
    btn.dataset.oldLabel = btn.textContent;
    btn.disabled = true;
    btn.textContent = label || t("openworld.working") || "处理中…";
  } else {
    btn.disabled = false;
    if (btn.dataset.oldLabel) btn.textContent = btn.dataset.oldLabel;
  }
}

function loadImage(src) {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = () => reject(new Error("image decode failed"));
    img.src = src;
  });
}

function blobUrl(bytes, type) {
  return URL.createObjectURL(new Blob([bytes], { type: type || "application/octet-stream" }));
}

export { parseBinaryPly };

// ---------------------------------------------------------------------------
// World Lab
// ---------------------------------------------------------------------------

let worldInited = false;
let worldViewer = null;
let selectedImages = [];
let lastSceneId = "";

export async function initOpenWorld() {
  if (worldInited) return;
  worldInited = true;
  wireSubtabs("#pane-openworld", "ow-tab", "ow-view");
  await ensureWorldStage();
  moveWorldCanvas("world");
  setSourceState("world");
  if (worldViewer?.webgl) $("#ow-world-empty").hidden = true;
  $("#ow-world-reset")?.addEventListener("click", () => worldViewer?.reset());
  $("#ow-world-spin")?.addEventListener("click", (e) => {
    const on = e.currentTarget.classList.toggle("active");
    worldViewer?.setAutoRotate(on);
  });
  $("#ow-avatar-apply")?.addEventListener("click", applyAvatarFromText);
  $("#ow-enter-play")?.addEventListener("click", enterPlay);
  $("#ow-exit-play")?.addEventListener("click", exitPlay);
  $$("#pane-openworld [data-ow-src]").forEach((btn) => {
    btn.addEventListener("click", () => switchWorldSource(btn.dataset.owSrc));
  });
  window.addEventListener("ow-tab-change", (ev) => {
    if (ev.detail?.root === "#pane-openworld") onWorldTab(ev.detail.target);
  });
  wireRigTab();
  $("#ow-pick-image")?.addEventListener("click", async () => {
    try {
      const paths = await api.pickImages();
      if (!paths || !paths.length) return;
      if (paths.length > 6) {
        toast(t("openworld.tooMany"), { kind: "err" });
        return;
      }
      selectedImages = paths;
      lastSceneId = "";
      $("#ow-download-ply").hidden = true;
      $("#ow-scene-note").hidden = true;
      const names = paths.map((p) => p.split(/[\\/]/).pop());
      $("#ow-image-path").textContent = paths.length === 1
        ? paths[0]
        : `${paths.length} × ${names.join(" · ")}`;
      $("#ow-world-empty").hidden = true;
    } catch (e) { toast(errText(e), { kind: "err" }); }
  });
  $("#ow-run-depth")?.addEventListener("click", buildWorld);
  $("#ow-download-depth")?.addEventListener("click", downloadDepthModel);
  $("#ow-download-ply")?.addEventListener("click", downloadPly);
  await initStreet();
  await refreshStatus();
}

function moveWorldCanvas(hostName) {
  const canvas = $("#ow-stage-canvas");
  const host = $(`#ow-host-${hostName}`);
  if (!canvas || !host) return;
  if (canvas.parentElement !== host) host.appendChild(canvas);
  worldViewer?.resize();
  worldViewer?.render();
}

const SOURCE_LABEL = {
  world: "openworld.srcWorld",
  cloud: "openworld.srcCloud",
  scene: "openworld.srcScene",
  pano: "openworld.srcPano",
};

function setSourceState(mode) {
  const el = $("#ow-src-state");
  if (el) el.textContent = SOURCE_LABEL[mode] ? t(SOURCE_LABEL[mode]) : mode;
  $$("#pane-openworld [data-ow-src]").forEach((b) => {
    b.classList.toggle("active", b.dataset.owSrc === mode);
  });
}

function onWorldTab(target) {
  moveWorldCanvas(target);
  if (!worldViewer) return;
  if (target === "street") {
    worldViewer.setPresentation("pano");
    setSourceState("pano");
  } else if (target === "rig") {
    worldViewer.setPresentation(worldViewer.sceneGroup ? "scene" : "world");
    setSourceState(worldViewer.sceneGroup ? "scene" : "world");
  } else {
    worldViewer.setPresentation(worldViewer.cloud ? "cloud" : "world");
    setSourceState(worldViewer.cloud ? "cloud" : "world");
  }
  worldViewer.resize();
}

async function switchWorldSource(mode) {
  const stage = await ensureWorldStage();
  if (!stage) return;
  if (mode === "cloud") {
    if (!stage.cloud) { toast(t("openworld.needPhotos"), { kind: "warn" }); return; }
    const subtab = $(`#pane-openworld [data-ow-tab="world"]`);
    subtab?.click();
    stage.setPresentation("cloud");
  } else if (mode === "scene") {
    const subtab = $(`#pane-openworld [data-ow-tab="rig"]`);
    subtab?.click();
    if (!stage.sceneGroup) await loadRigScene("sample");
    else stage.setPresentation("scene");
  } else if (mode === "pano") {
    const subtab = $(`#pane-openworld [data-ow-tab="street"]`);
    subtab?.click();
    stage.setPresentation("pano");
  } else {
    const subtab = $(`#pane-openworld [data-ow-tab="rig"]`);
    subtab?.click();
    stage.setPresentation("world");
  }
  setSourceState(mode);
}

async function refreshStatus() {
  try {
    const s = await getStatus(true);
    renderDepthState(s.depth);
    renderModels(s.world_models || []);
    renderStreetStatus(s.street);
    renderSoundStatus(s);
    renderPlayStatus(s);
  } catch (e) {
    $("#ow-depth-state").textContent = errText(e);
    $("#ow-depth-state").className = "ow-depth-state warn";
  }
}

function wireSubtabs(rootSel, dataKey, viewKey) {
  const root = $(rootSel);
  if (!root) return;
  if (root.dataset.subtabsWired === "1") return;
  root.dataset.subtabsWired = "1";
  $$(`[data-${dataKey}]`, root).forEach((btn) => {
    btn.addEventListener("click", () => {
      $$(`[data-${dataKey}]`, root).forEach((b) => b.classList.toggle("active", b === btn));
      const target = btn.dataset[dataKey.replace(/-([a-z])/g, (_, c) => c.toUpperCase())];
      $$(`[data-${viewKey}]`, root).forEach((v) => {
        v.hidden = v.dataset[viewKey.replace(/-([a-z])/g, (_, c) => c.toUpperCase())] !== target;
      });
      if (rootSel === "#pane-openworld" && target !== "world") exitPlay();
      if (rootSel === "#pane-openworld" && target !== "rig") exitRigPlay();
      if (rootSel === "#pane-openworld") {
        window.dispatchEvent(new CustomEvent("ow-tab-change", {
          detail: { root: rootSel, target },
        }));
      }
      if (rootSel === "#pane-openworld" && target === "rig") {
        ensureRigStage().then(() => {
          rigStage?.resize();
          updateWorldInfo();
          if (rigStage && !rigStage.model) loadRigModel("sample");
        });
      }
    });
  });
}

// ---------------------------------------------------------------------------
// 骨骼角色子页（GLB / FBX + AnimationMixer + 第三人称 WASD）
// ---------------------------------------------------------------------------
let rigStage = null;
let rigMod = null;

function toArrayBuffer(bytes) {
  if (bytes instanceof ArrayBuffer) return bytes;
  const u8 = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
  return u8.buffer.slice(u8.byteOffset, u8.byteOffset + u8.byteLength);
}

async function ensureRigStage() {
  return ensureWorldStage();
}

// 整页唯一的 3D 世界运行时：程序化地形、外部 Mesh、点云和街景全景
// 都挂在同一个 WorldStage / WebGLRenderer / canvas 上，子页只切换可见性。
async function ensureWorldStage() {
  if (rigStage) return rigStage;
  const canvas = $("#ow-stage-canvas");
  if (!canvas) return null;
  rigMod = rigMod || await import("./openworld-world3d.js");
  rigStage = new rigMod.WorldStage(canvas);
  worldViewer = rigStage;
  if (!rigStage.webgl) {
    toast(t("openworld.noWebgl") || "当前环境不支持 WebGL", { kind: "err" });
  }
  try {
    if (localStorage.getItem("kevrai:openworld-debug") === "1") {
      window.__rigStage = rigStage;
      window.__owViewer = rigStage;
    }
  } catch (_) { /* private mode */ }
  updateWorldInfo();
  return rigStage;
}

function updateWorldInfo() {
  const el = $("#ow-rig-world");
  if (!el || !rigStage) return;
  const s = typeof rigStage.worldStats === "function" ? rigStage.worldStats() : null;
  if (!s) { el.textContent = "—"; return; }
  if (s.scene) {
    el.textContent = t("openworld.rigWorldScene", { kind: s.scene });
    return;
  }
  el.textContent = t("openworld.rigWorldInfo", {
    seed: s.seed, trees: s.trees, rocks: s.rocks, cloud: s.cloud,
  });
}

function setRigPlayUI(on) {
  const enter = $("#ow-rig-enter");
  const exit = $("#ow-rig-exit");
  if (enter) enter.hidden = on;
  if (exit) exit.hidden = !on;
}

async function loadRigModel(kind, source) {
  const info = $("#ow-rig-info");
  const meta = $("#ow-rig-meta");
  const pathEl = $("#ow-rig-path");
  const stage = await ensureRigStage();
  if (!stage) return;
  if (!stage.webgl) {
    if (info) info.textContent = t("openworld.noWebgl") || "当前环境不支持 WebGL";
    return;
  }
  try {
    const bytes = kind === "sample" ? await api.rigSample() : await api.rigReadModel(source);
    const buf = toArrayBuffer(bytes);
    const useGlb = kind === "sample" || /\.glb$/i.test(source || "");
    const stats = useGlb ? await stage.loadGlb(buf) : await stage.loadFbx(buf);
    if (pathEl) pathEl.textContent = kind === "sample" ? t("openworld.rigSamplePath") : source;
    if (info) {
      info.textContent = t("openworld.rigLoaded", {
        bones: stats.bones, verts: stats.vertices,
        clips: stats.clips.length ? stats.clips.join(" / ") : "—",
      });
    }
    if (meta) {
      meta.textContent = `${stats.bones} ${t("openworld.rigBones")} · ${stats.clips.length} ${t("openworld.rigClips")}`;
    }
    $("#ow-rig-empty").hidden = true;
    if (stats.skinned === 0 && info) info.textContent += ` · ${t("openworld.rigNoSkin")}`;
    updateWorldInfo();
  } catch (e) {
    if (info) info.textContent = errText(e);
    toast(errText(e), { kind: "err" });
  }
}

function applyRigLook() {
  const input = $("#ow-rig-prompt");
  const state = $("#ow-rig-look-state");
  if (!rigStage) {
    if (state) state.textContent = t("openworld.rigLoadFirst") || "先载入角色";
    return;
  }
  const spec = rigStage.applyPrompt(input ? input.value : "");
  if (state) state.textContent = characterSummary(spec);
}

function enterRigPlay() {
  if (!rigStage) {
    toast(t("openworld.rigLoadFirst") || "先载入角色", { kind: "err" });
    return;
  }
  if (!rigStage.enterPlay()) {
    toast(t("openworld.noWebgl") || "当前环境不支持 WebGL", { kind: "err" });
    return;
  }
  setRigPlayUI(true);
  $("#ow-stage-canvas")?.focus();
  toast(t("openworld.rigStarted") || "开始游玩：WASD 移动", { kind: "ok" });
}

function exitRigPlay() {
  rigStage?.exitPlay();
  setRigPlayUI(false);
}

async function loadRigScene(kind, source) {
  const info = $("#ow-rig-scene-info");
  const stage = await ensureRigStage();
  if (!stage) return;
  if (!stage.webgl) {
    if (info) info.textContent = t("openworld.noWebgl") || "当前环境不支持 WebGL";
    return;
  }
  try {
    const bytes = kind === "sample" ? await api.rigSampleScene() : await api.rigReadScene(source);
    const buf = toArrayBuffer(bytes);
    const stats = /\.obj$/i.test(source || "")
      ? await stage.loadSceneObj(new TextDecoder().decode(buf))
      : await stage.loadSceneGlb(buf);
    const pathEl = $("#ow-rig-path");
    if (pathEl) pathEl.textContent = kind === "sample" ? t("openworld.rigSceneSamplePath") : source;
    if (info) {
      info.textContent = t("openworld.rigSceneLoaded", {
        kind: stats.kind, meshes: stats.meshes, verts: stats.vertices,
      });
    }
    updateWorldInfo();
    toast(t("openworld.rigSceneLoaded", { kind: stats.kind, meshes: stats.meshes, verts: stats.vertices }), { kind: "ok" });
  } catch (e) {
    if (info) info.textContent = errText(e);
    toast(errText(e), { kind: "err" });
  }
}

function renderRunResult(res) {
  const box = $("#ow-rig-run-result");
  if (!box) return;
  box.hidden = false;
  const head = res.ok
    ? `<p class="ow-note ok">${escapeHtml(t("openworld.rigRunOk", { elapsed: res.elapsed_s }))}</p>`
    : `<p class="ow-note warn">${escapeHtml(t("openworld.rigRunFail", { reason: res.reason || "error" }))}</p>`;
  const cmd = res.command ? `<p class="ow-path"><code>${escapeHtml(res.command)}</code></p>` : "";
  const outputs = (res.outputs || []).length
    ? `<ul class="ow-run-outputs">${res.outputs.slice(0, 12).map((o) => `<li><code>${escapeHtml(o)}</code></li>`).join("")}</ul>`
    : "";
  const err = res.stderr_tail
    ? `<pre class="ow-run-stderr">${escapeHtml(res.stderr_tail)}</pre>`
    : "";
  box.innerHTML = head + cmd + outputs + err;
}

async function runPipelineStage(stageId, btn) {
  const input = $("#ow-rig-run-input");
  const prompt = $("#ow-rig-run-prompt");
  const payload = {
    stage_id: stageId,
    input_path: input ? input.value.trim() : "",
    prompt: prompt ? prompt.value.trim() : "",
  };
  if (stageId === "hy_motion" && !payload.prompt) {
    toast(t("openworld.rigRunNoPrompt"), { kind: "warn" });
    return;
  }
  if (stageId !== "hy_motion" && !payload.input_path) {
    toast(t("openworld.rigRunNoInput"), { kind: "warn" });
    return;
  }
  if (btn) { btn.disabled = true; btn.textContent = t("openworld.rigRunning"); }
  try {
    const res = await api.openworldPipelineRun(payload);
    renderRunResult(res || {});
  } catch (e) {
    renderRunResult({ ok: false, reason: errText(e), stderr_tail: "" });
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = t("openworld.rigRun"); }
  }
}

function wireRigTab() {
  $("#ow-rig-sample")?.addEventListener("click", () => loadRigModel("sample"));
  $("#ow-rig-cloud")?.addEventListener("click", async () => {
    try {
      const p = await api.pickCloud();
      if (!p) return;
      const bytes = await api.rigReadCloud(p);
      const stage = await ensureRigStage();
      const info = stage.loadCloud(bytes);
      const pathEl = $("#ow-rig-path");
      if (pathEl) pathEl.textContent = p;
      updateWorldInfo();
      toast(t("openworld.rigCloudLoaded", { points: info.points.toLocaleString() }), { kind: "ok" });
    } catch (e) {
      toast(errText(e), { kind: "err" });
    }
  });
  $("#ow-rig-reroll")?.addEventListener("click", async () => {
    const stage = await ensureRigStage();
    if (!stage) return;
    const s = stage.reroll();
    updateWorldInfo();
    toast(t("openworld.rigRerolled", { seed: s.seed }), { kind: "ok" });
  });
  $("#ow-rig-scene-sample")?.addEventListener("click", () => loadRigScene("sample"));
  $("#ow-rig-scene-pick")?.addEventListener("click", async () => {
    try {
      const p = await api.pickScene();
      if (!p) return;
      await loadRigScene("file", p);
    } catch (e) {
      toast(errText(e), { kind: "err" });
    }
  });
  $("#ow-rig-pipeline-status")?.addEventListener("click", (ev) => {
    const btn = ev.target.closest?.(".ow-rig-run");
    if (!btn || btn.disabled) return;
    runPipelineStage(btn.dataset.stage, btn);
  });
  $("#ow-rig-pick")?.addEventListener("click", async () => {
    try {
      const p = await api.pickModel();
      if (!p) return;
      await loadRigModel("file", p);
    } catch (e) {
      toast(errText(e), { kind: "err" });
    }
  });
  $("#ow-rig-apply")?.addEventListener("click", applyRigLook);
  $("#ow-rig-enter")?.addEventListener("click", enterRigPlay);
  $("#ow-rig-exit")?.addEventListener("click", exitRigPlay);
  $("#ow-rig-reset")?.addEventListener("click", () => rigStage?.reset());
  loadPipelineStatus();
}

async function loadPipelineStatus() {
  const box = $("#ow-rig-pipeline-status");
  if (!box) return;
  try {
    const p = await api.openworldPipelineStatus();
    const gpu = p.gpu || {};
    const head = gpu.available
      ? `${gpu.name || "NVIDIA"} · ${Math.round((gpu.memory_mb || 0) / 1024)}GB`
      : (t("openworld.rigNoGpu") || "未检测到 NVIDIA 显卡");
    const rows = (p.stages || []).map((s) => {
      const state = s.ready
        ? (t("openworld.rigStageReady") || "可用")
        : s.installed
          ? (t("openworld.rigStagePartial") || "已装代码，缺权重或显存")
          : (t("openworld.rigStageMissing") || "未安装");
      const cls = s.ready ? "ok" : s.installed ? "warn" : "";
      const need = `${s.min_vram_gb}GB+`;
      const title = s.ready
        ? `${s.name} · ${state}`
        : `${s.name} · ${state} · ${need}`;
      const hint = s.ready ? "" : `<code>${escapeHtml(s.install_hint)}</code>`;
      const runTitle = s.ready ? t("openworld.rigRun") : t("openworld.rigRunNotReady");
      const runBtn = `<button class="secondary ow-rig-run" type="button" data-stage="${escapeHtml(s.id)}" ${s.ready ? "" : "disabled"} title="${escapeHtml(runTitle)}">${escapeHtml(t("openworld.rigRun"))}</button>`;
      return `<div class="ow-rig-status-row">
        <span class="ow-rig-dot ${cls}"></span>
        <span class="ow-rig-status-name" title="${escapeHtml(title)}">${escapeHtml(s.name)}</span>
        <span class="ow-rig-status-state ${cls}">${escapeHtml(state)}</span>
        ${runBtn}
        ${hint}
      </div>`;
    }).join("");
    box.innerHTML = `<p class="ow-note">GPU：${escapeHtml(head)} · ${p.ready_count}/${p.total}</p>${rows}`;
  } catch (e) {
    box.innerHTML = `<p class="ow-note warn">${escapeHtml(errText(e))}</p>`;
  }
}

function setPlayUI(on) {
  const enter = $("#ow-enter-play");
  const exit = $("#ow-exit-play");
  const orbit = $("#ow-orbit-hint");
  const play = $("#ow-play-hint");
  if (enter) enter.hidden = on;
  if (exit) exit.hidden = !on;
  if (orbit) orbit.hidden = on;
  if (play) play.hidden = !on;
  const spin = $("#ow-world-spin");
  if (spin) { spin.disabled = on; if (on) spin.classList.remove("active"); }
}

function applyAvatarFromText() {
  const input = $("#ow-avatar-prompt");
  const state = $("#ow-avatar-state");
  const spec = parseCharacterSpec(input ? input.value : "");
  const points = buildAvatarPoints(spec);
  if (state) {
    state.textContent = t("openworld.avatarReady", {
      summary: characterSummary(spec), count: points.count,
    }) || `${characterSummary(spec)} · ${points.count} 点`;
  }
  if (!worldViewer) return;
  if (!worldViewer.webgl) {
    if (state) state.textContent = t("openworld.avatarNoWebgl") || "角色已生成，但当前环境没有 WebGL，无法显示。";
    return;
  }
  worldViewer.setPointAvatar(points.positions, points.colors);
  $("#ow-world-empty").hidden = true;
}

function enterPlay() {
  if (!worldViewer) return;
  if (!worldViewer.webgl) {
    toast(t("openworld.noWebgl") || "当前环境不支持 WebGL", { kind: "err" });
    return;
  }
  const ok = worldViewer.enterPlay();
  if (!ok) return;
  setPlayUI(true);
  $("#ow-world-empty").hidden = true;
  $("#ow-stage-canvas")?.focus();
  toast(t("openworld.playStarted") || "已进入世界：WASD 移动", { kind: "ok" });
}

function exitPlay() {
  worldViewer?.exitPlay();
  setPlayUI(false);
}

function renderDepthState(d) {
  const box = $("#ow-depth-state");
  const btn = $("#ow-download-depth");
  if (!box) return;
  if (d && d.ready) {
    box.className = "ow-depth-state ok";
    box.textContent = t("openworld.depthReady", { size: Math.round((d.size_bytes || 0) / 1048576) });
    if (btn) btn.hidden = true;
  } else {
    box.className = "ow-depth-state warn";
    box.textContent = t("openworld.depthMissing");
    if (btn) btn.hidden = false;
  }
}

function renderModels(models) {
  const root = $("#ow-world-models");
  if (!root) return;
  if (!models.length) { root.innerHTML = `<p class="muted">${escapeHtml(t("openworld.emptyModels"))}</p>`; return; }
  root.innerHTML = models.map((m) => {
    const badges = [
      `<span class="ow-badge ${m.commercial === "true" ? "ok" : "warn"}">${escapeHtml(m.license)}</span>`,
      `<span class="ow-badge">${escapeHtml(m.vram)}</span>`,
      m.installed ? `<span class="ow-badge ok">${escapeHtml(t("openworld.installed"))}</span>` : "",
    ].filter(Boolean).join("");
    return `<article class="ow-model-card">
      <h4>${escapeHtml(m.name)} <span class="ow-meta">${escapeHtml(m.vendor)}</span></h4>
      <div class="ow-badges">${badges}</div>
      <p><b>${escapeHtml(t("openworld.input"))}:</b> ${escapeHtml(m.input)}</p>
      <p><b>${escapeHtml(t("openworld.output"))}:</b> ${escapeHtml(m.output)}</p>
      <p>${escapeHtml(m.note)}</p>
      <a href="${escapeHtml(m.repo)}" target="_blank" rel="noreferrer">${escapeHtml(t("openworld.openRepo"))} ↗</a>
    </article>`;
  }).join("");
}

async function downloadDepthModel() {
  const btn = $("#ow-download-depth");
  setBusy(btn, true, t("openworld.downloading"));
  try {
    const d = await api.openworldDepthModel();
    renderDepthState(d);
    toast(t("openworld.downloadDone"), { kind: "ok" });
  } catch (e) {
    toast(errText(e), { kind: "err" });
  } finally { setBusy(btn, false); }
}

/** 单图 2.5D：把照片 + 深度图展开成 Three.js 点云数组，交给统一世界舞台。 */
async function depthImagesToPoints(sourceUrl, depthUrl) {
  const [src, dep] = await Promise.all([loadImage(sourceUrl), loadImage(depthUrl)]);
  const n = 322;
  const sc = document.createElement("canvas");
  sc.width = n; sc.height = n;
  const sctx = sc.getContext("2d", { willReadFrequently: true });
  sctx.drawImage(src, 0, 0, n, n);
  const rgb = sctx.getImageData(0, 0, n, n).data;
  const dc = document.createElement("canvas");
  dc.width = n; dc.height = n;
  const dctx = dc.getContext("2d", { willReadFrequently: true });
  dctx.drawImage(dep, 0, 0, n, n);
  const depData = dctx.getImageData(0, 0, n, n).data;
  const total = n * n;
  const positions = new Float32Array(total * 3);
  const colors = new Float32Array(total * 3);
  let k = 0;
  for (let y = 0; y < n; y++) {
    for (let x = 0; x < n; x++) {
      const i = (y * n + x) * 4;
      const d = depData[i] / 255;
      positions[k * 3] = (x / (n - 1) - 0.5) * 1.9;
      positions[k * 3 + 1] = (0.5 - y / (n - 1)) * 1.9;
      positions[k * 3 + 2] = 1.35 - d * 1.15;
      const shade = 0.58 + 0.42 * (1 - d);
      colors[k * 3] = (rgb[i] / 255) * shade;
      colors[k * 3 + 1] = (rgb[i + 1] / 255) * shade;
      colors[k * 3 + 2] = (rgb[i + 2] / 255) * shade;
      k += 1;
    }
  }
  return { positions, colors };
}

async function buildWorld() {
  const btn = $("#ow-run-depth");
  if (!selectedImages.length) {
    toast(t("openworld.needPhotos"));
    return;
  }
  const multi = selectedImages.length > 1;
  setBusy(btn, true, multi ? t("openworld.fusing") : t("openworld.building"));
  $("#ow-world-meta").textContent = multi ? t("openworld.fusing") : t("openworld.building");
  $("#ow-scene-note").hidden = true;
  try {
    if (multi) {
      const r = await api.openworldReconstruct({
        image_paths: selectedImages, max_points: 180_000, max_side: 640,
      });
      lastSceneId = r.id || "";
      const bytes = await api.openworldSceneFile(r.id);
      const stats = await worldViewer.loadCloud(bytes);
      const img = $("#ow-source-preview");
      if (r.source_data_url) { img.src = r.source_data_url; img.hidden = false; }
      $("#ow-depth-preview").hidden = true;
      $("#ow-world-empty").hidden = true;
      $("#ow-world-meta").textContent = t("openworld.viewsMeta", {
        views: r.view_count, points: stats.points.toLocaleString(), ms: r.elapsed_ms,
      });
      const note = $("#ow-scene-note");
      note.hidden = false;
      note.textContent = r.warning
        ? t("openworld.fusionWarning", { msg: r.warning })
        : t("openworld.plyReady", {
          views: r.view_count, points: r.points.toLocaleString(),
          mb: Math.max(0.1, (r.size_bytes || 0) / 1048576).toFixed(1),
        });
      $("#ow-download-ply").hidden = !lastSceneId;
      setSourceState("cloud");
    } else {
      const r = await api.openworldDepth({ image_path: selectedImages[0], max_side: 1024 });
      const img = $("#ow-source-preview");
      img.src = r.source_data_url;
      img.hidden = false;
      const dp = $("#ow-depth-preview");
      const dctx = dp.getContext("2d");
      const dimg = await loadImage(r.depth_data_url);
      dctx.drawImage(dimg, 0, 0, dp.width, dp.height);
      dp.hidden = false;
      $("#ow-world-empty").hidden = true;
      $("#ow-download-ply").hidden = true;
      const { positions, colors } = await depthImagesToPoints(r.source_data_url, r.depth_data_url);
      const stats = worldViewer.loadPoints(positions, colors);
      $("#ow-world-meta").textContent = t("openworld.worldMeta", {
        points: stats.points.toLocaleString(), ms: r.elapsed_ms,
      });
      setSourceState("cloud");
      toast(t("openworld.buildDone"), { kind: "ok" });
    }
  } catch (e) {
    $("#ow-world-meta").textContent = "—";
    toast(errText(e), { kind: "err" });
  } finally { setBusy(btn, false); }
}

async function downloadPly() {
  if (!lastSceneId) return;
  try {
    const bytes = await api.openworldSceneFile(lastSceneId);
    const url = blobUrl(bytes, "application/octet-stream");
    const a = document.createElement("a");
    a.href = url;
    a.download = `kevrai-${lastSceneId}.ply`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 8000);
  } catch (e) { toast(errText(e), { kind: "err" }); }
}

// ---------------------------------------------------------------------------
// Street Atlas
// ---------------------------------------------------------------------------

let streetInited = false;
let streetViewer = null;
let streetCurrent = -1;
let streetItems = [];
let streetObjectUrls = [];

export async function initStreet() {
  if (streetInited) return;
  streetInited = true;
  wireSubtabs("#pane-openworld", "ow-tab", "ow-view");
  streetViewer = await ensureWorldStage();
  $("#ow-street-search")?.addEventListener("click", searchStreet);
  $("#ow-street-locate")?.addEventListener("click", locateMe);
  $("#ow-street-download")?.addEventListener("click", downloadStreet);
  // OpenWorld init may not have run yet (user opened street via deep link).
  if (!worldInited) initOpenWorld();
}

function renderStreetStatus(s) {
  const el = $("#ow-street-status");
  if (!el || !s) return;
  el.textContent = t("openworld.streetReady", { license: s.license });
}

async function locateMe() {
  if (!navigator.geolocation) { toast(t("openworld.noGeo")); return; }
  navigator.geolocation.getCurrentPosition((pos) => {
    $("#ow-street-lat").value = pos.coords.latitude.toFixed(5);
    $("#ow-street-lon").value = pos.coords.longitude.toFixed(5);
    searchStreet();
  }, (e) => toast(errText(e), { kind: "err" }), { timeout: 8000 });
}

async function searchStreet() {
  const btn = $("#ow-street-search");
  const latRaw = $("#ow-street-lat").value.trim();
  const lonRaw = $("#ow-street-lon").value.trim();
  if (!latRaw || !lonRaw) {
    toast(t("openworld.needCoords"), { kind: "err" });
    return;
  }
  const lat = Number(latRaw);
  const lon = Number(lonRaw);
  if (!Number.isFinite(lat) || !Number.isFinite(lon)) {
    toast(t("openworld.needCoords"), { kind: "err" });
    return;
  }
  const radius = Number($("#ow-street-radius").value) || 350;
  setBusy(btn, true, t("openworld.searching"));
  $("#ow-street-status").textContent = t("openworld.searching");
  try {
    const r = await api.openworldStreetSearch({ lat, lon, radius, limit: 12 });
    streetItems = r.features || [];
    streetCurrent = -1;
    $("#ow-street-download").hidden = true;
    renderStreetGrid();
    $("#ow-street-status").textContent = streetItems.length
      ? t("openworld.streetCount", { count: streetItems.length, license: r.license })
      : t("openworld.streetNone");
    if (!streetItems.length) {
      $("#ow-street-empty").hidden = false;
      $("#ow-street-caption").textContent = t("openworld.streetNoCoverage");
    }
  } catch (e) {
    $("#ow-street-status").textContent = errText(e);
    toast(errText(e), { kind: "err" });
  } finally { setBusy(btn, false); }
}

function clearStreetUrls() {
  streetObjectUrls.forEach((u) => URL.revokeObjectURL(u));
  streetObjectUrls = [];
}

async function renderStreetGrid() {
  const root = $("#ow-street-grid");
  if (!root) return;
  clearStreetUrls();
  root.innerHTML = "";
  for (let i = 0; i < streetItems.length; i++) {
    const item = streetItems[i];
    const div = document.createElement("div");
    div.className = "ow-street-item";
    div.dataset.index = String(i);
    div.innerHTML = `<img alt="" /><span><b>${item.is_360 ? "360°" : "IMG"}</b><em>${Math.round(item.distance_m)}m</em></span>`;
    div.addEventListener("click", () => openStreet(i));
    root.appendChild(div);
    // Thumbnails are independent; load them in parallel instead of making the
    // grid appear one image per network round-trip.
    void (async () => {
      try {
        const res = await api.openworldStreetImage(item.thumb_url);
        const u = blobUrl(res.bytes, res.contentType || "image/jpeg");
        streetObjectUrls.push(u);
        div.querySelector("img").src = u;
      } catch {
        div.classList.add("broken");
      }
    })();
  }
}

async function openStreet(index) {
  const item = streetItems[index];
  if (!item) return;
  streetCurrent = index;
  $("#ow-street-download").hidden = false;
  $$("#ow-street-grid .ow-street-item").forEach((el, i) => el.classList.toggle("active", i === index));
  $("#ow-street-empty").hidden = true;
  $("#ow-street-meta").textContent = `${item.is_360 ? "360°" : "PHOTO"} · ${Math.round(item.distance_m)}m`;
  $("#ow-street-caption").textContent = [
    item.producer || "Panoramax",
    item.datetime ? item.datetime.slice(0, 10) : "",
    item.license,
  ].filter(Boolean).join(" · ");
  try {
    const res = await api.openworldStreetImage(item.image_url);
    const u = blobUrl(res.bytes, res.contentType || "image/jpeg");
    streetObjectUrls.push(u);
    if (streetViewer) {
      if (item.is_360) await streetViewer.loadPanorama(u);
      else await streetViewer.loadFlatImage(u);
      setSourceState("pano");
    }
  } catch (e) {
    toast(errText(e), { kind: "err" });
  }
}

async function downloadStreet() {
  const item = streetItems[streetCurrent];
  if (!item) { toast(t("openworld.pickStreetFirst")); return; }
  const btn = $("#ow-street-download");
  setBusy(btn, true, t("openworld.downloading"));
  try {
    const res = await api.openworldStreetImage(item.image_url);
    const type = String(res.contentType || "image/jpeg").toLowerCase();
    const ext = type.includes("png") ? "png" : type.includes("webp") ? "webp" : "jpg";
    const base = String(item.id || "panoramax").replace(/[^\w-]+/g, "").slice(0, 24) || "panoramax";
    const saved = await api.saveBytes({
      defaultName: `panoramax-${base}.${ext}`,
      bytes: res.bytes,
      contentType: type,
    });
    if (saved) toast(t("openworld.streetSaved"), { kind: "ok" });
  } catch (e) {
    toast(errText(e), { kind: "err" });
  } finally { setBusy(btn, false); }
}

// ---------------------------------------------------------------------------
// Sound Lab
// ---------------------------------------------------------------------------

let soundInited = false;
let soundMode = "podcast";
let soundAudioUrl = "";

export async function initSoundLab() {
  if (soundInited) return;
  soundInited = true;
  $$("#pane-soundlab [data-sound-mode]").forEach((b) => b.addEventListener("click", () => {
    soundMode = b.dataset.soundMode;
    $$("#pane-soundlab [data-sound-mode]").forEach((x) => x.classList.toggle("active", x === b));
    $("#sound-questions").innerHTML = "";
    $("#sound-script").placeholder = soundMode === "podcast"
      ? t("soundlab.scriptPh") : t("soundlab.listeningPh");
  }));
  $("#sound-generate")?.addEventListener("click", generateScript);
  $("#sound-parse")?.addEventListener("click", () => {
    const segs = parseScriptLines($("#sound-script").value);
    $("#sound-status").textContent = segs.length
      ? t("soundlab.parsed", { n: segs.length }) : t("soundlab.emptyScript");
  });
  $("#sound-synth")?.addEventListener("click", synthesizeAudio);
  try {
    const s = await getStatus();
    renderSoundStatus(s);
  } catch (e) {
    $("#sound-brain-state").textContent = errText(e);
  }
}

function defaultVoiceIds(voices, lang) {
  const pref = lang === "zh" ? "zh" : "en";
  const match = voices.filter((v) => String(v.lang || "").toLowerCase().startsWith(pref));
  const pool = match.length ? match : voices;
  return [pool[0]?.id || "", pool[1]?.id || pool[0]?.id || ""];
}

function renderSoundStatus(s) {
  const brain = s.brain || {};
  const audio = s.audio || {};
  const bEl = $("#sound-brain-state");
  if (bEl) {
    bEl.textContent = brain.ready
      ? t("soundlab.brainReady", { model: brain.model || "local" })
      : t("soundlab.brainMissing");
    bEl.className = brain.ready ? "ow-note ok" : "ow-note warn";
  }
  const voices = (audio.voices || []).filter((v) => v.id);
  const piperReady = Boolean(audio.piper_installed) && voices.length > 0;
  const a = $("#sound-voice-a"), b = $("#sound-voice-b");
  if (piperReady && a && b && !a.options.length) {
    for (const v of voices) {
      a.add(new Option(v.label || v.id, v.id));
      b.add(new Option(v.label || v.id, v.id));
    }
  }
  if (piperReady && a && b) {
    const applyVoices = () => {
      const [va, vb] = defaultVoiceIds(voices, $("#sound-language")?.value || "zh");
      if (va) a.value = va;
      if (vb) b.value = vb;
    };
    applyVoices();
    const langSel = $("#sound-language");
    if (langSel && langSel.dataset.voiceWired !== "1") {
      langSel.dataset.voiceWired = "1";
      langSel.addEventListener("change", applyVoices);
    }
  }
  const synth = $("#sound-synth");
  if (synth) {
    synth.disabled = !piperReady;
    if (!piperReady) $("#sound-status").textContent = t("soundlab.noPiper");
    else if ($("#sound-status")?.textContent === t("soundlab.noPiper")) {
      $("#sound-status").textContent = "";
    }
  }
}

async function generateScript() {
  const btn = $("#sound-generate");
  const topic = $("#sound-topic").value.trim();
  const source = $("#sound-source").value.trim();
  if (!topic && !source) { toast(t("soundlab.needInput")); return; }
  setBusy(btn, true, t("soundlab.generating"));
  try {
    const r = await api.openworldAudioScript({
      mode: soundMode, topic, source_text: source,
      language: $("#sound-language").value,
      level: $("#sound-level").value,
      duration_min: Number($("#sound-duration").value) || 5,
    });
    $("#sound-script").value = scriptToText(r.segments || []);
    if (r.title && !topic) $("#sound-topic").value = r.title;
    renderQuestions(r.questions || []);
    $("#sound-status").textContent = t("soundlab.generated", { model: r.model || "" });
  } catch (e) {
    $("#sound-status").textContent = errText(e);
    toast(errText(e), { kind: "err" });
  } finally { setBusy(btn, false); }
}

function renderQuestions(questions) {
  const root = $("#sound-questions");
  if (!root) return;
  if (!questions.length) { root.innerHTML = ""; return; }
  root.innerHTML = questions.map((q, i) => {
    const opts = (q.options || []).map((o) => `<li>${escapeHtml(o)}</li>`).join("");
    return `<details class="ow-question"><summary><b>Q${i + 1}</b> ${escapeHtml(q.question || "")}</summary>
      ${opts ? `<ol>${opts}</ol>` : ""}
      ${q.answer ? `<p class="muted">${escapeHtml(t("soundlab.answer"))}: ${escapeHtml(q.answer)}</p>` : ""}
    </details>`;
  }).join("");
}

async function synthesizeAudio() {
  const btn = $("#sound-synth");
  const segs = parseScriptLines($("#sound-script").value);
  if (!segs.length) { toast(t("soundlab.emptyScript")); return; }
  setBusy(btn, true, t("soundlab.synthesizing"));
  try {
    const r = await api.openworldAudioSynth({
      title: $("#sound-topic").value.trim(),
      segments: segs,
      voice_a: $("#sound-voice-a").value,
      voice_b: $("#sound-voice-b").value || $("#sound-voice-a").value,
      gap_ms: 280,
    });
    const bytes = await api.openworldAudioFile(r.job_id);
    if (soundAudioUrl) URL.revokeObjectURL(soundAudioUrl);
    soundAudioUrl = blobUrl(bytes, "audio/wav");
    const player = $("#sound-player");
    player.src = soundAudioUrl;
    player.hidden = false;
    const dl = $("#sound-download");
    dl.href = soundAudioUrl;
    dl.download = `${(r.title || "kevrai-podcast").replace(/[^\w\u4e00-\u9fa5-]+/g, "-")}.wav`;
    $("#sound-download-row").hidden = false;
    $("#sound-status").textContent = t("soundlab.synthDone", { s: r.duration_s, mb: (r.size_bytes / 1048576).toFixed(1) });
    toast(t("soundlab.synthDoneToast"), { kind: "ok" });
  } catch (e) {
    $("#sound-status").textContent = errText(e);
    toast(errText(e), { kind: "err" });
  } finally { setBusy(btn, false); }
}

// ---------------------------------------------------------------------------
// Play Lab — Snake
// ---------------------------------------------------------------------------

let playInited = false;
let snake = null;
let snakeTimer = null;
let snakeRunning = false;
let snakeLLMBusy = false;
let snakeLog = [];

export function initPlayLab() {
  if (playInited) return;
  playInited = true;
  wireSubtabs("#pane-playlab", "play-tab", "play-view");
  snake = createSnakeGame(20);
  drawSnake();
  wireSnake();
  wireTurtle();
  try { getStatus().then(renderPlayStatus).catch(() => {}); } catch { /* ignore */ }
}

function renderPlayStatus(s) {
  const ready = Boolean(s.brain && s.brain.ready);
  const llm = $("#snake-llm");
  const tl = $("#turtle-llm");
  if (llm) {
    llm.disabled = !ready;
    if (!ready) llm.checked = false;
  }
  if (tl) {
    tl.disabled = !ready;
    if (!ready) tl.checked = false;
  }
  const el = $("#turtle-host-state");
  if (el) {
    el.textContent = ready ? t("playlab.hostReady", { model: s.brain.model || "local" })
      : t("playlab.hostMissing");
    el.className = ready ? "ow-note ok" : "ow-note warn";
  }
}

function wireSnake() {
  $("#snake-start")?.addEventListener("click", startSnake);
  $("#snake-pause")?.addEventListener("click", pauseSnake);
  $("#snake-reset")?.addEventListener("click", resetSnake);
  $("#snake-speed")?.addEventListener("input", () => {
    if (snakeRunning) { pauseSnake(); startSnake(); }
  });
  $("#snake-ai")?.addEventListener("change", () => {
    if ($("#snake-ai").checked) $("#snake-llm").checked = false;
  });
  $("#snake-llm")?.addEventListener("change", () => {
    if ($("#snake-llm").checked) {
      $("#snake-ai").checked = true;
      toast(t("playlab.llmSlow"), { kind: "warn" });
    }
  });
  document.addEventListener("keydown", (e) => {
    if ($("#pane-playlab")?.hidden) return;
    if (!["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"].includes(e.key)) return;
    if ($("#snake-ai")?.checked) return;
    e.preventDefault();
    const map = { ArrowUp: "up", ArrowDown: "down", ArrowLeft: "left", ArrowRight: "right" };
    snake = stepSnake(snake, map[e.key]);
    drawSnake();
    if (!snake.alive || snake.won) pauseSnake();
  });
}

function resetSnake() {
  pauseSnake();
  snake = createSnakeGame(20);
  snakeLog = [];
  $("#snake-log").innerHTML = "";
  $("#snake-status").textContent = "—";
  drawSnake();
}

function startSnake() {
  if (snakeRunning) return;
  if (!snake || !snake.alive || snake.won) snake = createSnakeGame(20);
  snakeRunning = true;
  $("#snake-status").textContent = t("playlab.running");
  scheduleSnake();
}

function pauseSnake() {
  snakeRunning = false;
  if (snakeTimer) clearTimeout(snakeTimer);
  snakeTimer = null;
  $("#snake-status").textContent = t("playlab.paused");
}

function scheduleSnake() {
  if (snakeTimer) clearTimeout(snakeTimer);
  const speed = Number($("#snake-speed").value) || 110;
  snakeTimer = setTimeout(tickSnake, speed);
}

async function tickSnake() {
  if (!snakeRunning) return;
  let action = null;
  if ($("#snake-llm")?.checked && !snakeLLMBusy) {
    snakeLLMBusy = true;
    try {
      const r = await api.openworldDecide({
        game: "snake",
        state: {
          size: snake.size, snake: snake.snake, dir: snake.dir,
          food: snake.food, score: snake.score, steps: snake.steps,
        },
      });
      action = r.action || null;
      snakeLog.push(`LLM → ${action}`);
    } catch (e) {
      snakeLog.push(`LLM 失败：${errText(e)}，回退 BFS`);
      $("#snake-llm").checked = false;
      toast(t("playlab.llmFallback"), { kind: "warn" });
    } finally { snakeLLMBusy = false; }
  }
  if (!action && $("#snake-ai")?.checked) action = chooseSnakeAction(snake);
  snake = stepSnake(snake, action || snake.dir);
  if ($("#snake-ai")?.checked) snakeLog.push(`AI ${action || snake.dir}`);
  drawSnake();
  if (!snake.alive) {
    pauseSnake();
    $("#snake-status").textContent = t("playlab.dead", { score: snake.score });
    return;
  }
  if (snake.won) {
    pauseSnake();
    $("#snake-status").textContent = t("playlab.won", { score: snake.score });
    return;
  }
  updateSnakeLog();
  scheduleSnake();
}

function updateSnakeLog() {
  const root = $("#snake-log");
  if (!root) return;
  root.innerHTML = snakeLog.slice(-10).map((x) => `<div>${escapeHtml(x)}</div>`).join("");
}

function drawSnake() {
  const c = $("#snake-canvas");
  if (!c || !snake) return;
  const dpr = Math.min(2, window.devicePixelRatio || 1);
  const size = snake.size;
  const cell = Math.floor(Math.min(c.width, c.height) / size);
  const ctx = c.getContext("2d");
  const w = cell * size, h = cell * size;
  const ox = Math.floor((c.width - w) / 2), oy = Math.floor((c.height - h) / 2);
  ctx.fillStyle = "#080c14";
  ctx.fillRect(0, 0, c.width, c.height);
  // grid
  ctx.strokeStyle = "rgba(120,150,200,.07)";
  ctx.lineWidth = 1;
  for (let i = 0; i <= size; i++) {
    ctx.beginPath(); ctx.moveTo(ox + i * cell, oy); ctx.lineTo(ox + i * cell, oy + h); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(ox, oy + i * cell); ctx.lineTo(ox + w, oy + i * cell); ctx.stroke();
  }
  // food
  if (snake.food) {
    const f = snake.food;
    ctx.fillStyle = "#ff6b6b";
    ctx.beginPath();
    ctx.arc(ox + (f.x + 0.5) * cell, oy + (f.y + 0.5) * cell, cell * 0.33, 0, Math.PI * 2);
    ctx.fill();
  }
  // snake
  for (let i = snake.snake.length - 1; i >= 0; i--) {
    const p = snake.snake[i];
    const t = i / Math.max(1, snake.snake.length);
    ctx.fillStyle = i === 0 ? "#8ef0c0" : `rgb(${Math.round(40 + 40 * (1 - t))}, ${Math.round(190 - 60 * t)}, ${Math.round(150 - 20 * t)})`;
    const pad = i === 0 ? 1 : 2;
    roundRect(ctx, ox + p.x * cell + pad, oy + p.y * cell + pad, cell - pad * 2, cell - pad * 2, Math.max(2, cell * 0.2));
    ctx.fill();
  }
  const score = $("#snake-score");
  if (score) score.textContent = String(snake.score);
  updateSnakeLog();
}

function roundRect(ctx, x, y, w, h, r) {
  const rr = Math.min(r, w / 2, h / 2);
  ctx.beginPath();
  ctx.moveTo(x + rr, y);
  ctx.arcTo(x + w, y, x + w, y + h, rr);
  ctx.arcTo(x + w, y + h, x, y + h, rr);
  ctx.arcTo(x, y + h, x, y, rr);
  ctx.arcTo(x, y, x + w, y, rr);
  ctx.closePath();
}

// ---------------------------------------------------------------------------
// Play Lab — Turtle Soup
// ---------------------------------------------------------------------------

let turtleIndex = 0;
let turtleHistory = [];

function wireTurtle() {
  const sel = $("#turtle-puzzle");
  if (!sel || sel.dataset.wired === "1") return;
  sel.dataset.wired = "1";
  sel.innerHTML = TURTLE_PUZZLES.map((p, i) => `<option value="${i}">${escapeHtml(p.title)}</option>`).join("");
  sel.addEventListener("change", () => {
    turtleIndex = Number(sel.value) || 0;
    turtleHistory = [];
    renderTurtlePuzzle();
  });
  $("#turtle-ask")?.addEventListener("click", askTurtle);
  $("#turtle-question")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); askTurtle(); }
  });
  $("#turtle-reveal")?.addEventListener("click", () => {
    const p = TURTLE_PUZZLES[turtleIndex];
    const box = $("#turtle-secret");
    box.hidden = false;
    box.innerHTML = `<b>${escapeHtml(t("playlab.secret"))}</b>${escapeHtml(p.secret)}`;
  });
  renderTurtlePuzzle();
}

function renderTurtlePuzzle() {
  const p = TURTLE_PUZZLES[turtleIndex];
  $("#turtle-surface").textContent = p.surface;
  $("#turtle-log").innerHTML = "";
  $("#turtle-secret").hidden = true;
  $("#turtle-secret").innerHTML = "";
}

async function askTurtle() {
  const p = TURTLE_PUZZLES[turtleIndex];
  const q = $("#turtle-question").value.trim();
  if (!q) return;
  const btn = $("#turtle-ask");
  setBusy(btn, true, t("playlab.asking"));
  let ans;
  try {
    if ($("#turtle-llm")?.checked) {
      const r = await api.openworldTurtle({
        title: p.title, surface: p.surface, secret: p.secret,
        question: q, history: turtleHistory,
      });
      ans = { verdict: r.verdict, reply: r.reply };
    } else {
      ans = ruleTurtleAnswer(p, q);
    }
  } catch (e) {
    ans = { verdict: "irrelevant", reply: `${t("playlab.hostError")}: ${errText(e)}` };
    toast(errText(e), { kind: "err" });
  } finally { setBusy(btn, false); }
  turtleHistory.push({ question: q, answer: `${VERDICT_LABEL[ans.verdict] || ans.verdict} ${ans.reply}` });
  const line = document.createElement("div");
  line.innerHTML = `<div class="q">Q: ${escapeHtml(q)}</div><div class="a">${escapeHtml(VERDICT_LABEL[ans.verdict] || ans.verdict)} · ${escapeHtml(ans.reply || "")}</div>`;
  $("#turtle-log").appendChild(line);
  $("#turtle-log").scrollTop = $("#turtle-log").scrollHeight;
  $("#turtle-question").value = "";
}
