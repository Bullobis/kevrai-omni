"use strict";
/**
 * KV cache tiering store — portable, desktop-safe take on the idea behind
 * MiniMax's MFlashKV (KV cache off HBM onto NVMe, with prefetch).
 *
 * What this module actually does:
 *   - keeps per-session llama.cpp slot snapshots on the local SSD
 *   - accounts capacity in 4 KiB blocks (the unit a raw NVMe read/write uses)
 *   - restores the snapshot before a request so prefill is skipped ("prefetch")
 *   - evicts least-recently-used snapshots when the disk budget is exceeded
 *
 * What it deliberately does NOT do (see docs/KV_CACHE_SSD.md):
 *   - no accelerator-direct NVMe (needs Hopper+/DOCA and a kernel module)
 *   - no MSA2 sparse-attention block selection (needs a model trained for it)
 *   - no raw block writes: we only touch files under our own directory
 *
 * Pure Node (no electron imports) so it can be unit-tested with node:test.
 */

const fs = require("node:fs");
const fsp = fs.promises;
const path = require("node:path");
const crypto = require("node:crypto");

/** Raw NVMe I/O granularity; used only for capacity accounting. */
const KV_BLOCK_BYTES = 4096;
const INDEX_FILE = "index.json";
const CONFIG_FILE = "config.json";
const INDEX_VERSION = 1;
const CACHE_TYPES = ["f16", "bf16", "q8_0", "q5_1", "q4_0"];

const DEFAULT_CONFIG = Object.freeze({
  enabled: true,
  budgetGb: 8,
  cacheType: "q8_0",
  ctxSize: 4096,
  autoRestore: true,
  autoSave: true,
});

function clampNumber(value, lo, hi, fallback) {
  const n = Number(value);
  if (!Number.isFinite(n)) return fallback;
  return Math.min(hi, Math.max(lo, n));
}

function normalizeConfig(raw) {
  const src = raw && typeof raw === "object" ? raw : {};
  const budgetGb = clampNumber(src.budgetGb, 0, 512, DEFAULT_CONFIG.budgetGb);
  const ctxSize = Math.round(clampNumber(src.ctxSize, 512, 131072, DEFAULT_CONFIG.ctxSize) / 256) * 256;
  const cacheType = CACHE_TYPES.includes(src.cacheType) ? src.cacheType : DEFAULT_CONFIG.cacheType;
  return {
    enabled: src.enabled === undefined ? DEFAULT_CONFIG.enabled : !!src.enabled,
    budgetGb,
    cacheType,
    ctxSize,
    autoRestore: src.autoRestore === undefined ? DEFAULT_CONFIG.autoRestore : !!src.autoRestore,
    autoSave: src.autoSave === undefined ? DEFAULT_CONFIG.autoSave : !!src.autoSave,
  };
}

function alignBytes(bytes) {
  const n = Number(bytes);
  if (!Number.isFinite(n) || n <= 0) return 0;
  return Math.ceil(n / KV_BLOCK_BYTES) * KV_BLOCK_BYTES;
}

/** Session ids come from the renderer; keep them path-safe and collision-resistant. */
function safeSessionId(value) {
  const s = String(value == null ? "" : value).trim();
  if (!s) return "default";
  const cleaned = s.replace(/[^A-Za-z0-9_-]/g, "_").slice(0, 48);
  // Sanitising `a/b` and `a_b` to the same name would make two conversations
  // share one snapshot. Keep the readable prefix, append a hash of the raw id.
  if (cleaned === s) return cleaned;
  return `${cleaned || "sess"}-${sha12(s).slice(0, 8)}`;
}

function sha12(text) {
  return crypto.createHash("sha256").update(String(text)).digest("hex").slice(0, 12);
}

/**
 * Stable identity for a model file: path + size + mtime. A re-quantised or
 * replaced GGUF must not inherit the previous file's KV cache.
 */
function modelKeyFor(modelPath, stat, variant = "") {
  const p = path.resolve(String(modelPath || ""));
  const size = stat && Number(stat.size) || 0;
  const mtime = stat && Number(stat.mtimeMs) || 0;
  const base = `${p}|${size}|${mtime}`;
  return sha12(variant ? `${base}|${variant}` : base);
}

