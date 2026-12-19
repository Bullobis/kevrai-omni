// renderer/modules/sculta.js — Sculta 参数化 3D/CAD 建模面板。
//
// Sculta（github.com/wrong-nebula/sculta，GPL-3.0）是纯 Rust 无头多边形建模引擎：
//   - 声明式 Sculta-Pipe 脚本（box/cyl/gear | bevel | shell | cut | fillet …）
//   - 水密流形布尔运算、确定性几何 lint、零 GPU 四视图 PNG、SVG 工程图
//   - 原生导出 GLB / STL / OBJ / STEP / 3MF
// 后端 /api/sculta/* 调真实 CLI（原生二进制优先，npx sculta-3d 回退）。
"use strict";
import { api } from "./api.js";
import { toast } from "./toast.js";
import { t } from "./i18n.js";
import { escapeHtml } from "./net.js";

const $ = (s, r = document) => r.querySelector(s);

let inited = false;
let status = null;
let lastFiles = [];

function body(res) { return (res && res.body) ? res.body : res; }

function fmtBytes(n) {
  const v = Number(n) || 0;
  if (v < 1024) return `${v} B`;
  if (v < 1024 * 1024) return `${(v / 1024).toFixed(1)} KB`;
  return `${(v / 1024 / 1024).toFixed(2)} MB`;
}

function fmtNum(n, digits = 3) {
  const v = Number(n);
  if (!Number.isFinite(v)) return "—";
  if (Math.abs(v) >= 1000) return v.toFixed(1);
  return Number(v.toFixed(digits)).toString();
}

function currentScript() {
  const ta = $("#sculta-script");
  return ta ? ta.value : "";
}

function currentFormats() {
  return Array.from(document.querySelectorAll(".sculta-fmt:checked")).map((el) => el.value);
}

function readOptions() {
  return {
    script: currentScript(),
    name: ($("#sculta-name") && $("#sculta-name").value) || "model",
    unit: ($("#sculta-unit") && $("#sculta-unit").value) || "m",
    formats: currentFormats(),
    strict: !($("#sculta-strict") && !$("#sculta-strict").checked),
    critique: !($("#sculta-critique") && !$("#sculta-critique").checked),
    scene: !!($("#sculta-scene") && $("#sculta-scene").checked),
    view: ($("#sculta-view") && $("#sculta-view").value) || "quad",
    size: Number(($("#sculta-size") && $("#sculta-size").value) || 512),
  };
}

function renderStatus() {
  const st = $("#sculta-status");
  const installBtn = $("#sculta-install");
  if (!st) return;
  const s = status || {};
  if (s.available && s.kind === "native") {
    st.textContent = t("sculta.statusNative", { ver: s.version || "?", path: s.path || "" });
    st.dataset.state = "ready";
  } else if (s.available && s.kind === "npx") {
    st.textContent = t("sculta.statusNpx", { ver: s.version || "?" });
    st.dataset.state = "fallback";
  } else {
    st.textContent = s.reason || t("sculta.statusMissing");
    st.dataset.state = "missing";
  }
  if (installBtn) {
    installBtn.disabled = !s.asset || s.kind === "native";
    installBtn.textContent = s.kind === "native" ? t("sculta.installed") : t("sculta.install");
  }
  const insp = $("#sculta-inspect");
  if (insp) insp.disabled = !s.inspect;
  const inspHint = $("#sculta-inspect-hint");
  if (inspHint) inspHint.hidden = !!s.inspect;
}

function populatePresets() {
  const sel = $("#sculta-preset");
  if (!sel || !status || !Array.isArray(status.presets)) return;
  sel.innerHTML = status.presets.map((p) =>
    `<option value="${escapeHtml(p.id)}">${escapeHtml(t("sculta.preset_" + p.id) || p.label_zh)}</option>`).join("");
  applyPreset();
}

function applyPreset() {
  const sel = $("#sculta-preset");
  if (!sel || !status || !Array.isArray(status.presets)) return;
  const p = status.presets.find((x) => x.id === sel.value);
  if (!p) return;
  const ta = $("#sculta-script");
  if (ta) ta.value = p.script;
  const scene = $("#sculta-scene");
  if (scene) scene.checked = !!p.scene;
  const unit = $("#sculta-unit");
  if (unit) unit.value = p.script.includes('units("mm")') ? "mm" : "m";
}

