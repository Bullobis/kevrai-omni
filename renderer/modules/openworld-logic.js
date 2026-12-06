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

// ---------------------------------------------------------------------------
// Playable avatar: text -> deterministic low-poly point person
// ---------------------------------------------------------------------------

export const AVATAR_COLORS = {
  black: [0.10, 0.10, 0.13],
  brown: [0.34, 0.22, 0.14],
  blonde: [0.86, 0.69, 0.35],
  red: [0.66, 0.19, 0.16],
  silver: [0.80, 0.82, 0.86],
  blue: [0.20, 0.40, 0.76],
  green: [0.18, 0.52, 0.32],
  pink: [0.86, 0.45, 0.63],
  purple: [0.48, 0.31, 0.66],
  white: [0.94, 0.94, 0.94],
  grey: [0.45, 0.47, 0.50],
  yellow: [0.92, 0.76, 0.22],
  orange: [0.90, 0.46, 0.16],
  navy: [0.12, 0.18, 0.34],
  skinLight: [0.93, 0.76, 0.62],
  skinTan: [0.78, 0.56, 0.39],
  skinDeep: [0.52, 0.34, 0.24],
  shoe: [0.13, 0.14, 0.17],
  glass: [0.10, 0.13, 0.16],
};

const COLOR_WORDS = [
  ["银白", "silver"], ["银色", "silver"], ["白发", "silver"], ["银", "silver"],
  ["金", "blonde"], ["黄发", "blonde"],
  ["红", "red"], ["棕", "brown"], ["咖啡", "brown"],
  ["黑", "black"], ["蓝", "blue"], ["绿", "green"], ["粉", "pink"],
  ["紫", "purple"], ["白", "white"], ["灰", "grey"], ["橙", "orange"],
];

function colorFrom(text, fallback) {
  for (const [word, key] of COLOR_WORDS) {
    if (text.includes(word)) return key;
  }
  return fallback;
}

/** Turn a natural-language appearance sentence into a stable, renderable spec. */
export function parseCharacterSpec(input) {
  const text = String(input || "").trim().toLowerCase();
  const hairMatch = text.match(/(银白|银色|白发|银|金|黄|红|棕|咖啡|黑|蓝|绿|粉|紫|白|灰|橙)?\s*(长发|短发|卷发|直发|寸头|披肩|马尾|头发|发)/);
  const hairColor = hairMatch && hairMatch[1] ? colorFrom(hairMatch[1], "black") : "black";
  let hairStyle = "medium";
  if (/光头|秃|无发/.test(text)) hairStyle = "bald";
  else if (/长发|披肩|马尾|及腰/.test(text)) hairStyle = "long";
  else if (/短发|寸头|齐耳/.test(text)) hairStyle = "short";
  else if (/卷发|波浪/.test(text)) hairStyle = "curly";

  const outfitMatch = text.match(/(银白|银|金|红|棕|黑|蓝|绿|粉|紫|白|灰|橙|黄)?\s*(衬衫|t恤|tee|裙子|连衣裙|西装|夹克|卫衣|外套|背心|长裤|短裤|牛仔裤|衣服)/);
  let outfitColor = "blue";
  let outfitStyle = "shirt";
  if (outfitMatch) {
    outfitColor = outfitMatch[1] ? colorFrom(outfitMatch[1], "blue") : "blue";
    const cloth = outfitMatch[2];
    if (/裙/.test(cloth)) outfitStyle = "dress";
    else if (/西装/.test(cloth)) outfitStyle = "suit";
    else if (/夹克|外套|卫衣/.test(cloth)) outfitStyle = "jacket";
    else if (/背心/.test(cloth)) outfitStyle = "vest";
    else if (/长裤|短裤|牛仔/.test(cloth)) outfitStyle = "pants";
    else outfitStyle = "shirt";
  }
  // “黑长裤/白裙子”这类没有颜色紧邻布料时，再单独找一次颜色。
  if (!outfitMatch) outfitColor = colorFrom(text, "blue");

  let skin = "light";
  if (/深色皮肤|黑皮肤|古铜|黝黑/.test(text)) skin = "deep";
  else if (/小麦|晒黑|健康肤色/.test(text)) skin = "tan";
  else if (/白皙|白皮肤|冷白/.test(text)) skin = "light";

  let height = "normal";
  if (/很高|高个|个子高|高挑/.test(text)) height = "tall";
  else if (/很矮|矮个|娇小|个子矮/.test(text)) height = "short";
  else if (/小孩|儿童|孩子/.test(text)) height = "child";

  let build = "normal";
  if (/肌肉|壮|魁梧|健壮/.test(text)) build = "strong";
  else if (/很瘦|瘦|纤细|苗条/.test(text)) build = "slim";
  else if (/胖|圆润|微胖/.test(text)) build = "round";

  const accessories = [];
  if (/眼镜|墨镜/.test(text)) accessories.push("glasses");
  if (/帽子|鸭舌帽|礼帽|棒球帽/.test(text)) accessories.push("hat");
  if (/耳机/.test(text)) accessories.push("headphones");
  if (/口罩/.test(text)) accessories.push("mask");

  return {
    prompt: String(input || "").trim(),
    hairColor, hairStyle, outfitColor, outfitStyle, skin, height, build, accessories,
  };
}

