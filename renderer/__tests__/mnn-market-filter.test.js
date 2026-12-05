// MNN 模型目录超过 180 条后，市场必须能在客户端搜索、按类型/体积筛选和排序。
"use strict";

import { test } from "node:test";
import assert from "node:assert/strict";
import { setupDom } from "./helpers/dom.js";

setupDom('<section id="pane-mnn" class="pane active"><div id="mnn-root"></div></section>');

// mnn.js 会读写 localStorage；给一个内存实现。
const store = new Map();
globalThis.localStorage = {
  getItem: (k) => (store.has(k) ? store.get(k) : null),
  setItem: (k, v) => store.set(k, String(v)),
  removeItem: (k) => store.delete(k),
  clear: () => store.clear(),
};

// 不让页面轮询定时器把 Node 测试进程挂住。
globalThis.setInterval = () => 0;
globalThis.clearInterval = () => {};

const models = [
  { id: "m1", repo: "taobao-mnn/Qwen3.5-0.8B-MNN", name: "Qwen3.5 0.8B", description: "small chat", category: "llm", size_gb: 0.55, live: true },
  { id: "m2", repo: "taobao-mnn/Qwen3.5-4B-MNN", name: "Qwen3.5 4B", description: "medium chat", category: "llm", size_gb: 2.8, live: true },
  { id: "m3", repo: "taobao-mnn/Qwen3-VL-2B-Instruct-MNN", name: "Qwen3 VL 2B", description: "vision chat", category: "vision", size_gb: 1.47, live: true },
  { id: "m4", repo: "taobao-mnn/LFM3-Omni-2B-MNN", name: "LFM3 Omni 2B", description: "audio and vision", category: "multimodal", size_gb: 1.71, live: true },
  { id: "m5", repo: "taobao-mnn/Qwen3.6-35B-A3B-MNN", name: "Qwen3.6 35B A3B", description: "large chat", category: "llm", size_gb: 20.5, live: true },
];

let chatPayload = null;
globalThis.window.kevrai = {
  mnnStatus: async () => ({ loaded: true, model_name: "Qwen3.5-2B-MNN" }),
  mnnLocal: async () => ({ models: [] }),
  mnnModels: async () => ({ models }),
  mnnDownloadStatus: async () => ({ active: false, status: "idle" }),
  convertCapabilities: async () => ({}),
  convertTasks: async () => ({ tasks: [], active: null }),
  mnnDownloadCancel: async () => ({}),
  pickImage: async () => "/tmp/vision-42.png",
  mnnChat: async (opts) => {
    chatPayload = opts;
    return { body: { text: "ok", elapsed_s: 1, speed_cps: 1 } };
  },
};

const { renderMnnPage } = await import("../modules/mnn.js");

function rows() {
  return [...document.querySelectorAll("#mnn-market .row")];
}
function names() {
  return rows().map((r) => (r.querySelector(".name").childNodes[0]?.textContent || "").trim());
}
function fire(el, type) {
  el.dispatchEvent(new window.Event(type, { bubbles: true }));
}

test("MNN market renders every model and filters by keyword/type/size", async () => {
  const root = document.getElementById("mnn-root");
  await renderMnnPage(root);
  assert.equal(rows().length, 5);
  assert.equal(document.getElementById("mnn-market-count").textContent, "mnn.marketCount");
  assert.equal(document.getElementById("mnn-market-clear").disabled, true);

  const search = document.getElementById("mnn-market-search");
  search.value = "Qwen3-VL";
  fire(search, "input");
  assert.deepEqual(names(), ["Qwen3 VL 2B"]);
  assert.equal(document.getElementById("mnn-market-clear").disabled, false);
  assert.equal(document.getElementById("mnn-market-count").textContent, "mnn.marketFiltered");

  document.getElementById("mnn-market-clear").click();
  assert.equal(rows().length, 5);
  assert.equal(document.getElementById("mnn-market-clear").disabled, true);

  const category = document.getElementById("mnn-market-category");
  category.value = "llm";
  fire(category, "change");
  assert.equal(rows().length, 3);
  assert.ok(names().every((n) => !n.includes("VL") && !n.includes("Omni")));

  document.getElementById("mnn-market-clear").click();
  const size = document.getElementById("mnn-market-size");
  size.value = "small";
  fire(size, "change");
  assert.deepEqual(names(), ["Qwen3.5 0.8B"]);

  size.value = "large";
  fire(size, "change");
  assert.deepEqual(names(), ["Qwen3.6 35B A3B"]);
});

test("MNN market sorts by size and keeps filters across re-render", async () => {
  const root = document.getElementById("mnn-root");
  await renderMnnPage(root);
  document.getElementById("mnn-market-clear").click();

  const sort = document.getElementById("mnn-market-sort");
  sort.value = "size-asc";
  fire(sort, "change");
  assert.deepEqual(names(), ["Qwen3.5 0.8B", "Qwen3 VL 2B", "LFM3 Omni 2B", "Qwen3.5 4B", "Qwen3.6 35B A3B"]);

  const category = document.getElementById("mnn-market-category");
  category.value = "llm";
  fire(category, "change");
  await renderMnnPage(root); // 模拟下载刷新 / 切页重渲染
  assert.equal(document.getElementById("mnn-market-category").value, "llm");
  assert.equal(rows().length, 3);
});

test("MNN page opens on market grid and switches to local/convert without scrolling", async () => {
  const root = document.getElementById("mnn-root");
  await renderMnnPage(root);
  assert.ok(document.getElementById("mnn-market").classList.contains("mnn-market-grid"));
  assert.equal(document.getElementById("mnn-tab-market").getAttribute("aria-selected"), "true");
  assert.equal(document.getElementById("mnn-view-market").hidden, false);
  assert.equal(document.getElementById("mnn-view-local").hidden, true);
  assert.equal(document.getElementById("mnn-view-convert").hidden, true);

  document.getElementById("mnn-tab-local").click();
  assert.equal(document.getElementById("mnn-view-market").hidden, true);
  assert.equal(document.getElementById("mnn-view-local").hidden, false);

  document.getElementById("mnn-tab-convert").click();
  assert.equal(document.getElementById("mnn-view-local").hidden, true);
  assert.equal(document.getElementById("mnn-view-convert").hidden, false);
  assert.equal(document.getElementById("mnn-tab-convert").getAttribute("aria-selected"), "true");

  document.getElementById("mnn-tab-market").click();
  assert.equal(document.getElementById("mnn-view-market").hidden, false);
});


test("MNN chat attaches a picked image and sends its path", async () => {
  const root = document.getElementById("mnn-root");
  await renderMnnPage(root);
  const btn = document.getElementById("mnn-chat-image");
  assert.ok(btn, "image button must exist when a model is loaded");
  btn.click();
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(document.getElementById("mnn-chat-attach").hidden, false);
  assert.equal(document.getElementById("mnn-chat-attach-name").textContent, "vision-42.png");

  const input = document.getElementById("mnn-chat-input");
  input.value = "图里是什么？";
  document.getElementById("mnn-chat-send").click();
  await new Promise((r) => setTimeout(r, 0));
  assert.deepEqual(chatPayload.images, ["/tmp/vision-42.png"]);
  assert.equal(chatPayload.prompt, "图里是什么？");
  assert.equal(document.getElementById("mnn-chat-attach").hidden, true);
});
