"use strict";
/**
 * Unit + fake-server integration tests for the KV cache tier store.
 * Run: node --test electron/__tests__/kv_cache.test.js
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const fsp = fs.promises;
const os = require("node:os");
const path = require("node:path");
const http = require("node:http");

const {
  KV_BLOCK_BYTES,
  alignBytes,
  normalizeConfig,
  safeSessionId,
  KvStore,
  SlotClient,
  KvService,
  buildLlamaArgs,
} = require("../kv_cache.js");

async function tmpDir(label) {
  const dir = await fsp.mkdtemp(path.join(os.tmpdir(), `kevrai-kv-${label}-`));
  return dir;
}

async function makeSnapshot(dir, name, bytes) {
  const full = path.join(dir, name);
  await fsp.writeFile(full, Buffer.alloc(bytes, 7));
  return full;
}

/** A fake llama-server: /slots/0?action=save|restore against a directory. */
function startFakeServer(dir, { failRestore = false, emptySave = false, failSave = false, saveDelayMs = 0 } = {}) {
  const state = { emptySave, failSave, erased: false, saveDelayMs };
  const server = http.createServer((req, res) => {
    const url = new URL(req.url, "http://127.0.0.1");
    if (req.method !== "POST" || !url.pathname.startsWith("/slots/")) {
      res.writeHead(404).end("{}");
      return;
    }
    let body = "";
    req.on("data", (chunk) => { body += chunk; });
    req.on("end", async () => {
      const action = url.searchParams.get("action");
      let payload = {};
      try { payload = body ? JSON.parse(body) : {}; } catch (_) {}
      const filename = path.basename(String(payload.filename || "slot.bin"));
      const full = path.join(dir, filename);
      try {
        if (action === "save") {
          if (state.saveDelayMs) await new Promise((r) => setTimeout(r, state.saveDelayMs));
          if (state.failSave) {
            await fsp.writeFile(full, Buffer.alloc(10, 7));
            res.writeHead(500, { "content-type": "text/plain" });
            res.end("save failed");
            return;
          }
          const nSaved = state.emptySave ? 0 : 1234;
          await fsp.writeFile(full, Buffer.alloc(state.emptySave ? 0 : 9000, 1));
          res.writeHead(200, { "content-type": "application/json" });
          res.end(JSON.stringify({ id_slot: 0, filename, n_saved: nSaved, n_written: state.emptySave ? 0 : 9000, timings: { save_ms: 4.2 } }));
          return;
        }
        if (action === "restore") {
          if (failRestore) {
            res.writeHead(500, { "content-type": "application/json" });
            res.end(JSON.stringify({ error: "boom" }));
            return;
          }
          const st = await fsp.stat(full).catch(() => null);
          if (!st) {
            res.writeHead(400, { "content-type": "application/json" });
            res.end(JSON.stringify({ error: "not found" }));
            return;
          }
          res.writeHead(200, { "content-type": "application/json" });
          res.end(JSON.stringify({ id_slot: 0, filename, n_restored: 1234, n_read: st.size, timings: { restore_ms: 2.5 } }));
          return;
        }
        if (action === "erase") {
          state.erased = true;
          res.writeHead(200, { "content-type": "application/json" });
          res.end(JSON.stringify({ id_slot: 0, n_erased: 1234 }));
          return;
        }
      } catch (err) {
        res.writeHead(500).end(JSON.stringify({ error: String(err) }));
        return;
      }
      res.writeHead(400).end(JSON.stringify({ error: "bad action" }));
    });
  });
  return new Promise((resolve) => {
    server.listen(0, "127.0.0.1", () => {
      const { port } = server.address();
      resolve({ server, baseUrl: `http://127.0.0.1:${port}`, state });
    });
  });
}

test("alignBytes rounds up to 4 KiB blocks", () => {
  assert.equal(KV_BLOCK_BYTES, 4096);
  assert.equal(alignBytes(0), 0);
  assert.equal(alignBytes(1), 4096);
  assert.equal(alignBytes(4096), 4096);
  assert.equal(alignBytes(4097), 8192);
  assert.equal(alignBytes(NaN), 0);
});

