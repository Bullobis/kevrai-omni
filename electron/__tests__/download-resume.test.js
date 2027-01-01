"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { parseContentRange, resumePlan, formatDownloadText } = require("../download-resume");

test("parseContentRange parses partial and unknown-total ranges", () => {
  assert.deepEqual(parseContentRange("bytes 100-199/1000"), { start: 100, end: 199, total: 1000 });
  assert.deepEqual(parseContentRange("bytes 5-9/*"), { start: 5, end: 9, total: null });
  assert.equal(parseContentRange("bytes */1000"), null);
  assert.equal(parseContentRange("bytes 9-5/1000"), null);
});

test("resumePlan accepts a matching 206 range and rejects mismatches", () => {
  const good = resumePlan({ statusCode: 206, existingSize: 100, contentRange: "bytes 100-199/1000", contentLength: 900 });
  assert.deepEqual(good, { ok: true, append: true, offset: 100, total: 1000 });
  const bad = resumePlan({ statusCode: 206, existingSize: 100, contentRange: "bytes 0-199/1000", contentLength: 900 });
  assert.equal(bad.ok, false);
  assert.equal(bad.reason, "range start mismatch");
});

test("resumePlan restarts on 200 and treats 416 at existing size as complete", () => {
  assert.deepEqual(resumePlan({ statusCode: 200, existingSize: 100, contentLength: 1000 }),
    { ok: true, append: false, offset: 0, total: 1000 });
  assert.deepEqual(resumePlan({ statusCode: 416, existingSize: 1000 }),
    { ok: true, complete: true, append: false, offset: 1000, total: 1000 });
});

test("formatDownloadText shows size, speed and remaining time", () => {
  const text = formatDownloadText(157287000, 164963422, 20 * 1048576, 1.4);
  assert.match(text, /150\.0 \/ 157\.3 MB/);
  assert.match(text, /20\.0 MB\/s/);
  assert.match(text, /2s/);
  assert.equal(formatDownloadText(1048576, 0, 0, NaN), "1.0 MB");
});
