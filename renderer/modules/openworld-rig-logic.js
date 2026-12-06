// renderer/modules/openworld-rig-logic.js — 骨骼角色（GLB + AnimationMixer）的纯逻辑。
// 不碰 DOM、不碰 three.js：每个函数都是确定性的，可单测。
//
// 渲染层（openworld-rig.js）只负责把这里算出的结果画出来。
"use strict";

import { AVATAR_COLORS, parseCharacterSpec } from "./openworld-logic.js";

/** 骨骼名 → 身体部位。渲染层按部位重新上色，实现“文字描述改外观”。 */
export const RIG_PART_BY_BONE = {
  Hips: "pants",
  Spine: "outfit",
  Chest: "outfit",
  Neck: "skin",
  Head: "skin",
  Hair: "hair",
  LShoulder: "outfit",
  LUpperArm: "outfit",
  LLowerArm: "skin",
  LHand: "skin",
  RShoulder: "outfit",
  RUpperArm: "outfit",
  RLowerArm: "skin",
  RHand: "skin",
  LUpperLeg: "pants",
  LLowerLeg: "pants",
  LFoot: "shoes",
  RUpperLeg: "pants",
  RLowerLeg: "pants",
  RFoot: "shoes",
};

/** 渲染层可用的部位清单（顺序固定，便于测试与 UI 文案）。 */
export const RIG_PARTS = ["hair", "skin", "outfit", "pants", "shoes"];

/** 动作片段名；与 GLB 里的 clip 名一致。 */
export const RIG_CLIPS = { idle: "Idle", walk: "Walk", run: "Run" };

/** 行走速度阈值（米/秒）：低于 walkThreshold 播放 Idle，高于 runThreshold 播放 Run。 */
export const RIG_SPEED = { walk: 1.7, run: 3.6, walkThreshold: 0.15, runThreshold: 2.4 };

function rgb(key, fallback) {
  const c = AVATAR_COLORS[key] || AVATAR_COLORS[fallback];
  return [c[0], c[1], c[2]];
}

const COLOR_WORDS = [
  ["银白", "silver"], ["银色", "silver"], ["白发", "silver"], ["银", "silver"],
  ["金", "blonde"], ["黄发", "blonde"],
  ["红", "red"], ["棕", "brown"], ["咖啡", "brown"],
  ["黑", "black"], ["蓝", "blue"], ["绿", "green"], ["粉", "pink"],
  ["紫", "purple"], ["白", "white"], ["灰", "grey"], ["橙", "orange"],
];

/** 从“黑色长裤 / 白裙子”这类片段里取颜色词；取不到返回 null。 */
export function pantsColorFromPrompt(prompt) {
  const text = String(prompt || "").toLowerCase();
  const m = text.match(/(银白|银色|银|金|红|棕|咖啡|黑|蓝|绿|粉|紫|白|灰|橙)?\s*(长裤|短裤|牛仔裤|裤子|裙)/);
  if (!m || !m[1]) return null;
  const exact = new Map(COLOR_WORDS.map(([word, key]) => [word, key]));
  // 只做精确匹配：避免“白裙子”被“银白”抢先命中。
  if (exact.has(m[1])) return exact.get(m[1]);
  for (const [word, key] of COLOR_WORDS) {
    if (m[1] === word) return key;
  }
  return null;
}

/**
 * 把文字描述解析出的 spec 变成各部位的 RGB（0..1）。
 * 没写到的部位走中性默认值，不会编造颜色。
 */
export function partColorsFromSpec(spec) {
  const s = spec || parseCharacterSpec("");
  const outfit = rgb(s.outfitColor || "blue", "blue");
  const pantsKey = pantsColorFromPrompt(s.prompt);
  // 裤子：描述里单独写了颜色就用它，否则用比上衣更暗的中性色
  const pants = pantsKey ? rgb(pantsKey, "navy") : [0.14, 0.15, 0.18];
  const skinKey = s.skin === "tan" ? "skinTan" : s.skin === "deep" ? "skinDeep" : "skinLight";
  return {
    hair: s.hairStyle === "bald" ? rgb(s.skin === "tan" ? "skinTan" : s.skin === "deep" ? "skinDeep" : "skinLight", "skinLight") : rgb(s.hairColor || "black", "black"),
    skin: rgb(skinKey, "skinLight"),
    outfit,
    pants,
    shoes: rgb("shoe", "shoe"),
  };
}

