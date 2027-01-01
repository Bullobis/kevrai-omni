// Pure helpers for resumable HTTP downloads used by the first-run sidecar
// runtime downloader.  Kept separate from Electron main so they can be tested
// with plain `node --test`.

"use strict";

function parseContentRange(value) {
  const m = /^bytes\s+(\d+)-(\d+)\/(\d+|\*)$/i.exec(String(value || "").trim());
  if (!m) return null;
  const start = Number(m[1]);
  const end = Number(m[2]);
  const total = m[3] === "*" ? null : Number(m[3]);
  if (!Number.isFinite(start) || !Number.isFinite(end) || end < start) return null;
  if (total !== null && (!Number.isFinite(total) || total <= end)) return null;
  return { start, end, total };
}

function resumePlan({ statusCode, existingSize = 0, contentRange = "", contentLength = 0 } = {}) {
  const have = Number(existingSize) > 0 ? Number(existingSize) : 0;
  const len = Number(contentLength) > 0 ? Number(contentLength) : 0;
  if (statusCode === 206) {
    const cr = parseContentRange(contentRange);
    if (!cr) return { ok: false, reason: "missing content-range" };
    if (cr.start !== have) return { ok: false, reason: "range start mismatch" };
    return {
      ok: true,
      append: true,
      offset: have,
      total: cr.total || (len > 0 ? have + len : 0),
    };
  }
  if (statusCode === 200) {
    return { ok: true, append: false, offset: 0, total: len };
  }
  if (statusCode === 416 && have > 0) {
    return { ok: true, complete: true, append: false, offset: have, total: have };
  }
  return { ok: false, reason: `HTTP ${statusCode}` };
}

function formatDownloadText(got, total, bytesPerSec, secondsLeft) {
  const mb = (n) => (n / 1048576).toFixed(1);
  const parts = [];
  if (total > 0) parts.push(`${mb(got)} / ${mb(total)} MB`);
  else parts.push(`${mb(got)} MB`);
  if (Number.isFinite(bytesPerSec) && bytesPerSec > 0) {
    parts.push(`${(bytesPerSec / 1048576).toFixed(1)} MB/s`);
  }
  if (Number.isFinite(secondsLeft) && secondsLeft > 0 && total > got) {
    const s = Math.ceil(secondsLeft);
    parts.push(s >= 60 ? `${Math.floor(s / 60)}m${String(s % 60).padStart(2, "0")}s` : `${s}s`);
  }
  return parts.join(" · ");
}

module.exports = { parseContentRange, resumePlan, formatDownloadText };
