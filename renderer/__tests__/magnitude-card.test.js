// Static regression: the Magnitude card must stay wired to the same IPC names.
// No DOM here — this catches renames that would silently drop the card.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const here = new URL(".", import.meta.url);
const read = (p) => readFileSync(new URL(p, here), "utf8");
const engines = read("../modules/engines.js");
const api = read("../modules/api.js");

test("engines.js mounts one Magnitude card and probes status", () => {
  assert.match(engines, /card\.id = "magnitude-runtime-card"/);
  assert.match(engines, /mountMagnitudeCard\(\)/);
  assert.match(engines, /api\.magnitudeStatus\(/);
  assert.match(engines, /api\.magnitudePlan\(/);
  assert.match(engines, /api\.magnitudeConfig\(/);
});

test("api.js exposes every Magnitude call used by the card", () => {
  for (const name of ["magnitudeStatus", "magnitudeConfig", "magnitudeModels", "magnitudePlan"]) {
    assert.match(api, new RegExp(`${name}:\\s*wrap\\("${name}"`));
  }
});