async function statModelKey(modelPath, variant = "") {
  const st = await fsp.stat(modelPath).catch(() => null);
  return modelKeyFor(modelPath, st, variant);
}

async function readJson(file, fallback) {
  try {
    const txt = await fsp.readFile(file, "utf8");
    return JSON.parse(txt);
  } catch (_) {
    return fallback;
  }
}

/** Write JSON atomically: temp file in the same dir, then rename. */
async function writeJsonAtomic(file, obj) {
  const tmp = `${file}.${process.pid}.${Date.now()}.tmp`;
  const body = JSON.stringify(obj, null, 2);
  try {
    await fsp.writeFile(tmp, body, "utf8");
    await fsp.rename(tmp, file);
  } catch (err) {
    await fsp.unlink(tmp).catch(() => {});
    throw err;
  }
}

async function loadKvConfig(dir) {
  const raw = await readJson(path.join(dir, CONFIG_FILE), null);
  return normalizeConfig(raw || {});
}

async function saveKvConfig(dir, cfg) {
  const norm = normalizeConfig(cfg);
  await fsp.mkdir(dir, { recursive: true });
  await writeJsonAtomic(path.join(dir, CONFIG_FILE), norm);
  return norm;
}

/**
 * Persistent index + on-disk snapshots.
 *
 * Index shape:
 * {
 *   version: 1,
 *   entries: { [key]: { key, sessionId, modelKey, modelPath, filename,
 *                        bytes, aligned, tokens, createdAt, lastUsed, hits } },
 *   metrics: { hits, misses, evictions, saves, restoreMsTotal, restoreCount }
 * }
 */
class KvStore {
  constructor({ dir, budgetBytes, now, logger } = {}) {
    if (!dir) throw new Error("KvStore: dir required");
    this.dir = dir;
    this.now = typeof now === "function" ? now : Date.now;
    this.log = typeof logger === "function" ? logger : () => {};
    this.budgetBytes = Math.max(0, Number(budgetBytes) || 0);
    this.indexPath = path.join(dir, INDEX_FILE);
    this.entries = Object.create(null);
    this.metrics = KvStore.emptyMetrics();
    this._queue = Promise.resolve();
    this._ready = false;
  }

  static emptyMetrics() {
    return { hits: 0, misses: 0, evictions: 0, saves: 0, restoreMsTotal: 0, restoreCount: 0 };
  }

  /** Serialize index mutations so concurrent saves cannot clobber each other. */
  _serial(fn) {
    const run = this._queue.then(fn, fn);
    this._queue = run.catch(() => {});
    return run;
  }

  async init() {
    await fsp.mkdir(this.dir, { recursive: true });
    let raw = null;
    let unreadable = false;
    try {
      raw = JSON.parse(await fsp.readFile(this.indexPath, "utf8"));
    } catch (err) {
      unreadable = !!err && err.code !== "ENOENT";
    }
    if (raw && typeof raw === "object" && raw.version !== INDEX_VERSION) {
      // Do not interpret an index from a newer/older schema; quarantine it
      // instead of silently trusting fields we may no longer understand.
      unreadable = true;
      raw = null;
    }
    if (raw && typeof raw === "object" && raw.entries && typeof raw.entries === "object") {
      this.metrics = { ...KvStore.emptyMetrics(), ...(raw.metrics || {}) };
      for (const [key, val] of Object.entries(raw.entries)) {
        if (!val || typeof val !== "object" || !val.filename) continue;
        const safe = path.basename(String(val.filename));
        if (safe !== val.filename) continue; // reject traversal from a tampered index
        this.entries[key] = { ...val, filename: safe };
      }
    } else if (unreadable) {
      // Corrupt index: keep the old file for forensics, start clean.
      const backup = `${this.indexPath}.corrupt-${this.now()}`;
      await fsp.rename(this.indexPath, backup).catch(() => {});
      this.log(`kv index unreadable, moved to ${backup}`);
    }
    this._ready = true;
    await this.prune();
    const orphans = await this.pruneOrphans();
    if (orphans) this.log(`kv removed ${orphans} orphan snapshot(s)`);
    return this;
  }

