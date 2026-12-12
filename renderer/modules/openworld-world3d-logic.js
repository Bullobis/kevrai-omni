// renderer/modules/openworld-world3d-logic.js — 可漫游世界的纯逻辑。
//
// 地形高度、景物散布、点云摆放都必须确定性：同一个种子永远得到同一个世界，
// 测试可以直接断言，不会因为随机数让画面每次不一样。
// 渲染（three.js）在 openworld-rig.js / 世界构建那边；这里不依赖 DOM 和 WebGL。

/** mulberry32：小而稳的确定性 PRNG，返回 [0,1)。 */
export function mulberry32(seed) {
  let a = (Number(seed) || 0) >>> 0;
  return function next() {
    a |= 0;
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function hash2(ix, iz, seed) {
  let h = (Math.imul(ix, 374761393) + Math.imul(iz, 668265263) + Math.imul(seed, 1274126177)) | 0;
  h = Math.imul(h ^ (h >>> 13), 1274126177);
  return ((h ^ (h >>> 16)) >>> 0) / 4294967296;
}

function smooth(t) {
  return t * t * (3 - 2 * t);
}

/** 平滑值噪声，输出 [0,1]。scale 是格子边长（米）。 */
export function valueNoise2D(x, z, seed = 7, scale = 14) {
  const fx = x / scale, fz = z / scale;
  const ix = Math.floor(fx), iz = Math.floor(fz);
  const tx = smooth(fx - ix), tz = smooth(fz - iz);
  const a = hash2(ix, iz, seed);
  const b = hash2(ix + 1, iz, seed);
  const c = hash2(ix, iz + 1, seed);
  const d = hash2(ix + 1, iz + 1, seed);
  return a + (b - a) * tx + (c - a) * tz + (a - b - c + d) * tx * tz;
}

/**
 * 地形高度（米）。出生点附近压平，走出半径 3 米后渐起，
 * 两层噪声叠加成缓坡丘陵，幅度控制在 ±1.7 米内，角色不会漂。
 */
export function terrainHeight(x, z) {
  const d = Math.hypot(x, z);
  const rise = Math.min(1, Math.max(0, (d - 3) / 6));
  const h1 = valueNoise2D(x, z, 7, 18) - 0.5;
  const h2 = valueNoise2D(x, z, 23, 7) - 0.5;
  return (h1 * 2.6 + h2 * 0.7) * rise;
}

/**
 * 景物散布（树 / 石）。确定性：同 seed 同结果。
 * 出生点半径 minRadius 内不放景物，避免卡住角色。
 */
export function scatterProps(seed, count, opts = {}) {
  const bounds = Number.isFinite(opts.bounds) ? opts.bounds : 24;
  const minRadius = Number.isFinite(opts.minRadius) ? opts.minRadius : 5;
  const rng = mulberry32(seed);
  const out = [];
  let guard = 0;
  while (out.length < count && guard < count * 40) {
    guard++;
    const x = (rng() * 2 - 1) * bounds;
    const z = (rng() * 2 - 1) * bounds;
    if (Math.hypot(x, z) < minRadius) continue;
    const roll = rng();
    out.push({
      type: roll < 0.72 ? "tree" : "rock",
      x: Math.round(x * 100) / 100,
      z: Math.round(z * 100) / 100,
      rot: Math.round(rng() * Math.PI * 2 * 100) / 100,
      scale: Math.round((0.75 + rng() * 0.7) * 100) / 100,
    });
  }
  return out;
}

/**
 * 把点云缩放到 targetSize（最长边），水平居中、最低点归零。
 * 调用方再把结果抬到地形高度上。
 */
export function cloudTransform(cloud, opts = {}) {
  const target = Number.isFinite(opts.targetSize) ? opts.targetSize : 12;
  const pos = cloud.positions;
  const n = Math.floor(pos.length / 3);
  if (!n) throw new Error("point cloud is empty");
  let minX = Infinity, minY = Infinity, minZ = Infinity;
  let maxX = -Infinity, maxY = -Infinity, maxZ = -Infinity;
  for (let i = 0; i < n; i++) {
    const x = pos[i * 3], y = pos[i * 3 + 1], z = pos[i * 3 + 2];
    if (x < minX) minX = x; if (x > maxX) maxX = x;
    if (y < minY) minY = y; if (y > maxY) maxY = y;
    if (z < minZ) minZ = z; if (z > maxZ) maxZ = z;
  }
  const span = Math.max(maxX - minX, maxY - minY, maxZ - minZ) || 1;
  const s = target / span;
  const cx = (minX + maxX) / 2, cz = (minZ + maxZ) / 2;
  const out = new Float32Array(n * 3);
  for (let i = 0; i < n; i++) {
    out[i * 3] = (pos[i * 3] - cx) * s;
    out[i * 3 + 1] = (pos[i * 3 + 1] - minY) * s;
    out[i * 3 + 2] = (pos[i * 3 + 2] - cz) * s;
  }
  return {
    positions: out,
    colors: cloud.colors,
    count: n,
    span: span * s,
    height: (maxY - minY) * s,
  };
}

/**
 * v4.19.0 增量：外部 Mesh 场景包围盒归一化（纯函数，可单测）。
 * 与 cloudTransform 同一约定：最大边缩放到 targetSize，水平居中，最低点归零。
 * 返回 { scale, offset:[x,y,z] }；非法输入返回 null（不抛异常）。
 * 用法：scene.scale.setScalar(scale); scene.position.set(...offset)。
 */
export function sceneTransform(box, opts = {}) {
  const targetSize = Number.isFinite(opts.targetSize) && opts.targetSize > 0 ? opts.targetSize : 20;
  const okArr = (a) => Array.isArray(a) && a.length === 3 && a.every(Number.isFinite);
  if (!box || !okArr(box.min) || !okArr(box.max)) return null;
  const size = [0, 1, 2].map((i) => box.max[i] - box.min[i]);
  if (size.some((v) => v < 0)) return null;
  const maxDim = Math.max(...size);
  const scale = maxDim > 1e-9 ? targetSize / maxDim : 1;
  const center = [0, 1, 2].map((i) => (box.min[i] + box.max[i]) / 2);
  return {
    scale,
    offset: [-center[0] * scale, -box.min[1] * scale, -center[2] * scale],
  };
}
