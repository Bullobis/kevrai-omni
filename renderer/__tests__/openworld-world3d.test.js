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