  _ensureReady() {
    if (!this._ready) throw new Error("KvStore.init() not awaited");
  }

  _totalBytes() {
    let total = 0;
    for (const e of Object.values(this.entries)) total += Number(e.aligned) || 0;
    return total;
  }

  async _persist() {
    await writeJsonAtomic(this.indexPath, {
      version: INDEX_VERSION,
      budgetBytes: this.budgetBytes,
      entries: this.entries,
      metrics: this.metrics,
      updatedAt: this.now(),
    });
  }

  setBudgetBytes(bytes) {
    this.budgetBytes = Math.max(0, Number(bytes) || 0);
  }

  /** Record a freshly saved snapshot. Replaces the previous file for the key. */
  recordSave({ sessionId, modelKey, modelPath, filename, tokens, bytes }) {
    return this._serial(async () => {
      this._ensureReady();
      const session = safeSessionId(sessionId);
      const key = `${session}::${modelKey}`;
      const safeName = path.basename(String(filename));
      const full = path.join(this.dir, safeName);
      const st = await fsp.stat(full).catch(() => null);
      if (!st || !st.isFile()) throw new Error(`KV 快照不存在: ${safeName}`);
      const prev = this.entries[key];
      const entry = {
        key,
        sessionId: session,
        modelKey,
        modelPath: String(modelPath || ""),
        filename: safeName,
        bytes: st.size,
        aligned: alignBytes(st.size),
        tokens: Number(tokens) || 0,
        createdAt: prev ? prev.createdAt : this.now(),
        lastUsed: this.now(),
        hits: prev ? prev.hits : 0,
      };
      this.entries[key] = entry;
      this.metrics.saves += 1;
      try {
        await this._persist();
      } catch (err) {
        // Roll the in-memory index back so a failed write cannot make the
        // previous (still on-disk) snapshot unreachable.
        if (prev) this.entries[key] = prev;
        else delete this.entries[key];
        this.metrics.saves -= 1;
        throw err;
      }
      // Delete the superseded snapshot only after the new index is durable.
      // A failed index write must leave the previous file and entry intact.
      if (prev && prev.filename && prev.filename !== safeName) {
        await fsp.unlink(path.join(this.dir, prev.filename)).catch(() => {});
      }
      // The new snapshot is already durable in the index. An eviction write
      // failure must not reject the whole save and make the caller delete the
      // file we just indexed; surface it only in the log.
      let evicted = [];
      try {
        evicted = await this._evictLocked();
      } catch (err) {
        this.log(`kv eviction after save failed: ${String(err && err.message || err).slice(0, 160)}`);
      }
      return { entry, evicted };
    });
  }

  /** Look up a snapshot; a missing file is treated as a miss and dropped. */
  lookup(sessionId, modelKey) {
    return this._serial(async () => {
      this._ensureReady();
      const key = `${safeSessionId(sessionId)}::${modelKey}`;
      const entry = this.entries[key];
      if (!entry) return null;
      const full = path.join(this.dir, entry.filename);
      const st = await fsp.stat(full).catch(() => null);
      if (!st || !st.isFile() || st.size === 0) {
        delete this.entries[key];
        await this._persist();
        return null;
      }
      entry.lastUsed = this.now();
      await this._persist();
      return { ...entry };
    });
  }

  markMiss() {
    return this._serial(async () => {
      this.metrics.misses += 1;
      await this._persist();
    });
  }

  markRestore(key, ms) {
    return this._serial(async () => {
      const entry = this.entries[key];
      if (entry) {
        entry.lastUsed = this.now();
        entry.hits = (entry.hits || 0) + 1;
      }
      // Count a hit only after the server has actually restored the slot.
      this.metrics.hits += 1;
      const value = Number(ms);
      if (Number.isFinite(value) && value >= 0) {
        this.metrics.restoreMsTotal += value;
        this.metrics.restoreCount += 1;
      }
      await this._persist();
    });
  }

  remove(key, { deleteFile = true } = {}) {
    return this._serial(async () => {
      const entry = this.entries[key];
      if (!entry) return false;
      if (deleteFile) await fsp.unlink(path.join(this.dir, entry.filename)).catch(() => {});
      delete this.entries[key];
      await this._persist();
      return true;
    });
  }