test("normalizeConfig clamps and validates user input", () => {
  const c = normalizeConfig({ budgetGb: -5, ctxSize: 100, cacheType: "q3_k", enabled: 0 });
  assert.equal(c.budgetGb, 0);
  assert.equal(c.ctxSize, 512);
  assert.equal(c.cacheType, "q8_0");
  assert.equal(c.enabled, false);
  const d = normalizeConfig({ budgetGb: 999, ctxSize: 999999, cacheType: "q4_0" });
  assert.equal(d.budgetGb, 512);
  assert.equal(d.ctxSize, 131072);
  assert.equal(d.cacheType, "q4_0");
});

test("safeSessionId never escapes the cache directory", () => {
  const escaped = safeSessionId("../../etc/passwd");
  assert.match(escaped, /^______etc_passwd-[0-9a-f]{8}$/);
  assert.equal(safeSessionId(""), "default");
  assert.equal(safeSessionId("sess_abc-123"), "sess_abc-123");
  // Sanitising must not merge two distinct conversations into one snapshot.
  assert.notEqual(safeSessionId("a/b"), safeSessionId("a_b"));
});

test("recordSave/lookup/stats track hits and 4 KiB capacity", async () => {
  const dir = await tmpDir("basic");
  const store = new KvStore({ dir, budgetBytes: 1024 * 1024 });
  await store.init();
  await makeSnapshot(dir, "s1__m1.bin", 5000);
  const { entry } = await store.recordSave({
    sessionId: "s1", modelKey: "m1", modelPath: "/models/a.gguf",
    filename: "s1__m1.bin", tokens: 900, bytes: 5000,
  });
  assert.equal(entry.aligned, 8192);
  const hit = await store.lookup("s1", "m1");
  assert.ok(hit);
  assert.equal(hit.tokens, 900);
  await store.markRestore(hit.key, 12.5);
  const stats = store.stats();
  assert.equal(stats.entries, 1);
  assert.equal(stats.totalBytes, 8192);
  assert.equal(stats.hits, 1);
  assert.equal(stats.hitRate, 1);
  assert.ok(Math.abs(stats.avgRestoreMs - 12.5) < 1e-9);
});

test("init removes *.bin files that the index does not reference", async () => {
  const dir = await tmpDir("orphan");
  const store = new KvStore({ dir, budgetBytes: 1024 * 1024 });
  await store.init();
  await makeSnapshot(dir, "keep.bin", 4096);
  await store.recordSave({
    sessionId: "keep", modelKey: "m", modelPath: "/m",
    filename: "keep.bin", tokens: 10, bytes: 4096,
  });
  await makeSnapshot(dir, "crash-leftover.bin", 4096);
  await makeSnapshot(dir, "notes.txt", 10);

  const reopened = new KvStore({ dir, budgetBytes: 1024 * 1024 });
  await reopened.init();
  assert.equal(fs.existsSync(path.join(dir, "keep.bin")), true);
  assert.equal(fs.existsSync(path.join(dir, "crash-leftover.bin")), false);
  assert.equal(fs.existsSync(path.join(dir, "notes.txt")), true);
  assert.equal(reopened.stats().entries, 1);
});

test("LRU eviction removes the oldest snapshot when the budget is exceeded", async () => {
  const dir = await tmpDir("lru");
  let clock = 1000;
  const store = new KvStore({ dir, budgetBytes: 2 * 4096 + 1, now: () => clock });
  await store.init();

  for (const name of ["a", "b"]) {
    clock += 100;
    await makeSnapshot(dir, `${name}.bin`, 4096);
    await store.recordSave({ sessionId: name, modelKey: "m", modelPath: "/m", filename: `${name}.bin`, tokens: 1, bytes: 4096 });
  }
  clock += 100;
  await makeSnapshot(dir, "c.bin", 4096);
  const { evicted } = await store.recordSave({
    sessionId: "c", modelKey: "m", modelPath: "/m", filename: "c.bin", tokens: 1, bytes: 4096,
  });

  assert.equal(evicted.length, 1);
  assert.equal(evicted[0], "a::m");
  assert.equal(fs.existsSync(path.join(dir, "a.bin")), false);
  assert.equal(fs.existsSync(path.join(dir, "c.bin")), true);
  assert.equal(store.stats().evictions, 1);
});

test("lookup drops an entry whose snapshot file vanished", async () => {
  const dir = await tmpDir("missing");
  const store = new KvStore({ dir, budgetBytes: 1024 * 1024 });
  await store.init();
  await makeSnapshot(dir, "s.bin", 100);
  await store.recordSave({ sessionId: "s", modelKey: "m", modelPath: "/m", filename: "s.bin", tokens: 1, bytes: 100 });
  await fsp.unlink(path.join(dir, "s.bin"));
  assert.equal(await store.lookup("s", "m"), null);
  assert.equal(store.stats().entries, 0);
});

