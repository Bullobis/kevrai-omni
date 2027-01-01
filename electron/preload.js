"use strict";
/**
 * Kevrai Omni — preload (hardened context bridge).
 *
 * Rules:
 *   - Expose ONLY the audit-approved API on `window.kevrai`. No `ipcRenderer`
 *     and no Node primitives leak into the renderer.
 *   - Validate inputs at the bridge: type checks, length caps, enum checks.
 *   - Wrap every `invoke` in a Promise that *normalizes* errors to plain
 *     `Error` (string-only) so renderer cannot introspect internals.
 *
 * Renderer talks only to `window.kevrai`. contextIsolation is on, sandbox is
 * on, so the worst the renderer can do is call these names with bad args.
 */

const { contextBridge, ipcRenderer, webUtils } = require("electron");

// A sandboxed preload must be a SINGLE FILE: the sandbox cannot require other
// local scripts (Electron docs, "Breach to Barrier"). This pure normalizer is
// therefore inlined here; keep it in sync with electron/measure-args.js, which
// is retained as the copy imported by the plain-Node unit tests.
function normalizeMeasureArgs(opts) {
  const o = Array.isArray(opts) ? { urls: opts } : opts;
  if (o === null || typeof o !== "object") {
    throw new Error("opts must be an object or an array of urls");
  }
  const { urls } = o;
  if (!Array.isArray(urls)) throw new Error("urls must be an array of strings");
  const clean = [];
  for (const u of urls) {
    if (typeof u !== "string" || !/^https?:\/\//.test(u)) {
      throw new Error("each url must be an http(s) string");
    }
    clean.push(u.slice(0, 2048));
    if (clean.length >= 32) break;
  }
  const payload = { urls: clean };
  if (o.force === true) payload.force = true;
  if (Number.isFinite(o.file_size) && o.file_size > 0) {
    payload.file_size = Math.trunc(o.file_size);
  }
  return payload;
}

// ---------------------------------------------------------------------------
// Internal helpers (not exported)
// ---------------------------------------------------------------------------

const ERR_PRELUED = "kevrai:";

function exposeErr(name, e) {
  // Strip out stack traces and chans; renderer never sees raw ipcError.
  const msg = (e && e.message) ? String(e.message) : String(e);
  return new Error(`${ERR_PRELUED}${name}: ${msg}`);
}

function assert(cond, msg) {
  if (!cond) throw new Error(msg || "assertion failed");
}
function assertString(v, name, max = 256) {
  if (typeof v !== "string" || v.length === 0 || v.length > max) {
    throw new Error(`${name}: must be a non-empty string ≤${max}`);
  }
}
function assertEnum(v, list, name) {
  if (typeof v !== "string" || !list.includes(v)) {
    throw new Error(`${name}: must be one of ${list.join("|")}`);
  }
}
function assertObject(v, name) {
  if (!v || typeof v !== "object" || Array.isArray(v)) {
    throw new Error(`${name}: must be an object`);
  }
}
function assertOptionalString(v, name, max = 256) {
  if (v == null) return;
  if (typeof v !== "string" || v.length > max) {
    throw new Error(`${name}: must be string ≤${max}`);
  }
}

// Wraps `invoke(channel, ...args)` so renderer cannot pick arbitrary channels.
function invoke(channel, ...args) {
  return ipcRenderer.invoke(channel, ...args).catch((e) => {
    throw exposeErr(channel, e);
  });
}

// Wrap `ipcRenderer.on` and only forward specific, allowlisted channels with
// a safely-shaped payload. Return an unsubscribe function (renderer-clean).
function listen(channel, cb) {
  if (typeof cb !== "function") return () => {};
  const handler = (_event, payload) => {
    try { cb(payload); } catch (_) {}
  };
  ipcRenderer.on(channel, handler);
  return () => ipcRenderer.removeListener(channel, handler);
}

// ---------------------------------------------------------------------------
// Public API surface — mirror of electron/main.js handler list.
// ---------------------------------------------------------------------------