  _evictLocked() {
    return (async () => {
      const evicted = [];
      let total = this._totalBytes();
      if (!(this.budgetBytes > 0)) {
        // Budget 0 means "no disk cache": drop everything, keep the index honest.
        for (const entry of Object.values(this.entries)) {
          await fsp.unlink(path.join(this.dir, entry.filename)).catch(() => {});
          delete this.entries[entry.key];
          evicted.push(entry.key);
        }
        if (evicted.length) {
          this.metrics.evictions += evicted.length;
          await this._persist();
        }
        return evicted;
      }
      const ordered = Object.values(this.entries).sort((a, b) => (a.lastUsed || 0) - (b.lastUsed || 0));
      for (const entry of ordered) {
        if (total <= this.budgetBytes) break;
        await fsp.unlink(path.join(this.dir, entry.filename)).catch(() => {});
        delete this.entries[entry.key];
        total -= Number(entry.aligned) || 0;
        evicted.push(entry.key);
      }
      if (evicted.length) {
        this.metrics.evictions += evicted.length;
        await this._persist();
      }
      return evicted;
    })();
  }

  evictIfNeeded() {
    return this._serial(async () => {
      this._ensureReady();
      return this._evictLocked();
    });
  }

  /** Drop index entries whose snapshot file disappeared (manual cleanup, disk error). */
  prune() {
    return this._serial(async () => {
      let changed = false;
      for (const [key, entry] of Object.entries(this.entries)) {
        const st = await fsp.stat(path.join(this.dir, entry.filename)).catch(() => null);
        if (!st || !st.isFile() || st.size === 0) {
          delete this.entries[key];
          changed = true;
        }
      }
      if (changed) await this._persist();
      return changed;
    });
  }

  /**
   * Delete *.bin snapshots that no index entry references. These are left by
   * crashes between the slot write and recordSave, and would otherwise sit on
   * disk outside the budget forever. Only touch files this store owns.
   */
  pruneOrphans() {
    return this._serial(async () => {
      this._ensureReady();
      let names;
      try {
        names = await fsp.readdir(this.dir);
      } catch (_) {
        return 0;
      }
      const referenced = new Set(Object.values(this.entries).map((e) => e.filename));
      let removed = 0;
      for (const name of names) {
        if (!name.endsWith(".bin") || referenced.has(name)) continue;
        const full = path.join(this.dir, name);
        const st = await fsp.stat(full).catch(() => null);
        if (!st || !st.isFile()) continue;
        await fsp.unlink(full).catch(() => {});
        removed += 1;
      }
      return removed;
    });
  }

  clear() {
    return this._serial(async () => {
      for (const entry of Object.values(this.entries)) {
        await fsp.unlink(path.join(this.dir, entry.filename)).catch(() => {});
      }
      this.entries = Object.create(null);
      this.metrics = KvStore.emptyMetrics();
      await this._persist();
      return true;
    });
  }

  list() {
    return Object.values(this.entries)
      .sort((a, b) => (b.lastUsed || 0) - (a.lastUsed || 0))
      .map((e) => ({ ...e }));
  }

  stats() {
    const entries = Object.values(this.entries);
    const total = entries.reduce((sum, e) => sum + (Number(e.aligned) || 0), 0);
    const attempts = this.metrics.hits + this.metrics.misses;
    const avgRestore = this.metrics.restoreCount
      ? this.metrics.restoreMsTotal / this.metrics.restoreCount
      : 0;
    return {
      dir: this.dir,
      entries: entries.length,
      totalBytes: total,
      rawBytes: entries.reduce((sum, e) => sum + (Number(e.bytes) || 0), 0),
      budgetBytes: this.budgetBytes,
      hits: this.metrics.hits,
      misses: this.metrics.misses,
      hitRate: attempts ? this.metrics.hits / attempts : 0,
      evictions: this.metrics.evictions,
      saves: this.metrics.saves,
      avgRestoreMs: avgRestore,
      blockBytes: KV_BLOCK_BYTES,
      items: this.list().slice(0, 50).map((e) => ({
        sessionId: e.sessionId,
        modelPath: e.modelPath,
        tokens: e.tokens,
        bytes: e.aligned,
        lastUsed: e.lastUsed,
      })),
    };
  }
}

