// renderer/modules/openworld-logic.js — pure helpers for the Open World Lab.
// No DOM, no network: every function here is deterministic and unit-testable.
"use strict";

export const SNAKE_DIRS = {
  up: { x: 0, y: -1 },
  down: { x: 0, y: 1 },
  left: { x: -1, y: 0 },
  right: { x: 1, y: 0 },
};

const OPPOSITE = { up: "down", down: "up", left: "right", right: "left" };

export function createSnakeGame(size = 20, rng = Math.random) {
  const cx = Math.floor(size / 2);
  const cy = Math.floor(size / 2);
  const snake = [
    { x: cx, y: cy },
    { x: cx - 1, y: cy },
    { x: cx - 2, y: cy },
  ];
  return {
    size,
    snake,
    dir: "right",
    food: spawnFood(snake, size, rng),
    score: 0,
    alive: true,
    won: false,
    steps: 0,
  };
}

export function spawnFood(snake, size, rng = Math.random) {
  const occupied = new Set(snake.map((p) => `${p.x},${p.y}`));
  const free = [];
  for (let y = 0; y < size; y++) {
    for (let x = 0; x < size; x++) {
      if (!occupied.has(`${x},${y}`)) free.push({ x, y });
    }
  }
  if (!free.length) return null;
  return free[Math.floor(rng() * free.length) % free.length];
}

export function isOpposite(a, b) {
  return OPPOSITE[a] === b;
}

export function stepSnake(state, action, rng = Math.random) {
  if (!state || !state.alive || state.won) return state;
  const dir = SNAKE_DIRS[action] ? action : state.dir;
  const safeDir = isOpposite(dir, state.dir) ? state.dir : dir;
  const d = SNAKE_DIRS[safeDir];
  const head = state.snake[0];
  const next = { x: head.x + d.x, y: head.y + d.y };
  const eats = state.food && next.x === state.food.x && next.y === state.food.y;
  const body = eats ? state.snake : state.snake.slice(0, -1);
  const hitWall = next.x < 0 || next.y < 0 || next.x >= state.size || next.y >= state.size;
  const hitBody = body.some((p) => p.x === next.x && p.y === next.y);
  if (hitWall || hitBody) {
    return { ...state, dir: safeDir, alive: false, steps: state.steps + 1 };
  }
  const snake = [next, ...state.snake];
  if (!eats) snake.pop();
  const food = eats ? spawnFood(snake, state.size, rng) : state.food;
  return {
    ...state,
    snake,
    dir: safeDir,
    food,
    score: state.score + (eats ? 10 : 0),
    alive: true,
    won: eats && !food,
    steps: state.steps + 1,
  };
}

function key(p) {
  return `${p.x},${p.y}`;
}

function neighbors(p, size) {
  const out = [];
  for (const [name, d] of Object.entries(SNAKE_DIRS)) {
    const nx = p.x + d.x;
    const ny = p.y + d.y;
    if (nx >= 0 && ny >= 0 && nx < size && ny < size) out.push({ x: nx, y: ny, name });
  }
  return out;
}

function floodSize(start, blocked, size) {
  const seen = new Set([key(start)]);
  const stack = [start];
  while (stack.length) {
    const cur = stack.pop();
    for (const n of neighbors(cur, size)) {
      const k = key(n);
      if (seen.has(k) || blocked.has(k)) continue;
      seen.add(k);
      stack.push({ x: n.x, y: n.y });
      if (seen.size > size * size) return seen.size;
    }
  }
  return seen.size;
}

/**
 * BFS to food, with a tail-safety fallback. Returns one of up/down/left/right.
 * The tail is not treated as a permanent wall because it moves every step.
 */
export function chooseSnakeAction(state) {
  if (!state || !state.alive || state.won) return null;
  const head = state.snake[0];
  const size = state.size;
  const body = new Set(state.snake.slice(0, -1).map(key));
  const legal = neighbors(head, size).filter((n) => {
    if (body.has(key(n))) return false;
    return !isOpposite(n.name, state.dir);
  });
  if (!legal.length) return state.dir;

  if (state.food) {
    const prev = new Map();
    const start = { x: head.x, y: head.y };
    const q = [start];
    const seen = new Set([key(start)]);
    let found = null;
    for (let qi = 0; qi < q.length && !found; qi++) {
      const cur = q[qi];
      for (const n of neighbors(cur, size)) {
        const k = key(n);
        if (seen.has(k) || body.has(k)) continue;
        if (n.x === state.food.x && n.y === state.food.y) {
          found = { x: n.x, y: n.y };
          prev.set(k, cur);
          break;
        }
        seen.add(k);
        prev.set(k, cur);
        q.push({ x: n.x, y: n.y });
      }
    }
    if (found) {
      let cur = found;
      let before = prev.get(key(cur));
      while (before && !(before.x === head.x && before.y === head.y)) {
        cur = before;
        before = prev.get(key(cur));
      }
      const dir = Object.entries(SNAKE_DIRS).find(
        ([, d]) => head.x + d.x === cur.x && head.y + d.y === cur.y,
      );
      if (dir) return dir[0];
    }
  }

  // No path: pick the legal move with the most breathing room.
  let best = legal[0];
  let bestScore = -1;
  for (const n of legal) {
    const blocked = new Set(body);
    blocked.add(key(n));
    const score = floodSize({ x: n.x, y: n.y }, blocked, size);
    if (score > bestScore) {
      bestScore = score;
      best = n;
    }
  }
  return best.name;
}