test("a corrupt index is quarantined and the store starts clean", async () => {
  const dir = await tmpDir("corrupt");
  await fsp.writeFile(path.join(dir, "index.json"), "{not json");
  const store = new KvStore({ dir, budgetBytes: 1024 * 1024 });
  await store.init();
  assert.equal(store.stats().entries, 0);
  const backups = (await fsp.readdir(dir)).filter((f) => f.includes(".corrupt-"));
  assert.equal(backups.length, 1);
});

test("SlotClient aborts an in-flight save when the caller cancels", async () => {
  const dir = await tmpDir("abort-save");
  const { server, baseUrl } = await startFakeServer(dir, { saveDelayMs: 200 });
  try {
    const client = new SlotClient(baseUrl, { timeoutMs: 5000 });
    const controller = new AbortController();
    const pending = client.save("partial.bin", { signal: controller.signal });
    setTimeout(() => controller.abort(), 20);
    await assert.rejects(pending, /abort/i);
  } finally {
    server.close();
  }
});

test("KvService.eraseSlot clears the live slot but keeps disk snapshots", async () => {
  const dir = await tmpDir("erase-slot");
  const { server, baseUrl, state } = await startFakeServer(dir);
  try {
    const svc = await KvService.create({ dir, config: normalizeConfig({ budgetGb: 1 }) });
    svc.setClient(new SlotClient(baseUrl));
    await makeSnapshot(dir, "keep.bin", 4096);
    await svc.store.recordSave({
      sessionId: "s", modelKey: "m", modelPath: "/m",
      filename: "keep.bin", tokens: 10, bytes: 4096,
    });
    await svc.eraseSlot();
    assert.equal(state.erased, true);
    assert.equal((await svc.stats()).entries, 1);
  } finally {
    server.close();
  }
});

test("KvService saves then restores through the llama.cpp slot API", async () => {
  const dir = await tmpDir("service");
  const { server, baseUrl } = await startFakeServer(dir);
  try {
    const config = normalizeConfig({ budgetGb: 1, cacheType: "q8_0" });
    const svc = await KvService.create({ dir, config });
    svc.setClient(new SlotClient(baseUrl));
    const saved = await svc.saveSession({ sessionId: "sess_1", modelPath: "/models/model.gguf" });
    assert.equal(saved.ok, true);
    assert.equal(saved.tokens, 1234);
    assert.equal(saved.bytes, 4096 * 3); // 9000 -> 12288
    const restored = await svc.restoreSession({ sessionId: "sess_1", modelPath: "/models/model.gguf" });
    assert.equal(restored.hit, true);
    assert.equal(restored.tokens, 1234);
    assert.equal(restored.restore_ms, 2.5);
    const stats = await svc.stats();
    assert.equal(stats.entries, 1);
    assert.equal(stats.running, true);
    assert.equal(stats.hits, 1);
  } finally {
    server.close();
  }
});

test("restore failure removes the unusable snapshot", async () => {
  const dir = await tmpDir("restore-fail");
  const { server, baseUrl } = await startFakeServer(dir, { failRestore: true });
  try {
    const svc = await KvService.create({ dir, config: normalizeConfig({ budgetGb: 1 }) });
    svc.setClient(new SlotClient(baseUrl));
    await svc.saveSession({ sessionId: "s", modelPath: "/m.gguf" });
    await assert.rejects(
      () => svc.restoreSession({ sessionId: "s", modelPath: "/m.gguf" }),
      /HTTP 500/,
    );
    const stats = await svc.stats();
    assert.equal(stats.entries, 0);
    assert.equal(stats.hits, 0);
    assert.equal(stats.misses, 1);
  } finally {
    server.close();
  }
});

test("a different cache variant does not reuse or delete another variant", async () => {
  const dir = await tmpDir("variant");
  const { server, baseUrl } = await startFakeServer(dir);
  try {
    const svc = await KvService.create({ dir, config: normalizeConfig({ budgetGb: 1 }) });
    svc.setClient(new SlotClient(baseUrl));
    svc.setRuntimeVariant("f16@4096@1.1.0-dev (build 12858)");
    await svc.saveSession({ sessionId: "s", modelPath: "/m.gguf" });

    svc.setRuntimeVariant("q8_0@4096@1.1.0-dev (build 12858)");
    const miss = await svc.restoreSession({ sessionId: "s", modelPath: "/m.gguf" });
    assert.equal(miss.hit, false);
    assert.equal((await svc.stats()).entries, 1);

    svc.setRuntimeVariant("f16@4096@1.1.0-dev (build 12858)");
    const hit = await svc.restoreSession({ sessionId: "s", modelPath: "/m.gguf" });
    assert.equal(hit.hit, true);
    assert.equal((await svc.stats()).hits, 1);
  } finally {
    server.close();
  }
});