/** 按水平速度挑动作片段。 */
export function pickClip(speed) {
  const v = Math.abs(Number(speed) || 0);
  if (v < RIG_SPEED.walkThreshold) return RIG_CLIPS.idle;
  if (v < RIG_SPEED.runThreshold) return RIG_CLIPS.walk;
  return RIG_CLIPS.run;
}

/**
 * 推进第三人称角色。keys: { w, a, s, d, shift }。
 * 移动方向按相机 yaw 计算；返回的 yaw 是角色朝向（模型需要 rotY(yaw + PI) 才背对相机）。
 * speed 是本帧实际位移速度（米/秒），用来选动作。
 */
export function stepRigPlayer(player, keys = {}, dt = 0, bounds = 12) {
  const p = { x: 0, z: 0, yaw: 0, ...(player || {}) };
  const k = keys || {};
  const forward = (k.w ? 1 : 0) - (k.s ? 1 : 0);
  const right = (k.d ? 1 : 0) - (k.a ? 1 : 0);
  const step = Math.max(0, Math.min(0.1, Number(dt) || 0));
  if (!forward && !right || step <= 0) {
    return { ...p, moving: false, speed: 0 };
  }
  const len = Math.hypot(forward, right) || 1;
  const top = k.shift ? RIG_SPEED.run : RIG_SPEED.walk;
  const fx = -Math.sin(p.yaw), fz = -Math.cos(p.yaw);
  const rx = Math.cos(p.yaw), rz = -Math.sin(p.yaw);
  const dx = ((fx * forward + rx * right) / len) * top * step;
  const dz = ((fz * forward + rz * right) / len) * top * step;
  const nx = Math.max(-bounds, Math.min(bounds, p.x + dx));
  const nz = Math.max(-bounds, Math.min(bounds, p.z + dz));
  const moved = Math.hypot(nx - p.x, nz - p.z);
  return {
    ...p,
    x: nx,
    z: nz,
    moving: true,
    speed: moved / step,
  };
}

/** 角色朝向（弧度），用于让模型面向移动方向；无输入时保持原朝向。 */
export function facingFromInput(player, keys = {}) {
  const p = { yaw: 0, ...(player || {}) };
  const k = keys || {};
  const forward = (k.w ? 1 : 0) - (k.s ? 1 : 0);
  const right = (k.d ? 1 : 0) - (k.a ? 1 : 0);
  if (!forward && !right) return p.yaw;
  // 世界空间下的移动方向 = 相机前向 * forward + 相机右向 * right
  const fx = -Math.sin(p.yaw), fz = -Math.cos(p.yaw);
  const rx = Math.cos(p.yaw), rz = -Math.sin(p.yaw);
  const wx = fx * forward + rx * right;
  const wz = fz * forward + rz * right;
  return Math.atan2(-wx, -wz);
}

/** 相机位置：角色后上方；distance / pitch 可调。 */
export function cameraRig(player, opts = {}) {
  const p = { x: 0, z: 0, yaw: 0, ...(player || {}) };
  const distance = Number.isFinite(opts.distance) ? opts.distance : 3.2;
  const pitch = Number.isFinite(opts.pitch) ? opts.pitch : 0.28;
  const height = Number.isFinite(opts.height) ? opts.height : 1.25;
  const h = Math.cos(pitch) * distance;
  return {
    x: p.x + Math.sin(p.yaw) * h,
    y: height + Math.sin(pitch) * distance,
    z: p.z + Math.cos(p.yaw) * h,
    lookX: p.x,
    lookY: height,
    lookZ: p.z,
  };
}
