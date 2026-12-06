// renderer/__tests__/openworld.test.js — pure logic for the Open World Lab.
import { test } from "node:test";
import assert from "node:assert/strict";

import {
  TURTLE_PUZZLES, chooseSnakeAction, createSnakeGame, isOpposite,
  parseScriptLines, ruleTurtleAnswer, scriptToText, spawnFood, stepSnake,
} from "../modules/openworld-logic.js";
import { parseBinaryPly } from "../modules/openworld.js";

test("snake starts with three cells and food outside the body", () => {
  const g = createSnakeGame(20, () => 0.5);
  assert.equal(g.snake.length, 3);
  assert.equal(g.alive, true);
  assert.ok(g.food);
  assert.equal(g.snake.some((p) => p.x === g.food.x && p.y === g.food.y), false);
});

test("snake cannot reverse and dies at the wall", () => {
  const g = createSnakeGame(4, () => 0.5);
  const next = stepSnake(g, "left");
  assert.equal(next.dir, "right", "reverse must be ignored");
  let state = g;
  for (let i = 0; i < 10; i++) state = stepSnake(state, "right");
  assert.equal(state.alive, false);
  assert.equal(isOpposite("up", "down"), true);
});

test("snake eats food, grows and scores", () => {
  const g = createSnakeGame(6, () => 0);
  g.food = { x: g.snake[0].x + 1, y: g.snake[0].y };
  const next = stepSnake(g, "right", () => 0);
  assert.equal(next.score, 10);
  assert.equal(next.snake.length, 4);
});

test("BFS chooses a legal move and stays safe for a full lap", () => {
  let g = createSnakeGame(20, () => 0.37);
  for (let i = 0; i < 120; i++) {
    const a = chooseSnakeAction(g);
    assert.ok(["up", "down", "left", "right"].includes(a), `bad action at ${i}`);
    g = stepSnake(g, a, () => 0.37);
    assert.equal(g.alive, true, `died at step ${i}`);
    if (g.won) break;
  }
});

test("spawnFood returns null on a full board", () => {
  const snake = [];
  for (let y = 0; y < 3; y++) for (let x = 0; x < 3; x++) snake.push({ x, y });
  assert.equal(spawnFood(snake, 3, () => 0.5), null);
});

test("script parser handles A:/B：/bare lines and caps segments", () => {
  const segs = parseScriptLines("A: hello\nB：world\nbare line", 2);
  assert.deepEqual(segs, [
    { speaker: "A", text: "hello" },
    { speaker: "B", text: "world" },
  ]);
  assert.equal(scriptToText(segs), "A: hello\nB: world");
});

test("rule turtle host answers yes/no and falls back to irrelevant", () => {
  const p = TURTLE_PUZZLES[0];
  assert.equal(ruleTurtleAnswer(p, "他是自杀吗？").verdict, "yes");
  assert.equal(ruleTurtleAnswer(p, "餐馆老板杀了他吗？").verdict, "no");
  assert.equal(ruleTurtleAnswer(p, "今天天气怎么样").verdict, "irrelevant");
  assert.ok(TURTLE_PUZZLES.length >= 4);
});

test("binary PLY parser reads XYZ/RGB and normalizes the cloud", () => {
  const header = [
    "ply", "format binary_little_endian 1.0", "element vertex 2",
    "property float x", "property float y", "property float z",
    "property uchar red", "property uchar green", "property uchar blue",
    "end_header", "",
  ].join("\n");
  const head = new TextEncoder().encode(header);
  const body = new Uint8Array(30);
  const view = new DataView(body.buffer);
  view.setFloat32(0, 10, true); view.setFloat32(4, 20, true); view.setFloat32(8, 30, true);
  body[12] = 255; body[13] = 0; body[14] = 0;
  view.setFloat32(15, 12, true); view.setFloat32(19, 22, true); view.setFloat32(23, 34, true);
  body[27] = 0; body[28] = 255; body[29] = 0;
  const all = new Uint8Array(head.length + body.length);
  all.set(head); all.set(body, head.length);
  const cloud = parseBinaryPly(all);
  assert.equal(cloud.count, 2);
  assert.equal(cloud.positions.length, 6);
  assert.equal(cloud.colors[0], 1);
  assert.equal(cloud.colors[4], 1);
  // Centered + scaled, so the two points are symmetric around zero.
  assert.ok(Math.abs(cloud.positions[0] + cloud.positions[3]) < 1e-6);
});

import {
  buildAvatarPoints, characterSummary, parseCharacterSpec, stepPlayer,
} from "../modules/openworld-logic.js";

test("character parser reads hair, clothes, height and accessories", () => {
  const s = parseCharacterSpec("银白长发，白衬衫，黑长裤，戴眼镜，个子很高");
  assert.equal(s.hairColor, "silver");
  assert.equal(s.hairStyle, "long");
  assert.equal(s.outfitColor, "white");
  assert.equal(s.outfitStyle, "shirt");
  assert.equal(s.height, "tall");
  assert.deepEqual(s.accessories, ["glasses"]);
  assert.match(characterSummary(s), /银发长发/);
  assert.match(characterSummary(s), /眼镜/);
});

test("character parser handles defaults and bald/hat/skin", () => {
  const s = parseCharacterSpec("光头，深色皮肤，戴帽子，很壮");
  assert.equal(s.hairStyle, "bald");
  assert.equal(s.skin, "deep");
  assert.equal(s.build, "strong");
  assert.ok(s.accessories.includes("hat"));
  const d = parseCharacterSpec("");
  assert.equal(d.hairColor, "black");
  assert.equal(d.outfitStyle, "shirt");
});

test("avatar point cloud has feet at zero and a plausible height", () => {
  const spec = parseCharacterSpec("红发短发，蓝夹克，牛仔裤，瘦");
  assert.equal(spec.hairColor, "red");
  assert.equal(spec.hairStyle, "short");
  const a = buildAvatarPoints(spec);
  assert.ok(a.count > 800, `too few points: ${a.count}`);
  let minY = Infinity, maxY = -Infinity;
  for (let i = 1; i < a.positions.length; i += 3) {
    minY = Math.min(minY, a.positions[i]);
    maxY = Math.max(maxY, a.positions[i]);
  }
  assert.ok(minY > -0.01, `feet below ground: ${minY}`);
  assert.ok(maxY > 1.2, `too short: ${maxY}`);
  assert.ok(maxY < 2.0, `too tall: ${maxY}`);
  assert.equal(a.colors.length, a.positions.length);
});

test("stepPlayer moves forward along -Z and clamps to bounds", () => {
  const p = stepPlayer({ x: 0, z: 0, yaw: 0 }, { w: true }, 0.1, 1.25);
  assert.ok(p.z < 0);
  assert.equal(p.x, 0);
  const clamped = stepPlayer({ x: 1.24, z: 0, yaw: -Math.PI / 2 }, { w: true }, 1, 1.25);
  assert.equal(clamped.x, 1.25);
  const diag = stepPlayer({ x: 0, z: 0, yaw: 0 }, { w: true, d: true }, 0.1, 1.25);
  const len = Math.hypot(diag.x, diag.z);
  assert.ok(Math.abs(len - 0.17) < 0.02, `diagonal speed not normalized: ${len}`);
  const still = stepPlayer({ x: 0, z: 0, yaw: 0 }, {}, 0.1, 1.25);
  assert.equal(still.moving, false);
});
