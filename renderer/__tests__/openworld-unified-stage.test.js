// 世界实验室统一运行时回归：三个子页必须共用一块 canvas 和一套 WorldStage，
// 不允许再退回三套独立 WebGL 查看器。
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, resolve } from "node:path";

const here = dirname(fileURLToPath(import.meta.url));
const html = readFileSync(resolve(here, "../index.html"), "utf8");
const ui = readFileSync(resolve(here, "../modules/openworld.js"), "utf8");
const stage = readFileSync(resolve(here, "../modules/openworld-world3d.js"), "utf8");

test("只有一个统一世界画布，三个子页不再各自建 canvas", () => {
  assert.equal((html.match(/id="ow-stage-canvas"/g) || []).length, 1);
  assert.ok(html.includes('id="ow-host-world"'));
  assert.ok(html.includes('id="ow-host-rig"'));
  assert.ok(html.includes('id="ow-host-street"'));
  for (const old of ["ow-world-canvas", "ow-rig-canvas", "ow-street-canvas"]) {
    assert.ok(!html.includes(`id="${old}"`), `${old} 应已删除`);
  }
});

test("前端只实例化一个 WorldStage，并用 moveWorldCanvas 在子页间移动", () => {
  assert.equal((ui.match(/new rigMod\.WorldStage\(/g) || []).length, 1);
  assert.ok(ui.includes("function moveWorldCanvas"));
  assert.ok(ui.includes('moveWorldCanvas("world")'));
  assert.ok(!ui.includes("new PointCloudViewer"));
  assert.ok(!ui.includes("new PanoViewer"));
});

test("同一个舞台支持世界、点云、外部场景和全景四种呈现", () => {
  for (const marker of [
    'this.presentation = "world"',
    'setPresentation(mode)',
    'async loadPanorama(url)',
    'loadPoints(positions, colors)',
    'setPointAvatar(positions, colors)',
    'setAutoRotate(on)',
  ]) {
    assert.ok(stage.includes(marker), `缺少 ${marker}`);
  }
});
