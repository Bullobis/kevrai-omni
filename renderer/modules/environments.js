// renderer/modules/environments.js — in-app environment / dependency page.
// Detects what is installed locally, prompts the user to install missing deps,
// and shows the multi-source mirror picker for downloads.
"use strict";
import { api } from "./api.js";
import { toast } from "./toast.js";
import { unwrap } from "./net.js";
import { t } from "./i18n.js";

const KNOWN_PIP_MIRRORS = [
  { id: "pypi-official",   label: "PyPI 官方", labelKey: "env.pypiOfficial",          url: "https://pypi.org/simple/" },
  { id: "aliyun",          label: "阿里云 PyPI 镜像", labelKey: "env.aliyunPypi",   url: "https://mirrors.aliyun.com/pypi/simple/" },
  { id: "tsinghua",        label: "清华 PyPI 镜像", labelKey: "env.tsinghuaPypi",     url: "https://pypi.tuna.tsinghua.edu.cn/simple/" },
  { id: "huaweicloud",     label: "华为云 PyPI 镜像", labelKey: "env.huaweiPypi",   url: "https://mirrors.huaweicloud.com/repository/pypi/simple/" },
  { id: "tencent",         label: "腾讯云 PyPI 镜像", labelKey: "env.tencentPypi",   url: "https://mirrors.cloud.tencent.com/pypi/simple/" },
];

export const KNOWN_MODEL_MIRRORS = [
  { id: "hf-official",  label: "HuggingFace 官方", labelKey: "env.hfOfficial",  url: "https://huggingface.co" },
  { id: "hf-mirror",    label: "HF-Mirror (CN)",    url: "https://hf-mirror.com" },
  // hf-mirror.us / hf-cn-mirror.com removed: both fail DNS (verified 2026-10),
  // listing them as selectable only set users up for dead downloads. They stay
  // as disabled presets in the backend sources_registry.
  { id: "modelscope",   label: "ModelScope (CN)",   url: "https://modelscope.cn" },
  { id: "aliyun",       label: "阿里云 OSS", labelKey: "env.aliyunOss",        url: "https://oss.aliyun.com" },
];

function el(tag, props = {}, ...children) {
  const e = document.createElement(tag);
  for (const k in props) {
    if (k === "class") e.className = props[k];
    else if (k === "style") e.style.cssText = props[k];
    else if (k.startsWith("on") && typeof props[k] === "function") e.addEventListener(k.slice(2), props[k]);
    else if (k === "html") e.innerHTML = props[k];
    else e.setAttribute(k, props[k]);
  }
  for (const c of children) {
    if (c == null) continue;
    e.appendChild(typeof c === "string" ? document.createTextNode(c) : c);
  }
  return e;
}

function fmtBytes(n) {
  if (!n) return "0 B";
  const u = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return `${n.toFixed(1)} ${u[i]}`;
}

let state = {
  status: null,
  selectedPipMirrors: new Set(["aliyun", "tsinghua"]),
  selectedModelMirrors: new Set(["hf-official", "hf-mirror"]),
  speedResults: null,
  speedTestingFor: null,
};

export async function renderEnvironmentsPage(root) {
  root.innerHTML = "";
  const page = el("section", { class: "page page-env" });
  page.appendChild(el("h1", {}, t("envs.title")));
  page.appendChild(el("p", { class: "page-sub" }, t("envs.subtitle")));

  // Mirror manager
  const mirrorCard = el("div", { class: "card" });
  mirrorCard.appendChild(el("h2", {}, t("envs.downloadSources")));
  mirrorCard.appendChild(el("p", { class: "muted" }, t("envs.mirrorHint")));

  const pipMirrorGroup = el("div", { class: "mirror-group" });
  pipMirrorGroup.appendChild(el("h3", {}, t("envs.pipMirrors")));
  for (const m of KNOWN_PIP_MIRRORS) {
    pipMirrorGroup.appendChild(makeMirrorRow(m, "pip", state.selectedPipMirrors));
  }
  mirrorCard.appendChild(pipMirrorGroup);

  const modelMirrorGroup = el("div", { class: "mirror-group" });
  modelMirrorGroup.appendChild(el("h3", {}, t("envs.modelMirrors")));
  for (const m of KNOWN_MODEL_MIRRORS) {
    modelMirrorGroup.appendChild(makeMirrorRow(m, "model", state.selectedModelMirrors));
  }
  mirrorCard.appendChild(modelMirrorGroup);

  // Speed test button
  const testBtn = el("button", { class: "btn", onclick: () => testAllSources() },
    t("envs.testAll"));
  mirrorCard.appendChild(testBtn);

  const speedBox = el("div", { class: "speed-results" });
  mirrorCard.appendChild(speedBox);

  page.appendChild(mirrorCard);

  // Status card
  const statusCard = el("div", { class: "card" });
  statusCard.appendChild(el("h2", {}, t("envs.systemStatus")));
  const refreshBtn = el("button", { class: "btn", onclick: () => loadStatus(statusCard) }, t("envs.refresh"));
  statusCard.appendChild(refreshBtn);
  page.appendChild(statusCard);

  // Engines card
  const engCard = el("div", { class: "card" });
  engCard.appendChild(el("h2", {}, t("envs.engines")));
  page.appendChild(engCard);

  root.appendChild(page);

  await loadStatus(statusCard);
  await loadEngines(engCard);
}

