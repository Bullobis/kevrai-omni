// renderer/__tests__/openworld-rig.test.js — 骨骼角色纯逻辑。
import { test } from "node:test";
import assert from "node:assert/strict";

import {
  RIG_CLIPS, RIG_PARTS, RIG_PART_BY_BONE, RIG_SPEED,
  cameraRig, facingFromInput, pantsColorFromPrompt, partColorsFromSpec, pickClip, stepRigPlayer,
} from "../modules/openworld-rig-logic.js";
import { parseCharacterSpec } from "../modules/openworld-logic.js";

test("每个部位至少被一根骨骼覆盖", () => {
  const covered = new Set(Object.values(RIG_PART_BY_BONE));
  for (const part of RIG_PARTS) assert.ok(covered.has(part), `缺少部位 ${part}`);
});

test("按速度选动作：静止 Idle，走路 Walk，快跑 Run", () => {
  assert.equal(pickClip(0), RIG_CLIPS.idle);
  assert.equal(pickClip(0.05), RIG_CLIPS.idle);
  assert.equal(pickClip(RIG_SPEED.walk), RIG_CLIPS.walk);
  assert.equal(pickClip(RIG_SPEED.run), RIG_CLIPS.run);
  assert.equal(pickClip(-3), RIG_CLIPS.run, "速度取绝对值");
});

test("没有输入时角色不动，速度为 0", () => {
  const p = stepRigPlayer({ x: 1, z: 2, yaw: 0 }, {}, 0.05);
  assert.equal(p.x, 1);
  assert.equal(p.z, 2);
  assert.equal(p.moving, false);
  assert.equal(p.speed, 0);
});

test("W 向前走，Shift 快跑更快，斜向不超速", () => {
  const walk = stepRigPlayer({ x: 0, z: 0, yaw: 0 }, { w: true }, 0.05);
  const run = stepRigPlayer({ x: 0, z: 0, yaw: 0 }, { w: true, shift: true }, 0.05);
  const diag = stepRigPlayer({ x: 0, z: 0, yaw: 0 }, { w: true, d: true }, 0.05);
  assert.ok(walk.z < 0, "yaw=0 时前方是 -z");
  assert.ok(Math.abs(walk.x) < 1e-9);
  assert.ok(run.speed > walk.speed);
  assert.ok(Math.abs(diag.speed - walk.speed) < 1e-6, "斜向必须归一化，不能超速");
});

test("位置被边界 clamp", () => {
  let p = { x: 0, z: 0, yaw: 0 };
  for (let i = 0; i < 400; i++) p = stepRigPlayer(p, { w: true, shift: true }, 0.05, 2);
  assert.equal(p.z, -2);
  assert.ok(Math.abs(p.x) < 1e-9);
});

test("朝向跟随输入方向，松开后保持", () => {
  const base = { x: 0, z: 0, yaw: 0 };
  const fwd = facingFromInput(base, { w: true });
  assert.ok(Math.abs(fwd - 0) < 1e-9, "向前走时朝向不变");
  const right = facingFromInput(base, { d: true });
  assert.ok(Math.abs(right - (-Math.PI / 2)) < 1e-6, "向右走时朝向右方");
  assert.equal(facingFromInput({ yaw: 1.23 }, {}), 1.23, "无输入保持原朝向");
});

test("相机在角色后上方并看向角色", () => {
  const cam = cameraRig({ x: 1, z: -2, yaw: 0 }, { distance: 3, pitch: 0.3, height: 1.2 });
  assert.ok(cam.z > -2, "yaw=0 时相机在角色 +z 侧（身后）");
  assert.ok(cam.y > 1.2, "相机高于角色腰部");
  assert.equal(cam.lookX, 1);
  assert.equal(cam.lookZ, -2);
});

test("文字描述映射到部位颜色", () => {
  const spec = parseCharacterSpec("红发，红夹克，黑长裤，白皙皮肤");
  const colors = partColorsFromSpec(spec);
  for (const part of RIG_PARTS) {
    assert.equal(colors[part].length, 3, `${part} 必须是 RGB`);
    assert.ok(colors[part].every((v) => v >= 0 && v <= 1), `${part} 取值越界`);
  }
  assert.ok(colors.hair[0] > colors.hair[1], "红发：红色通道最大");
  assert.ok(colors.outfit[0] > colors.outfit[2], "红夹克：红色通道大于蓝色");
  assert.ok(colors.pants[0] < 0.2 && colors.pants[1] < 0.2, "黑长裤：接近黑色");
});

test("没写裤子颜色时用中性深色，不跟着上衣跑", () => {
  const colors = partColorsFromSpec(parseCharacterSpec("红发，红夹克"));
  assert.ok(colors.pants[0] < 0.2);
});

test("光头时头发部位跟随肤色", () => {
  const colors = partColorsFromSpec(parseCharacterSpec("光头，白衬衫"));
  assert.deepEqual(colors.hair, colors.skin);
});

test("裤子颜色只从裤/裙片段里取", () => {
  assert.equal(pantsColorFromPrompt("红夹克，黑长裤"), "black");
  assert.equal(pantsColorFromPrompt("红夹克"), null);
  assert.equal(pantsColorFromPrompt("白裙子"), "white");
});

test("空描述也有完整默认配色", () => {
  const colors = partColorsFromSpec(parseCharacterSpec(""));
  for (const part of RIG_PARTS) assert.equal(colors[part].length, 3);
});