async function refreshStatus(force = false) {
  try {
    const res = body(await api.scultaStatus(force));
    status = res && typeof res === "object" ? res : {};
  } catch (e) {
    status = { available: false, kind: "", reason: e.message };
  }
  renderStatus();
  populatePresets();
  return status;
}

function renderError(out, msg, extra) {
  if (!out) return;
  out.innerHTML = `<div class="sculta-error"><strong>${escapeHtml(t("sculta.failed"))}</strong>` +
    `<pre class="sculta-pre">${escapeHtml(String(msg || ""))}</pre>` +
    (Array.isArray(extra) && extra.length
      ? `<ul class="sculta-findings">${extra.map((w) => `<li>${escapeHtml(typeof w === "string" ? w : JSON.stringify(w))}</li>`).join("")}</ul>`
      : "") + `</div>`;
}

function partsTable(parts) {
  const rows = Object.entries(parts || {});
  if (!rows.length) return "";
  const head = `<tr><th>${escapeHtml(t("sculta.part"))}</th><th>V</th><th>F</th><th>Tris</th>` +
    `<th>${escapeHtml(t("sculta.genus"))}</th><th>${escapeHtml(t("sculta.volume"))}</th>` +
    `<th>${escapeHtml(t("sculta.surface"))}</th><th>${escapeHtml(t("sculta.watertight"))}</th></tr>`;
  const bodyHtml = rows.map(([name, p]) => {
    const wt = p.watertight === true
      ? `<span class="sculta-ok">✓</span>`
      : `<span class="sculta-bad">✗ (${escapeHtml((p.boundary_edges ?? 0) + "/" + (p.non_manifold_edges ?? 0))})</span>`;
    return `<tr><td>${escapeHtml(name)}</td><td>${p.verts ?? "—"}</td><td>${p.faces ?? "—"}</td>` +
      `<td>${p.tris ?? "—"}</td><td>${p.genus ?? "—"}</td><td>${fmtNum(p.volume)}</td>` +
      `<td>${fmtNum(p.surface_area)}</td><td>${wt}</td></tr>`;
  }).join("");
  return `<div class="sculta-table-wrap"><table class="sculta-parts"><thead>${head}</thead><tbody>${bodyHtml}</tbody></table></div>`;
}

function lintBlock(lint) {
  if (!lint) return "";
  const findings = Array.isArray(lint.findings) ? lint.findings : [];
  const warnings = Array.isArray(lint.warnings) ? lint.warnings : [];
  const clean = lint.clean !== false && !findings.length;
  let html = `<p class="sculta-lint ${clean ? "clean" : "warn"}">${clean
    ? escapeHtml(t("sculta.lintClean"))
    : escapeHtml(t("sculta.lintFindings", { n: findings.length }))}</p>`;
  if (findings.length) {
    html += `<ul class="sculta-findings">${findings.map((f) => {
      if (typeof f === "string") return `<li>${escapeHtml(f)}</li>`;
      return `<li><code>${escapeHtml(f.code || "")}</code> [${escapeHtml(f.severity || "")}] ` +
        `${escapeHtml(f.part ? f.part + ": " : "")}${escapeHtml(f.message || "")}</li>`;
    }).join("")}</ul>`;
  }
  if (warnings.length) {
    html += `<details class="sculta-details"><summary>${escapeHtml(t("sculta.warnings", { n: warnings.length }))}</summary>` +
      `<ul class="sculta-findings">${warnings.map((w) => `<li>${escapeHtml(String(w))}</li>`).join("")}</ul></details>`;
  }
  return html;
}

