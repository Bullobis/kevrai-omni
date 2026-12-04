// renderer/modules/i18n.js — 极简 i18n：嵌套 key、{param} 占位符、字典回退、DOM 绑定。
//
// 设计目标：
//   - 纯 ES module，零依赖，无构建步骤。
//   - 在 Node 下也可 import（DOM 相关函数做环境检测，不抛错），方便单元测试。
//   - 字典回退链：当前语言 → zh-CN（兜底）→ key 本身。
//   - 语言记忆：localStorage["kevrai-locale"]，默认 "zh-CN"。
//
// 浏览器里字典由 locales/<lang>.json 通过 fetch 加载（见 loadLocale）；
// Node/测试环境下可直接 registerDict(lang, obj) 注入字典。
"use strict";

const STORAGE_KEY = "kevrai-locale";
const FALLBACK = "zh-CN";
const DEFAULT_LOCALE = "zh-CN";

/** @type {Record<string, Record<string, any>>} */
const dicts = {};
let currentLocale = DEFAULT_LOCALE;
let readyPromise = null;

// ── 环境检测 ────────────────────────────────────────────────────────────────
const hasLocalStorage = (() => {
  try {
    return typeof localStorage !== "undefined";
  } catch (_) {
    return false;
  }
})();
const hasDocument = typeof document !== "undefined";
const hasFetch = typeof fetch === "function";

// ── 内部工具 ────────────────────────────────────────────────────────────────
/** 按点号路径取嵌套值，找不到返回 undefined。 */
function lookup(dict, path) {
  if (!dict || typeof dict !== "object") return undefined;
  const parts = String(path).split(".");
  let node = dict;
  for (const p of parts) {
    if (node && typeof node === "object" && p in node) node = node[p];
    else return undefined;
  }
  return node;
}

/** 把 "你好 {name}" 里的 {name} 用 params 替换；缺失占位符原样保留。 */
function interpolate(str, params) {
  if (!params || typeof params !== "object") return str;
  return String(str).replace(/\{(\w+)\}/g, (m, name) => {
    return Object.prototype.hasOwnProperty.call(params, name) ? String(params[name]) : m;
  });
}

// ── 公开 API ────────────────────────────────────────────────────────────────

/**
 * t(key, params?) — 取当前语言文案。
 * 回退：当前语言 → zh-CN → key 本身。params 用于 {name} 占位符替换。
 * 当 params 带 count 或 n 时，优先查 `${key}_${pluralCategory}`
 * （如 market.count_one / market.count_other），再回退到基础 key。
 */
export function t(key, params) {
  const lookupKey = (k) => {
    let value = lookup(dicts[currentLocale], k);
    if (value === undefined && currentLocale !== FALLBACK) {
      value = lookup(dicts[FALLBACK], k);
    }
    return value;
  };
  let raw = lookupKey(key);
  const count = params && (params.count !== undefined ? params.count : params.n);
  if (count !== undefined && Number.isFinite(Number(count))) {
    let category = "other";
    try {
      category = new Intl.PluralRules(currentLocale).select(Number(count));
    } catch (_) {}
    const plural = lookupKey(`${key}_${category}`)
      ?? lookupKey(`${key}_other`);
    if (plural !== undefined) raw = plural;
  }
  if (raw === undefined || raw === null) return String(key);
  if (typeof raw !== "string") raw = String(raw);
  return params ? interpolate(raw, params) : raw;
}


