// 生成一个带骨骼 + 蒙皮 + 三段动作（Idle / Walk / Run）的示例 GLB。
//
// 用途：在没有显卡、也没有 UniRig / HY-Motion 产物的机器上，先把
// “GLB 载入 → SkinnedMesh → AnimationMixer → 第三人称 WASD” 这条链路跑通并可截图验收。
// 它不是文生 3D 的产物，也不冒充生成模型输出；真正的角色资产由 UniRig + HY-Motion 产出后
// 走同一条载入路径。
//
// 用法：node scripts/gen_rigged_glb.mjs [输出路径]
import { writeFileSync, mkdirSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import * as THREE from "../renderer/vendor/three/three.module.js";

const here = dirname(fileURLToPath(import.meta.url));
const outPath = resolve(here, "..", "assets", "models", "sample-rigged-mannequin.glb");
const FPS = 30;

// ---------------------------------------------------------------------------
// 1. 骨架定义（Y 轴向上，单位米，角色身高约 1.72）
//    所有骨骼的静止旋转都是单位四元数，这样动作只需要绕 X / Z 轴摆动即可。
// ---------------------------------------------------------------------------
const BONES = [
  // name, parent, world rest position
  ["Hips", null, [0, 0.95, 0]],
  ["Spine", "Hips", [0, 1.08, 0]],
  ["Chest", "Spine", [0, 1.24, 0]],
  ["Neck", "Chest", [0, 1.45, 0]],
  ["Head", "Neck", [0, 1.53, 0]],
  ["Hair", "Head", [0, 1.66, 0]],
  ["LShoulder", "Chest", [0.06, 1.40, 0]],
  ["LUpperArm", "LShoulder", [0.19, 1.40, 0]],
  ["LLowerArm", "LUpperArm", [0.19, 1.13, 0]],
  ["LHand", "LLowerArm", [0.19, 0.88, 0]],
  ["RShoulder", "Chest", [-0.06, 1.40, 0]],
  ["RUpperArm", "RShoulder", [-0.19, 1.40, 0]],
  ["RLowerArm", "RUpperArm", [-0.19, 1.13, 0]],
  ["RHand", "RLowerArm", [-0.19, 0.88, 0]],
  ["LUpperLeg", "Hips", [0.09, 0.93, 0]],
  ["LLowerLeg", "LUpperLeg", [0.09, 0.50, 0]],
  ["LFoot", "LLowerLeg", [0.09, 0.08, 0]],
  ["RUpperLeg", "Hips", [-0.09, 0.93, 0]],
  ["RLowerLeg", "RUpperLeg", [-0.09, 0.50, 0]],
  ["RFoot", "RLowerLeg", [-0.09, 0.08, 0]],
];

const boneIndex = new Map(BONES.map((b, i) => [b[0], i]));
const worldPos = BONES.map((b) => new THREE.Vector3(...b[2]));

// ---------------------------------------------------------------------------
// 2. 网格：每个骨骼一段刚性绑定的盒体，足够看清姿态与动作
//    part 用于渲染层按文字描述重新上色（hair / skin / outfit / pants / shoes）。
// ---------------------------------------------------------------------------
const PARTS = {
  Hips: { part: "pants", size: [0.30, 0.20, 0.19], center: [0, 0.96, 0] },
  Spine: { part: "outfit", size: [0.30, 0.16, 0.19], center: [0, 1.16, 0] },
  Chest: { part: "outfit", size: [0.34, 0.22, 0.21], center: [0, 1.34, 0] },
  Neck: { part: "skin", size: [0.09, 0.08, 0.09], center: [0, 1.49, 0] },
  Head: { part: "skin", size: [0.20, 0.22, 0.21], center: [0, 1.60, 0] },
  Hair: { part: "hair", size: [0.22, 0.09, 0.23], center: [0, 1.72, 0] },
  LShoulder: { part: "outfit", size: [0.13, 0.09, 0.13], center: [0.125, 1.40, 0] },
  LUpperArm: { part: "outfit", size: [0.09, 0.27, 0.09], center: [0.19, 1.265, 0] },
  LLowerArm: { part: "skin", size: [0.08, 0.25, 0.08], center: [0.19, 1.005, 0] },
  LHand: { part: "skin", size: [0.07, 0.10, 0.05], center: [0.19, 0.83, 0] },
  RShoulder: { part: "outfit", size: [0.13, 0.09, 0.13], center: [-0.125, 1.40, 0] },
  RUpperArm: { part: "outfit", size: [0.09, 0.27, 0.09], center: [-0.19, 1.265, 0] },
  RLowerArm: { part: "skin", size: [0.08, 0.25, 0.08], center: [-0.19, 1.005, 0] },
  RHand: { part: "skin", size: [0.07, 0.10, 0.05], center: [-0.19, 0.83, 0] },
  LUpperLeg: { part: "pants", size: [0.13, 0.43, 0.14], center: [0.09, 0.715, 0] },
  LLowerLeg: { part: "pants", size: [0.11, 0.42, 0.12], center: [0.09, 0.29, 0] },
  LFoot: { part: "shoes", size: [0.11, 0.08, 0.24], center: [0.09, 0.04, 0.05] },
  RUpperLeg: { part: "pants", size: [0.13, 0.43, 0.14], center: [-0.09, 0.715, 0] },
  RLowerLeg: { part: "pants", size: [0.11, 0.42, 0.12], center: [-0.09, 0.29, 0] },
  RFoot: { part: "shoes", size: [0.11, 0.08, 0.24], center: [-0.09, 0.04, 0.05] },
};

// 默认配色（渲染层会按文字描述覆盖）
const PART_COLORS = {
  hair: [0.16, 0.16, 0.18, 1],
  skin: [0.93, 0.76, 0.63, 1],
  outfit: [0.85, 0.87, 0.90, 1],
  pants: [0.14, 0.15, 0.18, 1],
  shoes: [0.10, 0.10, 0.11, 1],
};

const positions = [];
const normals = [];
const colors = [];
const joints = [];
const weights = [];
const indices = [];

for (const [boneName, spec] of Object.entries(PARTS)) {
  const bi = boneIndex.get(boneName);
  if (bi === undefined) throw new Error(`未知骨骼 ${boneName}`);
  const geo = new THREE.BoxGeometry(spec.size[0], spec.size[1], spec.size[2]);
  geo.translate(spec.center[0], spec.center[1], spec.center[2]);
  const base = positions.length / 3;
  const pos = geo.attributes.position;
  const nor = geo.attributes.normal;
  const col = PART_COLORS[spec.part];
  for (let i = 0; i < pos.count; i++) {
    positions.push(pos.getX(i), pos.getY(i), pos.getZ(i));
    normals.push(nor.getX(i), nor.getY(i), nor.getZ(i));
    colors.push(col[0], col[1], col[2], col[3]);
    joints.push(bi, 0, 0, 0);
    weights.push(1, 0, 0, 0);
  }
  const idx = geo.index;
  for (let i = 0; i < idx.count; i++) indices.push(base + idx.getX(i));
  geo.dispose();
}

// ---------------------------------------------------------------------------
// 3. 动作：绕 X 轴摆动四肢，Hips 做上下起伏；每个动作首尾帧相同以便循环
// ---------------------------------------------------------------------------
const quat = (rx, ry = 0, rz = 0) => {
  const q = new THREE.Quaternion().setFromEuler(new THREE.Euler(rx, ry, rz, "XYZ"));
  return [q.x, q.y, q.z, q.w];
};

function buildClip(name, duration, poseAt) {
  const frames = Math.round(duration * FPS);
  const times = [];
  for (let f = 0; f <= frames; f++) times.push((f / frames) * duration);
  // 每个骨骼一条旋转通道；Hips 额外一条平移通道
  const rot = BONES.map(() => []);
  const hipsPos = [];
  for (let f = 0; f <= frames; f++) {
    const t = f / frames; // 0..1
    const pose = poseAt(t);
    for (let b = 0; b < BONES.length; b++) {
      const r = pose.rot[BONES[b][0]] || [0, 0, 0];
      rot[b].push(quat(r[0], r[1], r[2]));
    }
    const hp = pose.hipsPos || [0, 0.95, 0];
    hipsPos.push(hp);
  }
  return { name, times, rot, hipsPos };
}

const TAU = Math.PI * 2;

const idle = buildClip("Idle", 2.4, (t) => {
  const s = Math.sin(t * TAU);
  return {
    rot: {
      Spine: [0.02 * s, 0, 0],
      Chest: [0.03 * s, 0, 0],
      Head: [-0.02 * s, 0.05 * s, 0],
      LUpperArm: [0.03 * s, 0, -0.06],
      RUpperArm: [0.03 * s, 0, 0.06],
      LLowerArm: [-0.12, 0, 0],
      RLowerArm: [-0.12, 0, 0],
    },
    hipsPos: [0, 0.95 + 0.006 * s, 0],
  };
});

const walk = buildClip("Walk", 1.0, (t) => {
  const s = Math.sin(t * TAU);
  const c = Math.cos(t * TAU);
  const kneeL = Math.max(0, -c) * 0.75;
  const kneeR = Math.max(0, c) * 0.75;
  return {
    rot: {
      Hips: [0.04, 0.05 * s, 0],
      Spine: [0.03, -0.04 * s, 0],
      Chest: [0.03, -0.05 * s, 0],
      LUpperLeg: [-0.52 * s, 0, 0],
      RUpperLeg: [0.52 * s, 0, 0],
      LLowerLeg: [kneeL, 0, 0],
      RLowerLeg: [kneeR, 0, 0],
      LFoot: [0.18 * s, 0, 0],
      RFoot: [-0.18 * s, 0, 0],
      LUpperArm: [0.42 * s, 0, -0.05],
      RUpperArm: [-0.42 * s, 0, 0.05],
      LLowerArm: [-0.30 - 0.12 * s, 0, 0],
      RLowerArm: [-0.30 + 0.12 * s, 0, 0],
    },
    hipsPos: [0, 0.94 + 0.022 * Math.abs(s), 0],
  };
});

const run = buildClip("Run", 0.62, (t) => {
  const s = Math.sin(t * TAU);
  const c = Math.cos(t * TAU);
  const kneeL = 0.35 + Math.max(0, -c) * 1.25;
  const kneeR = 0.35 + Math.max(0, c) * 1.25;
  return {
    rot: {
      Hips: [0.16, 0.08 * s, 0],
      Spine: [0.10, -0.06 * s, 0],
      Chest: [0.08, -0.08 * s, 0],
      Head: [-0.18, 0, 0],
      LUpperLeg: [-0.95 * s, 0, 0],
      RUpperLeg: [0.95 * s, 0, 0],
      LLowerLeg: [kneeL, 0, 0],
      RLowerLeg: [kneeR, 0, 0],
      LFoot: [0.30 * s, 0, 0],
      RFoot: [-0.30 * s, 0, 0],
      LUpperArm: [0.85 * s, 0, -0.08],
      RUpperArm: [-0.85 * s, 0, 0.08],
      LLowerArm: [-1.25, 0, 0],
      RLowerArm: [-1.25, 0, 0],
    },
    hipsPos: [0, 0.92 + 0.045 * Math.abs(s), 0],
  };
});

const clips = [idle, walk, run];

// ---------------------------------------------------------------------------
// 4. 写 GLB
// ---------------------------------------------------------------------------
const bufferViews = [];
const accessors = [];
const chunks = [];
let offset = 0;

function pushBuffer(typed, target) {
  const bytes = new Uint8Array(typed.buffer, typed.byteOffset, typed.byteLength);
  const pad = (4 - (bytes.byteLength % 4)) % 4;
  const view = { buffer: 0, byteOffset: offset, byteLength: bytes.byteLength };
  if (target) view.target = target;
  bufferViews.push(view);
  chunks.push(bytes);
  if (pad) chunks.push(new Uint8Array(pad));
  offset += bytes.byteLength + pad;
  return bufferViews.length - 1;
}

function pushAccessor(typed, type, count, target, minmax) {
  const view = pushBuffer(typed, target);
  const acc = { bufferView: view, componentType: 5126, count, type };
  if (minmax) {
    acc.min = minmax.min;
    acc.max = minmax.max;
  }
  accessors.push(acc);
  return accessors.length - 1;
}

const posArr = new Float32Array(positions);
const norArr = new Float32Array(normals);
const colArr = new Float32Array(colors);
const jntArr = new Uint16Array(joints);
const wgtArr = new Float32Array(weights);
const idxArr = new Uint16Array(indices);

const posMin = [Infinity, Infinity, Infinity];
const posMax = [-Infinity, -Infinity, -Infinity];
for (let i = 0; i < posArr.length; i += 3) {
  for (let k = 0; k < 3; k++) {
    posMin[k] = Math.min(posMin[k], posArr[i + k]);
    posMax[k] = Math.max(posMax[k], posArr[i + k]);
  }
}

const POSITION = pushAccessor(posArr, "VEC3", posArr.length / 3, 34962, { min: posMin, max: posMax });
const NORMAL = pushAccessor(norArr, "VEC3", norArr.length / 3, 34962);
const COLOR_0 = pushAccessor(colArr, "VEC4", colArr.length / 4, 34962);
const JOINTS_0 = pushAccessor(jntArr, "VEC4", jntArr.length / 4, 34962);
accessors[JOINTS_0].componentType = 5123; // UNSIGNED_SHORT
const WEIGHTS_0 = pushAccessor(wgtArr, "VEC4", wgtArr.length / 4, 34962);
const INDICES = pushAccessor(idxArr, "SCALAR", idxArr.length, 34963);
accessors[INDICES].componentType = 5123; // UNSIGNED_SHORT

// 逆向绑定矩阵：静止姿态下所有骨骼旋转为单位四元数，世界矩阵即纯平移
const ibm = new Float32Array(BONES.length * 16);
for (let b = 0; b < BONES.length; b++) {
  const m = new THREE.Matrix4().makeTranslation(-worldPos[b].x, -worldPos[b].y, -worldPos[b].z);
  m.toArray(ibm, b * 16);
}
const IBM = pushAccessor(ibm, "MAT4", BONES.length);

// 节点：0 = Armature 根，1..N = 骨骼，N+1 = 网格节点
const nodes = [];
nodes.push({ name: "Armature", children: [] });
const jointNodeIndex = BONES.map((b, i) => i + 1);
for (let b = 0; b < BONES.length; b++) {
  const [name, parent] = BONES[b];
  const parentPos = parent ? worldPos[boneIndex.get(parent)] : new THREE.Vector3(0, 0, 0);
  const local = worldPos[b].clone().sub(parentPos);
  nodes.push({ name, translation: [local.x, local.y, local.z], rotation: [0, 0, 0, 1] });
}
const meshNodeIndex = nodes.length;
nodes.push({ name: "Mannequin", mesh: 0, skin: 0 });
// 根骨骼挂在 Armature 下
nodes[0].children = [jointNodeIndex[0], meshNodeIndex];
for (let b = 0; b < BONES.length; b++) {
  const parent = BONES[b][1];
  if (!parent) continue;
  const pi = jointNodeIndex[boneIndex.get(parent)];
  (nodes[pi].children ||= []).push(jointNodeIndex[b]);
}

const meshes = [{
  name: "MannequinMesh",
  primitives: [{
    attributes: { POSITION, NORMAL, COLOR_0, JOINTS_0, WEIGHTS_0 },
    indices: INDICES,
    material: 0,
    mode: 4,
  }],
}];

const materials = [{
  name: "MannequinMaterial",
  pbrMetallicRoughness: {
    baseColorFactor: [1, 1, 1, 1],
    metallicFactor: 0.05,
    roughnessFactor: 0.85,
  },
  doubleSided: false,
}];

const skins = [{
  name: "MannequinSkin",
  inverseBindMatrices: IBM,
  joints: jointNodeIndex,
  skeleton: jointNodeIndex[0],
}];

// 动画通道
const animations = clips.map((clip) => {
  const times = new Float32Array(clip.times);
  const timeAcc = pushAccessor(times, "SCALAR", times.length);
  const samplers = [];
  const channels = [];
  for (let b = 0; b < BONES.length; b++) {
    const values = new Float32Array(clip.rot[b].flat());
    const out = pushAccessor(values, "VEC4", clip.rot[b].length);
    samplers.push({ input: timeAcc, output: out, interpolation: "LINEAR" });
    channels.push({ sampler: samplers.length - 1, target: { node: jointNodeIndex[b], path: "rotation" } });
  }
  const hipsValues = new Float32Array(clip.hipsPos.flat());
  const hipsOut = pushAccessor(hipsValues, "VEC3", clip.hipsPos.length);
  samplers.push({ input: timeAcc, output: hipsOut, interpolation: "LINEAR" });
  channels.push({ sampler: samplers.length - 1, target: { node: jointNodeIndex[0], path: "translation" } });
  return { name: clip.name, samplers, channels };
});

const binLength = offset;
const json = {
  asset: { version: "2.0", generator: "kevrai-omni scripts/gen_rigged_glb.mjs" },
  scene: 0,
  scenes: [{ name: "Scene", nodes: [0] }],
  nodes,
  meshes,
  materials,
  skins,
  animations,
  accessors,
  bufferViews,
  buffers: [{ byteLength: binLength }],
};

let jsonText = JSON.stringify(json);
const jsonPad = (4 - (Buffer.byteLength(jsonText, "utf8") % 4)) % 4;
jsonText += " ".repeat(jsonPad);
const jsonBuf = Buffer.from(jsonText, "utf8");
const binBuf = Buffer.concat(chunks.map((c) => Buffer.from(c.buffer, c.byteOffset, c.byteLength)));

const total = 12 + 8 + jsonBuf.length + 8 + binBuf.length;
const header = Buffer.alloc(12);
header.writeUInt32LE(0x46546c67, 0); // 'glTF'
header.writeUInt32LE(2, 4);
header.writeUInt32LE(total, 8);
const jsonHeader = Buffer.alloc(8);
jsonHeader.writeUInt32LE(jsonBuf.length, 0);
jsonHeader.writeUInt32LE(0x4e4f534a, 4); // 'JSON'
const binHeader = Buffer.alloc(8);
binHeader.writeUInt32LE(binBuf.length, 0);
binHeader.writeUInt32LE(0x004e4942, 4); // 'BIN\0'

mkdirSync(dirname(outPath), { recursive: true });
writeFileSync(outPath, Buffer.concat([header, jsonHeader, jsonBuf, binHeader, binBuf]));

console.log(`written ${outPath}`);
console.log(`  bones=${BONES.length} verts=${positions.length / 3} tris=${indices.length / 3}`);
console.log(`  clips=${clips.map((c) => `${c.name}(${c.times.at(-1).toFixed(2)}s)`).join(" ")}`);
console.log(`  bytes=${total}`);
