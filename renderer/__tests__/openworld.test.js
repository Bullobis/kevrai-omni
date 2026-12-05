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