function filesBlock(files, includeInspect) {
  const rows = (files || []).filter((f) => f && f.kind !== "png" && f.kind !== "svg");
  if (!rows.length) return "";
  return `<ul class="sculta-files">${rows.map((f) => {
    const inspectBtn = includeInspect && ["glb", "stl", "obj"].includes(f.kind)
      ? ` <button class="secondary sculta-inspect-one" data-path="${escapeHtml(f.path)}">${escapeHtml(t("sculta.inspect"))}</button>`
      : "";
    return `<li><span class="sculta-fmt">${escapeHtml(String(f.kind || "").toUpperCase())}</span> ` +
      `<span class="mono sculta-path">${escapeHtml(f.path)}</span> ` +
      `<span class="muted">${fmtBytes(f.size_bytes)}</span>${inspectBtn}</li>`;
  }).join("")}</ul>`;
}

async function runEval() {
  const btn = $("#sculta-eval");
  const out = $("#sculta-result");
  const opts = readOptions();
  if (!opts.script.trim()) { toast(t("sculta.empty"), { kind: "err" }); return; }
  if (btn) { btn.disabled = true; btn.textContent = t("sculta.running"); }
  if (out) out.innerHTML = `<p class="muted">${escapeHtml(t("sculta.runningHint"))}</p>`;
  try {
    const res = body(await api.scultaEval({ ...opts, render: true, draw: true }));
    if (!res || res.ok === false) {
      renderError(out, (res && res.error) || t("sculta.failed"), res && res.warnings);
      return;
    }
    lastFiles = res.files || [];
    let html = `<div class="sculta-head">` +
      `<h3 class="mm-answer-title">${escapeHtml(t("sculta.resultTitle"))} · ${escapeHtml(t("sculta.elapsed", { ms: fmtNum(res.elapsed_ms, 1), s: res.wall_s }))}</h3>`;
    if (res.diff) html += `<p class="muted mono sculta-diff">${escapeHtml(res.diff)}</p>`;
    html += `</div>`;
    if (res.text) html += `<pre class="sculta-pre">${escapeHtml(res.text)}</pre>`;
    html += lintBlock(res.lint);
    if (res.render && res.render.data_uri) {
      html += `<div class="sculta-preview"><img src="${res.render.data_uri}" alt="${escapeHtml(t("sculta.previewAlt"))}" loading="lazy" /></div>`;
    } else if (opts.formats.length === 0) {
      html += `<p class="muted">${escapeHtml(t("sculta.noFormats"))}</p>`;
    }
    html += partsTable(res.parts);
    html += filesBlock(res.files, !!(status && status.inspect));
    if (res.blueprint && res.blueprint.svg) {
      html += `<details class="sculta-details"><summary>${escapeHtml(t("sculta.blueprint"))} (${fmtBytes(res.blueprint.bytes)})</summary>` +
        `<div class="sculta-svg">${res.blueprint.svg}</div></details>`;
    }
    html += `<p class="muted sculta-outdir">${escapeHtml(t("sculta.outDir", { dir: res.out_dir || "" }))}</p>`;
    html += `<div id="sculta-inspect-out"></div>`;
    if (out) out.innerHTML = html;
    toast(t("sculta.done"), { kind: "ok" });
  } catch (e) {
    renderError(out, e.message);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = t("sculta.run"); }
  }
}

