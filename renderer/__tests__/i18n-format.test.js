// renderer/__tests__/i18n-format.test.js — locale-aware formatting and
// localisation of backend error messages.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

import {
  registerDict, setLocale, formatDate, formatNumber, localizeServerMessage, t,
} from "../modules/i18n.js";

const here = new URL(".", import.meta.url);
registerDict("zh-CN", JSON.parse(readFileSync(new URL("../locales/zh-CN.json", here), "utf8")));
registerDict("en-US", JSON.parse(readFileSync(new URL("../locales/en-US.json", here), "utf8")));

test("formatDate follows the selected locale", async () => {
  const d = new Date(2026, 11, 2, 12, 0, 0);
  await setLocale("en-US");
  assert.equal(formatDate(d), "Dec 2");
  await setLocale("zh-CN");
  assert.match(formatDate(d), /12月2日/);
});

test("formatNumber follows the selected locale", async () => {
  await setLocale("en-US");
  assert.equal(formatNumber(1234567), "1,234,567");
  await setLocale("zh-CN");
  assert.equal(formatNumber(1234567), "1,234,567");
});

test("known backend Chinese errors are localised in English", async () => {
  await setLocale("en-US");
  assert.equal(localizeServerMessage("MNN 模型尚未加载"), "No MNN model is loaded yet.");
  assert.match(
    localizeServerMessage("GGUF 仓库枚举失败：timeout"),
    /^Failed to enumerate the GGUF repository: timeout$/,
  );
  assert.equal(localizeServerMessage("model foo/bar not found"), "model foo/bar not found");
});

test("unknown Chinese backend errors fall back to a generic English message", async () => {
  await setLocale("en-US");
  assert.equal(
    localizeServerMessage("某个还没映射的中文错误"),
    "The local service returned an error. Check the logs for details.",
  );
});

test("Chinese locale keeps the original backend message", async () => {
  await setLocale("zh-CN");
  assert.equal(localizeServerMessage("MNN 模型尚未加载"), "MNN 模型尚未加载");
});


test("t() selects English plural forms from count/n", async () => {
  await setLocale("en-US");
  assert.equal(t("market.count", { n: 1 }), "1 item");
  assert.equal(t("market.count", { n: 2 }), "2 items");
  assert.equal(t("market.count", { n: 0 }), "0 items");
  assert.equal(t("market.bottomReached", { n: 1 }), "End of results · 1 item total");
  assert.equal(t("embeddings.count", { n: 1 }), "Generated 1 vector");
  assert.equal(t("embeddings.count", { n: 5 }), "Generated 5 vectors");
});

test("t() keeps Chinese base strings without plural suffixes", async () => {
  await setLocale("zh-CN");
  assert.match(t("market.count", { n: 1 }), /1/);
  assert.match(t("market.count", { n: 3 }), /3/);
});