function makeMirrorRow(mirror, kind, selectedSet) {
  const id = `${kind}-${mirror.id}`;
  const cb = el("input", { type: "checkbox", id });
  cb.checked = selectedSet.has(mirror.id);
  cb.addEventListener("change", () => {
    if (cb.checked) selectedSet.add(mirror.id);
    else selectedSet.delete(mirror.id);
  });
  return el("label", { class: "mirror-row", for: id },
    cb, el("span", { class: "mirror-label" }, mirror.labelKey ? t(mirror.labelKey) : mirror.label),
    el("span", { class: "mirror-url" }, mirror.url));
}

async function testAllSources() {
  const all = [
    ...[...state.selectedPipMirrors].map(id => KNOWN_PIP_MIRRORS.find(m => m.id === id)?.url).filter(Boolean),
    ...[...state.selectedModelMirrors].map(id => KNOWN_MODEL_MIRRORS.find(m => m.id === id)?.url).filter(Boolean),
  ];
  if (!all.length) { toast(t("envs.needMirror"), { kind: "warn" }); return; }
  toast(t("envs.testingN", { n: all.length }));
  const res = unwrap(await api.measureSources(all));
  state.speedResults = res.ranking || [];
  renderSpeedResults();
}

function renderSpeedResults() {
  const box = document.querySelector(".speed-results");
  if (!box) return;
  box.innerHTML = "";
  if (!state.speedResults || !state.speedResults.length) {
    box.appendChild(el("p", { class: "muted" }, t("envs.notTested")));
    return;
  }
  const ul = el("ol", { class: "speed-list" });
  for (const r of state.speedResults) {
    const ok = r.ok ? "ok" : "fail";
    const speed = r.speed_mbps ? `${r.speed_mbps} MB/s` : "—";
    const lat = r.latency_ms ? `${Math.round(r.latency_ms)} ms` : "—";
    ul.appendChild(el("li", { class: `speed-row ${ok}` },
      el("span", { class: "rank" }, `#${state.speedResults.indexOf(r) + 1}`),
      el("span", { class: "url" }, r.url),
      el("span", { class: "metric" }, `${speed} / ${lat}`),
      el("span", { class: "status" }, r.status || "err")));
  }
  box.appendChild(ul);
}

async function loadStatus(card) {
  card.innerHTML = "";
  card.appendChild(el("h2", {}, t("envs.systemStatus")));
  card.appendChild(el("p", { class: "muted" }, t("envs.detecting")));
  let s;
  try {
    s = unwrap(await api.envStatus());
  } catch (e) {
    card.innerHTML = "";
    card.appendChild(el("h2", {}, t("envs.systemStatus")));
    card.appendChild(el("p", { class: "err" }, t("envs.detectFailed", { err: e.message })));
    return;
  }
  state.status = s;
  card.innerHTML = "";
  card.appendChild(el("h2", {}, t("envs.systemStatus")));
  card.appendChild(el("button", { class: "btn", onclick: () => loadStatus(card) }, t("envs.refresh")));

  // Issues banner
  if (s.issues && s.issues.length) {
    const banner = el("div", { class: "issues-banner" });
    for (const i of s.issues) {
      banner.appendChild(el("p", { class: "issue" }, "⚠ " + i));
    }
    card.appendChild(banner);
  }

  // Python / Node / GPU rows
  const summary = el("div", { class: "status-grid" });
  summary.appendChild(makeKV("Python", s.python?.available ? `${s.python.version}  (pip ${s.python.pip_version || "?"})` : t("environments.unavailable")));
  summary.appendChild(makeKV("Node.js", s.node?.available ? s.node.version : t("environments.notDetected")));
  summary.appendChild(makeKV("GPU", (s.gpus || []).map(g => `${g.vendor}/${g.name} ${g.vram_mb ? g.vram_mb + "MB" : ""}`).join("、") || t("environments.cpuOnly")));
  summary.appendChild(makeKV(t("environments.diskFree"), fmtBytes(s.disk?.free_bytes || 0) + ` / ${fmtBytes(s.disk?.total_bytes || 0)}`));
  summary.appendChild(makeKV(t("environments.modelsDir"), fmtBytes(s.disk?.models_dir_bytes || 0)));
  summary.appendChild(makeKV(t("environments.enginesDir"), fmtBytes(s.disk?.engines_dir_bytes || 0)));
  card.appendChild(summary);

  // pip packages
  const pkg = el("div", { class: "pkg-list" });
  pkg.appendChild(el("h3", {}, t("environments.depsTitle")));
  const tbl = el("table", { class: "pkg-table" });
  const thead = el("thead", {}, el("tr", {},
    el("th", {}, t("environments.colPackage")), el("th", {}, t("environments.colInstalled")), el("th", {}, t("environments.colRequired")), el("th", {}, t("environments.colAction"))));
  tbl.appendChild(thead);
  const tbody = el("tbody");
  for (const p of (s.pip_packages || []).slice(0, 50)) {
    const tr = el("tr", {});
    tr.appendChild(el("td", {}, p.name));
    tr.appendChild(el("td", { class: p.version ? "" : "missing" }, p.version || t("environments.notInstalledShort")));
    tr.appendChild(el("td", { class: "muted" }, p.required || ""));
    const btn = el("button", { class: "btn small" },
      p.version ? t("environments.upgrade") : t("environments.installPkg"));
    btn.addEventListener("click", () => installOrUpgrade(p));
    tr.appendChild(el("td", {}, btn));
    tbody.appendChild(tr);
  }
  tbl.appendChild(tbody);
  pkg.appendChild(tbl);
  card.appendChild(pkg);
}

