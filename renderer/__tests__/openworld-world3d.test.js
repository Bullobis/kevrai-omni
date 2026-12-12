// renderer/__tests__/openworld-world3d.test.js — 可漫游世界纯逻辑。
import { test } from "node:test";
import assert from "node:assert/strict";

import {
  cloudTransform,
  mulberry32,
  scatterProps,
  terrainHeight,
  valueNoise2D,
} from "../modules/openworld-world3d-logic.js";

test("出生点 3 米内是平地，角色不会一上来就漂", () => {
  for (const [x, z] of [[0, 0], [1.5, 0], [0, -2.9], [2, 2]]) {
    assert.equal(terrainHeight(x, z), 0, `(${x},${z}) 应为 0`);
  }
});

test("地形高度有限且平缓，不会出现悬崖", () => {
  let max = 0;
  for (let x = -26; x <= 26; x += 2) {
    for (let z = -26; z <= 26; z += 2) {
      const h = terrainHeight(x, z);
      assert.ok(Number.isFinite(h));
      max = Math.max(max, Math.abs(h));
    }
  }
  assert.ok(max < 2.2, `地形最大高度 ${max} 应小于 2.2 米`);
});

test("同一 seed 的景物完全一致，换 seed 会变", () => {
  const a = scatterProps(11, 30, { bounds: 24, minRadius: 6 });
  const b = scatterProps(11, 30, { bounds: 24, minRadius: 6 });
  const c = scatterProps(12, 30, { bounds: 24, minRadius: 6 });
  assert.deepEqual(a, b);
  assert.notDeepEqual(a, c);
  assert.equal(a.length, 30);
});

test("景物不会生成在出生点附近", () => {
  const props = scatterProps(7, 50, { bounds: 24, minRadius: 6 });
  for (const p of props) assert.ok(Math.hypot(p.x, p.z) >= 6, `${p.x},${p.z} 太近`);
  for (const p of props) assert.ok(p.type === "tree" || p.type === "rock");
});

test("点云缩放到目标尺寸，水平居中、最低点归零", () => {
  const positions = new Float32Array([
    -2, 1, -1,
    4, 3, 5,
    0, 2, 2,
  ]);
  const out = cloudTransform({ positions, colors: new Float32Array(9), count: 3 }, { targetSize: 12 });
  assert.equal(out.count, 3);
  let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity, minZ = Infinity, maxZ = -Infinity;
  for (let i = 0; i < 3; i++) {
    const x = out.positions[i * 3], y = out.positions[i * 3 + 1], z = out.positions[i * 3 + 2];
    minX = Math.min(minX, x); maxX = Math.max(maxX, x);
    minY = Math.min(minY, y); maxY = Math.max(maxY, y);
    minZ = Math.min(minZ, z); maxZ = Math.max(maxZ, z);
  }
  assert.ok(Math.abs(Math.max(maxX - minX, maxY - minY, maxZ - minZ) - 12) < 1e-6);
  assert.ok(Math.abs(minY) < 1e-6, "最低点应归零");
  assert.ok(Math.abs((minX + maxX) / 2) < 1e-6);
  assert.ok(Math.abs((minZ + maxZ) / 2) < 1e-6);
});

test("噪声落在 [0,1]，PRNG 可复现", () => {
  for (let i = 0; i < 40; i++) {
    const v = valueNoise2D(i * 1.7, i * -2.3, 7, 14);
    assert.ok(v >= 0 && v <= 1);
  }
  const a = mulberry32(99);
  const b = mulberry32(99);
  for (let i = 0; i < 10; i++) assert.equal(a(), b());
});

// ---------------------------------------------------------------------------
// v4.19.0 增量：外部 Mesh 场景（HY-World 2.0 导出 GLB/OBJ、示例房间）
// 载入时的归一化纯逻辑。与点云 cloudTransform 同一套约定：
// 水平居中、最低点归零、最大边缩放到 targetSize。
// ---------------------------------------------------------------------------
import { sceneTransform } from "../modules/openworld-world3d-logic.js";

test("场景包围盒归一化：最大边缩放、水平居中、最低点归零", () => {
  const box = { min: [-10, 2, -4], max: [10, 6, 4] }; // 20 x 4 x 8
  const t = sceneTransform(box, { targetSize: 20 });
  assert.ok(Math.abs(t.scale - 1) < 1e-9, "最大边已是 20，scale 应为 1");
  assert.ok(Math.abs(t.offset[0] - 0) < 1e-9, "水平中心已对齐");
  assert.ok(Math.abs(t.offset[1] - (-2)) < 1e-9, "最低点 y=2 应下移到 0");
  assert.ok(Math.abs(t.offset[2] - 0) < 1e-9);
});

test("场景缩放：小房间放大到目标尺寸", () => {
  const box = { min: [0, 0, 0], max: [2, 3, 2] }; // 最大边 3
  const t = sceneTransform(box, { targetSize: 12 });
  assert.ok(Math.abs(t.scale - 4) < 1e-9);
  assert.ok(Math.abs(t.offset[0] - (-1 * 4)) < 1e-9, "中心 x=1 缩放后移回 0");
  assert.ok(Math.abs(t.offset[1] - 0) < 1e-9);
});

test("退化包围盒不产生 NaN/Infinity", () => {
  for (const box of [
    { min: [0, 0, 0], max: [0, 0, 0] },
    { min: [1, 1, 1], max: [1, 5, 1] },
  ]) {
    const t = sceneTransform(box, { targetSize: 12 });
    assert.ok(Number.isFinite(t.scale) && t.scale > 0);
    assert.ok(t.offset.every(Number.isFinite));
  }
});

test("非法输入返回 null，不抛异常", () => {
  assert.equal(sceneTransform(null, {}), null);
  assert.equal(sceneTransform({ min: [0, 0], max: [1, 1, 1] }, {}), null);
  assert.equal(sceneTransform({ min: [NaN, 0, 0], max: [1, 1, 1] }, {}), null);
});