async function runLint() {
  const btn = $("#sculta-lint");
  const out = $("#sculta-lint-out");
  const opts = readOptions();
  if (!opts.script.trim()) { toast(t("sculta.empty"), { kind: "err" }); return; }
  if (btn) btn.disabled = true;
  if (out) out.innerHTML = `<p class="muted">${escapeHtml(t("sculta.runningHint"))}</p>`;
  try {
    const res = body(await api.scultaLint({
      script: opts.script, name: opts.name, unit: opts.unit,
      strict: opts.strict, critique: opts.critique, scene: opts.scene,
    }));
    if (!res || res.ok === false) { renderError(out, (res && res.error) || t("sculta.failed")); return; }
    let html = `<h3 class="mm-answer-title">${escapeHtml(t("sculta.lintTitle"))}</h3>` + lintBlock(res);
    const contacts = Array.isArray(res.contacts) ? res.contacts : [];
    if (contacts.length) {
      html += `<details class="sculta-details"><summary>${escapeHtml(t("sculta.contacts", { n: contacts.length }))}</summary>` +
        `<pre class="sculta-pre">${escapeHtml(JSON.stringify(contacts, null, 2))}</pre></details>`;
    }
    if (res.note) html += `<p class="muted">${escapeHtml(res.note)}</p>`;
    if (out) out.innerHTML = html;
  } catch (e) {
    renderError(out, e.message);
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function runInspect(path, outEl) {
  if (!path) { toast(t("sculta.inspectNeedFile"), { kind: "err" }); return; }
  const out = outEl || $("#sculta-inspect-out") || $("#sculta-result");
  if (out) out.innerHTML = `<p class="muted">${escapeHtml(t("sculta.runningHint"))}</p>`;
  try {
    const res = body(await api.scultaInspect(path));
    if (!res || res.ok === false) { renderError(out, (res && res.error) || t("sculta.failed")); return; }
    const f = res.features || {};
    const rows = Object.entries(f).filter(([, v]) => v !== null && v !== undefined);
    let html = `<h3 class="mm-answer-title">${escapeHtml(t("sculta.inspectTitle"))} · ${escapeHtml(res.name || "")}</h3>`;
    if (rows.length) {
      html += `<ul class="sculta-facts">${rows.slice(0, 40).map(([k, v]) =>
        `<li><span class="muted">${escapeHtml(k)}</span>: <span class="mono">${escapeHtml(
          typeof v === "object" ? JSON.stringify(v).slice(0, 400) : String(v))}</span></li>`).join("")}</ul>`;
    }
    html += `<details class="sculta-details"><summary>${escapeHtml(t("sculta.rawJson"))}</summary>` +
      `<pre class="sculta-pre">${escapeHtml(JSON.stringify(res.raw || f, null, 2).slice(0, 20000))}</pre></details>`;
    if (out) out.innerHTML = html;
  } catch (e) {
    renderError(out, e.message);
  }
}

async function runSpec() {
  const out = $("#sculta-spec-out");
  if (out) out.innerHTML = `<p class="muted">${escapeHtml(t("sculta.runningHint"))}</p>`;
  try {
    const res = body(await api.scultaSpec(""));
    if (!res || res.ok === false) { renderError(out, (res && res.error) || t("sculta.failed")); return; }
    if (out) {
      out.innerHTML = `<details class="sculta-details" open><summary>${escapeHtml(t("sculta.specTitle"))}</summary>` +
        `<pre class="sculta-pre">${escapeHtml(res.text || "")}</pre></details>`;
    }
  } catch (e) {
    renderError(out, e.message);
  }
}

async function installEngine() {
  const btn = $("#sculta-install");
  if (btn) { btn.disabled = true; btn.textContent = t("sculta.installing"); }
  try {
    const res = body(await api.scultaInstall());
    if (!res || res.ok === false) {
      toast((res && res.error) || t("sculta.installFailed"), { kind: "err" });
    } else {
      toast(t("sculta.installedOk", { ver: res.version || "" }), { kind: "ok" });
    }
    await refreshStatus(true);
  } catch (e) {
    toast(e.message, { kind: "err" });
  } finally {
    renderStatus();
  }
}

export async function initSculta() {
  if (inited) return;
  const card = $("#sculta-card");
  if (!card) return;
  inited = true;

  $("#sculta-preset")?.addEventListener("change", applyPreset);
  $("#sculta-reset")?.addEventListener("click", applyPreset);
  $("#sculta-eval")?.addEventListener("click", runEval);
  $("#sculta-lint")?.addEventListener("click", runLint);
  $("#sculta-spec-btn")?.addEventListener("click", runSpec);
  $("#sculta-refresh")?.addEventListener("click", () => refreshStatus(true).catch(() => {}));
  $("#sculta-install")?.addEventListener("click", installEngine);
  $("#sculta-inspect")?.addEventListener("click", () => {
    const first = lastFiles.find((f) => ["glb", "stl", "obj"].includes(f.kind));
    runInspect(first ? first.path : "");
  });
  $("#sculta-result")?.addEventListener("click", (ev) => {
    const b = ev.target.closest(".sculta-inspect-one");
    if (!b) return;
    runInspect(b.getAttribute("data-path") || "");
  });

  await refreshStatus(false);
  window.addEventListener("kevrai:view-change", (e) => {
    if (e.detail && e.detail.view === "3d") refreshStatus(false).catch(() => {});
  });
}