const HEIGHTS = { tall: 1.78, normal: 1.58, short: 1.38, child: 1.08 };
const SKIN = { light: "skinLight", tan: "skinTan", deep: "skinDeep" };

function mulberry(seed) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6D2B79F5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function sceneColor(name) {
  return AVATAR_COLORS[name] || AVATAR_COLORS.grey;
}

function push(out, x, y, z, rgb) {
  out.push(x, y, z, rgb[0], rgb[1], rgb[2]);
}

function sphere(out, cx, cy, cz, r, count, rgb, rand, hemi = 0) {
  for (let i = 0; i < count; i++) {
    const u = rand() * 2 - 1;
    const phi = rand() * Math.PI * 2;
    const rr = Math.sqrt(Math.max(0, 1 - u * u));
    const x = cx + Math.cos(phi) * rr * r;
    const y = cy + u * r;
    const z = cz + Math.sin(phi) * rr * r;
    if (hemi > 0 && y < cy + r * (1 - hemi)) continue;
    if (hemi < 0 && y > cy + r * (1 + hemi)) continue;
    push(out, x, y, z, rgb);
  }
}

function box(out, cx, cy, cz, sx, sy, sz, count, rgb, rand) {
  for (let i = 0; i < count; i++) {
    push(out,
      cx + (rand() - 0.5) * sx,
      cy + (rand() - 0.5) * sy,
      cz + (rand() - 0.5) * sz, rgb);
  }
}

function cylinder(out, x0, y0, z0, x1, y1, z1, r, count, rgb, rand) {
  for (let i = 0; i < count; i++) {
    const t = rand();
    const a = rand() * Math.PI * 2;
    const rr = Math.sqrt(rand()) * r;
    push(out,
      x0 + (x1 - x0) * t + Math.cos(a) * rr,
      y0 + (y1 - y0) * t,
      z0 + (z1 - z0) * t + Math.sin(a) * rr, rgb);
  }
}