const api = {
  // ----- Version / updates -----
  getAppVersion: () => invoke("kevrai:app-version")
    .then((v) => (typeof v === "string" ? v : ""))
    .catch(() => ""),
  checkUpdates:     () => invoke("kevrai:check-updates"),
  downloadUpdate:   () => invoke("kevrai:download-update"),
  installUpdate:    () => invoke("kevrai:install-update"),
  // Workspaces (profiles)
  workspaceList:    () => invoke("kevrai:workspaces:list"),
  workspaceCreate:  (name) => invoke("kevrai:workspaces:create", name),
  workspaceRename:  (id, name) => {
    assertString(id, "id", 40);
    return invoke("kevrai:workspaces:rename", id, name);
  },
  workspaceRemove:  (id) => {
    assertString(id, "id", 40);
    return invoke("kevrai:workspaces:remove", id);
  },
  workspaceSwitch:  (id) => {
    assertString(id, "id", 40);
    return invoke("kevrai:workspaces:switch", id);
  },
  onUpdateAvailable: (cb) => listen("kevrai:update-available", cb),
  onUpdateProgress: (cb) => listen("kevrai:update-progress", cb),
  onUpdateDownloaded:(cb) => listen("kevrai:update-downloaded", cb),
  onUpdateError:    (cb) => listen("kevrai:update-error", cb),

  // ----- Settings -----
  getSettings:   () => invoke("kevrai:get-settings"),
  putSettings:   (s) => {
    assertObject(s, "settings");
    return invoke("kevrai:put-settings", s);
  },

  // ----- Detection -----
  detectGPU:     () => invoke("kevrai:detect-gpu"),

  // ----- Models / catalog (legacy surface kept for renderer/app.js compat) -----
  health:        () => invoke("api:health"),
  // Faster Whisper speech recognition / translation.
  asrCapabilities: () => invoke("api:asr:capabilities"),
  asr:           (payload) => invoke("api:asr", payload),
  // Sentence-transformers text embeddings.
  embeddingsCapabilities: () => invoke("api:embeddings:capabilities"),
  embeddings:             (payload) => invoke("api:embeddings", payload),
  // Local knowledge base / RAG.
  knowledgeCapabilities: () => invoke("api:knowledge:capabilities"),
  knowledgeList:    () => invoke("api:knowledge:list"),
  knowledgeCreate:  (payload) => invoke("api:knowledge:create", payload),
  knowledgeGet:     (kbId) => invoke("api:knowledge:get", kbId),
  knowledgeDelete:  (kbId) => invoke("api:knowledge:delete", kbId),
  knowledgeDocs:    (kbId) => invoke("api:knowledge:docs", kbId),
  knowledgeAddDoc:  (payload) => invoke("api:knowledge:add-doc", payload),
  knowledgeDeleteDoc: (payload) => invoke("api:knowledge:delete-doc", payload),
  knowledgeSetPin:  (payload) => invoke("api:knowledge:set-pin", payload),
  knowledgeSearch:  (payload) => invoke("api:knowledge:search", payload),
  knowledgeAsk:     (payload) => invoke("api:knowledge:ask", payload),
  knowledgeExport:  (kbId) => invoke("api:knowledge:export", kbId),
  knowledgeImport:  (payload) => invoke("api:knowledge:import", payload),
  backupDiskGet:     () => invoke("api:backup:disk:get"),
  backupDiskPut:     (payload) => invoke("api:backup:disk:put", payload),
  // WebDAV cloud backup sync.
  webdavConfigGet:   () => invoke("api:backup:webdav:config:get"),
  webdavConfigSet:   (payload) => invoke("api:backup:webdav:config:set", payload),
  webdavTest:        (payload) => invoke("api:backup:webdav:test", payload),
  webdavPush:        () => invoke("api:backup:webdav:push"),
  webdavPull:        (payload) => invoke("api:backup:webdav:pull", payload),
  // On-device text translation.
  translate:        (payload) => invoke("api:translate", payload),
  // Demucs music source separation.
  separationCapabilities: () => invoke("api:separation:capabilities"),
  separation:             (payload) => invoke("api:separation", payload),
  separationStream:       (params) => invoke("api:separation:stream", params),
  piperCapabilities:      () => invoke("api:tts-piper:capabilities"),
  piperSynthesize:        (payload) => invoke("api:tts-piper:synthesize", payload),
  piperStream:            (params) => invoke("api:tts-piper:stream", params),
  // Open World Lab: Panoramax street search, depth point cloud, audio workshop.
  openworldStatus:        () => invoke("api:openworld:status"),
  openworldPipelineStatus:() => invoke("api:openworld:pipeline-status"),
  openworldPipelineRun: (payload) => invoke("api:openworld:pipeline-run", payload || {}),
  openworldStreetSearch:  (payload) => invoke("api:openworld:street-search", payload),
  openworldStreetImage:   (url) => {
    assertString(url, "url", 4096);
    return invoke("api:openworld:street-image", url);
  },
  openworldDepthModel:    () => invoke("api:openworld:depth-model"),
  openworldDepth:         (payload) => invoke("api:openworld:depth", payload),
  openworldReconstruct:   (payload) => invoke("api:openworld:reconstruct", payload),
  openworldSceneFile:     (sceneId) => {
    assertString(sceneId, "scene_id", 80);
    return invoke("api:openworld:scene-file", sceneId);
  },
  // 骨骼角色：内置示例资产 + 读取本地 GLB / FBX
  rigSample:             () => invoke("api:rig:sample"),
  rigSampleScene:        () => invoke("api:rig:sample-scene"),
  rigReadScene:          (filePath) => {
    assert(isString(filePath, 4096), "path: invalid");
    return invoke("api:rig:read-scene", filePath);
  },
  rigReadModel:          (filePath) => {
    assertString(filePath, "path", 4096);
    return invoke("api:rig:read-model", filePath);
  },
  rigReadCloud:          (filePath) => {
    assertString(filePath, "path", 4096);
    return invoke("api:rig:read-cloud", filePath);
  },
  openworldAudioScript:   (payload) => invoke("api:openworld:audio-script", payload),
  openworldAudioSynth:    (payload) => invoke("api:openworld:audio-synthesize", payload),
  openworldAudioFile:     (jobId) => {
    assertString(jobId, "job_id", 80);
    return invoke("api:openworld:audio-file", jobId);
  },
  openworldDecide:        (payload) => invoke("api:openworld:decide", payload),
  openworldTurtle:        (payload) => invoke("api:openworld:turtle", payload),
  multimodalCapabilities: () => invoke("api:multimodal:capabilities"),
  multimodalChat:         (payload) => invoke("api:multimodal:chat", payload),
  multimodalGenerateImage:(payload) => invoke("api:multimodal:generate-image", payload),
  localTransformersChat:  (payload) => invoke("api:local:transformers-chat", payload),
  localVideo:             (payload) => invoke("api:local:video", payload),
  localAudio:             (payload) => invoke("api:local:audio", payload),
  localTTS:               (payload) => invoke("api:local:tts", payload),
  // Native MusicGen text-to-music.
  musicCapabilities: () => invoke("api:music:capabilities"),
  musicGenerate:     (payload) => invoke("api:music:generate", payload),
  // ClawdChat heartbeat (runs server-side; credential stays in the sidecar).
  clawdchatHeartbeat: () => invoke("api:clawdchat-heartbeat"),
  categories:    () => invoke("api:categories"),
  models:        (params) => {
    const p = (params == null || typeof params === "object") ? (params || {}) : {};
    assertObject(p, "params");
    const clean = {};
    if (p.category != null) { assertString(p.category, "category", 64); clean.category = p.category; }
    if (p.q       != null) { assertString(p.q, "q", 200); clean.q = p.q; }
    if (p.search   != null) { assertString(p.search, "search", 200); clean.q = p.search; }
    return invoke("api:models", clean);
  },
  listModels:    (filter) => {
    const f = (filter == null) ? {} : filter;
    if (f && typeof f !== "object") throw new Error("filter: must be an object");
    const clean = {};
    if (f.category != null) { assertString(f.category, "category", 64); clean.category = f.category; }
    if (f.search   != null) { assertString(f.search, "search", 200); clean.q = f.search; }
    return invoke("api:models", clean);
  },
  modelDetail:   (id) => { assertString(id, "id", 128); return invoke("api:model:detail", id); },
  modelRevisions:(id) => { assertString(id, "id", 128); return invoke("api:model:revisions", id); },
  modelGgufFiles:(id, revision) => {
    assertString(id, "id", 128);
    assertOptionalString(revision, "revision", 128);
    return invoke("api:model:gguf-files", id, revision || "");
  },
  getModelDetail:(id) => { assertString(id, "id", 128); return invoke("api:model:detail", id); },
  ggufRepos:     () => invoke("api:gguf-repos"),

  // ----- Engines -----
  engineRoute:   (params) => invoke("api:engine:route", params || {}),
  // 外部 OpenAI 兼容服务（vLLM / SGLang / Ollama）
  vllmStatus:    () => invoke("api:vllm:status"),
  vllmConfig:    (payload) => invoke("api:vllm:config", payload || {}),
  vllmModels:    (baseUrl) => invoke("api:vllm:models", baseUrl || ""),
  /** 本机外部推理服务扫描（vLLM / SGLang / Ollama / ComfyUI …）。 */
  externalScan:  (force) => invoke("api:engines:external-scan", !!force),
  // Magnitude 三层推理（权重走 GPU/RAM/SSD，KV 由其运行时管理）
  magnitudeStatus: (baseUrl) => invoke("api:magnitude:status", baseUrl || ""),
  magnitudeConfig: (payload) => invoke("api:magnitude:config", payload || {}),
  magnitudeModels: (baseUrl) => invoke("api:magnitude:models", baseUrl || ""),
  magnitudePlan:   (payload) => invoke("api:magnitude:plan", payload || {}),
  // hybrid-engine 联合调度预览（仿真，不是推理服务）
  hybridStatus:    (engineDir) => invoke("api:hybrid:status", engineDir || ""),
  hybridConfig:    (payload) => invoke("api:hybrid:config", payload || {}),
  hybridSimulate:  (payload) => invoke("api:hybrid:simulate", payload || {}),
  hybridSweep:     (payload) => invoke("api:hybrid:sweep", payload || {}),
  hybridRecommend: (payload) => invoke("api:hybrid:recommend", payload || {}),
  hybridModels: (payload) => invoke("api:hybrid:models", payload || {}),
  hybridGenerate: (payload) => invoke("api:hybrid:generate", payload || {}),
  hybridBench: (payload) => invoke("api:hybrid:bench", payload || {}),
  hybridChat: (payload) => invoke("api:hybrid:chat", payload || {}),
  hybridMoeChat: (payload) => invoke("api:hybrid:moe-chat", payload || {}),
  hybridTranscribe: (payload) => invoke("api:hybrid:transcribe", payload || {}),
  hybridTts: (payload) => invoke("api:hybrid:tts", payload || {}),
  hybridImage: (payload) => invoke("api:hybrid:image", payload || {}),

  // ----- 通道补全：后端早已实现、此前无桥接的能力 -----
  // 用途槽位
  roles:            (opts) => invoke("api:roles", opts || {}),
  rolesCapabilities: () => invoke("api:roles:capabilities"),
  rolesFit:         (vram) => invoke("api:roles:fit", vram),
  rolesPin:         (payload) => invoke("api:roles:pin", payload),
  rolesUnpin:       (role) => invoke("api:roles:unpin", role),
  // 参数人话化
  paramsCatalogue:  () => invoke("api:params"),
  paramsExplain:    (p) => invoke("api:params:explain", p),
  paramsScenario:   (key) => invoke("api:params:scenario", key),
  paramsScenarioValues: (key) => invoke("api:params:scenario-values", key),
  agentTools:       () => invoke("api:agent:tools"),
  paramsExplainAll: (p) => invoke("api:params:explain-all", p || {}),
  // 声音克隆
  piperListClones:  () => invoke("api:tts-piper:clones"),
  piperCreateClone: (payload) => invoke("api:tts-piper:clone-create", payload),
  piperDeleteClone: (name) => invoke("api:tts-piper:clone-delete", name),
  // 3D 生成
  threeDCapabilities: () => invoke("api:3d:capabilities"),
  threeDGenerate:     (payload) => invoke("api:3d:generate", payload),
  threeDTasks:        () => invoke("api:3d:tasks"),
  threeDTask:         (id) => invoke("api:3d:task", id),
  threeDCancel:       (id) => invoke("api:3d:cancel", id),
  threeDOutputs:      () => invoke("api:3d:outputs"),
  // Sculta 参数化建模（纯 CPU）
  scultaStatus:  (force) => invoke("api:sculta:status", !!force),
  scultaInstall: () => invoke("api:sculta:install"),
  scultaEval:    (payload) => invoke("api:sculta:eval", payload),
  scultaLint:    (payload) => invoke("api:sculta:lint", payload),
  scultaInspect: (path) => invoke("api:sculta:inspect", path),
  scultaSpec:    (topic) => invoke("api:sculta:spec", topic || ""),
  // LLM-as-a-Verifier 自验证择优
  verifierStatus:     (probe) => invoke("api:verifier:status", probe !== false),
  verifierConfig:     (payload) => invoke("api:verifier:config", payload),
  verifierCompare:    (payload) => invoke("api:verifier:compare", payload),
  verifierSelect:     (payload) => invoke("api:verifier:select", payload),
  verifierUsageReset: () => invoke("api:verifier:usage-reset"),
  // ComfyUI 通用后端
  comfyuiStatus:         (baseUrl) => invoke("api:comfyui:status", baseUrl || ""),
  comfyuiMusicTemplates: () => invoke("api:comfyui:music-templates"),
  comfyuiMusicBuild:     (payload) => invoke("api:comfyui:music-build", payload),
  comfyuiMusicGenerate:  (payload) => invoke("api:comfyui:music-generate", payload),
  comfyuiSubmit:         (payload) => invoke("api:comfyui:submit", payload),
  comfyuiHistory:        (p) => invoke("api:comfyui:history", p),
  comfyuiQueue:          (baseUrl) => invoke("api:comfyui:queue", baseUrl || ""),
  comfyuiFree:           (baseUrl) => invoke("api:comfyui:free", baseUrl || ""),
  comfyuiImageTemplates: () => invoke("api:comfyui:image-templates"),
  comfyuiImageBuild:     (payload) => invoke("api:comfyui:image-build", payload),
  comfyuiImageGenerate:  (payload) => invoke("api:comfyui:image-generate", payload),
  comfyuiCheckpoints:    (baseUrl) => invoke("api:comfyui:checkpoints", baseUrl || ""),
  // 分离：本地文件直分离
  separationSeparateLocal: (payload) => invoke("api:separation:separate-local", payload),
  engines:       () => invoke("api:engines"),
  listEngines:   () => invoke("api:engines"),
  installEngine: (id) => {
    assertString(id, "id", 128);
    return invoke("api:engines:install", id);
  },
  uninstallEngine: (id) => {
    assertString(id, "id", 128);
    return invoke("api:engines:uninstall", id);
  },
  // v2.4.1 — engine update detection / one-click update
  checkEngineUpdates: (opts) => invoke("api:engines:check-updates", opts || {}),
  updateEngine: (id) => {
    assertString(id, "id", 128);
    return invoke("api:engines:update", id);
  },

  // ----- Local models / import -----
  localModels:     () => invoke("api:models:local"),
  listLocalModels: () => invoke("api:models:local"),
  importModel:     (pathOrOpts) => {
    // Accept either legacy string-only path, or {path, mode} opts.
    if (typeof pathOrOpts === "string") {
      assertString(pathOrOpts, "path", 4096);
      return invoke("api:models:import", pathOrOpts);
    }
    assertObject(pathOrOpts, "opts");
    assertString(pathOrOpts.path, "opts.path", 4096);
    if (pathOrOpts.mode != null) {
      assertEnum(pathOrOpts.mode, ["copy", "symlink"], "opts.mode");
      return invoke("api:models:import", pathOrOpts.path);
    }
    return invoke("api:models:import", pathOrOpts.path);
  },
  progress:        () => invoke("api:progress"),

  // ----- v2.2.0: environment / dependency / engine management -----
  envStatus:        () => invoke("kevrai:env-status"),
  envInstallPip: (opts) => {
    assertObject(opts, "opts");
    assertString(opts.name, "opts.name", 128);
    if (opts.version != null) assertString(opts.version, "opts.version", 64);
    if (opts.mirrors != null && !Array.isArray(opts.mirrors)) {
      throw new Error("opts.mirrors must be an array of urls");
    }
    if (Array.isArray(opts.mirrors)) {
      for (const m of opts.mirrors) {
        if (typeof m !== "string" || !/^https:\/\//.test(m)) {
          throw new Error("opts.mirrors entries must be https:// urls");
        }
      }
    }
    return invoke("kevrai:env-install", opts);
  },
  envUpgrade: (opts) => {
    assertObject(opts, "opts");
    assertString(opts.name, "opts.name", 128);
    if (opts.mirrors != null) {
      if (!Array.isArray(opts.mirrors)) {
        throw new Error("opts.mirrors must be an array of urls");
      }
      // Same rule as envInstall: a pip index over plain http would let an
      // on-path attacker serve packages into the managed runtime.
      for (const m of opts.mirrors) {
        if (typeof m !== "string" || !/^https:\/\//.test(m)) {
          throw new Error("opts.mirrors entries must be https:// urls");
        }
      }
    }
    return invoke("kevrai:env-upgrade", opts);
  },
  envInstallEngine: (opts) => {
    assertObject(opts, "opts");
    assertString(opts.id, "opts.id", 128);
    return invoke("kevrai:env-install-engine", opts);
  },
  measureSources: (opts) => {
    // Normalisation/validation lives in electron/measure-args.js (unit-tested).
    // Accepts a legacy array or { urls, force, file_size }; this makes the
    // downloads "force remeasure" button work (it passes an object) and
    // actually forwards force to the sidecar.
    return invoke("kevrai:measure-sources", normalizeMeasureArgs(opts));
  },

  // ----- v2.8.1: source registry / health / lock ------------------------
  getSourceRegistry: () => invoke("kevrai:source-registry"),
  getSourceHealth:   () => invoke("kevrai:source-health"),
  lockSource: (sourceId) => {
    if (typeof sourceId !== "string") throw new Error("sourceId must be a string");
    return invoke("kevrai:lock-source", { source_id: sourceId.slice(0, 128) });
  },

  // ----- v2.3.0: hardware detection / recommendations / MNN runtime -----
  hardware: (opts) => {
    const o = (opts == null || typeof opts === "object") ? (opts || {}) : {};
    return invoke("kevrai:hardware", o);
  },
  recommend: (opts) => {
    const o = (opts == null || typeof opts === "object") ? (opts || {}) : {};
    if (o.category != null) assertString(o.category, "category", 64);
    if (o.limit != null && !Number.isInteger(o.limit)) {
      throw new Error("limit: must be an integer");
    }
    return invoke("kevrai:recommend", o);
  },
  mnnModels: () => invoke("kevrai:mnn-models"),
  mnnModelFiles: (id) => {
    assertString(id, "id", 128);
    return invoke("kevrai:mnn-model-files", id);
  },
  mnnStatus: () => invoke("kevrai:mnn-status"),
  mnnLoad: (opts) => {
    assertObject(opts, "opts");
    assertString(opts.model_dir, "opts.model_dir", 4096);
    if (opts.model_name != null) assertString(opts.model_name, "opts.model_name", 200);
    return invoke("kevrai:mnn-load", opts);
  },
  mnnUnload: () => invoke("kevrai:mnn-unload"),
  mnnChat: (opts) => {
    assertObject(opts, "opts");
    assertString(opts.prompt, "opts.prompt", 32000);
    if (opts.history != null && !Array.isArray(opts.history)) {
      throw new Error("opts.history: must be an array");
    }
    if (opts.images != null) {
      if (!Array.isArray(opts.images) || opts.images.length > 4) {
        throw new Error("opts.images: must be an array of at most 4 paths");
      }
      for (const p of opts.images) assertString(p, "opts.images[]", 4096);
    }
    return invoke("kevrai:mnn-chat", opts);
  },
  mnnDownload: (opts) => {
    // Accept { entry_id } / { repo } or bare-string entry_id (legacy).
    if (typeof opts === "string") {
      assertString(opts, "entry_id", 128);
      return invoke("kevrai:mnn-download", { entry_id: opts });
    }
    const payload = {};
    if (opts && opts.entry_id != null) { assertString(opts.entry_id, "entry_id", 128); payload.entry_id = opts.entry_id; }
    if (opts && opts.repo != null) { assertString(opts.repo, "repo", 256); payload.repo = opts.repo; }
    if (!payload.entry_id && !payload.repo) throw new Error("mnnDownload: entry_id or repo required");
    return invoke("kevrai:mnn-download", payload);
  },
  mnnDownloadCancel: () => invoke("kevrai:mnn-download-cancel"),
  mnnDownloadStatus: () => invoke("kevrai:mnn-download-status"),
  mnnLocal: () => invoke("kevrai:mnn-local"),

  // ----- llama.cpp local runtime (DIY GGUF) -----
  llmStart: (opts) => {
    assertObject(opts, "opts");
    assertString(opts.model_path, "opts.model_path", 4096);
    return invoke("kevrai:llm-start", opts);
  },
  llmStop: () => invoke("kevrai:llm-stop"),
  llmStatus: () => invoke("kevrai:llm-status"),

  // ----- KV cache (SSD session snapshots, MFlashKV-inspired) -----
  kvConfigGet: () => invoke("kevrai:kv-config-get"),
  kvConfigSet: (patch) => {
    assertObject(patch, "patch");
    return invoke("kevrai:kv-config-set", patch);
  },
  kvStats: () => invoke("kevrai:kv-stats"),
  kvClear: () => invoke("kevrai:kv-clear"),
  kvSave: (sessionId) => {
    if (sessionId != null) assertString(sessionId, "sessionId", 64);
    return invoke("kevrai:kv-save", sessionId);
  },
  kvAttach: (sessionId) => {
    if (sessionId != null) assertString(sessionId, "sessionId", 64);
    return invoke("kevrai:kv-attach", sessionId);
  },

  // ----- Model converter -----
  convertCapabilities: () => invoke("kevrai:convert-capabilities"),
  convertStart: (opts) => {
    assertObject(opts, "opts");
    assertString(opts.kind, "opts.kind", 64);
    assertString(opts.src, "opts.src", 4096);
    assertString(opts.dst, "opts.dst", 4096);
    if (opts.arch != null) assertString(opts.arch, "opts.arch", 64);
    if (opts.quant_bit != null && !Number.isInteger(opts.quant_bit)) throw new Error("quant_bit: must be an integer");
    if (opts.lm_quant_bit != null && !Number.isInteger(opts.lm_quant_bit)) throw new Error("lm_quant_bit: must be an integer");
    if (opts.quant_block != null && !Number.isInteger(opts.quant_block)) throw new Error("quant_block: must be an integer");
    return invoke("kevrai:convert-start", opts);
  },
  convertTasks: () => invoke("kevrai:convert-tasks"),
  convertTask: (id) => {
    assertString(id, "id", 128);
    return invoke("kevrai:convert-task", id);
  },
  convertCancel: (id) => {
    assertString(id, "id", 128);
    return invoke("kevrai:convert-cancel", id);
  },

  // ----- Drama Agent (AI 短剧生成) -----
  dramaOptions: () => invoke("kevrai:drama-options"),
  dramaBrainstorm: (opts) => {
    assertObject(opts, "opts");
    assertString(opts.topic, "opts.topic", 1000);
    return invoke("kevrai:drama-brainstorm", opts);
  },
  dramaScript: (opts) => {
    assertObject(opts, "opts");
    assertString(opts.topic, "opts.topic", 1000);
    return invoke("kevrai:drama-script", opts);
  },
  dramaStoryboard: (opts) => {
    assertObject(opts, "opts");
    if (typeof opts.script !== "object" || opts.script === null) {
      throw new Error("opts.script: must be an object");
    }
    return invoke("kevrai:drama-storyboard", opts);
  },
  dramaRenderPlan: (opts) => {
    assertObject(opts, "opts");
    if (typeof opts.storyboard !== "object" || opts.storyboard === null) {
      throw new Error("opts.storyboard: must be an object");
    }
    return invoke("kevrai:drama-render-plan", opts);
  },
  dramaStorycraft: () => invoke("kevrai:drama-storycraft"),

  // ----- v2.7.0: Kevrai Agent (通用 AI 助手) -----
  agentStatus: () => invoke("kevrai:agent-status"),
  agentChat: (opts) => {
    assert(opts && typeof opts === "object", "opts: invalid");
    assertString(opts.message, "message", 5000);
    assertString(opts.session_id, "session_id", 128);
    return invoke("kevrai:agent-chat", opts);
  },
  // WebSocket endpoint + loopback secret for streaming the agent's final
  // answer token-by-token. The renderer opens the socket itself; the secret is
  // sent as a ?token= query parameter (browser WS cannot set headers).
  agentWsInfo: () => invoke("kevrai:agent-ws-info"),
  agentSessions: (limit) => invoke("kevrai:agent-sessions", limit),
  agentSessionMessages: (sessionId, limit) => invoke("kevrai:agent-session-messages", sessionId, limit),
  agentRegenerate: (sessionId) => {
    assertString(sessionId, "sessionId", 128);
    return invoke("kevrai:agent-regenerate", sessionId);
  },
  agentDeleteMessage: (sessionId, messageId) => {
    assertString(sessionId, "sessionId", 128);
    assert(Number.isInteger(messageId) && messageId > 0, "messageId: must be a positive integer");
    return invoke("kevrai:agent-delete-message", sessionId, messageId);
  },
  agentEditMessage: (sessionId, messageId, content) => {
    assertString(sessionId, "sessionId", 128);
    assert(Number.isInteger(messageId) && messageId > 0, "messageId: must be a positive integer");
    assertString(content, "content", 5000);
    return invoke("kevrai:agent-edit-message", sessionId, messageId, content);
  },
  agentGetPreferences: () => invoke("kevrai:agent-prefs-get"),
  agentSetPreference: (key, value) => invoke("kevrai:agent-prefs-set", key, value),
  // ----- v2.8.0: 可插拔技能库 -----
  agentSkills: () => invoke("kevrai:agent-skills"),
  agentToggleSkill: (skillId, enabled) => {
    assertString(skillId, "skillId", 64);
    assert(typeof enabled === "boolean", "enabled: must be boolean");
    return invoke("kevrai:agent-toggle-skill", skillId, enabled);
  },
  agentResetSkills: () => invoke("kevrai:agent-reset-skills"),
  // ----- v3.23.0: 本地大脑选择 + 中断 -----
  agentBrain: () => invoke("kevrai:agent-brain"),
  agentSetBrain: (backend) => {
    assertString(backend, "backend", 200);
    return invoke("kevrai:agent-set-brain", backend);
  },
  agentCompareAnswers: (payload) => {
    assertObject(payload, "payload");
    return invoke("kevrai:agent-compare-answers", payload);
  },
  agentPersona: () => invoke("kevrai:agent-persona"),
  agentSetPersona: (persona) => {
    assertString(persona, "persona", 64);
    return invoke("kevrai:agent-set-persona", persona);
  },
  agentRenameSession: (sessionId, title) => {
    assertString(sessionId, "sessionId", 128);
    assertString(title, "title", 200);
    return invoke("kevrai:agent-rename-session", sessionId, title);
  },
  agentExportSession: (sessionId) => {
    assertString(sessionId, "sessionId", 128);
    return invoke("kevrai:agent-export-session", sessionId);
  },
  agentExportTrace: (sessionId, replay) => {
    assertString(sessionId, "sessionId", 128);
    return invoke("kevrai:agent-export-trace", sessionId, !!replay);
  },
  // ----- Remote MCP servers -----
  mcpListServers: () => invoke("kevrai:mcp-list-servers"),
  mcpImportExternal: () => invoke("kevrai:mcp-import-external"),
  mcpListInputRequests: () => invoke("kevrai:mcp-input-requests"),
  mcpRespondInput: (requestId, action, content) => {
    assertString(requestId, "requestId", 64);
    assertString(action, "action", 16);
    return invoke("kevrai:mcp-respond-input", requestId, action, content || {});
  },
  mcpAddServer: (server) => invoke("kevrai:mcp-add-server", server),
  mcpRemoveServer: (serverId) => {
    assertString(serverId, "serverId", 64);
    return invoke("kevrai:mcp-remove-server", serverId);
  },
  mcpSetEnabled: (serverId, enabled) =>
    invoke("kevrai:mcp-set-enabled", serverId, !!enabled),
  mcpListTools: (serverId) => {
    assertString(serverId, "serverId", 64);
    return invoke("kevrai:mcp-list-tools", serverId);
  },
  mcpCallTool: (serverId, toolName, args) => {
    assertString(serverId, "serverId", 64);
    assertString(toolName, "toolName", 120);
    return invoke("kevrai:mcp-call-tool", serverId, toolName, args || {});
  },
  agentCancel: (sessionId) => {
    assertString(sessionId, "sessionId", 128);
    return invoke("kevrai:agent-cancel", sessionId);
  },
  // ----- Agent tool-call approval gate -----
  agentApprovals: () => invoke("kevrai:agent-approvals"),
  agentApproveTool: (requestId, sessionId, editedParams) => {
    assertString(requestId, "requestId", 64);
    if (sessionId != null) assertString(sessionId, "sessionId", 128);
    return invoke("kevrai:agent-approval-approve", requestId, sessionId || null, editedParams || null);
  },
  agentRejectTool: (requestId, sessionId) => {
    assertString(requestId, "requestId", 64);
    if (sessionId != null) assertString(sessionId, "sessionId", 128);
    return invoke("kevrai:agent-approval-reject", requestId, sessionId || null);
  },
  agentApprovalPolicy: (sessionId) =>
    invoke("kevrai:agent-approval-policy", sessionId || "default"),
  agentSetApprovalPolicy: (sessionId, policy) => {
    assertString(sessionId, "sessionId", 128);
    return invoke("kevrai:agent-approval-policy-set", sessionId || "default", policy);
  },
  // Coding workspace folder. Picked by the user via the native dialog; the
  // model cannot change it through a tool call.
  agentWorkspace: () => invoke("kevrai:agent-workspace"),
  agentSetWorkspace: (root) => {
    if (typeof root !== "string" || root.length > 4096) {
      throw new TypeError("root: must be a string of at most 4096 chars");
    }
    return invoke("kevrai:agent-workspace-set", root);
  },
  // Coding workspace execution mode. The mode is a user choice, not a model
  // tool; the renderer reads and writes it through these IPC calls.
  agentExecutionMode: () => invoke("kevrai:agent-execution-mode"),
  agentSetExecutionMode: (mode, acknowledgeRisk) => {
    assertString(mode, "mode", 32);
    if (!["none", "test_runner", "approval_shell"].includes(mode)) {
      throw new TypeError("mode: must be none|test_runner|approval_shell");
    }
    return invoke("kevrai:agent-execution-mode-set", mode, !!acknowledgeRisk);
  },

  // ----- v2.9.0: skill hub（导入外部 SKILL.md 技能）-----
  skillHubList: () => invoke("kevrai:skill-hub-list"),
  skillHubImportDir: (dirPath) => {
    assertString(dirPath, "dirPath", 4096);
    return invoke("kevrai:skill-hub-import", dirPath);
  },
  skillHubImportZip: (zipPath) => {
    assertString(zipPath, "zipPath", 4096);
    return invoke("kevrai:skill-hub-import-zip", zipPath);
  },
  skillHubImportGit: (url) => {
    assertString(url, "url", 2048);
    return invoke("kevrai:skill-hub-import-git", url);
  },
  skillHubRemove: (skillId) => {
    assertString(skillId, "skillId", 64);
    return invoke("kevrai:skill-hub-remove", skillId);
  },

  // ----- v4.17.5: DSH-compatible plugin manager -----
  pluginsList:      () => invoke("api:plugins"),
  pluginInstall:    (url, id) => invoke("api:plugins:install", { url, id }),
  pluginActivate:   (id) => { assertString(id, "id", 128); return invoke("api:plugins:activate", id); },
  pluginDeactivate: (id) => { assertString(id, "id", 128); return invoke("api:plugins:deactivate", id); },
  pluginRemove:     (id) => { assertString(id, "id", 128); return invoke("api:plugins:remove", id); },

  // ----- v2.4.0: super search -----
  search: (params) => {
    const p = (params == null || typeof params !== "object") ? {} : params;
    const clean = {};
    if (p.q != null)            { assertString(p.q, "q", 200); clean.q = p.q; }
    if (p.category != null)     { assertString(p.category, "category", 64); clean.category = p.category; }
    if (p.engine != null)       { assertString(p.engine, "engine", 64); clean.engine = p.engine; }
    if (p.license != null)      { assertString(p.license, "license", 128); clean.license = p.license; }
    if (p.size_bucket != null)  { assertString(p.size_bucket, "size_bucket", 32); clean.size_bucket = p.size_bucket; }
    if (p.trending != null)     { clean.trending = p.trending ? 1 : 0; }
    if (p.sort != null)         { assertEnum(p.sort, ["relevance","name_asc","size_desc","size_asc","trending"], "sort"); clean.sort = p.sort; }
    if (p.page != null)         { clean.page = Math.max(1, Math.min(500, parseInt(p.page, 10) || 1)); }
    if (p.page_size != null)    { clean.page_size = Math.max(1, Math.min(200, parseInt(p.page_size, 10) || 50)); }
    return invoke("api:search", clean);
  },
  searchRecent: () => invoke("api:search:recent"),
  searchClearRecent: () => invoke("api:search:recent:clear"),

  // ----- v2.8.0: dual-source hub (HuggingFace + ModelScope + curated) -----
  hubSources: () => invoke("kevrai:hub-sources"),
  // v2.9.0 — does this network actually reach each remote source? Used to hide
  // an unreachable source instead of showing an empty market section.
  hubHealth: () => invoke("kevrai:hub-health"),
  hubSearch: (params) => {
    const p = (params == null || typeof params !== "object") ? {} : params;
    const clean = {};
    if (typeof p.q === "string") clean.q = p.q.slice(0, 200);
    if (typeof p.sources === "string") clean.sources = p.sources.slice(0, 120);
    if (p.sources != null && !Array.isArray(p.sources) && typeof p.sources !== "string") {
      throw new Error("sources: must be a string or array");
    }
    if (Array.isArray(p.sources)) {
      clean.sources = p.sources
        .filter((s) => typeof s === "string")
        .map((s) => s.slice(0, 32))
        .join(",");
    }
    if (typeof p.category === "string") clean.category = p.category.slice(0, 64);
    if (typeof p.engine === "string") clean.engine = p.engine.slice(0, 64);
    if (typeof p.license === "string") clean.license = p.license.slice(0, 128);
    if (p.sort != null) {
      assertEnum(p.sort, ["relevance", "downloads", "likes", "recent", "name_asc"], "sort");
      clean.sort = p.sort;
    }
    if (p.page_size != null) clean.page_size = Math.max(1, Math.min(100, parseInt(p.page_size, 10) || 30));
    if (typeof p.cursor === "string") clean.cursor = p.cursor.slice(0, 4096);
    return invoke("kevrai:hub-search", clean);
  },
  hubModel: (params) => {
    assertObject(params, "params");
    const clean = { hub: params.hub, repo: params.repo };
    if (typeof params.revision === "string") clean.revision = params.revision.slice(0, 128);
    return invoke("kevrai:hub-model", clean);
  },
  hubFiles: (params) => {
    assertObject(params, "params");
    const clean = { hub: params.hub, repo: params.repo };
    if (typeof params.revision === "string") clean.revision = params.revision.slice(0, 128);
    return invoke("kevrai:hub-files", clean);
  },
  hubDownload: (params) => {
    assertObject(params, "params");
    const files = Array.isArray(params.files)
      ? params.files.filter((f) => typeof f === "string").map((f) => f.slice(0, 1024)).slice(0, 200)
      : [];
    const autoPick = params.auto_pick !== false;
    // Empty files is valid only for auto-pick: the sidecar's repo_picker
    // chooses the weight shards. Requiring a non-empty list here is what
    // blocked every non-GGUF model (165/259) from ever reaching the backend.
    if (!files.length && !autoPick) throw new Error("files: at least one path required");
    const clean = {
      hub: params.hub, repo: params.repo, files,
      revision: typeof params.revision === "string" ? params.revision.slice(0, 128) : "",
      auto_pick: autoPick,
    };
    return invoke("kevrai:hub-download", clean);
  },
  hubJob: (jobId) => {
    assertString(jobId, "jobId", 128);
    return invoke("kevrai:hub-job", jobId);
  },

  // ----- v2.4.0: LTX-2.5 video generation -----
  ltxCapabilities: () => invoke("api:ltx:capabilities"),
  ltxGenerate: (opts) => {
    assertObject(opts, "opts");
    assertString(opts.prompt, "opts.prompt", 2000);
    assertEnum(opts.mode || "t2v", ["t2v", "i2v"], "opts.mode");
    if (opts.mode === "i2v") assertString(opts.image_path, "opts.image_path", 4096);
    const clean = {
      mode: opts.mode || "t2v",
      prompt: opts.prompt,
      negative_prompt: typeof opts.negative_prompt === "string" ? opts.negative_prompt.slice(0, 2000) : "",
      model_id: typeof opts.model_id === "string"
        ? opts.model_id.slice(0, 512) : "kevrai/preview-video",
      preset: opts.preset || "balanced",
      width: parseInt(opts.width, 10) || 768,
      height: parseInt(opts.height, 10) || 432,
      num_frames: parseInt(opts.num_frames, 10) || 97,
      num_inference_steps: parseInt(opts.num_inference_steps, 10) || 25,
      guidance_scale: parseFloat(opts.guidance_scale) || 3.0,
      seed: parseInt(opts.seed, 10) || -1,
      image_path: opts.image_path || "",
      strength: parseFloat(opts.strength) || 0.85,
      fps: parseInt(opts.fps, 10) || 24,
      output_format: opts.output_format || "mp4",
      enable_vae_slicing: opts.enable_vae_slicing !== false,
      enable_model_cpu_offload: !!opts.enable_model_cpu_offload,
    };
    return invoke("api:ltx:generate", clean);
  },
  ltxTasks: () => invoke("api:ltx:tasks"),
  ltxTask: (id) => { assertString(id, "id", 128); return invoke("api:ltx:task", id); },
  ltxCancel: (id) => { assertString(id, "id", 128); return invoke("api:ltx:cancel", id); },
  ltxOutputs: () => invoke("api:ltx:outputs"),

  // ----- Downloads -----
  startDownload: (opts) => {
    assertObject(opts, "opts");
    assertString(opts.url, "opts.url", 2048);
    assertString(opts.dest_filename, "opts.dest_filename", 256);
    if (opts.sha256 != null) assertString(opts.sha256, "opts.sha256", 64);
    if (opts.gated != null && typeof opts.gated !== "boolean") {
      throw new Error("opts.gated must be boolean");
    }
    return invoke("kevrai:start-download", opts);
  },
  cancelDownload: (taskId) => {
    assertString(taskId, "taskId", 128);
    return invoke("kevrai:cancel-download", { task_id: taskId });
  },
  onDownloadProgress: (cb) => listen("download:progress", cb),

  // ----- v2.5.0 Python runtime bootstrap -----
  bootstrapStatus: () => invoke("kevrai:bootstrap-status"),
  installSidecarRuntime: () => invoke("kevrai:install-runtime"),
  installPythonRuntime: () => invoke("kevrai:install-python"),
  installPythonDeps: () => invoke("kevrai:install-deps"),
  bootstrapRetry: () => invoke("kevrai:bootstrap-retry"),
  onBootstrapProgress: (cb) => listen("bootstrap:progress", cb),

  // ----- Dialogs / paths / errors / shell -----
  pickFolder:   () => invoke("dialog:pickFolder"),
  pickFile:     () => invoke("dialog:pickFile"),
  pickImage:    () => invoke("dialog:pickImage"),
  pickImages:   () => invoke("dialog:pickImages"),
  pickModel:    () => invoke("dialog:pickModel"),
  pickScene:    () => invoke("dialog:pickScene"),
  pickCloud:    () => invoke("dialog:pickCloud"),
  saveBytes:    (opts) => invoke("dialog:saveBytes", opts),
  // Custom / frameless title bar controls (see main.js window:* handlers).
  platform: process.platform,
  winMinimize:       () => invoke("window:minimize"),
  winToggleMaximize: () => invoke("window:toggle-maximize"),
  winClose:          () => invoke("window:close"),
  winIsMaximized:    () => invoke("window:is-maximized"),
  onWinMaxChange:    (cb) => listen("window:maximize-change", cb),
  // Large-screen / 4K readability: renderer asks main to zoom the whole window.
  // Main re-validates and clamps; this bridge only rejects non-numbers.
  setUiScale: (factor) => {
    const n = Number(factor);
    if (!Number.isFinite(n)) throw new Error("ui scale: not a finite number");
    return invoke("ui:set-scale", n);
  },
  // Resolve the absolute path of a dropped/selected File object. The nonstandard
  // File.path was removed in Electron 32 (the app runs Electron 33); webUtils is
  // the supported replacement and must be called from preload under context
  // isolation. Returns "" for a JS-built File not backed by disk.
  pathForFile:  (file) => {
    try { return webUtils.getPathForFile(file); }
    catch (_) { return ""; }
  },
  openPath:     (p) => {
    assertString(p, "path", 4096);
    return invoke("kevrai:open-path", { path: p });
  },
  showErrorDialog: (opts) => {
    assertObject(opts, "opts");
    assertString(opts.title, "opts.title", 200);
    assertString(opts.message, "opts.message", 4000);
    if (opts.detail != null) assertString(opts.detail, "opts.detail", 8000);
    return invoke("kevrai:show-error-dialog", opts);
  },
  openExternal: (url) => {
    // Very tight allowlist at the bridge too; main re-validates.
    assertString(url, "url", 2048);
    if (!/^https?:\/\//i.test(url)) throw new Error("url: only http(s) allowed");
    return invoke("shell:openExternal", url);
  },

  // ----- Logging helpers (small, safe) -----
  // Renderer cannot write to disk directly; use this to push events into main log.
  logEvent: (level, msg) => {
    assertEnum(level, ["info", "warn", "error"], "level");
    assertString(msg, "msg", 1000);
    return invoke("kevrai:log-event", { level, msg });
  },

  // ----- Subscriptions / events -----
  onHealth:        (cb) => listen("sidecar:health", cb),
  onSidecarDown:   (cb) => listen("sidecar:down", cb),
};

// Keep `progress` events flowing too (named in original preload).
api.onProgress = (cb) => listen("api:progress:event", cb);

contextBridge.exposeInMainWorld("kevrai", api);
