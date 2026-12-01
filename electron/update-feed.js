// electron/update-feed.js — pick a reachable, fast update feed.
//
// electron-builder publishes update metadata (latest.yml / latest-linux.yml /
// latest-mac.yml) on GitHub Releases. GitHub itself is often slow or blocked
// in mainland China, so electron-updater's default GitHub provider can hang
// for a minute and then fail even though the same files are one mirror away.
//
// This module probes the official URL and the GitHub mirrors in parallel,
// validates that the response really is update metadata (not an HTML error
// page), and returns the best base URL for a generic provider. It is pure
// Node (no electron imports) so it can be unit-tested.

"use strict";

const METADATA_FILE = {
  win32: "latest.yml",
  linux: "latest-linux.yml",
  darwin: "latest-mac.yml",
};

const REPO = "Bullobis/kevrai-omni";
const GITHUB_BASE = `https://github.com/${REPO}/releases/latest/download`;

// Mirrors are prefixes around the full GitHub URL, same scheme the engine
// downloader uses. Order here is only a fallback hint; ranking is measured.
const MIRROR_PREFIXES = ["", "https://gh-proxy.com/", "https://ghproxy.net/"];

function metadataFileFor(platform) {
  return METADATA_FILE[platform] || null;
}

function feedCandidates(platform) {
  const file = metadataFileFor(platform);
  if (!file) return [];
  const seen = new Set();
  const out = [];
  for (const prefix of MIRROR_PREFIXES) {
    const base = `${prefix}${GITHUB_BASE}/`.replace(/([^:])\/{2,}/g, "$1/");
    if (seen.has(base)) continue;
    seen.add(base);
    out.push({ base, file, host: new URL(base).hostname });
  }
  return out;
}

async function probeFeed(candidate, { fetchImpl = fetch, timeoutMs = 5000 } = {}) {
  const url = candidate.base + candidate.file;
  const started = Date.now();
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetchImpl(url, {
      method: "GET",
      redirect: "follow",
      signal: controller.signal,
      headers: { "User-Agent": "KevraiOmni-updater" },
    });
    const ttfbMs = Date.now() - started;
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const text = await res.text();
    // A captive portal / proxy error page returns 200 with HTML. Only accept
    // something that actually looks like electron-builder metadata.
    if (!/^\s*version\s*:/m.test(text)) throw new Error("not update metadata");
    const elapsedMs = Math.max(1, Date.now() - started);
    return {
      ...candidate,
      ok: true,
      ttfbMs,
      bytes: text.length,
      speedBps: text.length / (elapsedMs / 1000),
      version: (text.match(/^\s*version\s*:\s*(\S+)/m) || [])[1] || "",
    };
  } catch (e) {
    return {
      ...candidate,
      ok: false,
      error: e && e.name === "AbortError" ? "timeout" : String((e && e.message) || e),
    };
  } finally {
    clearTimeout(timer);
  }
}

// Same shape as the engine mirror ranker: speed matters most, latency breaks
// ties, and both are normalised against the best candidate in this run.
function rankFeeds(results) {
  const ok = results.filter((r) => r.ok);
  if (!ok.length) return [];
  const maxSpeed = Math.max(...ok.map((r) => r.speedBps), 1);
  const minTtfb = Math.max(1, Math.min(...ok.map((r) => r.ttfbMs)));
  const score = (r) => 0.5 * (r.speedBps / maxSpeed) + 0.5 * (minTtfb / r.ttfbMs);
  return ok.slice().sort((a, b) =>
    score(b) - score(a) || b.speedBps - a.speedBps || a.ttfbMs - b.ttfbMs);
}

async function chooseUpdateFeed({ platform = process.platform, fetchImpl = fetch, timeoutMs = 5000 } = {}) {
  const candidates = feedCandidates(platform);
  if (!candidates.length) return null;
  const results = await Promise.all(
    candidates.map((c) => probeFeed(c, { fetchImpl, timeoutMs })));
  const ranked = rankFeeds(results);
  return {
    best: ranked[0] || null,
    ranked,
    failed: results.filter((r) => !r.ok),
  };
}

module.exports = {
  METADATA_FILE,
  GITHUB_BASE,
  metadataFileFor,
  feedCandidates,
  probeFeed,
  rankFeeds,
  chooseUpdateFeed,
};