/** Build a point-cloud person. Feet sit at y=0; the figure faces +z. */
export function buildAvatarPoints(spec) {
  const s = spec || parseCharacterSpec("");
  const rand = mulberry(0x9e3779b9 ^ (s.prompt || "").length * 2654435761);
  const H = HEIGHTS[s.height] || HEIGHTS.normal;
  const skin = sceneColor(SKIN[s.skin] || "skinLight");
  const hair = sceneColor(s.hairColor);
  const outfit = sceneColor(s.outfitColor);
  const pants = s.outfitStyle === "pants" ? outfit : sceneColor("navy");
  const shoe = sceneColor("shoe");
  const buildW = s.build === "strong" ? 1.24 : s.build === "slim" ? 0.82 : s.build === "round" ? 1.16 : 1;
  const headR = H * 0.082;
  const headY = H - headR * 1.35;
  const shoulderY = H * 0.78;
  const hipY = H * 0.47;
  const waistW = H * 0.135 * buildW;
  const chestW = H * 0.175 * buildW;
  const depth = H * 0.095 * (s.build === "round" ? 1.35 : 1);
  const out = [];

  // head + neck
  sphere(out, 0, headY, 0, headR, 230, skin, rand);
  box(out, 0, headY - headR * 1.35, 0, headR * 0.55, headR * 0.55, headR * 0.5, 40, skin, rand);

  // hair
  if (s.hairStyle !== "bald") {
    sphere(out, 0, headY + headR * 0.10, -headR * 0.03, headR * 1.06, 190, hair, rand, 0.45);
    if (s.hairStyle === "long") {
      box(out, 0, headY - headR * 1.5, -headR * 0.92, headR * 1.55, headR * 3.4, headR * 0.45, 150, hair, rand);
      box(out, -headR * 0.92, headY - headR * 1.0, 0, headR * 0.35, headR * 2.6, headR * 1.1, 60, hair, rand);
      box(out, headR * 0.92, headY - headR * 1.0, 0, headR * 0.35, headR * 2.6, headR * 1.1, 60, hair, rand);
    } else if (s.hairStyle === "short") {
      box(out, 0, headY + headR * 0.92, -headR * 0.15, headR * 1.35, headR * 0.32, headR * 1.3, 45, hair, rand);
    } else if (s.hairStyle === "curly") {
      for (let i = 0; i < 9; i++) {
        const a = (i / 9) * Math.PI * 2;
        sphere(out, Math.cos(a) * headR * 0.85, headY + headR * 0.35 + (i % 3) * headR * 0.22,
          Math.sin(a) * headR * 0.85, headR * 0.40, 24, hair, rand);
      }
    }
  }

  // torso: shirt / jacket / dress
  const torsoTop = shoulderY;
  const torsoBottom = s.outfitStyle === "dress" ? hipY * 0.62 : hipY;
  box(out, 0, (torsoTop + torsoBottom) / 2, 0,
    chestW * 2, torsoTop - torsoBottom, depth * 2, 300, outfit, rand);
  if (s.outfitStyle === "jacket" || s.outfitStyle === "suit") {
    box(out, 0, (torsoTop + torsoBottom) / 2, depth * 0.42,
      chestW * 0.45, torsoTop - torsoBottom, depth * 0.82, 80, sceneColor("white"), rand);
  }
  if (s.outfitStyle === "dress") {
    box(out, 0, torsoBottom * 0.78, 0,
      chestW * 2.9, torsoBottom * 0.6, depth * 2.2, 180, outfit, rand);
  }

  // arms
  const armDrop = H * 0.30;
  for (const side of [-1, 1]) {
    const sx = side * chestW * 0.98;
    cylinder(out, sx, shoulderY - H * 0.01, 0, side * (chestW * 1.20), shoulderY - armDrop, 0,
      H * 0.026 * buildW, 90, outfit, rand);
    cylinder(out, side * (chestW * 1.20), shoulderY - armDrop, 0,
      side * (chestW * 1.28), shoulderY - armDrop - H * 0.10, H * 0.008,
      H * 0.022, 55, skin, rand);
    sphere(out, side * (chestW * 1.28), shoulderY - armDrop - H * 0.115, 0,
      H * 0.028, 40, skin, rand);
  }

  // legs
  for (const side of [-1, 1]) {
    const lx = side * waistW * 0.55;
    cylinder(out, lx, hipY, 0, lx, H * 0.07, 0, H * 0.040 * buildW, 120, pants, rand);
    box(out, lx, H * 0.032, H * 0.025, H * 0.085, H * 0.055, H * 0.15, 55, shoe, rand);
  }

  // accessories
  if (s.accessories.includes("glasses")) {
    const gy = headY + headR * 0.12;
    const gz = headR * 0.96;
    for (const side of [-1, 1]) {
      box(out, side * headR * 0.38, gy, gz, headR * 0.48, headR * 0.32, headR * 0.08, 35, sceneColor("glass"), rand);
    }
    box(out, 0, gy, gz, headR * 0.28, headR * 0.08, headR * 0.06, 12, sceneColor("glass"), rand);
  }
  if (s.accessories.includes("hat")) {
    const brimY = headY + headR * 0.82;
    cylinder(out, 0, brimY, 0, 0, brimY + H * 0.006, 0, headR * 1.55, 90, sceneColor("black"), rand);
    cylinder(out, 0, brimY, 0, 0, brimY + headR * 0.9, 0, headR * 0.88, 100, sceneColor("black"), rand);
  }
  if (s.accessories.includes("headphones")) {
    const bandY = headY + headR * 0.95;
    box(out, 0, bandY, 0, headR * 2.2, headR * 0.18, headR * 0.22, 40, sceneColor("black"), rand);
    for (const side of [-1, 1]) {
      box(out, side * headR * 1.05, headY, 0, headR * 0.28, headR * 0.62, headR * 0.62, 35, sceneColor("black"), rand);
    }
  }
  if (s.accessories.includes("mask")) {
    box(out, 0, headY - headR * 0.25, headR * 0.86, headR * 1.25, headR * 0.55, headR * 0.10, 45, sceneColor("white"), rand);
  }

  const count = out.length / 6;
  const pos = new Float32Array(count * 3);
  const col = new Float32Array(count * 3);
  for (let i = 0; i < count; i++) {
    pos[i * 3] = out[i * 6];
    pos[i * 3 + 1] = out[i * 6 + 1];
    pos[i * 3 + 2] = out[i * 6 + 2];
    col[i * 3] = out[i * 6 + 3];
    col[i * 3 + 1] = out[i * 6 + 4];
    col[i * 3 + 2] = out[i * 6 + 5];
  }
  return { positions: pos, colors: col, count, height: H };
}

