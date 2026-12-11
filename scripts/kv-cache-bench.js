#!/usr/bin/env node
"use strict";
/**
 * Real-machine smoke test + benchmark for the SSD KV cache tier.
 *
 * It starts the installed llama-server twice: once cold, once after restoring
 * the slot snapshot from disk, and reports how many prompt tokens the server
 * could reuse (cache_n) and how long prefill took (prompt_ms).
 *
 * Usage:
 *   node scripts/kv-cache-bench.js --model /path/to/model.gguf
 *   node scripts/kv-cache-bench.js --model m.gguf --server /path/to/llama-server --tokens 1500
 *
 * No model is bundled. With no --model the script prints usage and exits 2.
 */

const fs = require("node:fs");
const fsp = fs.promises;
const os = require("node:os");
const path = require("node:path");
const net = require("node:net");
const { spawn } = require("node:child_process");
const { KvService, SlotClient, normalizeConfig } = require("../electron/kv_cache.js");

function parseArgs(argv) {
  const out = { tokens: 1200, ctx: 4096, server: "", model: "", kvType: "f16" };
  for (let i = 0; i < argv.length; i += 1) {
    const key = argv[i];
    const next = argv[i + 1];
    if (key === "--model") { out.model = next; i += 1; }
    else if (key === "--server") { out.server = next; i += 1; }
    else if (key === "--tokens") { out.tokens = Number(next); i += 1; }
    else if (key === "--ctx") { out.ctx = Number(next); i += 1; }
    else if (key === "--kv-type") { out.kvType = String(next); i += 1; }
    else if (key === "--help" || key === "-h") { out.help = true; }
  }
  return out;
}

function findServer() {
  const candidates = [
    process.env.LLAMA_SERVER,
    path.join(os.homedir(), ".local/share/KevraiOmni/engines/llama.cpp/llama-server"),
    "/usr/local/bin/llama-server",
    "/usr/bin/llama-server",
  ].filter(Boolean);
  return candidates.find((p) => fs.existsSync(p)) || "";
}

function freePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.on("error", reject);
    srv.listen(0, "127.0.0.1", () => {
      const { port } = srv.address();
      srv.close(() => resolve(port));
    });
  });
}

function sleep(ms) { return new Promise((r) => setTimeout(r, ms)); }

async function waitHealthy(port, timeoutMs = 60000) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    try {
      const res = await fetch(`http://127.0.0.1:${port}/health`, { signal: AbortSignal.timeout(1500) });
      if (res.ok) return;
    } catch (_) { /* not up yet */ }
    await sleep(250);
  }
  throw new Error(`llama-server 未在 ${timeoutMs}ms 内就绪`);
}

async function startServer({ server, model, ctx, slotDir, kvType }) {
  const port = await freePort();
  const args = ["-m", model, "--host", "127.0.0.1", "--port", String(port),
    "-c", String(ctx), "-np", "1", "-t", "4"];
  if (slotDir) args.push("--slot-save-path", slotDir);
  if (kvType && kvType !== "f16") args.push("-ctk", kvType, "-ctv", kvType);
  const proc = spawn(server, args, { stdio: ["ignore", "pipe", "pipe"] });
  let tail = "";
  proc.stderr.on("data", (d) => { tail = (tail + d.toString()).slice(-2000); });
  proc.stdout.on("data", (d) => { tail = (tail + d.toString()).slice(-2000); });
  try {
    await waitHealthy(port);
  } catch (err) {
    proc.kill("SIGKILL");
    throw new Error(`${err.message}\n${tail.slice(-800)}`);
  }
  return { proc, port, stop: () => stopServer(proc) };
}

async function stopServer(proc) {
  if (!proc || proc.exitCode !== null) return;
  proc.kill("SIGTERM");
  const start = Date.now();
  while (Date.now() - start < 8000 && proc.exitCode === null) await sleep(100);
  if (proc.exitCode === null) proc.kill("SIGKILL");
}

/** Build a prompt that tokenises to roughly `targetTokens` tokens. */
function buildPrompt(rounds) {
  const line = "The quick brown fox jumps over the lazy dog while the archive writes its index to disk. ";
  return line.repeat(rounds);
}

