// v4.19.0 增量：内置示例房间 GLB 资产校验。
// 要求.txt C：没有 HY-World 2.0 也能验收角色控制和动画 → 需要一个
// 许可证干净（自制）的场景资产。资产由 scripts/gen_room_glb.mjs 生成。
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, resolve } from "node:path";

const here = dirname(fileURLToPath(import.meta.url));
const glbPath = resolve(here, "../../assets/models/sample-room.glb");

test("示例房间 GLB 存在且是合法 glTF 2.0 二进制", () => {
  const buf = readFileSync(glbPath);
  assert.equal(buf.readUInt32LE(0), 0x46546c67, "magic glTF");
  assert.equal(buf.readUInt32LE(4), 2, "version 2");
  assert.equal(buf.readUInt32LE(8), buf.length, "总长一致");
  const jsonLen = buf.readUInt32LE(12);
  assert.equal(buf.readUInt32LE(16), 0x4e4f534a, "JSON chunk");
  const json = JSON.parse(buf.subarray(20, 20 + jsonLen).toString("utf8"));
  assert.equal(json.asset.version, "2.0");
  assert.ok(json.meshes.length >= 6, "房间至少要有地板/墙/桌子等 6 个网格");
  assert.ok(json.nodes.length >= json.meshes.length);
  assert.ok(!json.skins || json.skins.length === 0, "场景资产不带骨骼");
  assert.ok(json.materials.length >= 2, "至少两种材质区分地板与墙");
  assert.ok(json.asset.generator.includes("gen_room_glb.mjs"));
});