/** Move a player on the XZ plane; yaw 0 looks toward -Z. */
export function stepPlayer(player, keys = {}, dt = 0, bounds = 1.25) {
  const p = { x: 0, z: 0, yaw: 0, ...(player || {}) };
  const k = keys || {};
  const forward = (k.w ? 1 : 0) - (k.s ? 1 : 0);
  const right = (k.d ? 1 : 0) - (k.a ? 1 : 0);
  if (!forward && !right) return { ...p, moving: false };
  const len = Math.hypot(forward, right) || 1;
  const speed = (k.shift ? 3.6 : 1.7) * Math.max(0, Math.min(0.1, dt));
  const fx = -Math.sin(p.yaw), fz = -Math.cos(p.yaw);
  const rx = Math.cos(p.yaw), rz = -Math.sin(p.yaw);
  const dx = ((fx * forward + rx * right) / len) * speed;
  const dz = ((fz * forward + rz * right) / len) * speed;
  return {
    ...p,
    x: Math.max(-bounds, Math.min(bounds, p.x + dx)),
    z: Math.max(-bounds, Math.min(bounds, p.z + dz)),
    moving: true,
  };
}

export function characterSummary(spec) {
  const s = spec || parseCharacterSpec("");
  const hair = { black: "黑发", brown: "棕发", blonde: "金发", red: "红发", silver: "银发",
    blue: "蓝发", green: "绿发", pink: "粉发", purple: "紫发", white: "白发", grey: "灰发" }[s.hairColor] || "黑发";
  const style = { long: "长发", short: "短发", medium: "中发", curly: "卷发", bald: "光头" }[s.hairStyle] || "中发";
  const cloth = { shirt: "衬衫", dress: "裙子", suit: "西装", jacket: "夹克", vest: "背心", pants: "长裤" }[s.outfitStyle] || "衬衫";
  const acc = s.accessories.length ? ` · ${s.accessories.map((a) => ({ glasses: "眼镜", hat: "帽子", headphones: "耳机", mask: "口罩" }[a] || a)).join("、")}` : "";
  return `${hair}${style} · ${cloth}${acc}`;
}
