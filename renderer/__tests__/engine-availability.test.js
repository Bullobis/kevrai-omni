// Engine-market rows must say what they can actually do: run in the app,
// need an external service, or not run yet. And a "connect" action must take
// the user to the external service card with the default address prefilled,
// instead of leaving them to guess a port.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const read = (p) => readFileSync(join(here, "..", p), "utf8");
const engines = read("modules/engines.js");
const api = read("modules/api.js");
const preload = read("../electron/preload.js");
const main = read("../electron/main.js");
const css = read("styles/ui-refresh.css");

test("engine rows render the availability pill and the external hint", () => {
  assert.match(engines, /const av = e\.availability \|\| null;/);
  assert.match(engines, /engines\.engineAvailNative/);
  assert.match(engines, /engines\.engineAvailExternal/);
  assert.match(engines, /engines\.engineAvailUnsupported/);
  // 扫描到本机服务后同一行改显示"本机已检测到"
  assert.match(engines, /av\.local_url[\s\S]{0,160}engineAvailLocal/);
});

test("external engines offer Connect instead of only Install", () => {
  assert.match(engines, /data-action="connect"/);
  assert.match(engines, /engines\.installExternal/);
  assert.match(engines, /av\.local_url \|\| av\.default_url/);
  assert.match(engines, /#external-runtime-card/);
});

test("local scan is wired end to end", () => {
  assert.match(api, /externalScan: wrap\("externalScan"/);
  assert.match(preload, /api:engines:external-scan/);
  assert.match(main, /\/api\/engines\/external-scan/);
  assert.match(engines, /api\.externalScan\(true\)/);
  // 扫描结果逐条给"使用"按钮，填地址 + 保存
  assert.match(engines, /engines\.externalUse[\s\S]{0,300}url\.value = hit\.url/);
  assert.match(css, /\.external-runtime-found/);
});

test("hybrid card exposes the v1.2.0 controls", () => {
  assert.match(engines, /hyb-maxpos/);
  assert.match(engines, /hyb-lookup/);
  assert.match(engines, /feats\.kv_cache/);
});