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
                      "hybridRecommend", "hybridGenerate", "hybridBench", "hybridChat"]) {
    assert.match(engines, new RegExp(`api\\.${name}\\(`), `${name} must be called`);
  }
});

test("api.js and preload expose the same hybrid surface as the renderer uses", () => {
  for (const name of ["hybridStatus", "hybridConfig", "hybridSimulate", "hybridSweep",
                      "hybridRecommend", "hybridGenerate", "hybridBench", "hybridModels",
                      "hybridChat"]) {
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

test("v1.1.0 chat: the card switches controls per model kind and wires the chat route", () => {
  // A Qwen container and the char-level MoE share the card but not the controls.
  assert.match(engines, /api\.hybridChat\(/);
  assert.match(engines, /data-chat=/);
  assert.match(engines, /function applyMode\(\)/);
  assert.match(engines, /benchBtn\.hidden = chatMode/);
  assert.match(engines, /hyb-devlayers/);
  // main.js gives Qwen the long timeout it needs (CPU ~1 tok/s).
  assert.match(main, /api:hybrid:chat/);
  assert.match(main, /api:hybrid:chat[\s\S]{0,200}timeoutMs: 300_000/);
  // The chat prompt (ChatML) and dev_layers survive to the request body.
  assert.match(engines, /dev_layers: Math\.min\(Math\.max\(num\("#hyb-devlayers"\)/);
  // layers: 24 layers peaks ~3.3 GB RSS and was OOM-killed on the 4 GB box.
  // hybrid-engine v1.2.0 fixed the float64 leak (24 layers ≈ 12-16 tok/s,
  // ~2.3 GB RSS), so the 4 GB machine keeps the 24-layer default again.
  assert.match(engines, /navigator\.deviceMemory[\s\S]{0,120}<= 4[\s\S]{0,80}devLayersInput\.value = "24"/);
  assert.match(engines, /hyb-maxpos/);
  assert.match(engines, /lookup: Math\.min\(Math\.max\(num\("#hyb-lookup"\)/);
  assert.match(engines, /engine_dir: dir\.value\.trim\(\)[\s\S]{0,120}model: modelSel\.value[\s\S]{0,60}prompt: promptInput\.value/);
});

test("v1.1.0 serve: the OpenAI-compatible server is probed and can be set as external runtime", () => {
  assert.match(engines, /api\.vllmModels\(/);
  assert.match(engines, /hybrid-serve-probe/);
  assert.match(engines, /hybrid-serve-use/);
  assert.match(engines, /api\.vllmConfig\(\{ base_url: base \}\)/);
  assert.match(zh.hybridServeTitle, /runtime\.serve/);
  assert.match(en.hybridServeTitle, /runtime\.serve/);
  assert.match(zh.hybridServeHint, /\/v1\/chat\/completions/);
  assert.match(en.hybridServeHint, /\/v1\/chat\/completions/);
});

test("v1.1.0 wording: the real half is a real model, the simulator stays labelled", () => {
  assert.match(zh.hybridRealHint, /Qwen2\.5-0\.5B/);
  assert.match(en.hybridRealHint, /Qwen2\.5-0\.5B/);
  assert.match(zh.hybridChatStats, /实测/);
  assert.match(en.hybridChatStats, /measured/);
  assert.match(zh.hybridChatBtn, /Qwen/);
  // Release version comes from the changelog name, not the stale module field.
  assert.match(engines, /status\.release \|\| status\.runtime_version/);
});

test("v1.6–v1.10 35B MoE: weights drive availability and the chat route is wired", () => {
  // The card asks status for moe35 readiness, never shows a dead button, and
  // only shows the form when a GPTQ-Int4 checkpoint was actually found.
  assert.match(engines, /id="hybrid-moe35"/);
  assert.match(engines, /function paintMoe35\(status\)/);
  assert.match(engines, /modalities\.moe35/);
  assert.match(engines, /moeChatBox\.hidden = false/);
  assert.match(engines, /api\.hybridMoeChat\(/);
  assert.match(engines, /engine_kind: kind/);
  assert.match(engines, /act8: kind === "qwen4moe"/);
  assert.match(engines, /prefetch: true/);
  // Only Qwen4 exposes --act8 / --mtp (v1.9.0).
  assert.match(engines, /moeAct8Row\.hidden = k !== "qwen4moe"/);
  assert.match(engines, /moeMtpRow\.hidden = k !== "qwen4moe"/);
  for (const name of ["hybridMoeChat"]) {
    assert.match(api, new RegExp(`${name}:\\s*wrap\\("${name}"`), `${name} wrap`);
    assert.match(preload, new RegExp(`${name}:\\s*\\(`), `${name} preload`);
  }
  assert.match(main, /api:hybrid:moe-chat/);
  assert.match(main, /api:hybrid:moe-chat[\s\S]{0,160}timeoutMs: 900_000/);
  assert.ok(zh.hybridMoeHint.includes("QWEN35MOE_DIR"));
  assert.ok(en.hybridMoeHint.includes("QWEN35MOE_DIR"));
  assert.ok(zh.hybridMoeHint.includes("QWEN4MOE_DIR"));
  assert.ok(zh.hybridMoeStats.includes("tok/s") && en.hybridMoeStats.includes("tok/s"));
});