function makeKV(k, v) {
  return el("div", { class: "kv" },
    el("span", { class: "k" }, k),
    el("span", { class: "v" }, v));
}

async function installOrUpgrade(pkg) {
  const mirrors = [...state.selectedPipMirrors]
    .map(id => KNOWN_PIP_MIRRORS.find(m => m.id === id)?.url)
    .filter(Boolean);
  toast(t("environments.pkgBusy", { action: pkg.version ? t("environments.upgrade") : t("environments.installPkg"), pkg: pkg.name }));
  try {
    if (pkg.version) {
      await api.envUpgrade({ name: pkg.name, mirrors });
    } else {
      await api.envInstallPip({ name: pkg.name, kind: "pip", mirrors });
    }
    toast(t("environments.pkgDone", { pkg: pkg.name }));
    // refresh
    const card = document.querySelector(".page-env .card:nth-of-type(2)");
    if (card) loadStatus(card);
  } catch (e) {
    toast(t("environments.pkgFailed", { pkg: pkg.name, err: e.message }), { kind: "err" });
  }
}

async function loadEngines(card) {
  card.innerHTML = "";
  card.appendChild(el("h2", {}, t("environments.enginesTitle")));
  let engines;
  try {
    engines = unwrap(await api.engines());
  } catch (e) {
    card.appendChild(el("p", { class: "err" }, t("environments.loadFailed", { err: e.message })));
    return;
  }
  const list = (engines.engines || []);
  const grid = el("div", { class: "engine-grid" });
  for (const e of list) {
    const isInstalled = e.installed || e.state === "installed";
    const item = el("div", { class: `engine-item ${isInstalled ? "installed" : ""}` });
    item.appendChild(el("h4", {}, e.name || e.id));
    item.appendChild(el("p", { class: "muted small" },
      `${e.category || ""} · ${e.license || "?"} · v${e.version || "?"}`));
    if (e.sources && e.sources.length) {
      item.appendChild(el("p", { class: "muted xsmall" },
        `${t("environments.sourceCount", { n: e.sources.length })}`));
    }
    const btn = el("button", { class: "btn small" },
      isInstalled ? t("environments.reinstall") : t("environments.installPkg"));
    btn.addEventListener("click", () => installEngine(e));
    item.appendChild(btn);
    grid.appendChild(item);
  }
  card.appendChild(grid);
}

async function installEngine(engine) {
  toast(t("environments.installingEngine", { engine: engine.name || engine.id }));
  try {
    const res = unwrap(await api.envInstallEngine({ id: engine.id }));
    toast(t("environments.installDone", { engine: engine.name, source: res.source_used }));
    const card = document.querySelector(".page-env .card:nth-of-type(3)");
    if (card) loadEngines(card);
  } catch (e) {
    toast(t("environments.installFailed", { engine: engine.name, err: e.message }), { kind: "err" });
  }
}

export function getSelectedPipMirrors() {
  return [...state.selectedPipMirrors]
    .map(id => KNOWN_PIP_MIRRORS.find(m => m.id === id)?.url)
    .filter(Boolean);
}