test("clear wipes snapshots and metrics", async () => {
  const dir = await tmpDir("clear");
  const store = new KvStore({ dir, budgetBytes: 1024 * 1024 });
  await store.init();
  await makeSnapshot(dir, "x.bin", 4096);
  await store.recordSave({ sessionId: "x", modelKey: "m", modelPath: "/m", filename: "x.bin", tokens: 1, bytes: 4096 });
  await store.clear();
  assert.equal(store.stats().entries, 0);
  assert.equal(fs.existsSync(path.join(dir, "x.bin")), false);
});

test("an empty slot is skipped instead of replacing a good snapshot", async () => {
  const dir = await tmpDir("empty-slot");
  const { server, baseUrl } = await startFakeServer(dir, { emptySave: true });
  try {
    const svc = await KvService.create({ dir, config: normalizeConfig({ budgetGb: 1 }) });
    svc.setClient(new SlotClient(baseUrl));
    const saved = await svc.saveSession({ sessionId: "s", modelPath: "/m.gguf" });
    assert.equal(saved.skipped, "empty-slot");
    assert.equal((await svc.stats()).entries, 0);
    const bins = (await fsp.readdir(dir)).filter((f) => f.endsWith(".bin"));
    assert.deepEqual(bins, []);
  } finally {
    server.close();
  }
});

test("an empty save keeps the previous good snapshot", async () => {
  const dir = await tmpDir("empty-slot-keeps-good");
  const { server, baseUrl, state } = await startFakeServer(dir);
  try {
    const svc = await KvService.create({ dir, config: normalizeConfig({ budgetGb: 1 }) });
    svc.setClient(new SlotClient(baseUrl));
    const first = await svc.saveSession({ sessionId: "s", modelPath: "/m.gguf" });
    assert.equal(first.ok, true);
    assert.equal(fs.existsSync(path.join(dir, first.filename)), true);

    state.emptySave = true;
    const second = await svc.saveSession({ sessionId: "s", modelPath: "/m.gguf" });
    assert.equal(second.skipped, "empty-slot");
    assert.equal((await svc.stats()).entries, 1);
    assert.equal(fs.existsSync(path.join(dir, first.filename)), true);
  } finally {
    server.close();
  }
});

test("a failed save removes the partial file", async () => {
  const dir = await tmpDir("save-fail-cleanup");
  const { server, baseUrl, state } = await startFakeServer(dir);
  try {
    const svc = await KvService.create({ dir, config: normalizeConfig({ budgetGb: 1 }) });
    svc.setClient(new SlotClient(baseUrl));
    state.failSave = true;
    await assert.rejects(
      () => svc.saveSession({ sessionId: "s", modelPath: "/m.gguf" }),
      /HTTP 500/,
    );
    const leftovers = fs.readdirSync(dir).filter((name) => name.endsWith(".bin"));
    assert.deepEqual(leftovers, []);
    assert.equal((await svc.stats()).entries, 0);
  } finally {
    server.close();
  }
});

test("a failed index write keeps the previous snapshot usable", async () => {
  const dir = await tmpDir("persist-fail");
  const store = new KvStore({ dir, budgetBytes: 1024 * 1024 });
  await store.init();
  await makeSnapshot(dir, "good.bin", 4096);
  await store.recordSave({ sessionId: "s", modelKey: "m", modelPath: "/m", filename: "good.bin", tokens: 10, bytes: 4096 });

  await makeSnapshot(dir, "next.bin", 4096);
  const realPersist = store._persist.bind(store);
  store._persist = async () => { throw new Error("disk full"); };
  await assert.rejects(
    () => store.recordSave({ sessionId: "s", modelKey: "m", modelPath: "/m", filename: "next.bin", tokens: 20, bytes: 4096 }),
    /disk full/,
  );
  store._persist = realPersist;

  const hit = await store.lookup("s", "m");
  assert.ok(hit);
  assert.equal(hit.filename, "good.bin");
  assert.equal(hit.tokens, 10);
  assert.equal(fs.existsSync(path.join(dir, "good.bin")), true);
});

