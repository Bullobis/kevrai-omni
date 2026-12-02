// renderer/__tests__/i18n-completeness.test.js — 防止中英文案再次漂移。
//
// 校验四件事：
//   1. zh-CN / en-US 的 key 集合完全一致；
//   2. 英文词典里不残留中文（仅允许刻意双语的三条）；
//   3. 同一 key 的 {placeholder} 集合一致；
//   4. index.html 里所有 data-i18n* 引用的 key 都存在。
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const here = new URL(".", import.meta.url);
const zh = JSON.parse(readFileSync(new URL("../locales/zh-CN.json", here), "utf8"));
const en = JSON.parse(readFileSync(new URL("../locales/en-US.json", here), "utf8"));
const html = readFileSync(new URL("../index.html", here), "utf8");

function flatten(obj, prefix = "", out = {}) {
  for (const [k, v] of Object.entries(obj)) {
    const path = prefix ? `${prefix}.${k}` : k;
    if (v && typeof v === "object" && !Array.isArray(v)) flatten(v, path, out);
    else out[path] = String(v);
  }
  return out;
}

const zhFlat = flatten(zh);
const enFlat = flatten(en);

const BILINGUAL_KEYS = new Set([
  "settings.language",   // “Language / 语言”
  "settings.zhCN",       // “简体中文”
  "cmdpal.actions.switchLocale", // “Switch language / 切换语言”
]);

function placeholders(s) {
  return [...String(s).matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort().join(",");
}

test("zh-CN and en-US expose exactly the same key set", () => {
  const zhKeys = Object.keys(zhFlat).sort();
  const enKeys = Object.keys(enFlat).sort();
  assert.deepEqual(enKeys, zhKeys);
});

test("no English value is empty", () => {
  for (const [k, v] of Object.entries(enFlat)) {
    assert.ok(v.trim().length > 0, `empty translation: ${k}`);
  }
});

test("English dictionary has no leftover Chinese", () => {
  const bad = Object.entries(enFlat).filter(
    ([k, v]) => /[\u4e00-\u9fff]/.test(v) && !BILINGUAL_KEYS.has(k),
  );
  assert.deepEqual(bad.map(([k]) => k), []);
});

test("placeholders match between languages", () => {
  for (const [k, v] of Object.entries(zhFlat)) {
    assert.equal(placeholders(enFlat[k]), placeholders(v), `placeholder drift: ${k}`);
  }
});

test("every data-i18n key used by index.html exists in both dictionaries", () => {
  const keys = new Set(
    [...html.matchAll(/data-i18n(?:-[\w-]+)?="([^"]+)"/g)].map((m) => m[1]),
  );
  assert.ok(keys.size > 300, `suspiciously few i18n bindings: ${keys.size}`);
  const missing = [...keys].filter((k) => !(k in zhFlat) || !(k in enFlat));
  assert.deepEqual(missing, []);
});

test("index.html has no untagged Chinese in static markup", () => {
  const stripped = html
    .replace(/<script[\s\S]*?<\/script>/g, "")
    .replace(/<style[\s\S]*?<\/style>/g, "")
    .replace(/<!--[\s\S]*?-->/g, "");
  const bad = stripped.split("\n").filter(
    (line) => /[\u4e00-\u9fff]/.test(line) && !line.includes("data-i18n"),
  );
  assert.deepEqual(bad.map((l) => l.trim()), []);
});