/**
 * llama.cpp argv for the managed server. Kept here (not in main.js) so the
 * flag contract — single slot, slot-save-path, KV type — is unit-testable.
 */
function buildLlamaArgs({
  modelPath, port, ctxSize = 4096, slotDir = "", cacheType = "f16",
} = {}) {
  if (!modelPath) throw new Error("buildLlamaArgs: modelPath required");
  const args = [
    "-m", modelPath,
    "--host", "127.0.0.1",
    "--port", String(port),
    "--jinja",
    "-c", String(ctxSize),
  ];
  if (slotDir) {
    // Slot 0 must be the only slot so save/restore has a deterministic target.
    args.push("-np", "1", "--slot-save-path", slotDir);
  }
  if (cacheType && cacheType !== "f16") args.push("-ctk", cacheType, "-ctv", cacheType);
  return args;
}

/** Minimal client for llama.cpp's /slots/{id}?action=save|restore|erase. */
class SlotClient {
  constructor(baseUrl, { slot = 0, timeoutMs = 20000, fetchImpl } = {}) {
    this.baseUrl = String(baseUrl || "").replace(/\/+$/, "");
    this.slot = Number.isInteger(slot) ? slot : 0;
    this.timeoutMs = timeoutMs;
    const impl = fetchImpl || globalThis.fetch;
    if (typeof impl !== "function") throw new Error("SlotClient: fetch unavailable");
    this.fetchImpl = impl;
  }

  async _post(action, body, { signal } = {}) {
    const controller = new AbortController();
    const abort = () => controller.abort();
    if (signal) {
      if (signal.aborted) abort();
      else signal.addEventListener("abort", abort, { once: true });
    }
    const timer = setTimeout(() => controller.abort(), this.timeoutMs);
    try {
      const res = await this.fetchImpl(
        `${this.baseUrl}/slots/${this.slot}?action=${action}`,
        {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify(body || {}),
          signal: controller.signal,
        },
      );
      const text = await res.text();
      if (!res.ok) {
        throw new Error(`slot ${action} 失败: HTTP ${res.status} ${text.slice(0, 200)}`);
      }
      return text ? JSON.parse(text) : {};
    } finally {
      clearTimeout(timer);
      if (signal) signal.removeEventListener("abort", abort);
    }
  }

  save(filename, options = {}) {
    return this._post("save", { filename }, options);
  }

  restore(filename) {
    return this._post("restore", { filename });
  }

  erase() {
    return this._post("erase", {});
  }
}

/**
 * Glue between the store and a running llama-server.
 * One service instance per app; the client is swapped on every model start.
 */
class KvService {
  constructor({ dir, store, client = null, config, logger } = {}) {
    this.dir = dir;
    this.store = store;
    this.client = client;
    this.config = normalizeConfig(config || {});
    this.runtimeVariant = "";
    this.log = typeof logger === "function" ? logger : () => {};
  }

  static async create({ dir, config, logger } = {}) {
    const cfg = normalizeConfig(config || {});
    const store = new KvStore({
      dir,
      budgetBytes: Math.round(cfg.budgetGb * 1024 * 1024 * 1024),
      logger,
    });
    await store.init();
    return new KvService({ dir, store, config: cfg, logger });
  }

  setClient(client) {
    this.client = client || null;
  }

  /**
   * Snapshot compatibility tag for the currently running server. KV layout
   * depends on the cache type (f16 vs quantised) and the allocated context, so
   * changing either must not reuse the old file.
   */
  setRuntimeVariant(variant) {
    this.runtimeVariant = String(variant || "");
  }

  setConfig(config) {
    this.config = normalizeConfig(config || {});
    this.store.setBudgetBytes(Math.round(this.config.budgetGb * 1024 * 1024 * 1024));
  }

  _requireClient() {
    if (!this.client) throw new Error("llama-server 未运行，无法读写 KV 快照");
    return this.client;
  }