// 后端仍以中文 detail 返回错误。英文界面在展示前做一次本地化：
// 常见错误按模式翻译，未覆盖的中文错误回退为通用英文提示（原文进控制台日志）。
const SERVER_ERROR_PATTERNS = [
  [/^GGUF 仓库枚举失败[:：]\s*(.*)$/s, (m) => `Failed to enumerate the GGUF repository: ${m[1]}`],
  [/^GGUF 仓库 refs 枚举失败[:：]\s*(.*)$/s, (m) => `Failed to enumerate GGUF refs: ${m[1]}`],
  [/^MNN 模型尚未加载$/, () => "No MNN model is loaded yet."],
  [/^OCR 失败[:：]\s*(.*)$/s, (m) => `OCR failed: ${m[1]}`],
  [/^PP-OCRv6 需要 det_model 与 rec_model 同时提供$/, () => "PP-OCRv6 requires both det_model and rec_model."],
  [/^WebDAV 同步失败[:：]\s*(.*)$/s, (m) => `WebDAV sync failed: ${m[1]}`],
  [/^data URL 解码失败[:：]\s*(.*)$/s, (m) => `Failed to decode the data URL: ${m[1]}`],
  [/^entry_id 与 repo 只能提供一项$/, () => "Provide either entry_id or repo, not both."],
  [/^entry_id 与 repo 至少提供一项$/, () => "Provide entry_id or repo."],
  [/^image_b64 解码失败[:：]\s*(.*)$/s, (m) => `Failed to decode image_b64: ${m[1]}`],
  [/^image_path 与 image_b64 至少提供一项$/, () => "Provide image_path or image_b64."],
  [/^invalid repo: (.*?)（须为 owner\/name 格式）$/s, (m) => `Invalid repo ${m[1]}: expected owner/name.`],
  [/^messages 不能为空$/, () => "messages cannot be empty."],
  [/^messages 中没有可用内容$/, () => "messages contains no usable content."],
  [/^model_choices 必须是对象$/, () => "model_choices must be an object."],
  [/^prompt 不能为空（图生图可只给图片）$/, () => "prompt is required (image-to-image may provide only an image)."],
  [/^prompt 不能为空$/, () => "prompt is required."],
  [/^stem not found（允许的格式：(.*?)）$/s, (m) => `Audio stem not found (allowed formats: ${m[1]}).`],
  [/^vLLM 调用失败[:：]\s*(.*)$/s, (m) => `vLLM call failed: ${m[1]}`],
  [/^(.+) 文件不存在[:：]\s*(.*)$/s, (m) => `${m[1]} file not found: ${m[2]}`],
  [/^分镜生成失败[:：]\s*(.*)$/s, (m) => `Storyboard generation failed: ${m[1]}`],
  [/^剧本生成失败[:：]\s*(.*)$/s, (m) => `Script generation failed: ${m[1]}`],
  [/^加载失败[:：]\s*(.*)$/s, (m) => `Load failed: ${m[1]}`],
  [/^图片不存在[:：]\s*(.*)$/s, (m) => `Image not found: ${m[1]}`],
  [/^头脑风暴失败[:：]\s*(.*)$/s, (m) => `Brainstorm failed: ${m[1]}`],
  [/^媒体下载失败[:：]\s*(.*)$/s, (m) => `Media download failed: ${m[1]}`],
  [/^尚未选择可用的本地大脑模型.*$/s, () => "No local brain model selected. Choose one on the AI Agent page first."],
  [/^已有 MNN 模型下载任务进行中$/, () => "An MNN model download is already in progress."],
  [/^恢复失败[:：]\s*(.*)$/s, (m) => `Restore failed: ${m[1]}`],
  [/^推理失败[:：]\s*(.*)$/s, (m) => `Inference failed: ${m[1]}`],
  [/^枚举文件失败[:：]\s*(.*)$/s, (m) => `File enumeration failed: ${m[1]}`],
  [/^渲染计划失败[:：]\s*(.*)$/s, (m) => `Plan rendering failed: ${m[1]}`],
  [/^源路径不存在[:：]\s*(.*)$/s, (m) => `Source path not found: ${m[1]}`],
  [/^缺少 script 对象$/, () => "Missing the script object."],
  [/^缺少 storyboard 对象$/, () => "Missing the storyboard object."],
  [/^获取剧作方法论失败[:：]\s*(.*)$/s, (m) => `Failed to load the dramaturgy guide: ${m[1]}`],
  [/^获取短剧选项失败[:：]\s*(.*)$/s, (m) => `Failed to load short-drama options: ${m[1]}`],
  [/^该模型已下载[:：]\s*(.*)$/s, (m) => `This model is already downloaded: ${m[1]}`],
  [/^输出路径必须位于模型目录内[:：]\s*(.*)$/s, (m) => `The output path must be inside the model directory: ${m[1]}`],
  [/^输出路径非法[:：]\s*(.*)$/s, (m) => `Invalid output path: ${m[1]}`],
  [/^model (.+) not found$/, (m) => `Model ${m[1]} not found.`],
  [/^.*未安装.*$/, () => "The required component is not installed."],
  [/^.*超时.*$/, () => "The operation timed out."],
  [/^.*不支持.*$/, () => "This operation is not supported."],
  [/^.*权限.*$/, () => "Permission denied."],
  [/^.*显存.*$/, () => "Not enough VRAM for this operation."],
  [/^.*内存.*$/, () => "Not enough memory for this operation."],
  [/^.*网络.*$/, () => "Network request failed."],
  [/^.*不存在.*$/, () => "The requested resource was not found."],
];

/** localizeServerMessage(msg) — 英文界面下把后端中文错误转成英文。 */
export function localizeServerMessage(msg) {
  const text = String(msg == null ? "" : msg);
  if (currentLocale !== "en-US" || !/[\u4e00-\u9fff]/.test(text)) return text;
  for (const [re, fn] of SERVER_ERROR_PATTERNS) {
    const m = re.exec(text);
    if (m) return fn(m);
  }
  return t("api.serverErrorGeneric");
}

/** 注册/覆盖某语言字典（合并式：浅合并到已有 dict 上）。测试与浏览器启动都可用。 */
export function registerDict(lang, dict) {
  if (!lang || !dict || typeof dict !== "object") return;
  if (!dicts[lang]) dicts[lang] = {};
  Object.assign(dicts[lang], dict);
}

/**
 * setLocale(lang) — 切换语言。会写 localStorage（若可用）。
 * 浏览器下若该语言字典尚未加载，会触发 fetch 加载；返回 Promise 表示加载完成。
 * 切换后自动重新 bindI18n(document)。
 */
