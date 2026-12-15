// Static regression: the hybrid-engine card must stay wired to the same IPC
// names, and must keep telling the user it is a simulation. No DOM here.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const here = new URL(".", import.meta.url);
const read = (p) => readFileSync(new URL(p, here), "utf8");
const engines = read("../modules/engines.js");
const api = read("../modules/api.js");
const preload = read("../../electron/preload.js");
const main = read("../../electron/main.js");
const zh = JSON.parse(read("../locales/zh-CN.json")).engines;
const en = JSON.parse(read("../locales/en-US.json")).engines;

test("engines.js mounts one hybrid card and calls every route it shows", () => {
  assert.match(engines, /card\.id = "hybrid-runtime-card"/);
  assert.match(engines, /mountHybridCard\(\)/);
  for (const name of ["hybridStatus", "hybridConfig", "hybridSimulate", "hybridSweep",
                      "hybridRecommend", "hybridGenerate", "hybridBench"]) {
    assert.match(engines, new RegExp(`api\\.${name}\\(`), `${name} must be called`);
  }
});

test("api.js and preload expose the same hybrid surface as the renderer uses", () => {
  for (const name of ["hybridStatus", "hybridConfig", "hybridSimulate", "hybridSweep",
                      "hybridRecommend", "hybridGenerate", "hybridBench", "hybridModels"]) {
    assert.match(api, new RegExp(`${name}:\\s*wrap\\("${name}"`), `${name} wrap`);
    assert.match(preload, new RegExp(`${name}:\\s*\\(`), `${name} preload`);
  }
});

test("main.js registers the IPC channels with long timeouts", () => {
  const block = main.slice(main.indexOf('ipcMain.handle("api:hybrid:status"'));
  assert.match(block, /api:hybrid:simulate/);
  assert.match(block, /timeoutMs: 180_000/);
  assert.match(block, /timeoutMs: 600_000/);
  assert.match(block, /encodeURIComponent\(engineDir\)/);
});

test("the bench verdict refuses to call a slower spec config a win", () => {
  assert.match(engines, /p\.pays_off/);
  assert.match(zh.hybridBenchNoGain, /没有净收益/);
  assert.match(en.hybridBenchNoGain, /does not pay/);
});

test("the card keeps the real engine and the simulator labelled apart", () => {
  // v1.0.0: two halves, two labels. A real run must never be shown as simulated.
  assert.match(zh.hybridRealTitle, /真引擎/);
  assert.match(zh.hybridGenStats, /实测/);
  assert.match(en.hybridGenStats, /measured/);
  assert.match(zh.hybridHint, /仿真/);
  assert.match(en.hybridHint, /simulat/i);
  assert.ok(zh.hybridSimResult.includes("tok/s"));
  assert.ok(en.hybridSimResult.includes("tok/s"));
});