  async saveSession({ sessionId = "default", modelPath, signal } = {}) {
    const client = this._requireClient();
    const mkey = await statModelKey(modelPath, this.runtimeVariant);
    // Never write over the last good snapshot. llama.cpp truncates the target
    // before writing; if the slot is empty (n_saved=0) a deterministic name
    // would destroy the cache we are trying to keep.
    const stamp = `${Date.now()}-${crypto.randomBytes(4).toString("hex")}`;
    const filename = `${safeSessionId(sessionId)}__${mkey}.${stamp}.bin`;
    const t0 = Date.now();
    let res;
    try {
      res = await client.save(filename, { signal });
    } catch (err) {
      // A failed save can leave a truncated/partial file under the unique name.
      await fsp.unlink(path.join(this.dir, filename)).catch(() => {});
      throw err;
    }
    const elapsed = Date.now() - t0;
    if (res && Number(res.n_saved) === 0) {
      // Empty slot: keep the previous snapshot for this key instead of
      // replacing a good one with a 0-token file.
      await fsp.unlink(path.join(this.dir, filename)).catch(() => {});
      return { ok: true, skipped: "empty-slot", filename, tokens: 0, bytes: 0 };
    }
    let saved;
    try {
      saved = await this.store.recordSave({
        sessionId,
        modelKey: mkey,
        modelPath,
        filename,
        tokens: res && res.n_saved,
        bytes: res && res.n_written,
      });
    } catch (err) {
      // Don't leave an unindexed snapshot behind if the index write failed.
      await fsp.unlink(path.join(this.dir, filename)).catch(() => {});
      throw err;
    }
    const { entry, evicted } = saved;
    this.log(`kv save ${filename} tokens=${entry.tokens} bytes=${entry.bytes} ms=${Math.round(elapsed)}`);
    return {
      ok: true,
      filename,
      tokens: entry.tokens,
      bytes: entry.aligned,
      save_ms: res && res.timings && Number(res.timings.save_ms) || elapsed,
      evicted,
    };
  }

  async restoreSession({ sessionId = "default", modelPath } = {}) {
    const client = this._requireClient();
    const mkey = await statModelKey(modelPath, this.runtimeVariant);
    const entry = await this.store.lookup(sessionId, mkey);
    if (!entry) {
      await this.store.markMiss();
      return { hit: false, reason: "no-snapshot" };
    }
    const t0 = Date.now();
    try {
      const res = await client.restore(entry.filename);
      const ms = (res && res.timings && Number(res.timings.restore_ms)) || (Date.now() - t0);
      await this.store.markRestore(entry.key, ms);
      this.log(`kv restore ${entry.filename} tokens=${res && res.n_restored} ms=${Math.round(ms)}`);
      return {
        hit: true,
        filename: entry.filename,
        tokens: (res && res.n_restored) || 0,
        restore_ms: ms,
        bytes: entry.aligned,
      };
    } catch (err) {
      // A snapshot the server refuses is worse than no snapshot: drop it.
      await this.store.remove(entry.key).catch(() => {});
      await this.store.markMiss().catch(() => {});
      throw err;
    }
  }

  async stats() {
    const s = this.store.stats();
    return { ...s, running: !!this.client, enabled: this.config.enabled, cacheType: this.config.cacheType };
  }

  /** Erase the live llama.cpp slot without touching on-disk snapshots. */
  async eraseSlot() {
    const client = this._requireClient();
    return client.erase();
  }

  async clear({ eraseSlot = false } = {}) {
    const result = await this.store.clear();
    // Disk snapshots are gone; if a model is still running, its live slot must
    // be erased too, otherwise the next stop/quit would immediately write the
    // old context back and undo the clear.
    if (eraseSlot && this.client) {
      try {
        await this.client.erase();
      } catch (err) {
        this.log(`kv live slot erase skipped: ${String(err && err.message || err).slice(0, 160)}`);
      }
    }
    return result;
  }
}

module.exports = {
  KV_BLOCK_BYTES,
  CACHE_TYPES,
  DEFAULT_CONFIG,
  alignBytes,
  buildLlamaArgs,
  normalizeConfig,
  safeSessionId,
  modelKeyFor,
  statModelKey,
  loadKvConfig,
  saveKvConfig,
  KvStore,
  SlotClient,
  KvService,
};