test("clear can erase the live slot so the snapshot is not re-saved", async () => {
  const dir = await tmpDir("clear-erase");
  const { server, baseUrl, state } = await startFakeServer(dir);
  try {
    const svc = await KvService.create({ dir, config: normalizeConfig({ budgetGb: 1 }) });
    svc.setClient(new SlotClient(baseUrl));
    await svc.saveSession({ sessionId: "s", modelPath: "/m.gguf" });
    await svc.clear({ eraseSlot: true });
    assert.equal(state.erased, true);
    assert.equal((await svc.stats()).entries, 0);
    assert.deepEqual(fs.readdirSync(dir).filter((name) => name.endsWith(".bin")), []);
  } finally {
    server.close();
  }
});

test("an index from a different schema is quarantined", async () => {
  const dir = await tmpDir("index-version");
  await fsp.mkdir(dir, { recursive: true });
  await makeSnapshot(dir, "old.bin", 4096);
  await fsp.writeFile(path.join(dir, "index.json"), JSON.stringify({
    version: 99,
    entries: { "s::m": { filename: "old.bin", aligned: 4096 } },
  }));
  const store = new KvStore({ dir, budgetBytes: 1024 * 1024 });
  await store.init();
  assert.equal(store.stats().entries, 0);
  assert.ok(fs.readdirSync(dir).some((name) => name.includes(".corrupt-")));
});

test("a failed eviction index write keeps the new snapshot", async () => {
  const dir = await tmpDir("evict-fail");
  const store = new KvStore({ dir, budgetBytes: 4096, logger: () => {} });
  await store.init();
  await makeSnapshot(dir, "a.bin", 4096);
  await store.recordSave({ sessionId: "a", modelKey: "m", modelPath: "/m", filename: "a.bin", tokens: 1, bytes: 4096 });

  await makeSnapshot(dir, "b.bin", 4096);
  const realPersist = store._persist.bind(store);
  let calls = 0;
  store._persist = async () => {
    calls += 1;
    if (calls >= 2) throw new Error("disk full during eviction");
    return realPersist();
  };
  const saved = await store.recordSave({
    sessionId: "b", modelKey: "m", modelPath: "/m", filename: "b.bin", tokens: 2, bytes: 4096,
  });
  store._persist = realPersist;

  assert.equal(saved.entry.filename, "b.bin");
  assert.equal((await store.stats()).entries, 1);
  assert.equal(fs.existsSync(path.join(dir, "b.bin")), true);
});

test("budget 0 drops every snapshot on write", async () => {
  const dir = await tmpDir("budget-zero");
  const store = new KvStore({ dir, budgetBytes: 0 });
  await store.init();
  await makeSnapshot(dir, "z.bin", 4096);
  const { evicted } = await store.recordSave({
    sessionId: "z", modelKey: "m", modelPath: "/m", filename: "z.bin", tokens: 1, bytes: 4096,
  });
  assert.deepEqual(evicted, ["z::m"]);
  assert.equal(store.stats().entries, 0);
  assert.equal(fs.existsSync(path.join(dir, "z.bin")), false);
});

test("buildLlamaArgs pins one slot only when KV is on", () => {
  const base = buildLlamaArgs({ modelPath: "/m.gguf", port: 1234, ctxSize: 8192, slotDir: "/kv" });
  assert.deepEqual(base, [
    "-m", "/m.gguf", "--host", "127.0.0.1", "--port", "1234",
    "--jinja", "-c", "8192", "-np", "1", "--slot-save-path", "/kv",
  ]);
  const quant = buildLlamaArgs({
    modelPath: "/m.gguf", port: 1234, ctxSize: 4096, slotDir: "/kv", cacheType: "q8_0",
  });
  assert.deepEqual(quant.slice(-4), ["-ctk", "q8_0", "-ctv", "q8_0"]);
  assert.equal(quant.includes("--slot-save-path"), true);
  const noSlot = buildLlamaArgs({ modelPath: "/m.gguf", port: 1, cacheType: "f16" });
  assert.equal(noSlot.includes("--slot-save-path"), false);
  assert.equal(noSlot.includes("-np"), false);
  assert.equal(noSlot.includes("-ctk"), false);
  assert.throws(() => buildLlamaArgs({}), /modelPath required/);
});
