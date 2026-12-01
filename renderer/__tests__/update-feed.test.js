// Update feed selection: mirrors are probed concurrently and the best
// measured source wins; HTML error pages never count as metadata.
import { test } from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const feed = require("../../electron/update-feed.js");

const META = "version: 4.18.3\nfiles:\n  - url: Kevrai-Omni-4.18.3-x86_64.AppImage\n";

function response(body, status = 200) {
  return { ok: status >= 200 && status < 300, status, text: async () => body };
}

test("candidates cover GitHub plus both mirrors on every platform", () => {
  for (const platform of ["linux", "win32", "darwin"]) {
    const list = feed.feedCandidates(platform);
    assert.equal(list.length, 3);
    assert.equal(list[0].host, "github.com");
    assert.ok(list.some((c) => c.host === "gh-proxy.com"));
    assert.ok(list.some((c) => c.host === "ghproxy.net"));
    assert.ok(list.every((c) => c.file === feed.metadataFileFor(platform)));
  }
  assert.deepEqual(feed.feedCandidates("freebsd"), []);
});

test("slow official feed loses to a fast mirror", async () => {
  const delays = { "github.com": 80, "gh-proxy.com": 5, "ghproxy.net": 160 };
  const fetchImpl = async (url) => {
    const host = new URL(url).hostname;
    await new Promise((r) => setTimeout(r, delays[host]));
    return response(META);
  };
  const picked = await feed.chooseUpdateFeed({ platform: "linux", fetchImpl });
  assert.equal(picked.best.host, "gh-proxy.com");
  assert.equal(picked.ranked.length, 3);
});

test("HTML error page is rejected, next mirror still usable", async () => {
  const fetchImpl = async (url) => {
    const host = new URL(url).hostname;
    if (host === "github.com") return response("<html>blocked</html>");
    return response(META);
  };
  const picked = await feed.chooseUpdateFeed({ platform: "win32", fetchImpl });
  assert.ok(picked.best);
  assert.notEqual(picked.best.host, "github.com");
  assert.equal(picked.failed.length, 1);
});

test("all feeds down returns null instead of throwing", async () => {
  const fetchImpl = async () => { throw new Error("ENETUNREACH"); };
  const picked = await feed.chooseUpdateFeed({ platform: "darwin", fetchImpl });
  assert.equal(picked.best, null);
  assert.equal(picked.failed.length, 3);
});

test("rankFeeds prefers throughput, then latency", () => {
  const ranked = feed.rankFeeds([
    { ok: true, host: "slow", speedBps: 100, ttfbMs: 50 },
    { ok: true, host: "fast", speedBps: 1000, ttfbMs: 80 },
    { ok: true, host: "same-fast-low-latency", speedBps: 1000, ttfbMs: 20 },
    { ok: false, host: "down" },
  ]);
  assert.equal(ranked[0].host, "same-fast-low-latency");
  assert.equal(ranked[1].host, "fast");
  assert.equal(ranked[2].host, "slow");
});
