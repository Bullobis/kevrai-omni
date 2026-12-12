// 生成一个许可证干净的内置示例房间 GLB（自制几何，无外部资产）。
//
// 用途：在没有显卡、也没有 HY-World 2.0 产物的机器上，验收
// “外部场景 GLB 载入 → 角色在场景里走” 这条链路（要求.txt C）。
// 它不是任何生成模型的输出，不冒充 HY-World 2.0 产物。
//
// 用法：node scripts/gen_room_glb.mjs [输出路径]
import { writeFileSync, mkdirSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const outPath = process.argv[2]
  ? resolve(process.argv[2])
  : resolve(here, "..", "assets", "models", "sample-room.glb");

const chunks = [];
let offset = 0;
const bufferViews = [];
const accessors = [];

function pushChunk(typed, target) {
  const pad = (4 - (offset % 4)) % 4;
  if (pad) { chunks.push(new Uint8Array(pad)); offset += pad; }
  const bytes = new Uint8Array(typed.buffer, typed.byteOffset, typed.byteLength);
  bufferViews.push({ buffer: 0, byteOffset: offset, byteLength: bytes.byteLength, target });
  chunks.push(bytes);
  offset += bytes.byteLength;
  return bufferViews.length - 1;
}

function pushAccessor(typed, type, count, componentType, target, minMax) {
  const bv = pushChunk(typed, target);
  const acc = { bufferView: bv, componentType, count, type };
  if (minMax) { acc.min = minMax.min; acc.max = minMax.max; }
  accessors.push(acc);
  return accessors.length - 1;
}

// 一个轴对齐盒体：24 顶点（每面 4 个，平直法线）+ 36 索引。
function boxMesh(cx, cy, cz, sx, sy, sz) {
  const hx = sx / 2, hy = sy / 2, hz = sz / 2;
  const faces = [
    { n: [0, 0, 1], verts: [[-hx, -hy, hz], [hx, -hy, hz], [hx, hy, hz], [-hx, hy, hz]] },
    { n: [0, 0, -1], verts: [[hx, -hy, -hz], [-hx, -hy, -hz], [-hx, hy, -hz], [hx, hy, -hz]] },
    { n: [1, 0, 0], verts: [[hx, -hy, hz], [hx, -hy, -hz], [hx, hy, -hz], [hx, hy, hz]] },
    { n: [-1, 0, 0], verts: [[-hx, -hy, -hz], [-hx, -hy, hz], [-hx, hy, hz], [-hx, hy, -hz]] },
    { n: [0, 1, 0], verts: [[-hx, hy, hz], [hx, hy, hz], [hx, hy, -hz], [-hx, hy, -hz]] },
    { n: [0, -1, 0], verts: [[-hx, -hy, -hz], [hx, -hy, -hz], [hx, -hy, hz], [-hx, -hy, hz]] },
  ];
  const pos = [], nor = [], idx = [];
  faces.forEach((f, fi) => {
    for (const v of f.verts) { pos.push(v[0] + cx, v[1] + cy, v[2] + cz); nor.push(...f.n); }
    const b = fi * 4;
    idx.push(b, b + 1, b + 2, b, b + 2, b + 3);
  });
  const min = [cx - hx, cy - hy, cz - hz], max = [cx + hx, cy + hy, cz + hz];
  const pAcc = pushAccessor(new Float32Array(pos), "VEC3", pos.length / 3, 5126, 34962, { min, max });
  const nAcc = pushAccessor(new Float32Array(nor), "VEC3", nor.length / 3, 5126, 34962);
  const iAcc = pushAccessor(new Uint16Array(idx), "SCALAR", idx.length, 5123, 34963);
  return { attributes: { POSITION: pAcc, NORMAL: nAcc }, indices: iAcc };
}

const materials = [
  { name: "Floor", pbrMetallicRoughness: { baseColorFactor: [0.62, 0.6, 0.56, 1], metallicFactor: 0, roughnessFactor: 0.9 } },
  { name: "Wall", pbrMetallicRoughness: { baseColorFactor: [0.82, 0.8, 0.74, 1], metallicFactor: 0, roughnessFactor: 0.95 } },
  { name: "Wood", pbrMetallicRoughness: { baseColorFactor: [0.45, 0.3, 0.18, 1], metallicFactor: 0, roughnessFactor: 0.7 } },
  { name: "Crate", pbrMetallicRoughness: { baseColorFactor: [0.55, 0.42, 0.25, 1], metallicFactor: 0, roughnessFactor: 0.8 } },
  { name: "Accent", pbrMetallicRoughness: { baseColorFactor: [0.25, 0.45, 0.6, 1], metallicFactor: 0.1, roughnessFactor: 0.5 } },
];

// 房间：14m x 14m，三面墙（前方朝相机敞开），层髙 3.2m。
const parts = [
  { name: "Floor", mat: 0, box: [0, -0.1, 0, 14, 0.2, 14] },
  { name: "WallBack", mat: 1, box: [0, 1.6, -7, 14, 3.2, 0.2] },
  { name: "WallLeft", mat: 1, box: [-7, 1.6, 0, 0.2, 3.2, 14] },
  { name: "WallRight", mat: 1, box: [7, 1.6, 0, 0.2, 3.2, 14] },
  { name: "TableTop", mat: 2, box: [-3, 0.78, -4, 2.2, 0.1, 1.1] },
  { name: "TableLeg1", mat: 2, box: [-3.95, 0.37, -4.45, 0.1, 0.74, 0.1] },
  { name: "TableLeg2", mat: 2, box: [-2.05, 0.37, -4.45, 0.1, 0.74, 0.1] },
  { name: "TableLeg3", mat: 2, box: [-3.95, 0.37, -3.55, 0.1, 0.74, 0.1] },
  { name: "TableLeg4", mat: 2, box: [-2.05, 0.37, -3.55, 0.1, 0.74, 0.1] },
  { name: "CrateA", mat: 3, box: [4, 0.4, -5, 0.8, 0.8, 0.8] },
  { name: "CrateB", mat: 3, box: [4.9, 0.3, -4.2, 0.6, 0.6, 0.6] },
  { name: "CrateC", mat: 3, box: [4.2, 1.05, -5.1, 0.5, 0.5, 0.5] },
  { name: "Bench", mat: 4, box: [3.5, 0.45, 3.5, 2.4, 0.12, 0.7] },
  { name: "BenchLeg1", mat: 2, box: [2.5, 0.2, 3.5, 0.12, 0.4, 0.6] },
  { name: "BenchLeg2", mat: 2, box: [4.5, 0.2, 3.5, 0.12, 0.4, 0.6] },
];

const meshes = [];
const nodes = [];
for (const p of parts) {
  const prim = boxMesh(...p.box);
  prim.material = p.mat;
  meshes.push({ name: p.name, primitives: [prim] });
  nodes.push({ name: p.name, mesh: meshes.length - 1 });
}

const json = {
  asset: { version: "2.0", generator: "kevrai-omni scripts/gen_room_glb.mjs" },
  scene: 0,
  scenes: [{ name: "Room", nodes: nodes.map((_, i) => i) }],
  nodes,
  meshes,
  materials,
  accessors,
  bufferViews,
  buffers: [{ byteLength: offset }],
};

let jsonText = JSON.stringify(json);
const jsonPad = (4 - (Buffer.byteLength(jsonText, "utf8") % 4)) % 4;
jsonText += " ".repeat(jsonPad);
const jsonBuf = Buffer.from(jsonText, "utf8");
const binBuf = Buffer.concat(chunks.map((c) => Buffer.from(c.buffer, c.byteOffset, c.byteLength)));
const binPad = (4 - (binBuf.length % 4)) % 4;
const binPadded = binPad ? Buffer.concat([binBuf, Buffer.alloc(binPad)]) : binBuf;
json.buffers[0].byteLength = binPadded.length;
// 重新序列化（byteLength 可能因 padding 变化）
let jsonText2 = JSON.stringify(json);
const jsonPad2 = (4 - (Buffer.byteLength(jsonText2, "utf8") % 4)) % 4;
jsonText2 += " ".repeat(jsonPad2);
const jsonBuf2 = Buffer.from(jsonText2, "utf8");

const total = 12 + 8 + jsonBuf2.length + 8 + binPadded.length;
const header = Buffer.alloc(12);
header.writeUInt32LE(0x46546c67, 0);
header.writeUInt32LE(2, 4);
header.writeUInt32LE(total, 8);
const jsonHeader = Buffer.alloc(8);
jsonHeader.writeUInt32LE(jsonBuf2.length, 0);
jsonHeader.writeUInt32LE(0x4e4f534a, 4);
const binHeader = Buffer.alloc(8);
binHeader.writeUInt32LE(binPadded.length, 0);
binHeader.writeUInt32LE(0x004e4942, 4);

mkdirSync(dirname(outPath), { recursive: true });
writeFileSync(outPath, Buffer.concat([header, jsonHeader, jsonBuf2, binHeader, binPadded]));
console.log(`written ${outPath}`);
console.log(`  meshes=${meshes.length} materials=${materials.length} bytes=${total}`);