async function complete(port, prompt) {
  const res = await fetch(`http://127.0.0.1:${port}/completion`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({
      prompt,
      n_predict: 1,
      temperature: 0,
      cache_prompt: true,
      stream: false,
    }),
    signal: AbortSignal.timeout(120000),
  });
  const body = await res.json();
  if (!res.ok) throw new Error(`/completion HTTP ${res.status}: ${JSON.stringify(body).slice(0, 300)}`);
  return body;
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  if (args.help || !args.model) {
    console.log("用法: node scripts/kv-cache-bench.js --model <model.gguf> [--server <llama-server>] [--tokens 1200] [--kv-type q8_0]");
    process.exit(args.help ? 0 : 2);
  }
  const server = args.server || findServer();
  if (!server) throw new Error("找不到 llama-server，请用 --server 指定");
  if (!fs.existsSync(args.model)) throw new Error(`模型不存在: ${args.model}`);

  const dir = await fsp.mkdtemp(path.join(os.tmpdir(), "kevrai-kvbench-"));
  const slotDir = path.join(dir, "slots");
  await fsp.mkdir(slotDir, { recursive: true });

  const rounds = Math.max(10, Math.round(args.tokens / 16));
  const prompt = buildPrompt(rounds);

  console.log(`[1/5] 冷启动 (ctx=${args.ctx}, ~${rounds * 16} tokens)`);
  let srv = await startServer({ server, model: args.model, ctx: args.ctx, slotDir, kvType: args.kvType });
  const cold = await complete(srv.port, prompt);
  console.log(`      prompt_n=${cold.timings?.prompt_n} cache_n=${cold.timings?.cache_n ?? 0} prompt_ms=${cold.timings?.prompt_ms?.toFixed(1)}`);

  console.log("[2/5] 保存 slot 快照到 SSD");
  const svc = await KvService.create({ dir: slotDir, config: normalizeConfig({ budgetGb: 4, autoSave: true, autoRestore: true }) });
  svc.setClient(new SlotClient(`http://127.0.0.1:${srv.port}`));
  const saved = await svc.saveSession({ sessionId: "bench", modelPath: args.model });
  console.log(`      saved tokens=${saved.tokens} bytes=${saved.bytes} save_ms=${Math.round(saved.save_ms)}`);
  await srv.stop();
  svc.setClient(null);

  console.log("[3/5] 重启服务并从 SSD 恢复");
  srv = await startServer({ server, model: args.model, ctx: args.ctx, slotDir, kvType: args.kvType });
  svc.setClient(new SlotClient(`http://127.0.0.1:${srv.port}`));
  const restored = await svc.restoreSession({ sessionId: "bench", modelPath: args.model });
  console.log(`      restored=${restored.hit} tokens=${restored.tokens} restore_ms=${restored.restore_ms?.toFixed?.(1) ?? restored.restore_ms}`);

  console.log("[4/5] 用同一 prompt 再请求一次");
  const warm = await complete(srv.port, prompt);
  console.log(`      prompt_n=${warm.timings?.prompt_n} cache_n=${warm.timings?.cache_n ?? 0} prompt_ms=${warm.timings?.prompt_ms?.toFixed(1)}`);

  const stats = await svc.stats();
  console.log(`[5/5] 索引: entries=${stats.entries} bytes=${stats.totalBytes} hitRate=${(stats.hitRate * 100).toFixed(0)}%`);

  await srv.stop();

  const coldMs = Number(cold.timings?.prompt_ms) || 0;
  const warmMs = Number(warm.timings?.prompt_ms) || 0;
  const speedup = warmMs > 0 ? coldMs / warmMs : 0;
  const summary = {
    model: path.basename(args.model),
    kv_type: args.kvType,
    prompt_tokens: cold.timings?.prompt_n || 0,
    cold_prompt_ms: Number(coldMs.toFixed(2)),
    warm_prompt_ms: Number(warmMs.toFixed(2)),
    cache_n_warm: warm.timings?.cache_n ?? 0,
    restore_ms: restored.restore_ms,
    snapshot_bytes: saved.bytes,
    snapshot_tokens: saved.tokens,
    prefill_speedup: Number(speedup.toFixed(2)),
    kv_dir: slotDir,
  };
  console.log("\n" + JSON.stringify(summary, null, 2));

  const ok = restored.hit && (warm.timings?.cache_n || 0) > 0;
  console.log(ok ? "\nPASS: 重启后命中 SSD 快照，服务端复用了 token" : "\nFAIL: 快照未生效");
  process.exit(ok ? 0 : 1);
}

main().catch((err) => {
  console.error("ERROR:", err.message);
  process.exit(1);
});