export function setLocale(lang) {
  if (!lang) return Promise.resolve();
  currentLocale = lang;
  if (hasLocalStorage) {
    try { localStorage.setItem(STORAGE_KEY, lang); } catch (_) {}
  }
  const p = dicts[lang] ? Promise.resolve() : loadLocale(lang);
  return p.then(() => {
    if (hasDocument) {
      try { bindI18n(document); } catch (_) {}
    }
    // 通知外部（如命令面板标签重渲染）
    if (hasDocument && typeof window !== "undefined") {
      try { window.dispatchEvent(new CustomEvent("kevrai:locale-changed", { detail: { locale: lang } })); } catch (_) {}
    }
  });
}


/** formatNumber(n) — 按当前语言格式化数字（千分位等）。 */
export function formatNumber(n) {
  const v = Number(n);
  if (!Number.isFinite(v)) return String(n == null ? "" : n);
  try {
    return new Intl.NumberFormat(currentLocale).format(v);
  } catch (_) {
    return String(v);
  }
}

/** formatDate(value, opts?) — 按当前语言格式化日期，默认月日。 */
export function formatDate(value, opts) {
  const d = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(d.getTime())) return "";
  const options = opts || { month: "short", day: "numeric" };
  try {
    return new Intl.DateTimeFormat(currentLocale, options).format(d);
  } catch (_) {
    return d.toISOString().slice(0, 10);
  }
}

/** getLocale() — 当前语言。 */
export function getLocale() {
  return currentLocale;
}

/**
 * loadLocale(lang) — 浏览器下 fetch locales/<lang>.json 并注册。
 * Node 下无 fetch 时返回 resolved（调用方应改用 registerDict）。
 */
export function loadLocale(lang) {
  if (dicts[lang]) return Promise.resolve(dicts[lang]);
  if (!hasFetch || !hasDocument) return Promise.resolve(null);
  // locales/ 与 modules/ 同级：renderer/locales/<lang>.json
  const url = new URL("../locales/" + lang + ".json", import.meta.url).href;
  return fetch(url)
    .then((r) => { if (!r.ok) throw new Error("locale " + lang + " HTTP " + r.status); return r.json(); })
    .then((dict) => { registerDict(lang, dict); return dict; })
    .catch(() => null);
}

/**
 * bindI18n(root) — 扫描 root 下所有 [data-i18n] / [data-i18n-*] 并本地化。
 *   <span data-i18n="settings.title"></span>           → textContent = t(...)
 *   <input data-i18n-placeholder="search.placeholder"> → placeholder = t(...)
 * 任何 data-i18n-<attr> 形式都会把 <attr> 当作元素属性名写入。
 * 无 DOM 环境时静默返回。
 */
export function bindI18n(root) {
  if (!hasDocument) return;
  const scope = root || document;
  // 扫描 scope 下所有元素，按属性分发：
  //   data-i18n="key"            → textContent = t(key)
  //   data-i18n-<attr>="key"     → <attr> = t(key)
  // （用通配 "*" 而不是 [data-i18n]，否则只有 data-i18n-placeholder 的元素会被漏掉。）
  const nodes = scope.querySelectorAll ? scope.querySelectorAll("*") : [scope];
  const list = (scope === document) ? [document, ...Array.from(nodes)] : Array.from(nodes);
  for (const el of list) {
    if (!el.attributes) continue;
    // getAttributeNames() 在真实浏览器返回 ["data-i18n", ...]；
    // Node mock 下兜底用 Object.keys(attributes)。
    const names = typeof el.getAttributeNames === "function"
      ? el.getAttributeNames()
      : Object.keys(el.attributes);
    for (const name of names) {
      const key = el.getAttribute(name);
      if (!key) continue;
      if (name === "data-i18n") {
        el.textContent = t(key);
      } else {
        const m = /^data-i18n-([\w-]+)$/.exec(name);
        if (m) el.setAttribute(m[1], t(key));
      }
    }
  }
}

/**
 * initI18n() — 浏览器启动入口：读 localStorage 偏好 → 加载 zh-CN 兜底 → 加载当前语言 → bind。
 * 返回 Promise。Node 下调用是安全的（无 DOM/fetch 时直接 resolve）。
 */
export function initI18n() {
  let stored = DEFAULT_LOCALE;
  if (hasLocalStorage) {
    try { stored = localStorage.getItem(STORAGE_KEY) || DEFAULT_LOCALE; } catch (_) {}
  }
  currentLocale = stored;
  const chain = [];
  if (stored !== FALLBACK) chain.push(loadLocale(FALLBACK));
  chain.push(loadLocale(stored));
  readyPromise = Promise.all(chain).then(() => {
    if (hasDocument) bindI18n(document);
  });
  return readyPromise;
}

// 模块加载时若在浏览器里，自动读 localStorage（不自动 fetch，由 initI18n 触发）。
if (hasLocalStorage) {
  try {
    const s = localStorage.getItem(STORAGE_KEY);
    if (s) currentLocale = s;
  } catch (_) {}
}