// ---------------------------------------------------------------------------
// Script parsing
// ---------------------------------------------------------------------------

const SCRIPT_LINE = /^\s*([^:：]{1,20})\s*[:：]\s*(.+?)\s*$/;

export function parseScriptLines(text, maxSegments = 60) {
  const out = [];
  let fallback = 0;
  for (const raw of String(text || "").split(/\r?\n/)) {
    const line = raw.trim();
    if (!line) continue;
    const m = line.match(SCRIPT_LINE);
    let speaker;
    let body;
    if (m) {
      speaker = m[1].trim();
      body = m[2].trim();
    } else {
      speaker = fallback % 2 === 0 ? "A" : "B";
      body = line;
      fallback += 1;
    }
    if (!body) continue;
    out.push({ speaker: speaker.slice(0, 20), text: body.slice(0, 4000) });
    if (out.length >= maxSegments) break;
  }
  return out;
}

export function scriptToText(segments) {
  return (segments || []).map((s) => `${s.speaker}: ${s.text}`).join("\n");
}

// ---------------------------------------------------------------------------
// Turtle Soup rule host
// ---------------------------------------------------------------------------

export const TURTLE_PUZZLES = [
  {
    id: "sea-turtle",
    title: "海龟汤",
    surface: "一个男人走进餐馆，点了一碗海龟汤，喝了一口就走出门自杀了。为什么？",
    secret: "他和同伴海难后漂流，同伴骗他吃的是海龟汤，其实是同伴割下自己的肉救他。获救后他第一次喝到真正的海龟汤，发现味道不同，明白同伴牺牲了自己，于是自杀。",
    rules: [
      { test: /海龟|味道|汤/, answer: "yes", reply: "是，关键在那碗汤的味道。" },
      { test: /同伴|朋友|船员|人/, answer: "yes", reply: "是，和同行的人有关。" },
      { test: /自杀|自己.*死|寻死/, answer: "yes", reply: "是，他是自杀。" },
      { test: /海难|漂流|荒岛|船/, answer: "yes", reply: "是，他们经历过海难。" },
      { test: /吃.*人|人肉|割.*肉/, answer: "close", reply: "很接近了，和“吃的东西”有关。" },
      { test: /餐馆|老板|服务员|谋杀/, answer: "no", reply: "不是，餐馆里的人没有害他。" },
    ],
  },
  {
    id: "elevator",
    title: "电梯",
    surface: "一个男人住在十楼。每天下楼都坐电梯，但上楼只坐到七楼，然后走楼梯。雨天他却能直接坐到十楼。为什么？",
    secret: "他个子矮，够不到十楼按钮；雨天带着伞，可以用伞按按钮。",
    rules: [
      { test: /矮|身高|够不到|按钮/, answer: "yes", reply: "是，和身高、按钮有关。" },
      { test: /雨|伞/, answer: "yes", reply: "是，雨天他带着能帮忙的东西。" },
      { test: /电梯.*坏|故障|维修/, answer: "no", reply: "不是，电梯没有坏。" },
      { test: /走.*楼梯|锻炼|健身/, answer: "no", reply: "不是，他并不想走楼梯。" },
      { test: /小孩|孩子/, answer: "no", reply: "不是小孩，他是成年人。" },
    ],
  },
  {
    id: "bar",
    title: "酒吧",
    surface: "一个男人走进酒吧，向酒保要了一杯水。酒保却突然拔枪指着他。男人说“谢谢”，然后离开了。为什么？",
    secret: "男人打嗝不止，想要水止嗝。酒保用枪吓他，他被吓一跳，打嗝停了，于是道谢离开。",
    rules: [
      { test: /打嗝|嗝/, answer: "yes", reply: "是，他有打嗝的毛病。" },
      { test: /吓|惊吓|害怕/, answer: "yes", reply: "是，酒保是在吓他。" },
      { test: /枪.*真|子弹|杀/, answer: "no", reply: "不是，枪没有真的伤害他。" },
      { test: /水|渴/, answer: "yes", reply: "是，水本来是用来止嗝的。" },
      { test: /酒保.*认识|仇人|报复/, answer: "no", reply: "不是，他们并不认识。" },
    ],
  },
  {
    id: "photo",
    title: "照片",
    surface: "男人在看一张照片，说：“我没有兄弟姐妹，但照片里那个人的父亲，是我父亲的儿子。”照片里是谁？",
    secret: "照片里是他的儿子。他父亲的儿子就是他自己。",
    rules: [
      { test: /儿子|孩子/, answer: "yes", reply: "是，照片里是他的孩子。" },
      { test: /自己|本人/, answer: "close", reply: "接近了，但照片里的人不是他本人。" },
      { test: /兄弟|姐妹|哥哥|弟弟/, answer: "no", reply: "不是，他没有兄弟姐妹。" },
      { test: /父亲|爸爸/, answer: "yes", reply: "是，关系绕了一圈仍然指向他。" },
    ],
  },
];

export function ruleTurtleAnswer(puzzle, question) {
  const q = String(question || "");
  for (const rule of puzzle.rules || []) {
    if (rule.test.test(q)) return { verdict: rule.answer, reply: rule.reply };
  }
  return {
    verdict: "irrelevant",
    reply: "与汤底关系不大，换一个角度问“是不是……”。",
  };
}

export const VERDICT_LABEL = {
  yes: "是",
  no: "否",
  close: "接近",
  irrelevant: "无关",
};
