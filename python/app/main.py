"""FastAPI app — Kevrai Omni sidecar HTTP control plane.

Hardening changes:
    * Structured JSON logging with per-request ``request_id``.
    * CORS restricted to Electron local origins (no ``*``).
    * Simple in-memory token-bucket rate limit on ``/api/models/import``.
    * New endpoints: ``/api/gpu``, ``/api/settings`` (GET/PUT),
      ``/api/download/start`` (POST), ``/api/download/{id}`` (GET),
      ``/api/download/{id}/cancel`` (POST), ``/ws/download/{id}`` (WS).
    * ``GET /api/models/{id}`` validates ``id`` shape (defense in depth).
    * Lifespan handler: create data dirs, instantiate ``EngineManager``
      and a shared ``Downloader`` available via ``app.state``.
    * Backward compat: ``engines.is_installed`` import still works.
"""
from __future__ import annotations

import asyncio

# Fire-and-forget background tasks (e.g. retiring old HTTP pools) must keep a
# strong reference until they finish, or the event loop may GC them mid-flight.
BG_TASKS: set[asyncio.Task] = set()
import base64
import contextlib
import hmac
import json
import logging
import os
import re
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

# 国内默认让 huggingface_hub / transformers 的 from_pretrained 走镜像源，
# 否则大模型权重直连 huggingface.co 常超时。可用 KEVRAI_HF_ENDPOINT 覆盖
# （海外或自建镜像设为 https://huggingface.co 即可）。必须在任何
# huggingface_hub import 之前设置，因为它会在 import 时读取该变量。
os.environ.setdefault("HF_ENDPOINT",
                      os.environ.get("KEVRAI_HF_ENDPOINT", "https://hf-mirror.com"))

from fastapi import (
    FastAPI,
    File,
    Form,
    HTTPException,
    Request,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi import (
    Path as PathParam,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import (
    FileResponse,
    JSONResponse,
    Response,
    StreamingResponse,
)
from pydantic import BaseModel, Field, ValidationError

from . import (
    USER_AGENT,
    __version__,
    ai_trace,
    asr_runtime,
    availability,
    comfyui_image,
    comfyui_music,
    comfyui_runtime,
    demucs_runtime,
    embedding_runtime,
    external_probe,
    hybrid_runtime,
    knowledge_base,
    ltx_runtime,
    magnitude_runtime,
    media_runtime,
    ming_tts_runtime,
    mnn_runtime,
    multimodal_runtime,
    music_runtime,
    ocr_runtime,
    openworld_runtime,
    piper_runtime,
    rerank_runtime,
    sculta_runtime,
    special_runtime,
    verifier_runtime,
    vllm_runtime,
    world_pipeline,
)
from . import clawdchat as clawdchat_mod
from . import converter as converter_service
from . import drama as drama_agent
from . import engines as engines_module  # re-export
from . import mnn_catalog as mnn_market
from . import search as search_mod
from .catalog import (
    Catalog,
    load_catalog,
)
from .converter import (
    KIND_HF_TO_GGUF,
    KIND_HF_TO_MLX,
    KIND_HF_TO_MNN,
    KIND_HF_TO_ONNX,
    KIND_ONNX_TO_MNN,
    KIND_TORCH_TO_MNN,
)
from .downloader import Downloader, DownloadRefused
from .engines import (
    EngineManager,
    apply_engine_update,
    check_engine_updates,
    ensure_engine,
    list_engines_status,
    load_update_cache,
)
from .gen_params import (
    PARAMS as GEN_PARAMS,
)
from .gen_params import (
    SCENARIOS,
    describe_scenario,
    explain,
    explain_all,
    scenario_values,
)
from .gen_params import (
    catalogue as gen_params_catalogue,
)
from .gpu import detect as detect_gpus
from .hardware import detect_hardware
from .hub import (
    HUB_CURATED,
    BadCursor,
    cross_source_candidates,
    get_registry,
    reset_registry,
)
from .hub.base import ALL_HUBS, SearchSpec, is_valid_repo
from .hub.paths import UnsafePathError, hub_dest_root, safe_join
from .importer import (
    annotate_registry_engines,
    import_local,
    list_gguf_files,
    list_repo_revisions,
    load_local_registry,
    register_reference,
    snapshot_progress,
)
from .llm_runtime import (
    BrainEngineMissing,
    BrainModelError,
    BrainParamError,
    TextBrainManager,
)
from .ltx_runtime import LtxBusyError, LtxManager, LtxParamError, LtxParams
from .model_roles import (
    CAPABILITIES,
    ROLES,
    OverrideStore,
    derive_capabilities,
    fits_budget,
)
from .recommend import recommend as recommend_models
from .search import SearchQuery
from .search import license_family as _license_family
from .search import push_recent as search_push_recent
from .search import search as run_search
from .settings import (
    Settings,
    default_data_root,
    default_settings_path,
    ensure_dirs,
    load_settings,
    save_settings,
)
from .source_scheduler import SourceScheduler
from .sources_registry import (
    SourceMeta,
    SourceRegistry,
    normalize_user_mirrors,
)
from .three_d_runtime import (
    ThreeDBusyError,
    ThreeDManager,
    ThreeDParamError,
    ThreeDParams,
)
from .three_d_runtime import (
    capabilities as three_d_capabilities,
)

# ---------------------------------------------------------------------------
# GZip compression (super optimization: shrink JSON responses on the wire)
# ---------------------------------------------------------------------------
try:
    from fastapi.middleware.gzip import GZipMiddleware
    _HAS_GZIP = True
except Exception:  # pragma: no cover
    _HAS_GZIP = False

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

# Make engines.is_installed(eng_id) still importable for callers that use it.
engines_module.is_installed = EngineManager.is_installed  # type: ignore[attr-defined]  # legacy alias


def _app_data_root() -> Path:
    return default_data_root()


APP_ROOT = _app_data_root()
APP_ROOT.mkdir(parents=True, exist_ok=True)
MODELS_DIR = APP_ROOT / "models"
MODELS_DIR.mkdir(parents=True, exist_ok=True)
# In a frozen PyInstaller bundle __file__ no longer points at the source tree,
# so the Electron main process passes the catalog location explicitly. Fall
# back to the source-relative path for dev runs.
CATALOG_DIR = Path(
    os.environ.get("KEVRAI_CATALOG_DIR")
    or (Path(__file__).resolve().parent.parent.parent / "catalog")
)

try:
    CATALOG, ENGINES = load_catalog(CATALOG_DIR)
except Exception as exc:  # noqa: BLE001
    # 目录缺失在开发环境可以接受，但静默 fallback 会让安装版变成"空应用"：
    # 引擎页一片空白、装任何引擎都 404，却没有任何线索。至少留下日志。
    logging.getLogger("kevrai").warning(
        "catalog load failed from %s: %s", CATALOG_DIR, exc
    )
    CATALOG, ENGINES = Catalog(version="0", models=[]), {}

# P0-1 hardening: CORS is restricted to the Electron app origin plus the known
# vite dev servers. ``file://`` is deliberately REMOVED — it let any local HTML
# page (opened from disk) issue simple POSTs at the control plane. The real
# boundary is the per-request Bearer secret (see ``_auth_middleware`` below);
# CORS only governs browser reads and is kept narrow as defense-in-depth.
ALLOWED_ORIGINS = [
    "http://localhost:5173",    # vite dev server
    "http://localhost:5174",
    "http://localhost:5175",
    "http://localhost:3000",
    "http://127.0.0.1:5173",
    "http://127.0.0.1:3000",
    "app://.",                   # Electron custom-file/protocol origin
]

# Only the headers the Electron main process actually sends. ``*`` was removed
# because it let any local page preflight a wider header surface.
ALLOWED_HEADERS = ["content-type", "x-request-id", "authorization"]

# Paths exempt from the Bearer-secret check. /api/health is polled by the
# Electron main process during bootstrap and carries no state-changing
# capability, so it stays open.
_UNAUTHENTICATED_PATHS = {"/api/health"}


# ---------------------------------------------------------------------------
# Structured logging
# ---------------------------------------------------------------------------


class _JsonFormatter(logging.Formatter):
    """Emit JSON line per log record."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(record.created)),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        rid = getattr(record, "request_id", None)
        if rid:
            payload["request_id"] = rid
        for k, v in record.__dict__.items():
            if k.startswith("_") or k in {
                "name", "msg", "args", "levelname", "levelno",
                "pathname", "filename", "module", "exc_info",
                "exc_text", "stack_info", "lineno", "funcName",
                "created", "msecs", "relativeCreated", "thread",
                "threadName", "processName", "process", "message",
                "request_id",
            }:
                continue
            payload[k] = v
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


def _configure_logging() -> None:
    root = logging.getLogger()
    if getattr(root, "_kevrai_configured", False):
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(_JsonFormatter())
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    root._kevrai_configured = True  # type: ignore[attr-defined]


_configure_logging()
log = logging.getLogger("kevrai")


# ---------------------------------------------------------------------------
# App lifecycle
# ---------------------------------------------------------------------------


@contextlib.asynccontextmanager
async def _lifespan(app: FastAPI):
    # Data dirs
    settings = load_settings()
    ensure_dirs(settings)
    # Engine manager
    em = EngineManager(APP_ROOT)
    em.ensure_engine_dir()
    # 历史 binary/source 安装只写了 status.json；启动时补进 manifest，
    # 让「引擎页已安装」和卸载/更新/启动校验看到同一份事实。
    with contextlib.suppress(Exception):
        em.reconcile_from_status()
    app.state.engine_manager = em
    app.state.settings = settings
    app.state.settings_path = default_settings_path()
    # Downloader (concurrency cap from settings)
    app.state.downloader = Downloader(
        max_concurrent=max(1, int(settings.max_concurrent_downloads))
    )
    # Rate-limit state for /api/models/import
    app.state.import_bucket = _TokenBucket(rate=3 / 60.0, capacity=3)
    # Converter toolchain cache (llm-export clone lives under data_root/tools)
    converter_service.configure_tools_dir(APP_ROOT / "tools")
    # LTX-2.5 video generation manager (outputs to data_root/outputs/ltx)
    app.state.ltx = LtxManager(APP_ROOT / "outputs" / "ltx")
    # 3D asset generation manager (outputs to data_root/outputs/3d)
    # v4.11.0: closes the largest runtime gap — 24 catalog 3D models were
    # download-only before this.
    app.state.three_d = ThreeDManager(APP_ROOT / "outputs" / "3d")
    # v4.11.0: 用户钉住的模型槽位（与出厂目录分离，覆盖层不污染 catalog）
    app.state.role_pins = OverrideStore()
    # Faster Whisper speech recognition manager (models cached in-process).
    app.state.asr = asr_runtime.AsrManager(APP_ROOT)
    # Local-only AI trace (off unless KEVRAI_AI_TRACE=1).
    ai_trace.configure(APP_ROOT)
    # Sentence-transformers embedding manager (models cached in-process).
    app.state.emb = embedding_runtime.EmbeddingManager(APP_ROOT)
    # Optional cross-encoder reranker for the knowledge base (lazy-loaded).
    app.state.rerank = rerank_runtime.RerankManager(APP_ROOT)
    # Local knowledge base (RAG). Reuses the shared embedding manager so no
    # second model instance is loaded; data lives under APP_ROOT/knowledge/.
    app.state.knowledge = knowledge_base.KnowledgeBase(
        APP_ROOT, embedder=app.state.emb, reranker=app.state.rerank
    )
    # RapidOCR manager (ONNX Runtime CPU, engine installed on demand).
    app.state.ocr = ocr_runtime.OCRManager(APP_ROOT)
    # Demucs music source-separation manager (separators cached in-process).
    app.state.demucs = demucs_runtime.DemucsManager(APP_ROOT)
    # Piper lightweight neural TTS manager (ONNX voices cached in-process).
    app.state.piper = piper_runtime.PiperManager(APP_ROOT)
    # Generic transformers vision-language manager (image+text chat).
    app.state.multimodal = multimodal_runtime.MultimodalManager(APP_ROOT)
    # Native MusicGen text-to-music manager (reuses the transformers engine).
    app.state.music = music_runtime.MusicManager(APP_ROOT)
    # Remote MCP (Model Context Protocol) server client manager.
    from .mcp_manager import MCPManager
    _mcp = MCPManager(APP_ROOT)
    # 2026-07-28 MRTR: surface interactive input requests to the UI and wait
    # for the user's answer (timeout -> decline) instead of blindly declining.
    _mcp.set_input_handler(_mcp.wait_for_user_input)
    app.state.mcp = _mcp
    # Dual-source hub registry (HF + ModelScope + curated). Adapters own their
    # httpx clients, so the lifespan must aclose() them on shutdown. Wire the
    # lifespan handle to the *process singleton* (get_registry), NOT a fresh
    # build_registry(): otherwise two registries exist, the one actually
    # serving requests is never the one shutdown closes, and its HTTP pools
    # leak at exit.
    # DSH-compatible plugin manager (MVP v4.17.5).
    from .plugins import PluginManager
    app.state.plugins = PluginManager(APP_ROOT)
    app.state.plugins.mount_routes(app)

    app.state.hub = get_registry(settings)
    # v2.8.1 — source metadata registry + health (design §2.4).
    app.state.source_registry = _build_source_registry(settings)
    # Aggregated multi-file download jobs (in-process; restart clears them).
    app.state.hub_jobs = {}
    log.info("kevrai-sidecar started", extra={"version": __version__, "data_root": str(APP_ROOT)})
    try:
        yield
    finally:
        log.info("kevrai-sidecar stopping")
        hub = getattr(app.state, "hub", None)
        if hub is not None:
            with contextlib.suppress(Exception):
                await hub.aclose()
        dl: Downloader = app.state.downloader
        with contextlib.suppress(Exception):
            await dl.aclose()


class _TokenBucket:
    """Simple in-memory token bucket for rate-limiting."""

    def __init__(self, rate: float, capacity: float) -> None:
        self.rate = float(rate)
        self.capacity = float(capacity)
        self.tokens = float(capacity)
        self.ts = time.monotonic()
        self._lock = asyncio.Lock()

    async def take(self) -> bool:
        async with self._lock:
            now = time.monotonic()
            elapsed = now - self.ts
            self.ts = now
            self.tokens = min(self.capacity, self.tokens + elapsed * self.rate)
            if self.tokens >= 1:
                self.tokens -= 1
                return True
            return False


# ---------------------------------------------------------------------------
# FastAPI app
# ---------------------------------------------------------------------------

app = FastAPI(title="Kevrai Omni Sidecar", version=__version__, lifespan=_lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=ALLOWED_HEADERS,
)
if _HAS_GZIP:
    app.add_middleware(GZipMiddleware, minimum_size=1024)


# ---------------------------------------------------------------------------
# Global uncaught-exception handler
#
# Without this, an endpoint that raises a plain (non-HTTPException) error
# falls through to Starlette's default plain-text 500, which leaks a
# traceback-ish body and breaks the frontend's assumption that every error
# is JSON. We return a uniform JSON envelope and *never* echo exception
# text, file paths, tokens, or stack frames back to the client.
#
# HTTPException keeps its default handler (FastAPI registers one for the
# more-specific type, so it wins during MRO lookup); we additionally
# re-raise HTTPException here as a belt-and-braces guard.
# ---------------------------------------------------------------------------


@app.exception_handler(Exception)
async def _unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    # HTTPException has its own registered handler; let it through.
    if isinstance(exc, HTTPException):
        raise exc
    log.exception("unhandled error on %s", request.url.path)
    return JSONResponse(
        status_code=500,
        content={
            "error_type": "internal_error",
            "error": "服务器内部错误，请稍后重试",
        },
    )


# ---------------------------------------------------------------------------
# Request-ID middleware + access log
# ---------------------------------------------------------------------------


@app.middleware("http")
async def _request_id_middleware(request: Request, call_next):
    rid = request.headers.get("x-request-id") or uuid.uuid4().hex
    token = _RidToken.set(rid)
    t0 = time.monotonic()
    # 显式初始化：异常路径下 `response` 不会被赋值，此前依赖
    # `locals().get("response")` 会让 status 恒为 0，异常日志失去诊断价值。
    response: Response | None = None
    try:
        response = await call_next(request)
    except Exception:  # pragma: no cover — propagate
        log.exception("request failed", extra={"path": request.url.path})
        raise
    finally:
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        log.info(
            "http_access",
            extra={
                "path": request.url.path,
                "method": request.method,
                "status": response.status_code if response is not None else 500,
                "elapsed_ms": elapsed_ms,
            },
        )
        _RidToken.reset(token)
    response.headers["x-request-id"] = rid
    return response


# ---------------------------------------------------------------------------
# P0-1: sidecar bearer-secret authentication
# ---------------------------------------------------------------------------
# The sidecar binds 127.0.0.1:17890 but exposes a state-changing control plane
# (download arbitrary URLs, install engines, git-clone skills, load/unload
# models, read settings incl. tokens). CORS only governs *browser reads* and
# does nothing against a local non-browser process, so we require a per-session
# random secret that the Electron main process generates at spawn time and
# passes via ``KEVRAI_SIDECAR_SECRET``. Every request (except /api/health) must
# carry ``Authorization: Bearer <secret>``.


def _sidecar_secret() -> str:
    """Expected bearer secret from the environment.

    Returns "" when the sidecar was started without the env var (e.g. a dev
    running ``uvicorn`` directly). The middleware fails CLOSED in that case
    rather than silently serving an unauthenticated control plane.
    """
    return os.environ.get("KEVRAI_SIDECAR_SECRET", "")


def _extract_bearer(headers: Any) -> str:
    """Pull the token out of an ``Authorization: Bearer <token>`` header.

    Accepts a Starlette ``Headers`` / dict-like (HTTP and WebSocket requests)
    or a raw ASGI header list of ``(bytes, bytes)`` pairs. Returns "" when
    missing or malformed.
    """
    auth = ""
    if hasattr(headers, "get") and callable(headers.get):
        # Starlette Headers is case-insensitive.
        auth = headers.get("authorization", "") or ""
    else:  # ASGI list of (bytes, bytes) pairs
        for pair in headers or []:
            k, v = pair[0], pair[1]
            if k == b"authorization":
                auth = v.decode("latin-1", "ignore")
                break
    if isinstance(auth, bytes):
        auth = auth.decode("latin-1", "ignore")
    auth = str(auth)
    if auth[:7].lower() == "bearer ":
        return auth[7:].strip()
    return ""


def _bearer_matches(headers: Any) -> bool:
    expected = _sidecar_secret()
    if not expected:
        return False
    presented = _extract_bearer(headers)
    return bool(presented) and hmac.compare_digest(presented, expected)


@app.middleware("http")
async def _auth_middleware(request: Request, call_next):
    path = request.url.path
    # CORS preflight must reach CORSMiddleware; never reject OPTIONS here.
    if request.method == "OPTIONS" or path in _UNAUTHENTICATED_PATHS:
        return await call_next(request)

    if not _sidecar_secret():
        # Started directly without Electron's generated secret: fail closed
        # with an explicit 500 instead of silently trusting every local caller.
        return JSONResponse(
            status_code=500,
            content={
                "detail": (
                    "sidecar secret not configured (KEVRAI_SIDECAR_SECRET); "
                    "the control plane is refused until launched by the Electron host"
                )
            },
        )

    if not _bearer_matches(request.headers):
        return JSONResponse(status_code=401, content={"detail": "unauthorized"})

    return await call_next(request)


async def _ws_authorize(websocket: WebSocket) -> bool:
    """Authenticate a WebSocket upgrade (the HTTP middleware does not cover WS).

    Closes with policy-violation (1008) when the bearer secret is missing/wrong
    or when no secret was configured at all. Returns True only when the caller
    may proceed to ``accept()``.

    The bearer may arrive either in the ``Authorization`` header (as the HTTP
    middleware uses) or, because a browser ``WebSocket`` cannot set custom
    headers, as a ``?token=`` query parameter for the in-app renderer.
    """
    expected = _sidecar_secret()
    if not expected:
        await websocket.close(code=1008)
        return False
    if _bearer_matches(websocket.headers):
        return True
    qtoken = str(websocket.query_params.get("token", "") or "")
    if qtoken and hmac.compare_digest(qtoken, expected):
        return True
    await websocket.close(code=1008)
    return False


# Lightweight contextvar for log enrichment
try:
    import contextvars
    _RidToken = contextvars.ContextVar("kevrai_request_id", default="")
except Exception:  # pragma: no cover
    class _RidToken:  # type: ignore[no-redef]
        @staticmethod
        def set(v: str) -> str:
            return v

        @staticmethod
        def reset(v: str) -> None:
            pass


# Patch the json formatter to attach `request_id` if available.
_orig_format = _JsonFormatter.format


def _format_with_rid(self: _JsonFormatter, record: logging.LogRecord) -> str:  # type: ignore[override]
    with contextlib.suppress(Exception):  # best-effort request-id injection
        rid = _RidToken.get() if hasattr(_RidToken, "get") else ""
        if rid and not getattr(record, "request_id", None):
            record.request_id = rid
    return _orig_format(self, record)


_JsonFormatter.format = _format_with_rid  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------


class ImportReq(BaseModel):
    path: str


class EnsureEngineReq(BaseModel):
    engine_id: str


class SettingsUpdate(BaseModel):
    # ``extra="forbid"``: a typo'd renderer field (e.g. ``thme``) must come back
    # as a 422 instead of being silently dropped, which previously made the UI
    # look like the setting "didn't save" with no diagnostic.
    model_config = {"protected_namespaces": (), "extra": "forbid"}
    model_dir: str | None = None
    engine_dir: str | None = None
    download_dir: str | None = None
    theme: str | None = None
    default_engine_id: str | None = None
    hardware_acceleration: str | None = None
    telemetry_enabled: bool | None = None
    max_concurrent_downloads: int | None = None
    max_model_size_gb: int | None = None
    allow_custom_blocked_mirrors: bool | None = None
    debug_http_logs: bool | None = None
    hf_token: str | None = None
    ms_token: str | None = None
    hub_enabled_sources: list[str] | None = None
    hub_page_size: int | None = None
    hub_cache_ttl_s: int | None = None


#: Settings that must never be echoed back in plaintext (P0-1).
_SENSITIVE_SETTINGS: frozenset[str] = frozenset({"hf_token", "ms_token"})


def _redact_settings(settings: Settings) -> dict[str, Any]:
    """Return ``model_dump()`` with secret values replaced by a presence flag.

    The renderer never read these from the Python sidecar (it uses Electron's
    own settings store), so redaction is a zero-frontend-risk hardening.
    ``*_set`` booleans let the UI show "已配置" without leaking the secret.
    """
    data = settings.model_dump()
    for key in _SENSITIVE_SETTINGS:
        value = data.pop(key, "")
        data[f"{key}_set"] = bool(str(value or "").strip())
    return data


class DownloadStartReq(BaseModel):
    """Start a download. Either `url` OR `candidates` (list) must be provided.

    If `candidates` is given, the sidecar speed-tests every URL, picks the
    fastest, and starts the download from that one. `url` is then treated as
    a hint and may be overwritten by the auto-pick.
    """
    url: str = ""
    candidates: list[str] = Field(default_factory=list)
    dest_filename: str
    sha256: str | None = None
    auto_pick: bool = True
    # True when the target repo is gated on HuggingFace (e.g. LTX-2.5):
    # requires settings.hf_token + license acceptance on the repo page.
    gated: bool = False


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
# MNN 仓库直下 repo 参数：owner/name，仅字母数字._-，段不以点开头，禁路径穿越/绝对路径
_REPO_RE = re.compile(r"^(?![.])(?!.*\.\.)[A-Za-z0-9._-]{1,64}/(?![.])[A-Za-z0-9._-]{1,128}$")


def _validate_model_id(model_id: str) -> str:
    if not _MODEL_ID_RE.fullmatch(model_id or ""):
        raise HTTPException(
            status_code=400,
            detail=f"invalid model_id shape: {model_id!r}",
        )
    return model_id


def _get_settings(request: Request) -> Settings:
    s = getattr(request.app.state, "settings", None)
    if s is None:
        s = load_settings()
    return s


#: Serialises the settings read-modify-write critical section in
#: ``PUT /api/settings``. Without it, two concurrent partial updates (A patches
#: field x, B patches field y) both snapshot the same old Settings object and
#: the later writer clobbers the earlier one's change (a lost update). The
#: lock is re-created per running loop — asyncio locks bind to the loop that
#: first acquires them, and the test-suite drives many short-lived loops.
_SETTINGS_LOCK: asyncio.Lock | None = None
_SETTINGS_LOCK_LOOP: object = None


def _settings_lock() -> asyncio.Lock:
    global _SETTINGS_LOCK, _SETTINGS_LOCK_LOOP
    loop = asyncio.get_running_loop()
    if _SETTINGS_LOCK is None or _SETTINGS_LOCK_LOOP is not loop:
        _SETTINGS_LOCK = asyncio.Lock()
        _SETTINGS_LOCK_LOOP = loop
    return _SETTINGS_LOCK


async def _persist_settings(s: Settings, path: str | os.PathLike[str]) -> None:
    """Async seam around the atomic on-disk write.

    The write itself stays synchronous and atomic (temp-file + fsync +
    ``os.replace``). It is surfaced as an ``async`` seam so tests can insert a
    deterministic suspension between the read-copy and the write-back inside
    the RMW critical section (see ``test_settings_atomic.py``).
    """
    save_settings(s, path)


def _get_downloader(request: Request) -> Downloader:
    return request.app.state.downloader


def _get_engine_manager(request: Request) -> EngineManager:
    return request.app.state.engine_manager


def _get_hub(request: Request):
    """Return the hub registry, rebuilding it if settings changed mid-flight.

    ``get_registry`` keys off the settings object identity, so a ``PUT
    /api/settings`` (which replaces ``app.state.settings``) transparently
    refreshes tokens/mirrors for the adapters.
    """
    settings = _get_settings(request)
    return get_registry(settings)


async def _aclose_hub_quietly(hub: Any) -> None:
    """Close a retired hub registry's HTTP pools, best-effort.

    Called from ``PUT /api/settings`` after the registry singleton was rebuilt.
    Searches are short and already fault-tolerant (never 5xx), so closing the
    warm old client mid-flight only degrades one in-flight request — far better
    than leaking the old pool on every settings change.
    """
    with contextlib.suppress(Exception):
        await hub.aclose()


async def _retire_downloader(dl: Downloader) -> None:
    """Close a retired downloader's connection pool once its tasks drain.

    A ``PUT /api/settings`` that changes ``max_concurrent_downloads`` swaps in a
    fresh :class:`Downloader`; the old one keeps running any in-flight tasks
    (they are intentionally left to finish — the UI already loses track of
    them). Its self-built httpx pool used to be dropped on the floor, leaking
    keep-alive sockets on every settings change. We wait for the task table to
    drain before closing, so an in-flight download is never cut mid-stream.
    """
    try:
        while True:
            snaps = await dl.list_tasks()
            if not any(t["status"] not in {"done", "failed", "cancelled"} for t in snaps):
                break
            await asyncio.sleep(1.0)
    finally:
        # Runs even when the loop is cancelled at shutdown — the pool must
        # still be closed.
        with contextlib.suppress(Exception):
            await dl.aclose()


def _build_source_registry(settings: Settings) -> SourceRegistry:
    """Construct the source registry from settings (design §2.3.3 / §2.4.7)."""
    persist_path = None
    if bool(getattr(settings, "source_health_persist", True)):
        persist_path = default_data_root() / "source_health.json"
    reg = SourceRegistry(
        persist_path=persist_path,
        cache_ttl_s=float(getattr(settings, "probe_cache_ttl_s", 300) or 300),
        fail_threshold=int(getattr(settings, "cooldown_fail_threshold", 3) or 3),
        cooldown_seconds=float(getattr(settings, "cooldown_seconds", 300.0) or 300.0),
    )
    # Normalise the legacy ``extra_model_mirrors`` into non-preset user sources.
    for meta in normalize_user_mirrors(
        getattr(settings, "extra_model_mirrors", []) or [],
        existing_ids=set(reg.sources.keys()),
    ):
        reg.add_source(meta)
    # User-defined sources from the new ``source_registry`` setting.
    for raw in getattr(settings, "source_registry", []) or []:
        if isinstance(raw, dict):
            meta = SourceMeta.from_dict({**raw, "preset": False})
            if meta.id:
                reg.add_source(meta)
    # GitCode is opt-in only (design §2.6): enable the preset entry when the
    # user has both flipped the switch and supplied a verified template.
    gc = reg.get("gitcode")
    if gc is not None:
        template = str(getattr(settings, "gitcode_repo_api", "") or "").strip()
        gc.enabled = bool(getattr(settings, "gitcode_enabled", False)) and bool(template)
    reg.load()
    return reg


def _get_source_registry(request: Request) -> SourceRegistry:
    reg = getattr(request.app.state, "source_registry", None)
    if reg is None:
        reg = _build_source_registry(_get_settings(request))
        request.app.state.source_registry = reg
    return reg


def _get_scheduler(request: Request) -> SourceScheduler:
    settings = _get_settings(request)
    reg = _get_source_registry(request)
    return SourceScheduler(
        reg,
        ewma_alpha=float(getattr(settings, "ewma_alpha", 0.4) or 0.4),
        size_threshold_mb=float(getattr(settings, "size_profile_threshold_mb", 512) or 512),
        cache_ttl_s=float(getattr(settings, "probe_cache_ttl_s", 300) or 300),
    )


def _hub_error_detail(e: Exception, hub: str = "", repo: str = "") -> dict[str, Any]:
    """Map adapter exceptions to the error-body contract of design §2.6."""
    if isinstance(e, LookupError):
        return {"error": "model_not_found", "hub": hub, "repo": repo}
    if isinstance(e, ValueError):
        return {"error": "bad_repo", "hub": hub, "repo": repo}
    return {"error": "upstream_unavailable", "hub": hub, "repo": repo}


# ---------------------------------------------------------------------------
# Existing routes — DO NOT change response shapes
# ---------------------------------------------------------------------------


@app.get("/api/health")
def health(request: Request) -> dict[str, Any]:
    """Liveness probe.

    The route is intentionally unauthenticated (Electron polls it before the
    renderer exists), so it must not disclose absolute filesystem paths to any
    local process. Authenticated callers still get the detailed paths used by
    the in-app diagnostics panel.
    """
    body: dict[str, Any] = {"ok": True, "version": __version__}
    if _bearer_matches(request.headers):
        body["models_dir"] = str(MODELS_DIR)
        body["app_root"] = str(APP_ROOT)
    return body


@app.get("/api/categories")
def categories() -> dict[str, Any]:
    return {"categories": [
        {"id": "llm",       "label": "大语言模型 / LLM"},
        {"id": "tts",       "label": "语音合成 / TTS"},
        {"id": "video",     "label": "视频生成 / Video"},
        {"id": "image",     "label": "图像生成 / Image"},
        {"id": "superres",  "label": "超分辨率 / Super-Resolution"},
        {"id": "audio",     "label": "音频生成 / Audio"},
        {"id": "embedding", "label": "向量嵌入 / Embeddings"},
        {"id": "3d",        "label": "3D 生成 / 3D"},
        {"id": "vision",    "label": "视觉工具 / Vision"},
        {"id": "other",     "label": "其它 / Other"},
    ]}


@app.get("/api/availability/summary")
def availability_summary() -> dict[str, Any]:
    """How many catalog entries are natively runnable / external / waiting."""
    return availability.summary(CATALOG.models)


@app.get("/api/models")
def list_models(category: str | None = None, q: str | None = None,
                sort: str | None = None) -> dict[str, Any]:
    out = []
    for m in CATALOG.models:
        if category and m.category != category:
            continue
        if q and q.lower() not in (
            m.name + " " + m.description + " " + m.id + " " + m.repo
            + " " + " ".join(m.engine or [])
        ).lower():
            continue
        data = m.model_dump()
        data["availability"] = availability.describe(m)
        out.append(data)
    if sort == "name":
        out.sort(key=lambda x: str(x.get("name", "")).lower())
    elif sort == "size_desc":
        out.sort(key=lambda x: float(x.get("size_gb") or 0), reverse=True)
    elif sort == "trending":
        out.sort(key=lambda x: bool(x.get("trending")), reverse=True)
    return {"count": len(out), "models": out, "gguf_repos": [g.model_dump() for g in CATALOG.gguf_repos]}


# IMPORTANT: specific routes MUST be declared before the parameterized
# `/api/models/{model_id}` route, otherwise the latter will swallow them.
@app.get("/api/models/local")
def list_local() -> dict[str, Any]:
    # v2.8.0 DIY: entries carry a read-time compatible_engines annotation so
    # the UI can offer a matching runtime (llama.cpp / mnn / diffusers / …).
    return {"local": annotate_registry_engines(load_local_registry(MODELS_DIR))}


@app.get("/api/models/{model_id}")
def model_detail(
    model_id: str = PathParam(...),
) -> dict[str, Any]:
    model_id = _validate_model_id(model_id)
    for m in CATALOG.models:
        if m.id == model_id:
            # v2.3.0 — no synchronous GGUF enumeration here: on cold hits it
            # can take 10s+ and would block the whole detail panel. The UI
            # lazy-loads files via GET /api/models/{id}/gguf-files instead.
            data = m.model_dump()
            data["availability"] = availability.describe(m)
            return data
    for e in load_local_registry(MODELS_DIR):
        if e.get("id") == model_id:
            return annotate_registry_engines([e])[0]
    raise HTTPException(status_code=404, detail=f"model {model_id} not found")


@app.get("/api/models/{model_id}/gguf-files")
def model_gguf_files(model_id: str, revision: str = "main") -> dict[str, Any]:
    """Lazy GGUF file enumeration for a model (called after the panel shows).

    ``?revision=`` selects the branch / tag / commit to list (defaults to
    ``"main"``); it is forwarded verbatim to the HF Hub tree API.
    """
    model_id = _validate_model_id(model_id)
    for m in CATALOG.models:
        if m.id == model_id:
            if not m.gguf_repo:
                return {"files": [], "count": 0}
            try:
                files = list_gguf_files(m.gguf_repo, "*.gguf", revision=revision)
                return {"files": files, "count": len(files),
                        "repo": m.gguf_repo, "revision": revision}
            except Exception as e:
                raise HTTPException(status_code=502, detail=f"GGUF 仓库枚举失败：{e}") from e
    raise HTTPException(status_code=404, detail=f"model {model_id} not found")


@app.get("/api/models/{model_id}/revisions")
def model_revisions(model_id: str) -> dict[str, Any]:
    """Return a model's GGUF repo branches / tags (refs) for the version picker.

    A model without a ``gguf_repo`` yields an empty structure (the picker has
    nothing to choose from) rather than a 404; an unknown ``model_id`` still
    404s, and an upstream Hub failure surfaces as 502.
    """
    model_id = _validate_model_id(model_id)
    for m in CATALOG.models:
        if m.id == model_id:
            if not m.gguf_repo:
                return {"repo": "", "branches": [], "tags": []}
            try:
                refs = list_repo_revisions(m.gguf_repo)
            except Exception as e:
                raise HTTPException(status_code=502, detail=f"GGUF 仓库 refs 枚举失败：{e}") from e
            return {"repo": m.gguf_repo,
                    "branches": refs.get("branches", []),
                    "tags": refs.get("tags", [])}
    raise HTTPException(status_code=404, detail=f"model {model_id} not found")


#: TTL cache for the live GGUF enumeration (it hits the network for every repo).
_GGUF_CACHE: dict[str, Any] = {"ts": 0.0, "repos": None}
_GGUF_TTL_SECONDS: float = 600.0


@app.get("/api/gguf-repos")
def gguf_repos(force: bool = False) -> dict[str, Any]:
    """List all GGUF repos and their files (enumerated live from HF).

    Repos are enumerated concurrently (the per-repo call is blocking) and the
    result is held in a short TTL cache so repeated requests do not re-hit the
    network. ``?force=true`` bypasses the cache.
    """
    import time
    from concurrent.futures import ThreadPoolExecutor

    now = time.monotonic()
    if (
        not force
        and _GGUF_CACHE["repos"] is not None
        and (now - _GGUF_CACHE["ts"]) < _GGUF_TTL_SECONDS
    ):
        return {"repos": _GGUF_CACHE["repos"], "cached": True}

    def one(g: Any) -> dict[str, Any]:
        try:
            files = list_gguf_files(g.owner_repo, g.filter)
        except Exception as e:  # noqa: BLE001 — keep per-repo failure isolated
            return {"id": g.id, "name": g.name, "owner_repo": g.owner_repo, "error": str(e)}
        return {"id": g.id, "name": g.name, "owner_repo": g.owner_repo,
                "files": files, "count": len(files)}

    targets = list(CATALOG.gguf_repos)
    workers = min(12, max(4, len(targets)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        out = list(pool.map(one, targets))

    _GGUF_CACHE["ts"] = now
    _GGUF_CACHE["repos"] = out
    return {"repos": out, "cached": False}


#: Extensions that may be imported as a model file or archive (P0-3).
_IMPORT_ALLOWED_EXTS: frozenset[str] = frozenset({
    ".gguf", ".safetensors", ".bin", ".pt", ".pth", ".ckpt", ".onnx",
    ".mnn", ".json", ".zip", ".tar", ".gz", ".tgz", ".txt", ".md", ".yaml", ".yml",
})


@app.post("/api/models/import")
async def import_model(req: ImportReq, request: Request) -> dict[str, Any]:
    bucket: _TokenBucket = request.app.state.import_bucket
    if not await bucket.take():
        raise HTTPException(
            status_code=429,
            detail="import rate limit exceeded (3/min)",
        )

    # P0-3: reject NUL bytes / control chars before touching the filesystem.
    raw = str(req.path or "")
    if not raw or "\x00" in raw or any(ord(c) < 32 for c in raw):
        raise HTTPException(status_code=400, detail="invalid path")

    src = Path(raw).expanduser().resolve()
    try:
        if not src.exists():
            raise HTTPException(status_code=400, detail="path does not exist")
        if src.is_file() and src.suffix.lower() not in _IMPORT_ALLOWED_EXTS:
            raise HTTPException(
                status_code=400,
                detail=f"unsupported file extension: {src.suffix or '(none)'}",
            )
        # A directory import must not swallow a user data dir; refuse obviously
        # dangerous roots (filesystem root / home) — they are never model dirs.
        if src.is_dir() and (src == Path(src.anchor) or src == Path.home()):
            raise HTTPException(status_code=400, detail="refusing to import this directory")
    except HTTPException:
        raise
    except (OSError, ValueError) as e:
        raise HTTPException(status_code=400, detail=f"invalid path: {e}") from e

    settings = _get_settings(request)
    info = import_local(
        src,
        MODELS_DIR,
        max_size_bytes=settings.max_model_size_gb * (1024 ** 3),
    )
    reg = load_local_registry(MODELS_DIR)
    # ``info`` is a dict (legacy compat) with new hardening fields.
    return {
        "ok": True,
        "imported": info,
        "local_count": len(reg),
    }


@app.get("/api/engines")
def engines() -> dict[str, Any]:
    out = list_engines_status(ENGINES, APP_ROOT)
    # v2.4.1 — attach cached update info (no network here; the UI triggers
    # POST /api/engines/check-updates explicitly).
    cache = load_update_cache(APP_ROOT)
    for e in out:
        info = cache.get(e["id"]) or {}
        tag = str(info.get("latest_tag", "") or "")
        e["latest_tag"] = tag
        e["update_available"] = bool(tag) and tag != (e.get("version") or "") and e["installed"]
    return {"engines": out}


class CheckUpdatesReq(BaseModel):
    force: bool = False


@app.post("/api/engines/check-updates")
async def engines_check_updates(req: CheckUpdatesReq) -> dict[str, Any]:
    results = await check_engine_updates(APP_ROOT, ENGINES, force=req.force)
    return {"results": results}


@app.post("/api/engines/update")
def update_engine(req: EnsureEngineReq) -> dict[str, Any]:
    res = apply_engine_update(req.engine_id, ENGINES, APP_ROOT)
    if not res.ok:
        raise HTTPException(status_code=400, detail=res.message)
    return {"ok": True, "result": {"engine_id": res.engine_id, "path": res.path, "message": res.message}}


@app.post("/api/engines/install")
def install_engine(req: EnsureEngineReq) -> dict[str, Any]:
    res = ensure_engine(req.engine_id, CATALOG, ENGINES, APP_ROOT)
    if not res.ok:
        raise HTTPException(status_code=400, detail=res.message)
    return {"ok": True, "result": {"engine_id": res.engine_id, "path": res.path, "message": res.message}}


@app.get("/api/progress")
def progress() -> dict[str, Any]:
    return {"progress": snapshot_progress()}


# ---------------------------------------------------------------------------
# New endpoints
# ---------------------------------------------------------------------------


@app.get("/api/gpu")
async def gpu(request: Request) -> dict[str, Any]:
    """GPU inventory.

    ``detect`` forks several vendor probes with 3-5 s timeouts, so results are
    cached for 60 s; ``?refresh=1`` forces a fresh probe. GPU hardware does not
    change while the app runs, so a short TTL costs nothing and stops the
    repeated IPC calls from spawning the probes again.
    """
    force = str(request.query_params.get("refresh", "")).lower() in {"1", "true", "yes"}
    cached = _GPU_CACHE.get("data")
    if (cached is not None and not force
            and time.monotonic() - float(_GPU_CACHE.get("ts") or 0.0) < _GPU_CACHE_TTL_S):
        return cached

    gpus = await detect_gpus()
    payload = {"gpus": [g.model_dump() for g in gpus], "count": len(gpus)}
    _GPU_CACHE["data"] = payload
    _GPU_CACHE["ts"] = time.monotonic()
    return payload


# ---------------------------------------------------------------------------
# Environment / dependency management (in-app installer)
# ---------------------------------------------------------------------------


@app.get("/api/env/status")
async def env_status(request: Request) -> dict[str, Any]:
    """Detect Python / Node / pip packages / installed engines / disk / GPU.

    ``check_status`` forks ``pip freeze`` plus several version probes, which
    measured **650 ms on every call**. The UI polls this endpoint, so results
    are cached briefly; ``?refresh=1`` forces a fresh probe.
    """
    from .env import check_status

    force = str(request.query_params.get("refresh", "")).lower() in {"1", "true", "yes"}
    cached = _ENV_STATUS_CACHE.get("data")
    if cached is not None and not force:
        age = time.monotonic() - float(_ENV_STATUS_CACHE.get("ts") or 0.0)
        if age < _ENV_STATUS_TTL_S:
            return cached

    settings = _get_settings(request)
    em: EngineManager = request.app.state.engine_manager
    status = await check_status(
        em=em,
        models_dir=Path(settings.resolved_model_dir()),
        engines_dir=Path(settings.resolved_engine_dir()),
        catalog_engines=ENGINES,
    )
    payload = status.to_dict()
    _ENV_STATUS_CACHE["data"] = payload
    _ENV_STATUS_CACHE["ts"] = time.monotonic()
    return payload


@app.post("/api/env/install")
async def env_install(request: Request, body: dict[str, Any]) -> dict[str, Any]:
    """Install a pip package on demand (user opted in via the in-app UI)."""
    from .env import InstallError, install_pip_package
    kind = str(body.get("kind") or "").lower()
    if kind != "pip":
        raise HTTPException(status_code=400, detail=f"unsupported kind: {kind!r}")
    name = str(body.get("name") or "").strip()
    version = body.get("version")
    mirrors = body.get("mirrors")
    if not name or not re.match(r"^[A-Za-z0-9._-]{1,128}$", name):
        raise HTTPException(status_code=400, detail="invalid package name")
    if version is not None and not re.match(r"^[A-Za-z0-9_.+!~-]{1,64}$", str(version)):
        raise HTTPException(status_code=400, detail="invalid version")
    if mirrors is not None and (
        not isinstance(mirrors, list)
        or not all(isinstance(m, str) and m.startswith("https://") for m in mirrors)
    ):
        raise HTTPException(status_code=400, detail="mirrors must be list of https urls")
    try:
        result = await asyncio.to_thread(
            install_pip_package,
            name,
            str(version) if version else None,
            mirrors if isinstance(mirrors, list) else None,
        )
    except InstallError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e
    return result


@app.post("/api/env/upgrade")
async def env_upgrade(request: Request, body: dict[str, Any]) -> dict[str, Any]:
    from .env import InstallError, upgrade_pip_package
    name = str(body.get("name") or "").strip()
    mirrors = body.get("mirrors")
    if not name or not re.match(r"^[A-Za-z0-9._-]{1,128}$", name):
        raise HTTPException(status_code=400, detail="invalid package name")
    if mirrors is not None and (
        not isinstance(mirrors, list)
        or not all(isinstance(m, str) and m.startswith("https://") for m in mirrors)
    ):
        raise HTTPException(status_code=400, detail="mirrors must be list of https urls")
    try:
        result = await asyncio.to_thread(
            upgrade_pip_package, name,
            mirrors if isinstance(mirrors, list) else None,
        )
    except InstallError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e
    return result


@app.post("/api/env/install-engine")
async def env_install_engine(request: Request, body: dict[str, Any]) -> dict[str, Any]:
    """Install an engine from the catalog, using its declared `sources[]` mirrors.

    Handles every install strategy:
      - "pip"              → pip install into isolated engine dir
      - "source"           → git clone into engine dir
      - "zip" / "binary"   → download from sources[], auto-pick fastest mirror
    """
    eid = str(body.get("id") or "").strip()
    if not eid or not re.match(r"^[A-Za-z0-9._-]{1,128}$", eid):
        raise HTTPException(status_code=400, detail="invalid engine id")
    if eid not in ENGINES:
        raise HTTPException(status_code=404, detail=f"unknown engine: {eid}")
    cat = ENGINES[eid]
    inst_type = cat.get("install", "binary")

    # --- 1) pip install ---
    if inst_type == "pip" and cat.get("pypi"):
        em: EngineManager = request.app.state.engine_manager
        result = await asyncio.to_thread(
            em.install_pip, cat["pypi"], eid, cat.get("pip_extra")
        )
        return {
            "ok": True, "engine_id": eid, "mode": "pip",
            "pypi": cat["pypi"], "path": result.install_path,
            "message": "installed",
        }

    # --- 2) source / binary：统一交给 install_engine ---
    # 旧实现自己拼 URL：GitHub 仓库页一律拼成 .../heads/main.tar.gz，
    # ComfyUI 默认分支是 master 就 404；而且 .tar.gz 走到 zip 解压分支必失败。
    # install_engine 现在会按平台挑 release 资产、查默认分支、解 tar 并展平顶层目录。
    from .engines import ensure_engine
    result = await asyncio.to_thread(ensure_engine, eid, CATALOG, ENGINES, APP_ROOT)
    if not result.ok:
        raise HTTPException(status_code=400, detail=result.message)
    return {
        "ok": True,
        "engine_id": eid,
        "mode": inst_type or "auto",
        "path": result.path,
        "message": result.message,
    }


@app.post("/api/engines/uninstall")
async def engines_uninstall(request: Request, body: dict[str, Any]) -> dict[str, Any]:
    """Remove an installed engine and its manifest entry.

    The renderer has always called this endpoint (engines page "卸载"), but the
    route was missing, so every uninstall returned 404 and the button silently
    showed a failure toast. Keep the contract: engine_id -> {ok, engine_id}.
    """
    eid = str(body.get("engine_id") or body.get("id") or "").strip()
    if not eid or not re.match(r"^[A-Za-z0-9._-]{1,128}$", eid):
        raise HTTPException(status_code=400, detail="invalid engine id")
    em: EngineManager = request.app.state.engine_manager
    removed = await asyncio.to_thread(em.uninstall, eid)
    if not removed:
        raise HTTPException(status_code=404, detail=f"engine not installed: {eid}")
    return {"ok": True, "engine_id": eid}


# ---------------------------------------------------------------------------
# DSH-compatible Plugin Manager MVP (v4.17.5)
# ---------------------------------------------------------------------------

def _pm(request: Request):
    return request.app.state.plugins


@app.get("/api/plugins")
def list_plugins(request: Request) -> dict[str, Any]:
    """List all installed plugins (with activation state)."""
    return {
        "plugins": [p.to_dict() for p in _pm(request).list()],
        "tools": [{"id": k, "plugin": k.split(":", 1)[0]}
                  for k in _pm(request).tools()],
    }


@app.get("/api/plugins/{plugin_id}")
def get_plugin(request: Request, plugin_id: str) -> dict[str, Any]:
    p = _pm(request).get(plugin_id)
    if not p:
        raise HTTPException(status_code=404, detail=f"plugin {plugin_id} not found")
    return p.to_dict()


@app.post("/api/plugins/install")
async def install_plugin(request: Request, body: dict[str, Any]) -> dict[str, Any]:
    """Install a plugin from a git URL (GitHub shorthand or full URL)."""
    git_url = body.get("url") or body.get("git_url") or body.get("repo")
    if not git_url:
        raise HTTPException(status_code=400, detail="url required")
    try:
        meta = await asyncio.to_thread(_pm(request).install, git_url, body.get("id"))
    except Exception as exc:
        # v4.17.7 (B904): chain the cause so the sidecar log keeps the original
        # traceback instead of only the stringified message.
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return {"ok": True, "plugin": meta.to_dict()}


@app.post("/api/plugins/{plugin_id}/activate")
async def activate_plugin(request: Request, plugin_id: str) -> dict[str, Any]:
    try:
        meta = await asyncio.to_thread(_pm(request).activate, plugin_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"plugin {plugin_id} not found") from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return {"ok": True, "plugin": meta.to_dict()}


@app.post("/api/plugins/{plugin_id}/deactivate")
async def deactivate_plugin(request: Request, plugin_id: str) -> dict[str, Any]:
    try:
        meta = await asyncio.to_thread(_pm(request).deactivate, plugin_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"plugin {plugin_id} not found") from exc
    return {"ok": True, "plugin": meta.to_dict()}


@app.delete("/api/plugins/{plugin_id}")
async def uninstall_plugin(request: Request, plugin_id: str) -> dict[str, Any]:
    try:
        await asyncio.to_thread(_pm(request).uninstall, plugin_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"plugin {plugin_id} not found") from exc
    return {"ok": True, "plugin_id": plugin_id}


def platform_key() -> str:
    if sys.platform.startswith("win"):
        return "windows-x64"
    if sys.platform == "darwin":
        return "darwin-arm64" if os.uname().machine == "arm64" else "darwin-x64"
    return "linux-x64"


@app.get("/api/settings")
def get_settings(request: Request) -> dict[str, Any]:
    s = _get_settings(request)
    # P0-1: never echo secrets back to the renderer.
    return _redact_settings(s)


@app.put("/api/settings")
async def put_settings(request: Request, body: SettingsUpdate) -> dict[str, Any]:
    # Critical section: read the live snapshot -> apply the patch -> persist ->
    # publish on app.state.settings. Serialised by _settings_lock() so two
    # concurrent partial updates cannot each snapshot the same old Settings and
    # have the later write clobber the earlier one (lost update). The hub /
    # source-registry / downloader rebuilds below only touch app.state handles
    # and may run after the lock is released; by then state.settings already
    # holds the merged result.
    async with _settings_lock():
        s = _get_settings(request).model_copy()
        patch = body.model_dump(exclude_unset=True)
        try:
            for k, v in patch.items():
                if v is None:
                    continue
                # Theme / HardwareAccel are Literal — validate_assignment re-runs
                # the validator on setattr so typos here become a 400, not a
                # silently-persisted garbage value (which previously survived).
                if hasattr(s, k):
                    setattr(s, k, v)
        except ValidationError as e:
            locs = ".".join(str(x) for x in e.errors()[0].get("loc", [])) or "value"
            raise HTTPException(
                status_code=400, detail=f"invalid settings value for {locs}"
            ) from e
        await _persist_settings(s, request.app.state.settings_path)
        request.app.state.settings = s
    # Settings identity changed → rebuild the hub registry so new tokens/mirrors
    # take effect immediately without a restart. Repoint the lifespan handle at
    # the fresh singleton so shutdown closes the registry actually serving
    # requests; the warm old registry's HTTP pools are retired in the background.
    old_hub = getattr(request.app.state, "hub", None)
    reset_registry()
    request.app.state.hub = get_registry(s)
    if old_hub is not None and old_hub is not request.app.state.hub:
        _t = asyncio.create_task(_aclose_hub_quietly(old_hub))
        BG_TASKS.add(_t)
        _t.add_done_callback(BG_TASKS.discard)
    # v2.8.1 — rebuild the source registry so new mirrors / GitCode settings apply.
    prev_reg = getattr(request.app.state, "source_registry", None)
    if prev_reg is not None:
        with contextlib.suppress(Exception):
            prev_reg.save()
    request.app.state.source_registry = _build_source_registry(s)
    # Update downloader concurrency — only rebuild when the concurrency limit
    # actually changes. Rebuilding unconditionally orphans every in-flight
    # download task (progress/cancel return 404 while the download continues)
    # (BUG-04). The retired downloader keeps its in-flight tasks until they
    # drain, then closes its httpx pool (previously leaked on every change).
    new_concurrency = max(1, int(s.max_concurrent_downloads))
    old_dl: Downloader | None = getattr(request.app.state, "downloader", None)
    if old_dl is None or old_dl.max_concurrent != new_concurrency:
        request.app.state.downloader = Downloader(max_concurrent=new_concurrency)
        if old_dl is not None and old_dl is not request.app.state.downloader:
            _t = asyncio.create_task(_retire_downloader(old_dl))
            BG_TASKS.add(_t)
            _t.add_done_callback(BG_TASKS.discard)
    # P0-1: redact secrets in the PUT echo too.
    return _redact_settings(s)


# ---------------------------------------------------------------------------
# Dual-source hub (v2.8.0) — HuggingFace + ModelScope + curated
# ---------------------------------------------------------------------------
# All routes are NEW (`/api/hub/*`); no existing path or response shape changes.


class HubDownloadReq(BaseModel):
    hub: str
    repo: str
    revision: str = ""
    files: list[str] = Field(default_factory=list)
    auto_pick: bool = True


def _hub_query_spec(
    *,
    q: str,
    sources: str,
    category: str,
    engine: str,
    license_: str,
    sort: str,
    page_size: int,
) -> SearchSpec:
    """Build a normalized :class:`SearchSpec` from raw query params."""
    raw_sources = [s.strip() for s in str(sources or "").split(",") if s.strip()]
    spec = SearchSpec(
        q=str(q or ""),
        category=str(category or ""),
        engine=str(engine or ""),
        license=str(license_ or ""),
        sort=str(sort or "relevance"),
        page_size=int(page_size or 30),
        sources=raw_sources or list(ALL_HUBS),
    )
    return spec.normalized()


@app.get("/api/hub/sources")
def hub_sources(request: Request) -> dict[str, Any]:
    """List available sources plus their circuit/token state (design §2.7)."""
    hub = _get_hub(request)
    sources = hub.health()
    return {"sources": sources, "enabled": hub.enabled_sources()}


@app.get("/api/hub/health")
async def hub_health(request: Request, timeout_s: float = 12.0) -> dict[str, Any]:
    """Probe each remote source's reachability (v2.9.0).

    The market UI calls this once at start-up and **hides** any source the
    user's network cannot reach, instead of rendering an empty section. This is
    a NEW route — ``/api/hub/sources`` keeps its exact previous semantics.

    Always HTTP 200: an unreachable source is data (``online: false``), not an
    error. ``degraded`` is true only when *every* remote source is down and no
    curated entries are available either.
    """
    hub = _get_hub(request)
    try:
        budget = max(1.0, min(float(timeout_s or 12.0), 30.0))
    except (TypeError, ValueError):
        budget = 12.0
    try:
        probed = await hub.probe_sources(timeout_s=budget)
    except Exception as e:  # noqa: BLE001 — health must never 500
        log.warning("hub.probe_sources failed", extra={"err": str(e)})
        return {
            "sources": {}, "enabled": hub.enabled_sources(),
            "online": [], "degraded": False,
            "warning": str(e)[:200],
        }
    sources = probed.get("sources") or {}
    online = [h for h, info in sources.items() if info.get("online")]
    return {
        "sources": sources,
        "enabled": probed.get("enabled") or hub.enabled_sources(),
        "online": online,
        # Curated is local and never fails, so the market is only fully degraded
        # if the caller also excluded it.
        "degraded": not online and "curated" not in (probed.get("enabled") or []),
    }


@app.get("/api/hub/search")
async def hub_search(
    request: Request,
    q: str = "",
    sources: str = "curated,hf,modelscope",
    category: str = "",
    engine: str = "",
    license: str = "",
    sort: str = "relevance",
    page_size: int = 30,
    cursor: str = "",
    strict: int = 0,
) -> dict[str, Any]:
    """Merged dual-source search with cursor pagination (design §2.3).

    Never returns 5xx for an upstream failure: a broken source is reported in
    ``warnings`` with ``degraded: true`` and HTTP 200 (design §2.6). Pass
    ``strict=1`` to get a 502 instead (for diagnostics/tests).
    """
    t0 = time.monotonic()
    spec = _hub_query_spec(
        q=q, sources=sources, category=category, engine=engine,
        license_=license, sort=sort, page_size=page_size,
    )
    hub = _get_hub(request)
    try:
        page = await hub.search(spec, cursor)
    except BadCursor:
        raise HTTPException(status_code=400, detail={"error": "bad_cursor"}) from None
    except Exception as e:  # noqa: BLE001 — degrade, never 500
        log.warning("hub.search failed", extra={"err": str(e)})
        if strict:
            raise HTTPException(
                status_code=502,
                detail={"error": "upstream_unavailable"},
            ) from e
        return {
            "items": [], "next_cursor": "", "has_more": False,
            "page_size": spec.page_size, "counts": {},
            "counts_note": "远程总数为上游估算值，非精确去重后计数",
            "facets": {"engines": [], "licenses": [], "categories": [], "sizes": []},
            "facets_scope": "curated_full" if spec.sources == [HUB_CURATED] else "loaded",
            "degraded": True,
            "warnings": [{"hub": "", "code": "exception", "message": str(e)[:200]}],
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
        }

    if strict and page.degraded and not page.items:
        raise HTTPException(
            status_code=502,
            detail={"error": "upstream_unavailable", "warnings": page.warnings},
        )

    items = [m.to_dict() for m in page.items]
    facets = _hub_facets(page.items)
    return {
        "items": items,
        "next_cursor": page.next_cursor,
        "has_more": page.has_more,
        "page_size": spec.page_size,
        "counts": page.counts,
        "counts_note": "远程总数为上游估算值，非精确去重后计数",
        "facets": facets,
        "facets_scope": "curated_full" if spec.sources == [HUB_CURATED] else "loaded",
        "degraded": page.degraded,
        "warnings": page.warnings,
        "elapsed_ms": int((time.monotonic() - t0) * 1000),
    }


def _hub_facets(items: list[Any]) -> dict[str, Any]:
    """Facets over the *loaded* page range (design §2.3 honesty note)."""
    engines: dict[str, int] = {}
    licenses: dict[str, int] = {}
    categories: dict[str, int] = {}
    for m in items:
        for e in getattr(m, "engine", []) or []:
            engines[str(e)] = engines.get(str(e), 0) + 1
        lic = _license_family(str(getattr(m, "license", "") or ""))
        if lic:
            licenses[lic] = licenses.get(lic, 0) + 1
        cat = str(getattr(m, "category", "") or "")
        if cat:
            categories[cat] = categories.get(cat, 0) + 1
    return {
        "engines": [{"value": k, "count": v} for k, v in sorted(engines.items(), key=lambda kv: -kv[1])],
        "licenses": [{"value": k, "count": v} for k, v in sorted(licenses.items(), key=lambda kv: -kv[1])],
        "categories": [{"value": k, "count": v} for k, v in sorted(categories.items(), key=lambda kv: -kv[1])],
        "sizes": [],
    }


@app.get("/api/hub/model")
async def hub_model(
    request: Request,
    hub: str = HUB_CURATED,
    repo: str = "",
    revision: str = "",
) -> dict[str, Any]:
    """Remote model detail. ``repo`` travels as a query param (design §1.4)."""
    if hub not in ALL_HUBS:
        raise HTTPException(status_code=400, detail={"error": "unknown_hub", "hub": hub})
    if not is_valid_repo(repo):
        raise HTTPException(status_code=400, detail={"error": "bad_repo", "repo": repo})
    reg = _get_hub(request)
    try:
        model = await reg.detail(hub, repo)
    except LookupError:
        raise HTTPException(
            status_code=404,
            detail={"error": "model_not_found", "hub": hub, "repo": repo},
        ) from None
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=_hub_error_detail(e, hub, repo)) from e
    return {"model": model.to_dict(), "also_on": model.also_on, "degraded": False}


@app.get("/api/hub/model/files")
async def hub_model_files(
    request: Request,
    hub: str = HUB_CURATED,
    repo: str = "",
    revision: str = "",
) -> dict[str, Any]:
    """File listing + format-driven engine inference (design §1.7 / §4.1)."""
    if hub not in ALL_HUBS:
        raise HTTPException(status_code=400, detail={"error": "unknown_hub", "hub": hub})
    if not is_valid_repo(repo):
        raise HTTPException(status_code=400, detail={"error": "bad_repo", "repo": repo})
    reg = _get_hub(request)
    try:
        result = await reg.files(hub, repo, revision)
    except LookupError:
        raise HTTPException(
            status_code=404,
            detail={"error": "model_not_found", "hub": hub, "repo": repo},
        ) from None
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=_hub_error_detail(e, hub, repo)) from e
    return result


async def _register_hub_job_when_done(
    app: Any, dl: Downloader, job_id: str, job: dict[str, Any],
) -> None:
    """Wait for every file in a hub job, then register the directory in place.

    Without this, a completed download stayed under ``downloads/hub/...`` and
    never appeared in the local model list — the user had to find the folder
    manually and re-import it (which copied the whole model again). The
    registry entry points at the existing directory, so no disk is duplicated.
    """
    terminal = {"done", "failed", "cancelled", "expired"}
    tasks = list(job.get("tasks", {}))
    if not tasks:
        return
    for _ in range(24 * 60 * 60 // 2):  # up to 24h; jobs are user-driven
        await asyncio.sleep(2)
        snaps = []
        for task_id in tasks:
            try:
                snaps.append(await dl.progress(task_id))
            except Exception:  # noqa: BLE001 — a vanished task must not hang the watcher
                snaps.append(None)
        states = [str((s or {}).get("status") or "") for s in snaps]
        if all(st in terminal for st in states):
            done = sum(1 for st in states if st == "done")
            if done == len(tasks):
                meta = job.get("model") or {}
                try:
                    await asyncio.to_thread(
                        register_reference,
                        Path(str(job["dest_root"])),
                        MODELS_DIR,
                        catalog_id=str(meta.get("id") or f"download-{job_id[:8]}"),
                        name=str(meta.get("name") or Path(str(job["dest_root"])).name),
                        repo=str(meta.get("repo") or ""),
                        engine=list(meta.get("engine") or []),
                        category=str(meta.get("category") or ""),
                    )
                    job["registered"] = True
                except Exception as e:  # noqa: BLE001 — registration failure must not
                    # turn a successful download into a failed job.
                    log.warning("hub job register failed", extra={
                        "job_id": job_id, "err": str(e)[:200],
                    })
                    job["register_error"] = str(e)[:200]
            else:
                # Partial downloads are not registered: a half-populated
                # model directory would look runnable and fail at load time.
                job["register_error"] = (
                    f"partial download: {done}/{len(tasks)} files"
                )
            job["finished_at"] = time.time()
            return


@app.post("/api/hub/download")
async def hub_download(request: Request, body: HubDownloadReq) -> dict[str, Any]:
    """Multi-file download orchestration (design §2.7 / §4.3).

    Every file gets its own ``task_id`` from the shared :class:`Downloader`;
    progress/cancel/WS reuse the existing endpoints unchanged.
    """
    settings = _get_settings(request)
    if body.hub not in ALL_HUBS:
        raise HTTPException(status_code=400, detail={"error": "unknown_hub", "hub": body.hub})
    if not is_valid_repo(body.repo):
        raise HTTPException(status_code=400, detail={"error": "bad_repo", "repo": body.repo})
    files = [str(f) for f in (body.files or []) if isinstance(f, str) and f]

    reg = _get_hub(request)
    try:
        listing = await reg.files(body.hub, body.repo, body.revision)
    except LookupError:
        raise HTTPException(
            status_code=404,
            detail={"error": "model_not_found", "hub": body.hub, "repo": body.repo},
        ) from None
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=_hub_error_detail(e, body.hub, body.repo)) from e

    by_path = {str(f.get("path") or ""): f for f in listing.get("files", [])}

    # v4.11.0 — 未显式给出 files 时，由后端按权重/配置挑文件。
    #
    # 目录里 165/259 个模型没有 gguf_repo，前端拿不到具体的分片路径，
    # 旧流程因此走到"只装引擎、从不下载权重"的分支（用户看到 toast 以为装
    # 好了，本地目录却是空的）。auto_pick 原先只负责**换源**（在镜像里挑最快
    # 的 URL），不负责挑文件，所以这里补上真正的文件挑选。
    auto_files_picked = False
    if not files:
        if not body.auto_pick:
            raise HTTPException(status_code=400, detail="files required")
        from .repo_picker import pick_repo_files
        files = pick_repo_files(listing.get("files", []))
        auto_files_picked = True
        if not files:
            raise HTTPException(
                status_code=404,
                detail={
                    "error": "no_weight_files",
                    "hub": body.hub,
                    "repo": body.repo,
                    "hint": "仓库里没有识别到可下载的权重文件",
                },
            )
    if len(files) > 200:
        raise HTTPException(status_code=400, detail="too many files (max 200)")

    download_root = Path(settings.resolved_download_dir())
    dest_root = hub_dest_root(download_root, body.hub, body.repo)

    # Total size guard (settings.max_model_size_gb).
    total = sum(int(by_path.get(p, {}).get("size", 0) or 0) for p in files)
    max_bytes = max(1, int(settings.max_model_size_gb)) * (1024 ** 3)
    if total > max_bytes:
        raise HTTPException(
            status_code=400,
            detail={"error": "model_too_large", "size_bytes": total, "max_bytes": max_bytes},
        )

    extra_mirrors = getattr(settings, "extra_model_mirrors", []) or []
    also_on = listing.get("also_on") or []
    dl: Downloader = _get_downloader(request)
    # Fetch the shared job table. Do NOT use ``getattr(...) or {}``: an empty
    # dict is falsy, so that would allocate a *fresh* dict on every concurrent
    # request while the table is still empty, assign it to app.state.hub_jobs,
    # and then lose the job the other coroutine registered on its own copy —
    # the UI would 404 on the second job immediately. Only allocate when the
    # attribute is genuinely absent (e.g. lifespan not entered).
    jobs: dict[str, Any] | None = getattr(request.app.state, "hub_jobs", None)
    if jobs is None:
        jobs = {}
        request.app.state.hub_jobs = jobs
    job_id = uuid.uuid4().hex
    tasks_out: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    task_meta: dict[str, dict[str, Any]] = {}

    for rel in files:
        info = by_path.get(rel)
        if info is None:
            skipped.append({"path": rel, "reason": "not_in_repo"})
            continue
        try:
            dest = safe_join(dest_root, rel)
        except UnsafePathError:
            skipped.append({"path": rel, "reason": "unsafe_path"})
            continue
        if dest.exists() and int(dest.stat().st_size) == int(info.get("size") or 0):
            skipped.append({"path": rel, "reason": "already_exists"})
            continue

        candidates = info.get("candidates") or cross_source_candidates(
            hub=body.hub, repo=body.repo, path=rel, revision=body.revision,
            also_on=also_on, extra_mirrors=extra_mirrors,
        )
        if not candidates:
            candidates = [reg.adapter(body.hub).resolve_url(body.repo, rel, body.revision)]
        candidates = [c for c in candidates if c]

        chosen = candidates[0]
        if body.auto_pick and len(candidates) > 1:
            try:
                from .sources import measure_sources, pick_best
                ranking = await measure_sources(candidates)
                best = pick_best(ranking)
                if best is not None:
                    chosen = str(best["url"])
            except Exception as e:  # noqa: BLE001 — probe glitch must not block
                log.warning("hub download probe failed", extra={"err": str(e)})

        headers: dict[str, str] = {}
        try:
            ad = reg.adapter(body.hub)
            if ad is not None:
                headers = ad.auth_headers() or {}
        except Exception:  # pragma: no cover
            headers = {}
        try:
            task_id = await dl.start(
                chosen, dest,
                sha256=info.get("sha256") or None,
                candidates=candidates,
                extra_headers=headers or None,
            )
        except Exception as e:  # noqa: BLE001 — one file failing must not abort the job
            skipped.append({"path": rel, "reason": f"start_failed: {str(e)[:80]}"})
            continue
        tasks_out.append({"task_id": task_id, "path": rel, "dest": str(dest)})
        task_meta[task_id] = {"path": rel, "dest": str(dest), "size": int(info.get("size") or 0)}

    model_meta = next(
        (m for m in CATALOG.models if body.repo in (m.repo, m.gguf_repo)),
        None,
    )
    jobs[job_id] = {"tasks": task_meta, "dest_root": str(dest_root),
                    "created_at": time.time(),
                    # An install where every file already exists produces zero
                    # tasks. Without a terminal marker hub_job() reports
                    # "running" forever and Electron polls the empty job for six
                    # hours; mark it finished immediately.
                    "finished_at": (time.time() if not task_meta else None),
                    "model": (model_meta.model_dump() if model_meta else {
                        "id": f"download-{job_id[:8]}",
                        "name": Path(body.repo).name,
                        "repo": body.repo,
                        "engine": [],
                        "category": "",
                    })}
    # Fire-and-forget: poll task states, then register the downloaded folder
    # in place. The download response returns immediately; the watcher runs on
    # the app's event loop for at most 24h.
    watchers = getattr(request.app.state, "hub_watchers", None)
    if watchers is None:
        watchers = set()
        request.app.state.hub_watchers = watchers
    watcher = asyncio.create_task(_register_hub_job_when_done(
        request.app, dl, job_id, jobs[job_id]))
    watchers.add(watcher)
    watcher.add_done_callback(watchers.discard)
    # Bound the in-process job table (restart-only lifetime, §2.7).
    if len(jobs) > 200:
        for stale in sorted(jobs, key=lambda k: jobs[k].get("created_at", 0))[:100]:
            jobs.pop(stale, None)
    return {"job_id": job_id, "dest_root": str(dest_root),
            "tasks": tasks_out, "skipped": skipped,
            "status": ("done" if not tasks_out else "running"),
            # v4.11.0 — 让前端能区分"用户选的"和"后端代挑的"，
            # 代挑时提示一句，避免用户疑惑为什么下了一堆没见过的文件。
            "auto_files_picked": auto_files_picked}


@app.get("/api/hub/jobs/{job_id}")
async def hub_job(request: Request, job_id: str) -> dict[str, Any]:
    """Aggregated progress for a multi-file hub download job."""
    if not _MODEL_ID_RE.fullmatch(job_id or ""):
        raise HTTPException(status_code=400, detail="invalid job_id")
    jobs = getattr(request.app.state, "hub_jobs", {}) or {}
    job = jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    dl: Downloader = _get_downloader(request)
    tasks_snap: list[dict[str, Any]] = []
    files_done = files_failed = 0
    bytes_total = bytes_done = 0
    for task_id, meta in job.get("tasks", {}).items():
        snap = await dl.progress(task_id)
        status = "unknown"
        done_b = 0
        if snap is not None:
            status = str(snap.get("status") or snap.get("state") or "running")
            # DownloadTask.snapshot() emits ``downloaded_bytes`` (downloader.py);
            # the previous ``downloaded``/``bytes_done`` guesses never existed, so
            # bytes_done/ratio stayed 0 while multi-file hub jobs were in flight.
            done_b = int(snap.get("downloaded_bytes") or 0)
        if status in {"done", "completed", "success"}:
            files_done += 1
        elif status in {"failed", "error", "canceled", "cancelled"}:
            files_failed += 1
        expected = int(meta.get("size") or 0)
        bytes_total += expected
        bytes_done += min(done_b, expected) if expected else done_b
        tasks_snap.append({"task_id": task_id, "path": meta.get("path"),
                           "dest": meta.get("dest"), "status": status,
                           "bytes_done": done_b, "bytes_total": expected})
    files_total = len(job.get("tasks", {}))
    ratio = (bytes_done / bytes_total) if bytes_total else (files_done / files_total if files_total else 0.0)
    if not files_total:
        # Zero tasks means every selected file already existed (or none could
        # be started). Never leave such a job "running" forever.
        status = "done" if job.get("finished_at") else "running"
    elif files_failed and files_done + files_failed == files_total:
        status = "failed" if files_done == 0 else "partial"
    elif files_total and files_done == files_total:
        status = "done"
    else:
        status = "running"
    return {
        "job_id": job_id, "files_total": files_total, "files_done": files_done,
        "files_failed": files_failed, "bytes_total": bytes_total,
        "bytes_done": bytes_done, "ratio": round(min(1.0, max(0.0, ratio)), 4),
        "status": status, "dest_root": job.get("dest_root"), "tasks": tasks_snap,
        "registered": bool(job.get("registered")),
        "register_error": job.get("register_error", ""),
        "model_id": (job.get("model") or {}).get("id", ""),
    }


@app.post("/api/download/start")
async def download_start(request: Request, body: DownloadStartReq) -> dict[str, Any]:
    settings = _get_settings(request)
    if not body.dest_filename:
        raise HTTPException(status_code=400, detail="dest_filename required")
    if re.match(r"^[A-Za-z0-9._-]{1,128}$", body.dest_filename) is None:
        raise HTTPException(status_code=400, detail="dest_filename has unsafe characters")

    auto_pick = bool(body.auto_pick) and bool(getattr(settings, "auto_pick_best_source", True))

    # Build the list of candidate URLs. Start from the caller-supplied url /
    # candidates, then auto-expand mirror equivalents (host-swap the primary
    # URL onto every configured mirror) so the picker can compare real sources
    # for the *same* file and choose the fastest reachable one. All mirrors are
    # enabled by default (see Settings.extra_model_mirrors).
    candidates: list[str] = []
    for u in [body.url] + list(body.candidates or []):
        if u and u not in candidates:
            candidates.append(u)
    if auto_pick and candidates:
        from .sources import expand_mirror_candidates
        mirrors = getattr(settings, "extra_model_mirrors", []) or []
        for u in expand_mirror_candidates(candidates[0], mirrors):
            if u not in candidates:
                candidates.append(u)
    if not candidates:
        raise HTTPException(status_code=400, detail="url or candidates required")

    # Auto-pick the best source (measure latency + throughput for the first
    # 64 KiB of each), or fall back to the primary URL.
    #
    # v2.8.1 (design §2.4): the measurement is routed through the
    # SourceScheduler, which adds graded scoring, EWMA history, circuit-breaker
    # cooling (dead sources are skipped without a network call) and a probe
    # cache. `pick_best` semantics are preserved: the first OK entry wins, and
    # an empty-but-nonempty ranking still yields the 422 fast-fail below.
    chosen_url: str
    ranking: list[dict[str, Any]] = []
    skipped: list[str] = []
    if auto_pick and len(candidates) > 1:
        from .sources import pick_best
        try:
            sched = _get_scheduler(request)
            result = await sched.select(
                candidates, file_size=0, purpose="model",
            )
            ranking = result.ranking
            skipped = result.skipped
        except Exception as e:
            log.warning("sources.select failed", extra={"err": str(e)})
            ranking = []
        best = pick_best(ranking)
        if best is None:
            # Probe ran but no candidate is reachable. Fail fast with a clear
            # error instead of spawning a background task that is guaranteed to
            # fail. (If the probe itself crashed, `ranking` is empty and we fall
            # through to the primary URL so a probe glitch can't block a real
            # download.) Dead/ cooling sources are also skipped, so a wholly
            # unreachable set surfaces here rather than after a timeout.
            if ranking or skipped:
                raise HTTPException(
                    status_code=422,
                    detail={
                        "error": "all_sources_unreachable",
                        "message": (
                            f"全部 {len(ranking)} 个候选下载源当前均不可达，"
                            "请检查网络或稍后重试"
                        ),
                        "ranking": ranking[:10],
                    },
                )
            chosen_url = candidates[0]
        else:
            chosen_url = str(best["url"])
    else:
        chosen_url = candidates[0]

    # Validate the chosen URL (permissive: scheme + host presence). When the
    # request is gated we will attach the user's HF Bearer token, so the host
    # allowlist is force-enabled here (P0-2) — the token must never be sent to
    # an arbitrary/caller-controlled URL.
    try:
        from .downloader import _check_url as _ck
        _ck(chosen_url, has_auth_header=bool(body.gated))
    except DownloadRefused as e:
        raise HTTPException(status_code=400, detail=f"refused url: {e}") from e
    except Exception:
        raise HTTPException(status_code=400, detail="bad url") from None

    dest_dir = Path(settings.resolved_download_dir())
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / body.dest_filename
    if dest.exists():
        raise HTTPException(status_code=409, detail=f"dest already exists: {dest}")

    # Gated repos (e.g. Lightricks/LTX-2.5) need an HF bearer token. The user
    # must ALSO have accepted the model's license agreement on the repo page —
    # a token without acceptance still gets 401/403 from HuggingFace.
    extra_headers: dict[str, str] = {}
    if body.gated:
        token = (getattr(settings, "hf_token", "") or "").strip()
        if not token:
            raise HTTPException(
                status_code=422,
                detail={
                    "error": "gated_requires_token",
                    "message": (
                        "该模型仓库为 gated（受控访问）：请先在 HuggingFace 仓库页面"
                        "接受许可协议，然后在「设置」中填入你的 HF Token 后重试。"
                    ),
                },
            )
        extra_headers["Authorization"] = f"Bearer {token}"

    dl: Downloader = _get_downloader(request)
    try:
        task_id = await dl.start(chosen_url, dest, sha256=body.sha256,
                                 candidates=candidates,
                                 extra_headers=extra_headers or None)
    except DownloadRefused as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except FileExistsError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    return {
        "task_id": task_id,
        "started_at": time.time(),
        "url": chosen_url,
        "candidates_tried": len(candidates),
        "ranking": ranking[:5],  # top-5 for UI display
        "skipped": skipped[:10],  # v2.8.1 — cooling sources skipped this round
        "dest": str(dest),
    }


@app.post("/api/sources/measure")
async def sources_measure(request: Request, body: dict[str, Any]) -> dict[str, Any]:
    """Measure latency + throughput for a list of candidate URLs and return
    a ranking (best first). Does not start any download — read-only probe.

    v2.8.1 (design §2.4): routed through the SourceScheduler so the ranking
    carries graded ``score`` + ``source_type`` + ``cooling`` fields and honours
    the probe cache. Pass ``force=true`` to bypass the cache (used by the UI
    "一键重新测速" button).
    """
    urls = body.get("urls") or []
    if not isinstance(urls, list) or not urls:
        raise HTTPException(status_code=400, detail="urls list required")
    urls = [str(u) for u in urls if isinstance(u, str) and u][:32]
    if not urls:
        raise HTTPException(status_code=400, detail="urls list empty")
    force = bool(body.get("force"))
    file_size = 0
    try:
        file_size = int(body.get("file_size") or 0)
    except (TypeError, ValueError):
        file_size = 0
    sched = _get_scheduler(request)
    try:
        result = await sched.select(
            urls, file_size=file_size, purpose="model", force=force,
        )
    except Exception as e:
        log.warning("sources.select failed", extra={"err": str(e)})
        from .sources import measure_sources
        ranking = await measure_sources(urls)
        return {"ranking": ranking, "best": ranking[0] if ranking else None,
                "skipped": [], "from_cache": False}
    ranking = result.ranking
    return {
        "ranking": ranking,
        "best": ranking[0] if ranking else None,
        "skipped": result.skipped,
        "from_cache": result.from_cache,
    }


@app.get("/api/sources/registry")
async def sources_registry(request: Request) -> dict[str, Any]:
    """Return the full source registry: metadata + health for every source."""
    reg = _get_source_registry(request)
    return {"sources": reg.snapshot(), "cooling": _get_scheduler(request).skipped_cooling()}


@app.get("/api/sources/health")
async def sources_health(request: Request) -> dict[str, Any]:
    """Return per-source health (EWMA latency/throughput, success rate, breaker)."""
    reg = _get_source_registry(request)
    health = {sid: h.to_dict() for sid, h in reg.health.items()}
    return {"health": health, "cooling": _get_scheduler(request).skipped_cooling()}


@app.post("/api/sources/lock")
async def sources_lock(request: Request, body: dict[str, Any]) -> dict[str, Any]:
    """Lock (or unlock) a preferred source id.

    Saving to settings makes the choice durable and visible to
    ``SourceScheduler.select`` (which hoists the locked source to the top).
    Pass ``{"source_id": ""}`` to clear the lock.
    """
    source_id = str(body.get("source_id") or "").strip()
    if source_id:
        reg = _get_source_registry(request)
        enabled_ids = {m.id for m in reg.enabled_sources("")}
        if source_id not in reg.sources or source_id not in enabled_ids:
            raise HTTPException(status_code=404, detail="unknown or disabled source")
    # Serialise with PUT /api/settings so a concurrent settings update cannot
    # be clobbered by this read-modify-write (H3: sources_lock previously
    # bypassed _settings_lock and lost concurrent field changes).
    async with _settings_lock():
        s = _get_settings(request).model_copy()
        s.locked_source = source_id
        save_settings(s, request.app.state.settings_path)
        request.app.state.settings = s
    return {"locked": source_id}


@app.get("/api/download/{task_id}")
async def download_status(request: Request, task_id: str) -> dict[str, Any]:
    dl: Downloader = _get_downloader(request)
    snap = await dl.progress(task_id)
    if snap is None:
        raise HTTPException(status_code=404, detail="task not found")
    return snap


@app.post("/api/download/{task_id}/cancel")
async def download_cancel(request: Request, task_id: str) -> dict[str, Any]:
    dl: Downloader = _get_downloader(request)
    ok = await dl.cancel(task_id)
    if not ok:
        raise HTTPException(status_code=404, detail="task not found")
    return {"ok": True, "task_id": task_id}


@app.websocket("/ws/download/{task_id}")
async def ws_download(websocket: WebSocket, task_id: str) -> None:
    """Stream download progress updates over WebSocket.

    On connect, the server sends the current snapshot, then all subsequent
    events from the task queue. Closes when the task reaches a terminal state.
    """
    if not await _ws_authorize(websocket):
        return
    await websocket.accept()
    dl: Downloader = websocket.app.state.downloader
    task = dl.get_task(task_id)
    if task is None:
        await websocket.send_json({"error": "task not found", "task_id": task_id})
        await websocket.close()
        return
    try:
        await websocket.send_json(task.snapshot())
        terminal = {"done", "failed", "cancelled"}
        # The task may already have reached a terminal state before we
        # subscribed (e.g. a late reconnect after a page refresh). The
        # terminal event was emitted once and likely already drained from the
        # queue, so blocking on ``queue.get()`` below would hang forever
        # (heartbeats only) instead of closing. Detect the terminal snapshot
        # and close promptly.
        if task.status.value in terminal:
            return
        while True:
            try:
                evt = await asyncio.wait_for(task.queue.get(), timeout=60.0)
            except asyncio.TimeoutError:
                # keep-alive heartbeat
                await websocket.send_json({"event": "heartbeat"})
                continue
            await websocket.send_json(evt)
            if evt.get("status") in terminal or evt.get("event") == "done":
                break
    except WebSocketDisconnect:
        pass
    finally:
        with contextlib.suppress(Exception):
            await websocket.close()


# ===========================================================================
# v2.3.0 — 硬件检测 / 智能推荐 / MNN 引擎运行时
# ===========================================================================

# 硬件快照缓存（带宽探测成本高，5 分钟内复用）
_HW_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}
_HW_CACHE_TTL = 300.0

# /api/env/status 每次都 fork pip freeze 等 4 个子进程（实测恒 650ms）。
# 加一层短 TTL 缓存；?refresh=1 可强制刷新。
_ENV_STATUS_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}
_ENV_STATUS_TTL_S = 30.0

# /api/gpu 同样 fork 4 个探测子进程（nvidia-smi / rocm-smi 等，各带 3~5s
# 超时），而 GPU 硬件在进程生命周期内不会变。缓存 60s：既能挡住 UI 反复
# 询问造成的进程风暴，又不影响运行中插拔 eGPU 的场景。
_GPU_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}
_GPU_CACHE_TTL_S = 60.0


@app.get("/api/hardware")
async def hardware(request: Request, refresh: int = 0) -> dict[str, Any]:
    """整机硬件快照：CPU / 内存 / GPU / 磁盘 / 带宽 + 综合评分。"""
    settings = _get_settings(request)
    now = time.time()
    if (not refresh and _HW_CACHE["data"]
            and now - _HW_CACHE["ts"] < _HW_CACHE_TTL):
        return {"hardware": _HW_CACHE["data"], "cached": True}
    hw = await detect_hardware(Path(settings.resolved_model_dir()))
    _HW_CACHE["ts"] = now
    _HW_CACHE["data"] = hw
    return {"hardware": hw, "cached": False}


@app.get("/api/recommend")
async def recommend(limit: int = 12, category: str | None = None,
                    refresh: int = 0) -> dict[str, Any]:
    """根据本机硬件推荐可跑的好模型（含官方建议配置对比与理由）。"""
    limit = max(1, min(int(limit or 12), 50))
    if category is not None and category not in {
        c["id"] for c in categories()["categories"]
    }:
        raise HTTPException(status_code=400, detail=f"unknown category: {category!r}")

    now = time.time()
    if not (_HW_CACHE["data"] and now - _HW_CACHE["ts"] < _HW_CACHE_TTL):
        from .settings import load_settings as _ls
        s = _ls()
        _HW_CACHE["data"] = await detect_hardware(Path(s.resolved_model_dir()))
        _HW_CACHE["ts"] = now
    hw = _HW_CACHE["data"]
    recs = recommend_models(
        _get_dumped_models(),
        hw, limit=limit, category=category,
    )
    return {
        "hardware": hw,
        "count": len(recs),
        "recommendations": recs,
    }


class MnnLoadReq(BaseModel):
    model_config = {"protected_namespaces": ()}
    model_dir: str
    model_name: str = ""
    # 可选：调用方声明它认为该用哪个引擎。与解析结果不符时**明确拒绝**
    # 而不是照常加载——否则会把一个 mnn 模型塞进 MNN 之外、或反过来，
    # 用户看到的行为与他选的引擎对不上，且毫无提示。
    engine: str = ""


class MnnChatReq(BaseModel):
    prompt: str = Field(min_length=1, max_length=32_000)
    history: list[dict[str, str]] = Field(default_factory=list)
    max_new_tokens: int = 512
    images: list[str] = Field(default_factory=list, max_length=4)


@app.get("/api/mnn/models")
def mnn_models(live: int = 1) -> dict[str, Any]:
    """MNN official pre-converted market: curated rows + live org catalog.

    ``live=0`` keeps the offline-only curated list (used by tests and as a
    fallback when the org API is unreachable).
    """
    items = mnn_market.market_list(live=bool(live))
    return {"count": len(items), "models": items}


@app.get("/api/mnn/models/{entry_id}/files")
def mnn_model_files(entry_id: str) -> dict[str, Any]:
    """动态枚举某个 MNN 模型仓库的文件清单（镜像回退）。"""
    if not _MODEL_ID_RE.fullmatch(entry_id or ""):
        raise HTTPException(status_code=400, detail=f"invalid entry id: {entry_id!r}")
    entry = mnn_market.get_entry(entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"unknown mnn model: {entry_id}")
    try:
        files = mnn_market.list_mnn_files(entry["repo"])
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"枚举文件失败：{e}") from e
    total = sum(f.get("size", 0) for f in files)
    return {"entry": entry, "files": files, "count": len(files),
            "total_bytes": total}


@app.get("/api/mnn/status")
def mnn_status() -> dict[str, Any]:
    """MNN 运行时状态（引擎可用性 / 当前加载模型 / 下载任务）。"""
    st = mnn_runtime.status()
    st["download"] = _mnn_dl_state()
    return st


@app.get("/api/engine/route")
def engine_route(
    request: Request,
    engine: str = "",
    model_id: str = "",
    category: str = "",
) -> dict[str, Any]:
    """解析"这个模型该用哪个引擎、走哪个端点"。

    单一真相源：前端不再自己判断，避免各处规则不一致。
    ``default_engine_id`` 也是在这里第一次被真正消费。

    - ``engine``：逗号分隔的候选（模型的 engine 字段）
    - ``model_id``：仅用于诊断回显
    """
    from .engine_router import EngineResolveError, resolve_engine

    settings = _get_settings(request)
    candidates = [c.strip() for c in (engine or "").split(",") if c.strip()]
    try:
        res = resolve_engine(
            candidates,
            explicit=None,  # 显式选择走下面的 engine_explicit
            default_engine_id=getattr(settings, "default_engine_id", None),
            category=category or None,
        )
    except EngineResolveError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    res["model_id"] = model_id
    return res


@app.post("/api/engine/route")
def engine_route_resolve(req: dict[str, Any], request: Request) -> dict[str, Any]:
    """同上，但允许显式指定引擎（POST 体：candidates / explicit）。"""
    from .engine_router import EngineResolveError, resolve_engine

    settings = _get_settings(request)
    try:
        res = resolve_engine(
            req.get("candidates"),
            explicit=req.get("explicit") or None,
            default_engine_id=getattr(settings, "default_engine_id", None),
            # The POST form must carry the same category as the GET form;
            # otherwise Diffusers video/audio is routed to the image endpoint.
            category=str(req.get("category") or "").strip() or None,
        )
    except EngineResolveError as e:
        raise HTTPException(
            status_code=409, detail={"error": "engine_not_available", "message": str(e)}
        ) from e
    return res


@app.post("/api/mnn/load")
async def mnn_load(req: MnnLoadReq, request: Request) -> dict[str, Any]:
    # v4.11.1 — 调用方声明了引擎但不是 mnn → 明确拒绝。
    # 这个端点只能跑 MNN；静默加载会让用户以为自己在用他选的引擎。
    if req.engine and req.engine.strip().lower() not in ("mnn",):
        raise HTTPException(
            status_code=409,
            detail={
                "error": "engine_mismatch",
                "requested": req.engine,
                "endpoint": "/api/mnn/load",
                "message": f"/api/mnn/load 只能加载 mnn 引擎，收到 {req.engine!r}",
            },
        )
    d = Path(req.model_dir).expanduser()
    if not d.is_dir():
        raise HTTPException(status_code=404, detail=f"model dir not found: {req.model_dir}")
    # 防目录穿越：必须在模型目录内或数据根内。
    # 不能用 startswith 比对字符串：`/data/models-evil` 对 `/data/models`
    # 的 startswith 为 True，兄弟目录即可绕过。改为按路径分量判断，
    # 并在 resolve() 之后比较（symlink 也一并挡住）。
    settings = _get_settings(request)
    try:
        d_resolved = d.resolve()
        roots = [
            Path(settings.resolved_model_dir()).resolve(),
            Path(APP_ROOT).resolve(),
        ]
        ok = any(d_resolved.is_relative_to(r) for r in roots)
    except Exception:
        ok = False
    if not ok:
        raise HTTPException(status_code=400, detail="model dir outside allowed roots")
    try:
        res = await asyncio.to_thread(
            mnn_runtime.load_model, d, req.model_name[:100]
        )
        return {"ok": True, "status": res}
    except mnn_runtime.MnnEngineMissing as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"加载失败：{e}") from e


@app.post("/api/mnn/unload")
def mnn_unload() -> dict[str, Any]:
    mnn_runtime.unload_model()
    return {"ok": True, "status": mnn_runtime.status()}


@app.post("/api/mnn/chat")
async def mnn_chat(req: MnnChatReq) -> dict[str, Any]:
    """与已加载的 MNN 模型对话（同步推理，返回完整结果与速度统计）。"""
    if not mnn_runtime.status()["loaded"]:
        raise HTTPException(status_code=409, detail="MNN 模型尚未加载")
    if not (1 <= req.max_new_tokens <= 4096):
        raise HTTPException(status_code=400, detail="max_new_tokens must be 1..4096")
    try:
        if req.images:
            res = await asyncio.to_thread(
                mnn_runtime.chat_multimodal, req.prompt, req.history,
                req.max_new_tokens, req.images,
            )
        else:
            res = await asyncio.to_thread(
                mnn_runtime.chat, req.prompt, req.history, req.max_new_tokens
            )
        return {"ok": True, **res}
    except mnn_runtime.MnnEngineMissing as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"推理失败：{e}") from e


# ---------------------------------------------------------------------------
# MNN 模型下载（多文件目录，单任务槽 + 进度轮询）
# ---------------------------------------------------------------------------

_MNN_DL: dict[str, Any] = {
    "active": False,
    "entry_id": "",
    "name": "",
    "files_total": 0,
    "files_done": 0,
    "bytes_total": 0,
    "bytes_done": 0,
    "current_file": "",
    "status": "idle",  # idle | running | done | failed | cancelled
    "error": "",
    "dest": "",
    "cancel": False,
}

# Guard for _MNN_DL: the download worker runs in a thread pool while the
# /api/mnn/* endpoints run on the event loop / thread pool, so every read or
# write of _MNN_DL must hold this lock (H2 race: single-flight TOCTOU and
# status overwrite).
_MNN_DL_LOCK = threading.Lock()


def _mnn_dl_state() -> dict[str, Any]:
    with _MNN_DL_LOCK:
        return {k: v for k, v in _MNN_DL.items() if k != "cancel"}


class MnnDownloadReq(BaseModel):
    entry_id: str = ""
    repo: str = ""


def _mnn_download_worker(entry: dict[str, Any], dest: Path) -> None:
    """Blocking worker: enumerate files then download each into dest/."""

    with _MNN_DL_LOCK:
        _MNN_DL.update({
            "active": True, "status": "running", "error": "",
            "entry_id": entry["id"], "name": entry.get("name", ""),
            "files_done": 0, "bytes_done": 0, "current_file": "",
        })
    try:
        files = mnn_market.list_mnn_files(entry["repo"])
        if not files:
            raise RuntimeError("仓库文件列表为空")
        with _MNN_DL_LOCK:
            _MNN_DL["files_total"] = len(files)
            _MNN_DL["bytes_total"] = sum(f.get("size", 0) for f in files)
        for f in files:
            with _MNN_DL_LOCK:
                if _MNN_DL["cancel"]:
                    _MNN_DL["status"] = "cancelled"
                    _MNN_DL["current_file"] = ""
                    return
            _mnn_download_one_file(f, dest)
            # A cancel can land during the final chunk of the final file. Check
            # again before counting it as completed, otherwise the loop exits
            # and overwrites "cancelled" with "done" (UI then claims success
            # while only a .part file exists).
            with _MNN_DL_LOCK:
                if _MNN_DL["cancel"]:
                    _MNN_DL["status"] = "cancelled"
                    _MNN_DL["current_file"] = ""
                    return
                _MNN_DL["files_done"] += 1
        with _MNN_DL_LOCK:
            if _MNN_DL["cancel"]:
                _MNN_DL["status"] = "cancelled"
                _MNN_DL["current_file"] = ""
            else:
                _MNN_DL["status"] = "done"
                _MNN_DL["current_file"] = ""
    except Exception as e:  # noqa: BLE001
        with _MNN_DL_LOCK:
            _MNN_DL["status"] = "failed"
            _MNN_DL["error"] = str(e)
    finally:
        with _MNN_DL_LOCK:
            _MNN_DL["active"] = False


def _mnn_download_one_file(f: dict[str, Any], dest: Path) -> None:
    """Download one file with per-mirror retry + .part resume.

    Mirrors derived from the file's own url (host-swap onto every known
    MNN mirror); each mirror gets 2 attempts with backoff. Raises after
    all candidates fail.
    """
    import time as _time

    import httpx

    path = f["path"]
    with _MNN_DL_LOCK:
        _MNN_DL["current_file"] = path
    # ModelScope's file list is remote input: never join it onto the download
    # root without the shared traversal/Windows-reserved-name checks.
    try:
        target = safe_join(dest, path)
    except UnsafePathError as exc:
        raise ValueError(f"unsafe MNN download path: {path!r}") from exc
    target.parent.mkdir(parents=True, exist_ok=True)
    want_size = int(f.get("size", 0))
    if target.exists() and want_size and target.stat().st_size == want_size:
        with _MNN_DL_LOCK:
            _MNN_DL["bytes_done"] += want_size
        return

    tmp = target.with_suffix(target.suffix + ".part")
    # Candidates: primary (ModelScope resolve) first, HF mirror fallback.
    urls: list[str] = []
    for u in (f.get("url"), f.get("hf_url")):
        if u and u not in urls:
            urls.append(str(u))

    last_err: Exception | None = None
    for u in urls:
        for attempt in range(2):
            with _MNN_DL_LOCK:
                if _MNN_DL["cancel"]:
                    _MNN_DL["status"] = "cancelled"
                    return
            try:
                resume = tmp.stat().st_size if tmp.exists() else 0
                headers = {"User-Agent": USER_AGENT}
                if resume:
                    headers["Range"] = f"bytes={resume}-"
                with (
                    httpx.Client(
                        timeout=httpx.Timeout(120.0, connect=15.0, read=120.0, write=60.0, pool=15.0),
                        follow_redirects=True,
                    ) as client,
                    client.stream("GET", u, headers=headers) as resp,
                ):
                    if resp.status_code in (301, 302, 303, 307, 308):
                        resp.raise_for_status()
                    if resume and resp.status_code == 200:
                        # server ignored Range → restart
                        resume = 0
                    resp.raise_for_status()
                    mode = "ab" if resume else "wb"
                    with open(tmp, mode) as fh:
                        for chunk in resp.iter_bytes(65536):
                            with _MNN_DL_LOCK:
                                if _MNN_DL["cancel"]:
                                    _MNN_DL["status"] = "cancelled"
                                    return
                            fh.write(chunk)
                            with _MNN_DL_LOCK:
                                _MNN_DL["bytes_done"] += len(chunk)
                if not want_size or tmp.stat().st_size >= want_size:
                    tmp.replace(target)
                    return
                # size mismatch → treat as retryable
                last_err = RuntimeError(f"大小不符：{tmp.stat().st_size} < {want_size}")
            except Exception as e:  # noqa: BLE001
                last_err = e
                _time.sleep(0.8 * (attempt + 1))
    raise RuntimeError(f"文件 {path} 下载失败（所有镜像重试均失败）：{last_err}")


@app.post("/api/mnn/download")
async def mnn_download(req: MnnDownloadReq, request: Request) -> dict[str, Any]:
    """开始下载一个 MNN 市场模型到 models/mnn/<entry_id>/。

    支持两种来源：
    - entry_id：mnn_market 市场条目（保持原有行为）
    - repo：直接从 catalog 里 engine 含 mnn 的模型仓库直下，
      按 repo 枚举文件，entry_id 取仓库短名（taobao-mnn/xxx -> xxx）
    """
    if req.entry_id and req.repo:
        raise HTTPException(status_code=400, detail="entry_id 与 repo 只能提供一项")

    if req.entry_id:
        if not _MODEL_ID_RE.fullmatch(req.entry_id or ""):
            raise HTTPException(status_code=400, detail=f"invalid entry id: {req.entry_id!r}")
        entry = mnn_market.get_entry(req.entry_id)
        if entry is None:
            raise HTTPException(status_code=404, detail=f"unknown mnn model: {req.entry_id}")
        entry_id = req.entry_id
    elif req.repo:
        repo = req.repo.strip()
        if not _REPO_RE.fullmatch(repo):
            raise HTTPException(status_code=400, detail=f"invalid repo: {req.repo!r}（须为 owner/name 格式）")
        entry = {
            "id": repo.split("/")[-1] or repo,
            "repo": repo,
            "name": repo,
        }
        entry_id = entry["id"]
    else:
        raise HTTPException(status_code=400, detail="entry_id 与 repo 至少提供一项")

    settings = _get_settings(request)
    dest = Path(settings.resolved_model_dir()) / "mnn" / entry_id
    # A cancelled/failed attempt leaves config.json plus one or more .part
    # files behind. Treating that as "already downloaded" made retry impossible
    # (409), even though the model was never usable. Only a clean tree without
    # partial files counts as complete.
    if (dest / "config.json").exists() and not any(dest.rglob("*.part")):
        raise HTTPException(status_code=409, detail=f"该模型已下载：{dest}")
    dest.mkdir(parents=True, exist_ok=True)
    # Atomic single-flight reservation: check-and-reserve under the lock so two
    # concurrent POSTs cannot both see active==False and start (TOCTOU H2).
    with _MNN_DL_LOCK:
        if _MNN_DL["active"]:
            raise HTTPException(status_code=409, detail="已有 MNN 模型下载任务进行中")
        _MNN_DL["active"] = True
        _MNN_DL["cancel"] = False
        _MNN_DL["dest"] = str(dest)
    try:
        asyncio.get_running_loop().run_in_executor(None, _mnn_download_worker, entry, dest)
    except Exception:
        # Reservation made but the worker never launched — release the slot.
        with _MNN_DL_LOCK:
            _MNN_DL["active"] = False
        raise
    return {"ok": True, "entry_id": entry_id, "repo": req.repo, "dest": str(dest)}


@app.post("/api/mnn/download/cancel")
def mnn_download_cancel() -> dict[str, Any]:
    with _MNN_DL_LOCK:
        if not _MNN_DL["active"]:
            raise HTTPException(status_code=404, detail="no active mnn download")
        _MNN_DL["cancel"] = True
    return {"ok": True}


@app.get("/api/mnn/download")
def mnn_download_status() -> dict[str, Any]:
    return _mnn_dl_state()


@app.get("/api/mnn/local")
def mnn_local(request: Request) -> dict[str, Any]:
    """列出已下载的 MNN 模型目录（含是否可加载）。

    v2.8.0 DIY: 用户通过「本地导入」进来的 MNN 目录模型（config.json +
    *.mnn，登记在 _local.json 注册表中）也会出现在这里，与 mnn/ 子目录下
    官方预转换模型合并展示；按绝对路径去重，导入模型带 "diy": true 标记。
    """
    settings = _get_settings(request)
    root = Path(settings.resolved_model_dir()) / "mnn"
    out: list[dict[str, Any]] = []
    seen: set[str] = set()

    def _add(d: Path, *, diy: bool) -> None:
        real = str(d.resolve())
        if real in seen:
            return
        seen.add(real)
        loadable, error = True, ""
        try:
            # 目录里可能残留 HuggingFace 权重、草稿头或下载中断文件。列表层
            # 只做一次与真正 load 相同的结构校验，避免用户点了「加载」才报错。
            from .mnn_runtime import validate_model_dir
            validate_model_dir(d)
        except Exception as e:  # noqa: BLE001 — 坏目录也要展示，供用户删除/重下
            loadable, error = False, str(e)
        out.append({
            "id": d.name,
            "dir": str(d),
            "size_gb": round(
                sum(f.stat().st_size for f in d.rglob("*") if f.is_file()) / 1e9, 2
            ),
            "loadable": loadable,
            **({"load_error": error} if error else {}),
            **({"diy": True} if diy else {}),
        })

    if root.is_dir():
        for d in sorted(root.iterdir()):
            if d.is_dir() and (d / "config.json").is_file():
                _add(d, diy=False)

    # DIY-imported MNN models — the registry lives in MODELS_DIR, the same
    # directory /api/models/import writes to (settings.model_dir overrides
    # only the *download* root, not the import registry).
    for e in annotate_registry_engines(load_local_registry(MODELS_DIR)):
        if "mnn" in (e.get("compatible_engines") or []):
            try:
                _add(Path(e["path"]), diy=True)
            except (OSError, KeyError):
                continue
    return {"models": out, "count": len(out)}


# ---------------------------------------------------------------------------
# 模型格式转换（Model Converter）
# ---------------------------------------------------------------------------

class ConvertStartReq(BaseModel):
    kind: str = Field(..., description="转换类型: hf-to-mnn-llm / hf-to-gguf / hf-to-onnx / hf-to-mlx / onnx-to-mnn / torch-to-mnn")
    src: str = Field(..., max_length=4096, description="源模型目录（HF）或文件（onnx/pt）绝对路径")
    dst: str = Field(..., max_length=4096, description="输出目录（hf-to-mnn-llm/hf-to-gguf/hf-to-onnx/hf-to-mlx）或 .mnn 文件（onnx/torch）绝对路径")
    arch: str = Field(default="", max_length=64, description="hf-to-mnn-llm 的模型架构（qwen/qwen3/llama3/...），留空自动识别")
    quant_bit: int = Field(default=4, ge=1, le=8, description="权重量化位数")
    lm_quant_bit: int | None = Field(default=None, ge=1, le=16, description="LM 头量化位数，留空默认跟随 quant_bit")
    quant_block: int = Field(default=0, ge=0, le=128, description="量化块大小，0=通道级")
    visual_quant_bit: int | None = Field(default=None, ge=1, le=16, description="多模态视觉编码器量化位数")
    biz_code: str = Field(default="kevrai", max_length=128)
    outtype: str = Field(default="f16", max_length=16, description="hf-to-gguf 输出精度：f16/f32/bf16")
    task: str = Field(default="", max_length=64, description="hf-to-onnx 导出任务类型，留空自动推断")
    quantize: bool = Field(default=True, description="hf-to-mlx 是否量化（默认 4bit）")
    weight_quant_bits: int | None = Field(default=None, ge=1, le=8, description="onnx-to-mnn 权重量化位数（如 4/8）")
    weight_quant_block: int | None = Field(default=None, ge=0, le=128, description="onnx-to-mnn 权重量化块大小")


@app.get("/api/convert/capabilities")
def convert_capabilities() -> dict[str, Any]:
    """各引擎支持的模型格式与可用的转换路径。"""
    return {
        "converters": [
            {
                "kind": KIND_HF_TO_MNN,
                "from": ["huggingface safetensors / pytorch 原始权重目录"],
                "to": "MNN-LLM 模型目录（config.json + 权重）",
                "target_engine": "mnn",
                "tool": "llmexport（官方独立 pip 包，或 alibaba/MNN transformers/llm/export/llmexport.py）",
                "options": ["arch", "quant_bit", "lm_quant_bit", "quant_block", "visual_quant_bit"],
                "doc": "https://github.com/alibaba/MNN/blob/master/transformers/README.md",
            },
            {
                "kind": KIND_HF_TO_GGUF,
                "from": ["huggingface safetensors / pytorch 原始权重目录"],
                "to": "*.gguf（llama.cpp 可直接加载；Ollama 基于同一内核，是它的服务封装）",
                "target_engine": "llama.cpp",
                "tool": "llama.cpp convert_hf_to_gguf.py",
                "options": ["outtype"],
                "doc": "https://github.com/ggml-org/llama.cpp/blob/master/convert_hf_to_gguf.py",
            },
            {
                "kind": KIND_HF_TO_ONNX,
                "from": ["huggingface safetensors / pytorch 原始权重目录"],
                "to": "ONNX 模型目录（onnxruntime 可直接加载）",
                "target_engine": "onnxruntime",
                "tool": "optimum-cli export onnx",
                "options": ["task"],
                "doc": "https://huggingface.co/docs/optimum/onnx/usage_guides/export_a_model",
            },
            {
                "kind": KIND_HF_TO_MLX,
                "from": ["huggingface safetensors / pytorch 原始权重目录"],
                "to": "MLX 模型目录（Apple Silicon）",
                "target_engine": "mlx",
                "tool": "python -m mlx_lm.convert",
                "options": ["quantize"],
                "doc": "https://huggingface.co/docs/hub/mlx",
            },
            {
                "kind": KIND_ONNX_TO_MNN,
                "from": ["onnx (*.onnx)"],
                "to": "*.mnn",
                "target_engine": "mnn",
                "tool": "MNNConvert（pymnn 或 MNN 源码编译）",
                "options": ["biz_code", "weight_quant_bits", "weight_quant_block"],
                "doc": "https://github.com/alibaba/MNN/blob/master/tools/converter/README.md",
            },
            {
                "kind": KIND_TORCH_TO_MNN,
                "from": ["torchscript (*.pt / *.torchscript)"],
                "to": "*.mnn",
                "target_engine": "mnn",
                "tool": "MNNConvert（pymnn 或 MNN 源码编译）",
                "options": ["biz_code"],
                "doc": "https://github.com/alibaba/MNN/blob/master/tools/converter/README.md",
            },
        ],
        "note": "MNN-LLM 目录可直接被 /api/mnn/load 加载；*.gguf 供 llama.cpp（Ollama 亦基于该内核）；*.onnx 供 onnxruntime；*.mnn 供 MNN C++/Python 推理使用。",
    }


@app.post("/api/convert/start")
async def convert_start(req: ConvertStartReq, request: Request) -> dict[str, Any]:
    """发起模型格式转换任务（单飞）。"""
    src = Path(req.src).expanduser()
    if not src.exists():
        raise HTTPException(status_code=400, detail=f"源路径不存在：{src}")

    # 输出路径落盘前防护：禁止越出数据根目录
    settings = _get_settings(request)
    data_root = settings.resolved_model_dir().resolve()
    dst = Path(req.dst).expanduser()
    try:
        dst_resolved = dst.resolve()
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"输出路径非法：{req.dst}") from None
    # 同上：startswith 会被兄弟目录绕过（models-evil vs models），
    # 改用路径分量判断。
    if not dst_resolved.is_relative_to(data_root):
        raise HTTPException(
            status_code=400,
            detail=f"输出路径必须位于模型目录内：{data_root}",
        )

    options: dict[str, Any] = {
        "arch": req.arch.strip(),
        "quant_bit": req.quant_bit,
        "quant_block": req.quant_block,
        "biz_code": req.biz_code,
        "outtype": req.outtype,
        "task": req.task.strip(),
        "quantize": req.quantize,
    }
    if req.lm_quant_bit is not None:
        options["lm_quant_bit"] = req.lm_quant_bit
    if req.visual_quant_bit is not None:
        options["visual_quant_bit"] = req.visual_quant_bit
    if req.weight_quant_bits is not None:
        options["weight_quant_bits"] = req.weight_quant_bits
    if req.weight_quant_block is not None:
        options["weight_quant_block"] = req.weight_quant_block

    try:
        task = converter_service.start_convert(
            req.kind, str(src), str(dst), options=options,
            loop=asyncio.get_running_loop(),
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    return {"ok": True, "task_id": task.id}


@app.get("/api/convert/tasks")
def convert_tasks() -> dict[str, Any]:
    tasks = converter_service.list_tasks()
    return {"tasks": tasks, "count": len(tasks), "active": converter_service.active_task()}


@app.get("/api/convert/{task_id}")
def convert_task(task_id: str) -> dict[str, Any]:
    task = converter_service.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=f"unknown convert task: {task_id}")
    return task


@app.post("/api/convert/{task_id}/cancel")
def convert_cancel(task_id: str) -> dict[str, Any]:
    if not converter_service.cancel_task(task_id):
        raise HTTPException(status_code=404, detail=f"unknown convert task: {task_id}")
    return {"ok": True}


# ---------------------------------------------------------------------------
# AI 短剧生成 Agent（Drama Agent）
# ---------------------------------------------------------------------------

class DramaScriptReq(BaseModel):
    topic: str = Field(default="", max_length=1000)
    angle: str = Field(default="", max_length=500)
    answers: Any = None
    mode: str = Field(default="micro_film", max_length=40)
    style_anchor: str = Field(default="", max_length=200)


class DramaRenderPlanReq(BaseModel):
    model_config = {"protected_namespaces": ()}
    model_choices: dict[str, str] = Field(default_factory=dict)


@app.get("/api/drama/options")
def drama_options(request: Request) -> dict[str, Any]:
    """短剧 Agent 各环节可选模型（对话 AI + 图片/3D/音频/TTS/视频/LLM）。"""
    try:
        return drama_agent.drama_options(
            CATALOG,
            mnn_market,
            mnn_runtime.status(),
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取短剧选项失败：{e}") from e


@app.get("/api/drama/storycraft")
def drama_storycraft() -> dict[str, Any]:
    """剧作方法论库：两种基调结构、节拍、导演/动画风格锚点、题材库、四段产物。"""
    try:
        return {"ok": True, **drama_agent.storycraft_reference()}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取剧作方法论失败：{e}") from e


@app.post("/api/drama/brainstorm")
async def drama_brainstorm(req: DramaScriptReq) -> dict[str, Any]:
    """创意头脑风暴：返回引导方向 + 开放式问题（updream 式）。"""
    try:
        res = await asyncio.to_thread(drama_agent.brainstorm, req.topic, req.mode)
        return {"ok": True, **res}
    except drama_agent.LlmNotReady as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except drama_agent.DramaAgentError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"头脑风暴失败：{e}") from e


@app.post("/api/drama/script")
async def drama_script(req: DramaScriptReq) -> dict[str, Any]:
    """基于创意 + 头脑风暴结论生成结构化剧本。"""
    try:
        script = await asyncio.to_thread(
            drama_agent.generate_script,
            req.topic, req.angle, req.answers, req.mode, req.style_anchor,
        )
        return {"ok": True, "script": script}
    except drama_agent.LlmNotReady as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except drama_agent.DramaAgentError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"剧本生成失败：{e}") from e


@app.post("/api/drama/storyboard")
def drama_storyboard(body: dict[str, Any]) -> dict[str, Any]:
    """剧本 → 分镜表（补齐 3D/TTS/音乐渲染字段）。"""
    script = (body or {}).get("script")
    if not isinstance(script, dict):
        raise HTTPException(status_code=400, detail="缺少 script 对象")
    try:
        sb = drama_agent.build_storyboard(script)
        return {"ok": True, **sb}
    except drama_agent.DramaAgentError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"分镜生成失败：{e}") from e


@app.post("/api/drama/render-plan")
def drama_render_plan(body: dict[str, Any]) -> dict[str, Any]:
    """按用户选择的模型为分镜生成逐镜头渲染指令卡。"""
    sb = (body or {}).get("storyboard")
    choices = (body or {}).get("model_choices") or {}
    if not isinstance(sb, dict):
        raise HTTPException(status_code=400, detail="缺少 storyboard 对象")
    if not isinstance(choices, dict):
        raise HTTPException(status_code=400, detail="model_choices 必须是对象")
    try:
        plan = drama_agent.render_plan(sb, choices, CATALOG)
        return {"ok": True, **plan}
    except drama_agent.DramaAgentError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"渲染计划失败：{e}") from e


# ---------------------------------------------------------------------------
# OpenAI 兼容端点（/v1/*）—— 让 OpenClaw 等外部 Agent 直接用 Kevrai 本地模型
# 协议子集：GET /v1/models、POST /v1/chat/completions（文本对话，转发 mnn_runtime）
# ---------------------------------------------------------------------------

class V1ChatReq(BaseModel):
    model: str = ""
    messages: list[dict[str, Any]] = Field(default_factory=list, min_length=1)
    max_tokens: int | None = Field(default=None, ge=1, le=4096)
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    stream: bool = False

@app.get("/v1/models")
def v1_models() -> dict[str, Any]:
    """OpenAI 兼容模型列表：当前已加载的 MNN 模型 + catalog 中带 mnn 引擎的对话模型。"""
    st = mnn_runtime.status()
    out: list[dict[str, Any]] = []
    if st.get("loaded"):
        out.append({
            "id": st.get("model_name") or "mnn-loaded",
            "object": "model",
            "owned_by": "kevrai-mnn",
            "loaded": True,
        })
    seen = {o["id"] for o in out}
    for m in CATALOG.models:
        if m.category != "llm":
            continue
        if "mnn" not in (m.engine or []):
            continue
        if m.id in seen:
            continue
        out.append({
            "id": m.id,
            "object": "model",
            "owned_by": "kevrai",
            "loaded": False,
            "modality": m.modality,
        })
    return {"object": "list", "data": out}


@app.post("/v1/chat/completions")
async def v1_chat_completions(req: V1ChatReq):
    """OpenAI 兼容对话：转发到当前已加载的 MNN 模型。

    支持：
      * 纯文本 messages（str content）
      * OpenAI 多段 content（list parts：type=text / image_url / audio），
        图片支持 http(s) URL、data:base64、本地绝对路径 / file://；
        音频支持本地绝对路径 / file://
      * stream=True → SSE 流式返回（chat.completion.chunk）
    """
    if not req.messages:
        raise HTTPException(status_code=400, detail="messages 不能为空")

    history: list[dict[str, str]] = []
    prompt = ""
    images: list[str] = []
    audios: list[str] = []
    # N5：本请求由 _media_to_local 临时落盘的文件（data:/http(s) 下载产物）。
    # 请求结束（成功/失败/取消）后必须统一 unlink；用户自己的本地路径不在此列。
    created_temp: list[str] = []
    # N8: the loop below calls _media_to_local, which raises HTTPException(400)
    # on a bad data:/http URL. If that happens on the *2nd* message, the temp
    # files written on the *1st* message must still be unlinked — the only
    # existing cleanup finally wraps _v1_once, so a loop-time raise used to leak
    # every earlier temp file. Catch any loop-time failure, clean, re-raise.
    try:
        for msg in req.messages:
            role = str(msg.get("role", "user"))
            content = msg.get("content")
            if isinstance(content, list):
                # OpenAI 多段 content：提取文本 + 图片 + 音频
                text_parts: list[str] = []
                for part in content:
                    if not isinstance(part, dict):
                        continue
                    ptype = str(part.get("type", ""))
                    if ptype == "text":
                        text_parts.append(str(part.get("text", "") or ""))
                    elif ptype == "image_url":
                        url = part.get("image_url")
                        if isinstance(url, dict):
                            url = url.get("url", "")
                        img = await _media_to_local(str(url or ""), "image", created_temp)
                        if img:
                            images.append(img)
                    elif ptype == "audio":
                        src = part.get("audio") or part.get("input_audio") or {}
                        url = src.get("url") or src.get("data") if isinstance(src, dict) else src
                        aud_path = await _media_to_local(str(url or ""), "audio", created_temp)
                        if aud_path:
                            audios.append(aud_path)
                content = "\n".join(text_parts) if text_parts else ""
            content = str(content or "").strip()
            if not content:
                continue
            history.append({"role": role if role in ("user", "assistant") else "user", "content": content})
    except BaseException:
        for p in created_temp:
            with contextlib.suppress(OSError):
                os.unlink(p)
        raise

    if not history and not images and not audios:
        # 提前失败也清理已落盘的临时媒体。
        for p in created_temp:
            with contextlib.suppress(OSError):
                os.unlink(p)
        raise HTTPException(status_code=400, detail="messages 中没有可用内容")
    prompt = history[-1]["content"] if history else ""
    hist = history[:-1]

    model_id = req.model or (mnn_runtime.status().get("model_name") or "kevrai-mnn")

    if req.stream:
        return _v1_stream(prompt, hist, images, audios, req, model_id, created_temp)
    try:
        return await _v1_once(prompt, hist, images, audios, req, model_id)
    finally:
        for p in created_temp:
            with contextlib.suppress(OSError):
                os.unlink(p)


async def _media_to_local(url: str, kind: str,
                          created: list[str] | None = None) -> str:
    """把多段 content 里的媒体引用落成本地文件路径（http(s)/data:base64/file:///绝对路径）。

    注意：本函数是 async —— 它由 ``v1_chat_completions`` 这条纯 async 链路调用，
    此前用同步 ``httpx.Client`` 会在网络慢时**冻结整个 sidecar 最长 60 秒**
    （下载进度、WebSocket、Agent 全部停摆）。改为 AsyncClient。

    临时文件生命周期（N5 泄漏修复）：data:/http(s) 分支会 ``mkstemp`` 出一个新文件，
    其路径会被追加到 ``created`` 由调用方在请求结束（成功/失败/取消）时统一 unlink；
    本地绝对路径 / file:// 原样返回，**绝不**删除用户自己的文件。若本函数在 mkstemp
    之后、return 之前异常，这里就地 unlink 刚建的临时文件，避免半写文件泄漏。
    """
    url = (url or "").strip()
    if not url:
        return ""
    import base64
    import tempfile
    if url.startswith("data:"):
        path = ""
        try:
            meta, _, b64 = url.partition(",")
            raw = base64.b64decode(b64)
            ext = ".png" if kind == "image" else ".wav"
            mime = meta.split(";")[0].split("/")[-1] if "/" in meta else ""
            if mime in ("jpeg", "jpg"):
                ext = ".jpg"
            elif mime == "webp":
                ext = ".webp"
            elif mime == "mp3":
                ext = ".mp3"
            elif mime == "ogg":
                ext = ".ogg"
            fd, path = tempfile.mkstemp(prefix=f"kevrai-{kind}-", suffix=ext)
            with os.fdopen(fd, "wb") as f:
                f.write(raw)
            if created is not None:
                created.append(path)
            return path
        except Exception as e:  # noqa: BLE001
            if path:
                with contextlib.suppress(OSError):
                    os.unlink(path)
            raise HTTPException(status_code=400, detail=f"data URL 解码失败: {e}") from e
    if url.startswith("file://"):
        url = url[len("file://"):]
    if url.startswith(("http://", "https://")):
        path = ""
        try:
            import httpx
            async with httpx.AsyncClient(timeout=60.0, follow_redirects=True) as client:
                r = await client.get(url)
                r.raise_for_status()
            ext = ".png" if kind == "image" else ".wav"
            ctype = r.headers.get("content-type", "")
            if "jpeg" in ctype:
                ext = ".jpg"
            elif "webp" in ctype:
                ext = ".webp"
            elif "audio" in ctype or "mp3" in ctype:
                ext = ".mp3"
            fd, path = tempfile.mkstemp(prefix=f"kevrai-{kind}-", suffix=ext)
            with os.fdopen(fd, "wb") as f:
                f.write(r.content)
            if created is not None:
                created.append(path)
            return path
        except Exception as e:  # noqa: BLE001
            if path:
                with contextlib.suppress(OSError):
                    os.unlink(path)
            raise HTTPException(status_code=400, detail=f"媒体下载失败: {e}") from e
    # 本地绝对路径 —— 用户自己的文件，原样返回，不纳入 created 清理清单。
    if os.path.exists(url):
        return url
    raise HTTPException(status_code=400, detail=f"{kind} 文件不存在: {url}")


async def _v1_once(prompt: str, hist: list[dict[str, str]], images: list[str],
                   audios: list[str], req: V1ChatReq, model_id: str) -> dict[str, Any]:
    try:
        if images or audios:
            res = await asyncio.to_thread(
                mnn_runtime.chat_multimodal, prompt, hist, req.max_tokens or 512, images, audios
            )
        else:
            res = await asyncio.to_thread(
                mnn_runtime.chat, prompt, hist, req.max_tokens or 512
            )
    except mnn_runtime.MnnEngineMissing as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"推理失败：{e}") from e

    text = res.get("text", "")
    return {
        "id": f"chatcmpl-{uuid.uuid4().hex[:12]}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model_id,
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": text},
            "finish_reason": "stop",
        }],
        "usage": {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        },
        "kevrai": {
            "elapsed_s": res.get("elapsed_s"),
            "speed_cps": res.get("speed_cps"),
            "multimodal": bool(res.get("multimodal")),
        },
    }


def _v1_stream(prompt: str, hist: list[dict[str, str]], images: list[str],
               audios: list[str], req: V1ChatReq, model_id: str,
               created_temp: list[str] | None = None) -> StreamingResponse:
    """SSE 流式响应：逐段输出 chat.completion.chunk。"""
    def gen():
        try:
            it = mnn_runtime.chat_stream(prompt, hist, req.max_tokens or 512, images, audios)
            for delta, _finished in it:
                if not delta:
                    continue
                chunk = {
                    "id": f"chatcmpl-{uuid.uuid4().hex[:12]}",
                    "object": "chat.completion.chunk",
                    "created": int(time.time()),
                    "model": model_id,
                    "choices": [{
                        "index": 0,
                        "delta": {"content": delta},
                        "finish_reason": None,
                    }],
                }
                yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"
            final = {
                "id": f"chatcmpl-{uuid.uuid4().hex[:12]}",
                "object": "chat.completion.chunk",
                "created": int(time.time()),
                "model": model_id,
                "choices": [{
                    "index": 0,
                    "delta": {},
                    "finish_reason": "stop",
                }],
            }
            yield f"data: {json.dumps(final, ensure_ascii=False)}\n\n"
            # Only a *successful* stream is closed with [DONE]. Emitting it from
            # `finally` made a failed request look like a completed one to any
            # client that treats [DONE] / clean close as success.
            yield "data: [DONE]\n\n"
        except mnn_runtime.MnnEngineMissing as e:
            log.exception("SSE chat stream failed: engine missing")
            yield "event: error\n" + f"data: {json.dumps({'error': {'message': str(e), 'type': 'engine_missing'}})}\n\n"
            return
        except RuntimeError as e:
            log.exception("SSE chat stream failed: runtime error")
            yield "event: error\n" + f"data: {json.dumps({'error': {'message': str(e), 'type': 'runtime_error'}})}\n\n"
            return
        except ValueError as e:
            log.exception("SSE chat stream failed: invalid request")
            yield "event: error\n" + f"data: {json.dumps({'error': {'message': str(e), 'type': 'invalid_request'}})}\n\n"
            return
        except Exception as e:  # noqa: BLE001
            log.exception("SSE chat stream failed: internal error")
            yield "event: error\n" + f"data: {json.dumps({'error': {'message': f'推理失败：{e}', 'type': 'internal_error'}})}\n\n"
            return
        finally:
            # N5：流式生成器在客户端断开 / 异常 / 正常结束时都会走到这里，
            # 统一清理本请求临时落盘的媒体文件。
            if created_temp:
                for p in created_temp:
                    with contextlib.suppress(OSError):
                        os.unlink(p)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ===========================================================================
# v2.4.0 — Super Search (weighted fuzzy search + facets + history)
# ===========================================================================

_SORT_WHITELIST = {"relevance", "name_asc", "size_desc", "size_asc", "trending"}


# ---------------------------------------------------------------------------
# Search corpus cache
#
# ``CATALOG.models`` is a list of pydantic ModelEntry; ``.model_dump()`` is
# called per-request below. We memoize the dumped list *and* the tokenized
# Corpus keyed on ``CATALOG.version`` so that repeated searches (including
# per-keystroke typeahead) reuse the same Corpus instead of rebuilding it
# for all 121 models on every request. A version bump invalidates both.
# ---------------------------------------------------------------------------

_DUMPED_MODELS_CACHE: dict[str, list[dict[str, Any]]] = {}


def _get_dumped_models() -> list[dict[str, Any]]:
    v = CATALOG.version
    cached = _DUMPED_MODELS_CACHE.get(v)
    if cached is not None:
        return cached
    dumped = [m.model_dump() for m in CATALOG.models]
    _DUMPED_MODELS_CACHE[v] = dumped
    # bound the cache (we expect at most a handful of catalog versions)
    if len(_DUMPED_MODELS_CACHE) > 4:
        _DUMPED_MODELS_CACHE.pop(next(iter(_DUMPED_MODELS_CACHE)))
    return dumped


@app.get("/api/search")
def api_search(
    q: str = "",
    category: str | None = None,
    engine: str | None = None,
    license: str | None = None,
    size_bucket: str | None = None,
    trending: int = 0,
    sort: str = "relevance",
    page: int = 1,
    page_size: int = 50,
) -> dict[str, Any]:
    """Weighted, typo-tolerant search over the whole catalog with facets."""
    sq = SearchQuery(
        q=(q or "")[:200],
        category=(category or "")[:64],
        engine=(engine or "")[:64],
        license=(license or "")[:128],
        size_bucket=(size_bucket or "")[:32],
        trending_only=bool(trending),
        sort=sort if sort in _SORT_WHITELIST else "relevance",
        page=max(1, int(page or 1)),
        page_size=max(1, min(int(page_size or 50), 200)),
    )
    models = _get_dumped_models()
    result = run_search(models, sq, cache_key=CATALOG.version)
    if q and q.strip():
        search_push_recent(q.strip())
    return result


@app.get("/api/search/recent")
def api_search_recent() -> dict[str, Any]:
    return {"recent": search_mod.recent_searches()}


@app.delete("/api/search/recent")
def api_search_clear_recent() -> dict[str, Any]:
    search_mod.clear_recent()
    return {"ok": True}


# ===========================================================================
# v2.4.0 — LTX-2.5 video generation runtime
# ===========================================================================

def _ltx_manager(request: Request) -> LtxManager:
    mgr = getattr(request.app.state, "ltx", None)
    if mgr is None:
        mgr = LtxManager(APP_ROOT / "outputs" / "ltx")
        request.app.state.ltx = mgr
    return mgr


@app.get("/api/ltx/capabilities")
def ltx_capabilities(request: Request) -> dict[str, Any]:
    installed = [
        str(e.get("repo") or "")
        for e in load_local_registry(MODELS_DIR)
        if str(e.get("category") or "") == "video"
        and e.get("repo")
        and Path(str(e.get("path") or "")).exists()
    ]
    cap = ltx_runtime.capabilities(installed)
    cap["outputs_dir"] = str(_ltx_manager(request).output_root)
    return cap


class LtxGenerateReq(BaseModel):
    model_config = {"protected_namespaces": ()}  # model_id 字段合法
    mode: str = "t2v"
    prompt: str = Field(default="", max_length=2000)
    negative_prompt: str = ""  # 默认无负面提示词（用户偏好：不内置）
    model_id: str = "Lightricks/LTX-2.5"
    preset: str = "balanced"
    width: int = 768
    height: int = 432
    num_frames: int = 97
    num_inference_steps: int = 25
    guidance_scale: float = 3.0
    seed: int = -1
    image_path: str = ""
    audio_path: str = ""
    video_path: str = ""
    strength: float = 0.85
    fps: int = 24
    output_format: str = "mp4"
    enable_vae_slicing: bool = True
    enable_vae_tiling: bool = False
    enable_model_cpu_offload: bool = False
    quantization: str = "none"
    use_distilled: bool = False


@app.post("/api/ltx/generate")
def ltx_generate(request: Request, req: LtxGenerateReq) -> dict[str, Any]:
    params = LtxParams(
        mode=req.mode, prompt=req.prompt, negative_prompt=req.negative_prompt,
        model_id=req.model_id[:256], preset=req.preset, width=req.width,
        height=req.height, num_frames=req.num_frames,
        num_inference_steps=req.num_inference_steps, guidance_scale=req.guidance_scale,
        seed=req.seed, image_path=req.image_path, strength=req.strength,
        fps=req.fps, output_format=req.output_format,
        enable_vae_slicing=req.enable_vae_slicing,
        enable_vae_tiling=req.enable_vae_tiling,
        enable_model_cpu_offload=req.enable_model_cpu_offload,
        quantization=req.quantization,
        use_distilled=req.use_distilled,
    )
    mgr = _ltx_manager(request)
    try:
        task = mgr.start(params)
    except LtxParamError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except LtxBusyError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    return {"ok": True, "task": task.snapshot()}


@app.get("/api/ltx/tasks")
def ltx_tasks(request: Request) -> dict[str, Any]:
    mgr = _ltx_manager(request)
    return {"tasks": mgr.list_tasks(), "active": mgr.active()}


@app.get("/api/ltx/tasks/{task_id}")
def ltx_task_status(request: Request, task_id: str) -> dict[str, Any]:
    if not _MODEL_ID_RE.fullmatch(task_id or ""):
        raise HTTPException(status_code=400, detail="invalid task id")
    mgr = _ltx_manager(request)
    task = mgr.get(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    return task.snapshot()


@app.post("/api/ltx/tasks/{task_id}/cancel")
def ltx_task_cancel(request: Request, task_id: str) -> dict[str, Any]:
    if not _MODEL_ID_RE.fullmatch(task_id or ""):
        raise HTTPException(status_code=400, detail="invalid task id")
    mgr = _ltx_manager(request)
    if not mgr.cancel(task_id):
        raise HTTPException(status_code=404, detail="task not found or already finished")
    return {"ok": True, "task_id": task_id}


@app.get("/api/ltx/outputs")
def ltx_outputs(request: Request) -> dict[str, Any]:
    """List generated video files (newest first)."""
    root = _ltx_manager(request).output_root
    items: list[dict[str, Any]] = []
    if root.is_dir():
        for f in sorted(root.glob("*"), key=lambda p: p.stat().st_mtime, reverse=True)[:100]:
            if f.suffix.lower() in (".mp4", ".gif", ".webm", ".png"):
                st = f.stat()
                items.append({
                    "name": f.name,
                    "path": str(f),
                    "size_bytes": st.st_size,
                    "mtime": st.st_mtime,
                })
    return {"outputs": items, "count": len(items), "dir": str(root)}


# ===========================================================================
# v4.11.0 — 3D asset generation runtime (image-to-3D / text-to-3D)
# ===========================================================================

def _three_d_manager(request: Request) -> ThreeDManager:
    mgr = getattr(request.app.state, "three_d", None)
    if mgr is None:
        mgr = ThreeDManager(APP_ROOT / "outputs" / "3d")
        request.app.state.three_d = mgr
    return mgr


@app.get("/api/3d/capabilities")
def three_d_caps(request: Request) -> dict[str, Any]:
    """Report whether 3D generation can run here, and what's missing."""
    cap = three_d_capabilities()
    cap["outputs_dir"] = str(_three_d_manager(request).output_root)
    return cap


class ThreeDGenerateReq(BaseModel):
    model_config = {"protected_namespaces": ()}  # model_id 字段合法
    mode: str = "i23d"
    prompt: str = Field(default="", max_length=2000)
    negative_prompt: str = ""
    model_id: str = "stabilityai/TripoSR"
    preset: str = "fast"
    image_path: str = ""
    video_path: str = ""
    mask_path: str = ""
    num_frames: int = 125
    resolution: int = 256
    num_inference_steps: int = 20
    guidance_scale: float = 5.0
    seed: int = -1
    output_format: str = "glb"
    max_faces: int = 100000
    bake_texture: bool = True
    remove_background: bool = True
    enable_model_cpu_offload: bool = False


@app.post("/api/3d/generate")
def three_d_generate(request: Request, req: ThreeDGenerateReq) -> dict[str, Any]:
    params = ThreeDParams(
        mode=req.mode, prompt=req.prompt, negative_prompt=req.negative_prompt,
        model_id=req.model_id[:256], preset=req.preset, image_path=req.image_path,
        video_path=req.video_path, mask_path=req.mask_path, num_frames=req.num_frames,
        resolution=req.resolution, num_inference_steps=req.num_inference_steps,
        guidance_scale=req.guidance_scale, seed=req.seed,
        output_format=req.output_format, max_faces=req.max_faces,
        bake_texture=req.bake_texture, remove_background=req.remove_background,
        enable_model_cpu_offload=req.enable_model_cpu_offload,
    )
    mgr = _three_d_manager(request)
    try:
        task = mgr.start(params)
    except ThreeDParamError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except ThreeDBusyError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    return {"ok": True, "task": task.snapshot()}


@app.get("/api/3d/tasks")
def three_d_tasks(request: Request) -> dict[str, Any]:
    mgr = _three_d_manager(request)
    return {"tasks": mgr.list_tasks(), "active": mgr.active()}


@app.get("/api/3d/tasks/{task_id}")
def three_d_task_status(request: Request, task_id: str) -> dict[str, Any]:
    if not _MODEL_ID_RE.fullmatch(task_id or ""):
        raise HTTPException(status_code=400, detail="invalid task id")
    mgr = _three_d_manager(request)
    task = mgr.get(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    return task.snapshot()


@app.post("/api/3d/tasks/{task_id}/cancel")
def three_d_task_cancel(request: Request, task_id: str) -> dict[str, Any]:
    if not _MODEL_ID_RE.fullmatch(task_id or ""):
        raise HTTPException(status_code=400, detail="invalid task id")
    mgr = _three_d_manager(request)
    if not mgr.cancel(task_id):
        raise HTTPException(status_code=404, detail="task not found or already finished")
    return {"ok": True, "task_id": task_id}


@app.get("/api/3d/outputs")
def three_d_outputs(request: Request) -> dict[str, Any]:
    """List generated 3D assets (newest first)."""
    root = _three_d_manager(request).output_root
    exts = (".glb", ".gltf", ".obj", ".ply", ".usdz", ".fbx", ".mp4", ".webm", ".zip")
    items: list[dict[str, Any]] = []
    if root.is_dir():
        for f in sorted(root.glob("*"), key=lambda p: p.stat().st_mtime, reverse=True)[:100]:
            if f.suffix.lower() in exts:
                st = f.stat()
                items.append({
                    "name": f.name,
                    "path": str(f),
                    "size_bytes": st.st_size,
                    "mtime": st.st_mtime,
                    "format": f.suffix.lower().lstrip("."),
                })
    return {"outputs": items, "count": len(items), "dir": str(root)}


# ===========================================================================
# Sculta — 纯 Rust 无头 3D/CAD 参数化建模引擎（CPU 即可，真实执行）
# ===========================================================================

class ScultaEvalReq(BaseModel):
    script: str = Field(default="", max_length=20000)
    name: str = Field(default="model", max_length=64)
    unit: str = "m"
    formats: list[str] = Field(default_factory=lambda: ["glb"])
    strict: bool = True
    critique: bool = True
    scene: bool = False
    render: bool = True
    draw: bool = False
    view: str = "quad"
    size: int = 512


class ScultaLintReq(BaseModel):
    script: str = Field(default="", max_length=20000)
    name: str = Field(default="model", max_length=64)
    unit: str = "m"
    strict: bool = True
    critique: bool = True
    scene: bool = False


class ScultaInspectReq(BaseModel):
    path: str = Field(default="", max_length=600)


@app.get("/api/sculta/status")
def sculta_status(force: bool = False) -> dict[str, Any]:
    """检测 Sculta CLI：原生二进制（含 inspect）/ npx 回退 / 未安装。"""
    return sculta_runtime.status(force=force)


@app.post("/api/sculta/install")
def sculta_install() -> dict[str, Any]:
    """下载官方原生二进制（GitHub Release）并做 SHA-256 校验后安装。"""
    return sculta_runtime.install()


@app.post("/api/sculta/eval")
def sculta_eval(req: ScultaEvalReq) -> dict[str, Any]:
    """执行 Sculta-Pipe 脚本，按格式导出模型并可选渲染四视图 PNG / SVG 工程图。"""
    return sculta_runtime.eval_script(req.model_dump())


@app.post("/api/sculta/lint")
def sculta_lint(req: ScultaLintReq) -> dict[str, Any]:
    """确定性几何 lint + 装配体接触图。"""
    return sculta_runtime.lint_script(req.model_dump())


@app.post("/api/sculta/inspect")
def sculta_inspect(req: ScultaInspectReq) -> dict[str, Any]:
    """从 GLB/STL/OBJ 提取几何事实（平面、孔、壁厚、对称性）；仅原生版支持。"""
    return sculta_runtime.inspect_model(req.model_dump())


@app.get("/api/sculta/spec")
def sculta_spec(topic: str | None = None) -> dict[str, Any]:
    """Sculta-Pipe 语言速查（可指定 topic）。"""
    return sculta_runtime.spec(topic)



# ===========================================================================
# v4.11.0 — model capability tags + role slots (Cherry Studio 借鉴)
# ===========================================================================

def _role_store(request: Request) -> OverrideStore:
    store = getattr(request.app.state, "role_pins", None)
    if store is None:
        store = OverrideStore()
        request.app.state.role_pins = store
    return store


def _installed_ids() -> set[str]:
    """已安装模型的 id 集合（本地 registry）。"""
    try:
        return {str(e.get("id")) for e in load_local_registry(MODELS_DIR) if e.get("id")}
    except Exception:  # noqa: BLE001 — 目录不存在/损坏时视作"未安装任何模型"
        return set()


def _catalog_dicts() -> list[dict[str, Any]]:
    return [m.model_dump() for m in CATALOG.models]


@app.get("/api/roles")
def roles_index(request: Request, vram_budget: float | None = None) -> dict[str, Any]:
    """每个用途槽位当前用哪个模型 + 为什么。

    借鉴 Cherry Studio：模型按用途分槽（对话/后台小任务/复杂思考/看图/画图…），
    新用户不必理解协议与参数就能直接用。
    """
    if vram_budget is not None and (vram_budget <= 0 or vram_budget > 1024):
        raise HTTPException(status_code=400, detail="vram_budget must be 0..1024 GB")
    store = _role_store(request)
    out = store.resolve(_catalog_dicts(), vram_budget, _installed_ids())
    return {
        "roles": out,
        "vocabulary": list(CAPABILITIES),
        "slots": {k: {"label": v["label"], "hint": v["hint"]} for k, v in ROLES.items()},
        "installed": sorted(_installed_ids()),
        "vram_budget": vram_budget,
    }


class RolePinReq(BaseModel):
    role: str
    model_id: str = Field(min_length=1, max_length=256)


@app.post("/api/roles/pin")
def roles_pin(request: Request, req: RolePinReq) -> dict[str, Any]:
    """用户手动指定某槽位用哪个模型（覆盖自动选择）。"""
    store = _role_store(request)
    try:
        store.pin(req.role, req.model_id)
    except KeyError as e:
        raise HTTPException(status_code=400, detail=f"unknown role: {req.role}") from e
    return {"ok": True, "role": req.role, "model_id": req.model_id}


@app.delete("/api/roles/pin/{role}")
def roles_unpin(request: Request, role: str) -> dict[str, Any]:
    """恢复该槽位的自动选择。"""
    if role not in ROLES:
        raise HTTPException(status_code=400, detail=f"unknown role: {role}")
    _role_store(request).unpin(role)
    return {"ok": True, "role": role}


@app.get("/api/roles/capabilities")
def roles_capabilities(request: Request) -> dict[str, Any]:
    """列出全部模型的能力标签（含用户覆盖）。

    能力来自 catalog 的结构化字段（category / modality / tags），
    不靠模型 ID 猜；无法确定的显示 unknown。
    """
    store = _role_store(request)
    items = []
    for m in _catalog_dicts():
        items.append({
            "id": m.get("id"),
            "name": m.get("name"),
            "category": m.get("category"),
            "capabilities": store.capabilities_for(m),
            "derived": derive_capabilities(m),
            "overridden": m.get("id") in store.cap_overrides,
        })
    return {"capabilities": items, "count": len(items), "vocabulary": list(CAPABILITIES)}


@app.get("/api/roles/fit")
def roles_fit(vram_budget: float) -> dict[str, Any]:
    """按显存预算筛选可运行的模型（前端选档位时用）。"""
    if not (0 < vram_budget <= 1024):
        raise HTTPException(status_code=400, detail="vram_budget must be 0..1024 GB")
    fits = [m.get("id") for m in _catalog_dicts() if fits_budget(m, vram_budget)]
    return {"vram_budget": vram_budget, "fits": fits, "count": len(fits)}


# ===========================================================================
# v4.11.0 — 生成参数"人话化"（Cherry Studio 借鉴）
# ===========================================================================

class GenParamsReq(BaseModel):
    values: dict[str, float] = Field(default_factory=dict)


@app.get("/api/params")
def params_catalogue() -> dict[str, Any]:
    """全部生成参数的人话说明 + 场景档位（前端据此渲染滑块）。"""
    return gen_params_catalogue()


@app.get("/api/params/scenarios/{key}")
def params_scenario(key: str) -> dict[str, Any]:
    if key not in SCENARIOS:
        raise HTTPException(status_code=400, detail=f"unknown scenario: {key}")
    return describe_scenario(key)


@app.get("/api/params/explain")
def params_explain(key: str, value: float) -> dict[str, Any]:
    """解释"这个参数取这个值意味着什么"。"""
    if key not in GEN_PARAMS:
        raise HTTPException(status_code=400, detail=f"unknown param: {key}")
    return explain(key, value)


@app.post("/api/params/explain-all")
def params_explain_all(req: GenParamsReq) -> dict[str, Any]:
    """批量解释一整套参数（前端调参面板用）。"""
    unknown = [k for k in req.values if k not in GEN_PARAMS]
    if unknown:
        raise HTTPException(status_code=400, detail=f"unknown params: {unknown}")
    return {"params": explain_all(req.values)}


@app.get("/api/params/scenario-values/{key}")
def params_scenario_values(key: str) -> dict[str, Any]:
    if key not in SCENARIOS:
        raise HTTPException(status_code=400, detail=f"unknown scenario: {key}")
    return {"scenario": key, "values": scenario_values(key)}


class ParamsResolveReq(BaseModel):
    """解析"这套参数最终是什么、每一项从哪来"。

    借鉴 Local Dream 的三级优先级：**用户覆盖 > 模型自带 > 场景 > 全局默认**，
    逐字段合并，且外部值一律校验（越界 clamp、未知枚举丢弃）。

    字段名有两个坑（都踩过）：不能叫 ``model_config``（pydantic v2 保留名，
    会让模型类直接无法构造）；也不宜以 ``model_`` 开头（protected namespace，
    会触发警告）。这里用 ``recommended`` 表示"模型自带推荐值"。
    """
    scenario: str | None = None
    recommended: dict[str, Any] | None = None
    overrides: dict[str, Any] | None = None


@app.post("/api/params/resolve")
def params_resolve(req: ParamsResolveReq) -> dict[str, Any]:
    """解析最终参数值 + 每一项来自哪一级 + 哪些值被修正/忽略。

    前端据此显示"这个默认值是模型推荐的，不是全局的"，
    以及"你填的 80 步被压到了 50 步"。
    """
    from .model_param_defaults import describe_resolution, resolve_defaults

    if req.scenario and req.scenario not in SCENARIOS:
        raise HTTPException(status_code=400, detail=f"unknown scenario: {req.scenario}")
    res = resolve_defaults(
        scenario=req.scenario,
        model_config=req.recommended,
        overrides=req.overrides,
    )
    return {
        **res.to_dict(),
        "notes": describe_resolution(res),
    }


# ===========================================================================
# v3.16.0 — Faster Whisper speech recognition (CTranslate2)
# ===========================================================================


def _asr_manager(request: Request) -> asr_runtime.AsrManager:
    mgr = getattr(request.app.state, "asr", None)
    if mgr is None:
        mgr = asr_runtime.AsrManager(APP_ROOT)
        request.app.state.asr = mgr
    return mgr


def _asr_status_for(exc: Exception) -> int:
    if isinstance(exc, asr_runtime.AsrEngineMissing):
        return 503
    if isinstance(exc, asr_runtime.AsrParamError):
        return 400
    return 422


@app.get("/api/asr/capabilities")
def asr_capabilities(request: Request) -> dict[str, Any]:
    return asr_runtime.capabilities(APP_ROOT)


class AsrLocalReq(BaseModel):
    model: str
    audio_path: str
    language: str | None = None
    task: str = "transcribe"
    response_format: str = "verbose_json"
    beam_size: int = 5
    vad_filter: bool = True
    word_timestamps: bool = False


@app.post("/api/asr/transcribe")
def asr_transcribe_local(request: Request, req: AsrLocalReq) -> Response:
    mgr = _asr_manager(request)
    try:
        result = mgr.transcribe(
            req.model, req.audio_path, language=req.language, task=req.task,
            beam_size=req.beam_size, vad_filter=req.vad_filter,
            word_timestamps=req.word_timestamps,
        )
        body, media = asr_runtime.render_response(result, req.response_format)
    except asr_runtime.AsrError as e:
        raise HTTPException(status_code=_asr_status_for(e), detail=str(e)) from e
    return Response(content=body, media_type=media)


def _emb_manager(request: Request) -> embedding_runtime.EmbeddingManager:
    mgr = getattr(request.app.state, "emb", None)
    if mgr is None:
        mgr = embedding_runtime.EmbeddingManager(APP_ROOT)
        request.app.state.emb = mgr
    return mgr


def _emb_status_for(exc: Exception) -> int:
    if isinstance(exc, embedding_runtime.EmbeddingEngineMissing):
        return 503
    if isinstance(exc, embedding_runtime.EmbeddingParamError):
        return 400
    return 422


@app.get("/api/embeddings/capabilities")
def embeddings_capabilities(request: Request) -> dict[str, Any]:
    return embedding_runtime.capabilities(APP_ROOT)


class EmbeddingsReq(BaseModel):
    model: str
    input: str | list[str]
    encoding_format: str = "float"
    dimensions: int | None = None
    normalize_embeddings: bool = False


@app.post("/v1/embeddings")
def create_embeddings(request: Request, req: EmbeddingsReq) -> dict[str, Any]:
    mgr = _emb_manager(request)
    if req.encoding_format not in {"float", "base64"}:
        raise HTTPException(
            status_code=400,
            detail=f"unsupported encoding_format: {req.encoding_format!r}",
        )
    texts = [req.input] if isinstance(req.input, str) else req.input
    try:
        result = mgr.embed(
            req.model, texts, normalize_embeddings=req.normalize_embeddings
        )
        actual_dims = result.get("dimensions")
        if req.dimensions is not None and req.dimensions != actual_dims:
            # Do not silently truncate a non-Matryoshka model (would produce
            # meaningless vectors); report that the model has a fixed size.
            raise HTTPException(
                status_code=400,
                detail=(
                    f"model {req.model!r} exposes {actual_dims} dimensions;"
                    f" requested {req.dimensions}"
                ),
            )
        payload = embedding_runtime.render_openai(result)
        if req.encoding_format == "base64":
            import base64
            import struct

            for item in payload["data"]:
                buf = struct.pack(f"{len(item['embedding'])}f", *item["embedding"])
                item["embedding"] = base64.b64encode(buf).decode("ascii")
    except embedding_runtime.EmbeddingError as e:
        raise HTTPException(status_code=_emb_status_for(e), detail=str(e)) from e
    return payload


# ---------------------------------------------------------------------------
# Knowledge base / RAG (v4.29.0)
# ---------------------------------------------------------------------------


def _knowledge_manager(request: Request) -> knowledge_base.KnowledgeBase:
    mgr = getattr(request.app.state, "knowledge", None)
    if mgr is None:
        mgr = knowledge_base.KnowledgeBase(
            APP_ROOT,
            embedder=getattr(request.app.state, "emb", None),
            reranker=getattr(request.app.state, "rerank", None),
        )
        request.app.state.knowledge = mgr
    return mgr


def _knowledge_status_for(exc: Exception) -> int:
    if isinstance(exc, knowledge_base.KnowledgeEngineMissing):
        return 503
    if isinstance(exc, knowledge_base.KnowledgeNotFound):
        return 404
    if isinstance(exc, knowledge_base.KnowledgeParamError):
        return 400
    return 422


def _require_kb(mgr: knowledge_base.KnowledgeBase, kb_id: str) -> dict[str, Any]:
    try:
        return mgr.get_kb(kb_id)
    except knowledge_base.KnowledgeError as e:
        raise HTTPException(
            status_code=_knowledge_status_for(e), detail=str(e)
        ) from e


@app.get("/api/knowledge/capabilities")
def knowledge_capabilities(request: Request) -> dict[str, Any]:
    kb = _knowledge_manager(request)
    installed = True
    try:
        embedding_runtime.capabilities(APP_ROOT)
    except Exception:  # noqa: BLE001 — capability probe is best-effort
        installed = False
    return {
        "engine": "sentence-transformers",
        "engine_installed": installed,
        "kb_count": len(kb.list_kbs()),
        "supported_extensions": sorted(knowledge_base.SUPPORTED_EXTENSIONS),
        "retrieval_modes": list(knowledge_base.RETRIEVAL_MODES),
        "default_retrieval_mode": knowledge_base.DEFAULT_RETRIEVAL_MODE,
    }


class KbCreateReq(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    model: str = Field(..., max_length=200)
    chunk_size: int = knowledge_base.DEFAULT_CHUNK_SIZE
    overlap: int = knowledge_base.DEFAULT_CHUNK_OVERLAP


@app.post("/api/knowledge/kbs")
def knowledge_create(request: Request, req: KbCreateReq) -> dict[str, Any]:
    mgr = _knowledge_manager(request)
    try:
        return mgr.create_kb(req.name, req.model,
                             chunk_size=req.chunk_size, overlap=req.overlap)
    except knowledge_base.KnowledgeError as e:
        raise HTTPException(
            status_code=_knowledge_status_for(e), detail=str(e)
        ) from e


@app.get("/api/knowledge/kbs")
def knowledge_list(request: Request) -> dict[str, Any]:
    mgr = _knowledge_manager(request)
    items = mgr.list_kbs()
    return {"items": items, "count": len(items)}


@app.get("/api/knowledge/kbs/{kb_id}")
def knowledge_get(request: Request, kb_id: str) -> dict[str, Any]:
    mgr = _knowledge_manager(request)
    kb = _require_kb(mgr, kb_id)
    kb["documents"] = mgr.list_documents(kb_id)
    return kb


@app.delete("/api/knowledge/kbs/{kb_id}")
def knowledge_delete(request: Request, kb_id: str) -> dict[str, Any]:
    mgr = _knowledge_manager(request)
    try:
        mgr.delete_kb(kb_id)
    except knowledge_base.KnowledgeError as e:
        raise HTTPException(
            status_code=_knowledge_status_for(e), detail=str(e)
        ) from e
    return {"ok": True, "kb_id": kb_id}


class KbDocReq(BaseModel):
    filename: str = Field(..., max_length=255)
    # Text documents pass their payload in ``content``. PDFs are binary and are
    # sent base64-encoded in ``content_b64`` with ``encoding="base64"``.
    content: str = ""
    content_b64: str = ""
    encoding: str = ""
    # When true the document is stored verbatim (no chunk/embed) and injected
    # on every ask.
    pinned: bool = False


@app.post("/api/knowledge/kbs/{kb_id}/documents")
def knowledge_add_doc(request: Request, kb_id: str, req: KbDocReq) -> dict[str, Any]:
    mgr = _knowledge_manager(request)
    _require_kb(mgr, kb_id)
    try:
        suffix = Path(req.filename or "").suffix.lower()
        binary_ext = {".pdf", ".docx", ".pptx"} | knowledge_base.IMAGE_EXTENSIONS
        if suffix in binary_ext:
            if req.encoding != "base64" or not req.content_b64:
                raise knowledge_base.KnowledgeParamError(
                    f"{suffix} 需以 base64 编码上传（encoding=base64, content_b64）"
                )
            import base64

            try:
                data = base64.b64decode(req.content_b64, validate=True)
            except Exception as e:  # noqa: BLE001 — malformed b64 payload
                raise knowledge_base.KnowledgeParamError(
                    f"{suffix} 的 base64 数据无法解码"
                ) from e
            def _get_ocr():
                o = getattr(request.app.state, "ocr", None)
                if o is None:
                    o = ocr_runtime.OCRManager(APP_ROOT)
                    request.app.state.ocr = o
                return o

            if suffix == ".pdf":
                try:
                    text = knowledge_base.extract_pdf_bytes(data)
                except knowledge_base.ScannedPdfError as scanned:
                    # Scanned / image-only PDF: render pages and OCR them.
                    text = knowledge_base.ocr_scanned_pdf(
                        data, _get_ocr().extract, data_root=APP_ROOT
                    )
                    if not text:
                        raise knowledge_base.KnowledgeParamError(
                            "扫描件 OCR 未识别到文字（可能页面空白或文字过于模糊）。"
                        ) from scanned
            elif suffix == ".docx":
                # Optional OCR for embedded images; failures degrade silently
                # (text is still extracted) thanks to _ocr_one_image.
                text = knowledge_base.extract_docx_bytes(
                    data, ocr_callable=_get_ocr().extract
                )
            elif suffix == ".pptx":
                text = knowledge_base.extract_pptx_bytes(
                    data, ocr_callable=_get_ocr().extract
                )
            else:
                # Image: recognise text with the (on-demand) OCR engine.
                text = _get_ocr().extract(data)
                if not text:
                    raise knowledge_base.KnowledgeParamError(
                        "未在该图片中识别到文字（可能是空白图片或文字过于模糊）。"
                    )
            return mgr.add_document(kb_id, req.filename, text,
                                    pinned=req.pinned)
        if not req.content.strip():
            raise knowledge_base.KnowledgeParamError("document content is empty")
        return mgr.add_document(kb_id, req.filename, req.content,
                                pinned=req.pinned)
    except ocr_runtime.OCREngineMissing as e:
        # OCR engine not installed yet → 503 with the actionable guidance.
        raise HTTPException(status_code=503, detail=str(e)) from e
    except knowledge_base.KnowledgeError as e:
        raise HTTPException(
            status_code=_knowledge_status_for(e), detail=str(e)
        ) from e


@app.get("/api/knowledge/kbs/{kb_id}/documents")
def knowledge_docs(request: Request, kb_id: str) -> dict[str, Any]:
    mgr = _knowledge_manager(request)
    _require_kb(mgr, kb_id)
    items = mgr.list_documents(kb_id)
    return {"items": items, "count": len(items)}


@app.delete("/api/knowledge/kbs/{kb_id}/documents/{doc_id}")
def knowledge_delete_doc(request: Request, kb_id: str, doc_id: str) -> dict[str, Any]:
    mgr = _knowledge_manager(request)
    _require_kb(mgr, kb_id)
    try:
        mgr.delete_document(kb_id, doc_id)
    except knowledge_base.KnowledgeError as e:
        raise HTTPException(
            status_code=_knowledge_status_for(e), detail=str(e)
        ) from e
    return {"ok": True, "doc_id": doc_id}


class KbDocPinReq(BaseModel):
    pinned: bool = Field(...)


@app.post("/api/knowledge/kbs/{kb_id}/documents/{doc_id}/pin")
def knowledge_set_pin(request: Request, kb_id: str, doc_id: str,
                     req: KbDocPinReq) -> dict[str, Any]:
    mgr = _knowledge_manager(request)
    _require_kb(mgr, kb_id)
    try:
        return mgr.set_pinned(kb_id, doc_id, req.pinned)
    except knowledge_base.KnowledgeError as e:
        raise HTTPException(
            status_code=_knowledge_status_for(e), detail=str(e)
        ) from e


class KbSearchReq(BaseModel):
    query: str = Field(..., min_length=1)
    top_k: int = knowledge_base.DEFAULT_TOP_K
    # "hybrid" (default, RRF) | "dense" (cosine) | "bm25" (keywords only).
    mode: str = knowledge_base.DEFAULT_RETRIEVAL_MODE
    rerank: bool = False
    rerank_model: str = Field(
        knowledge_base.DEFAULT_RERANK_MODEL, max_length=200)


@app.post("/api/knowledge/kbs/{kb_id}/search")
def knowledge_search(request: Request, kb_id: str, req: KbSearchReq) -> dict[str, Any]:
    mgr = _knowledge_manager(request)
    _require_kb(mgr, kb_id)
    try:
        return mgr.search(kb_id, req.query, req.top_k, mode=req.mode,
                          rerank=req.rerank, rerank_model=req.rerank_model)
    except knowledge_base.KnowledgeError as e:
        raise HTTPException(
            status_code=_knowledge_status_for(e), detail=str(e)
        ) from e


class KbAskReq(BaseModel):
    question: str = Field(..., min_length=1)
    top_k: int = knowledge_base.DEFAULT_TOP_K
    # Optional transformers brain repo (e.g. "Qwen/Qwen2.5-1.5B-Instruct").
    # Empty/omitted → return retrieved context only.
    brain_model: str = Field("", max_length=200)
    # "hybrid" (default, RRF) | "dense" (cosine) | "bm25" (keywords only).
    mode: str = knowledge_base.DEFAULT_RETRIEVAL_MODE
    rerank: bool = False
    rerank_model: str = Field(
        knowledge_base.DEFAULT_RERANK_MODEL, max_length=200)


@app.post("/api/knowledge/kbs/{kb_id}/ask")
def knowledge_ask(request: Request, kb_id: str, req: KbAskReq) -> dict[str, Any]:
    mgr = _knowledge_manager(request)
    _require_kb(mgr, kb_id)

    # NOTE (v4.17.7): the callable is bound first and the annotation stays
    # ``Callable | None``. Previously the helper was *redefined* by ``def
    # brain(...)`` inside the ``if`` block, so pyflakes reported
    # "redefinition of unused 'brain'" and the outer ``brain = None`` was dead.
    brain: Any = None
    if req.brain_model and "/" in req.brain_model:
        from .llm_runtime import TextBrainManager

        _manager = TextBrainManager(APP_ROOT)
        _repo = req.brain_model

        def brain(system: str, prompt: str) -> str:  # noqa: F811 — intentional rebind
            return _manager.generate(_repo, prompt, system=system)

    try:
        return mgr.ask(kb_id, req.question, req.top_k, brain=brain,
                       mode=req.mode, rerank=req.rerank,
                       rerank_model=req.rerank_model)
    except knowledge_base.KnowledgeError as e:
        raise HTTPException(
            status_code=_knowledge_status_for(e), detail=str(e)
        ) from e


@app.websocket("/ws/knowledge/ask/{kb_id}")
async def ws_knowledge_ask(websocket: WebSocket, kb_id: str) -> None:
    """Stream a knowledge-base ask: sources first, then answer token-by-token.

    Protocol (mirrors :meth:`KnowledgeBase.ask_stream_sync`):
      Client sends JSON: {"event": "ask", "question": "...", "top_k": 4,
                          "brain_model": "owner/name"}
      Server sends events:
        {"event": "sources", "sources": [...], "results": [...], ...}
        {"event": "delta", "delta": "…"}            # many
        {"event": "done", "answer": "...", "brain_used": bool,
         "answer_note": "..."}
        {"event": "error", "message": "..."}
    """
    if not await _ws_authorize(websocket):
        return
    await websocket.accept()

    # Build a pseudo-request so _knowledge_manager can grab the singleton.
    class _FakeReq:
        app = websocket.app
    mgr = _knowledge_manager(_FakeReq())  # type: ignore[arg-type]

    try:
        _require_kb(mgr, kb_id)
    except knowledge_base.KnowledgeError as e:
        await websocket.send_json({"event": "error", "message": str(e)})
        await websocket.close()
        return

    try:
        data = await websocket.receive_json()
    except Exception:  # noqa: BLE001
        await websocket.send_json({"event": "error", "message": "invalid request"})
        await websocket.close()
        return

    if not isinstance(data, dict) or data.get("event") != "ask":
        await websocket.send_json({"event": "error", "message": "expected event=ask"})
        await websocket.close()
        return

    question = str(data.get("question") or "").strip()
    if not question:
        await websocket.send_json({"event": "error", "message": "question is empty"})
        await websocket.close()
        return
    top_k = int(data.get("top_k") or knowledge_base.DEFAULT_TOP_K)
    mode = str(data.get("mode") or knowledge_base.DEFAULT_RETRIEVAL_MODE)
    rerank = bool(data.get("rerank", False))
    rerank_model = str(data.get("rerank_model")
                       or knowledge_base.DEFAULT_RERANK_MODEL)
    brain_model = str(data.get("brain_model") or "")

    # Build the brain_stream callable (system, prompt) -> iterator[str].
    # v4.17.7: bound once with a typed placeholder; the previous
    # ``brain_stream = None`` followed by ``def brain_stream(...)`` was a
    # redefinition (pyflakes) that made the default-value trick redundant.
    brain_stream: Any = None
    if brain_model and "/" in brain_model:
        from .llm_runtime import TextBrainManager

        _manager = TextBrainManager(APP_ROOT)
        _repo = brain_model

        def brain_stream(sys_prompt: str, prompt: str) -> Any:  # noqa: F811
            return _manager.answer_stream(_repo, prompt, system=sys_prompt)

    # Run the synchronous generator on a worker thread, forwarding events to
    # the websocket as they arrive.
    loop = asyncio.get_running_loop()
    event_queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

    def _produce() -> None:
        try:
            gen = mgr.ask_stream_sync(kb_id, question, top_k,
                                      mode=mode, rerank=rerank,
                                      rerank_model=rerank_model,
                                      brain_stream=brain_stream)
            for ev in gen:
                asyncio.run_coroutine_threadsafe(
                    event_queue.put(ev), loop
                ).result()
        except knowledge_base.KnowledgeError as e:
            asyncio.run_coroutine_threadsafe(
                event_queue.put({"event": "error", "message": str(e)}), loop
            ).result()
        except Exception as e:  # noqa: BLE001 — never crash the socket thread
            asyncio.run_coroutine_threadsafe(
                event_queue.put({"event": "error", "message": f"ask failed: {e}"}),
                loop,
            ).result()
        finally:
            # Sentinel: producer is done.
            asyncio.run_coroutine_threadsafe(
                event_queue.put(None), loop
            ).result()

    worker = threading.Thread(target=_produce, daemon=True)
    worker.start()

    try:
        while True:
            ev = await event_queue.get()
            if ev is None:
                break
            etype = ev.get("type", "error")
            # Map internal event types to websocket event names.
            if etype == "sources":
                await websocket.send_json({"event": "sources", **ev})
            elif etype == "delta":
                await websocket.send_json({"event": "answer_delta",
                                           "delta": ev.get("delta", "")})
            elif etype == "done":
                await websocket.send_json({"event": "done", **ev})
            elif etype == "error":
                await websocket.send_json({"event": "error",
                                           "message": ev.get("message", "unknown error")})
                break
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001
        with contextlib.suppress(Exception):
            await websocket.send_json({"event": "error", "message": "stream interrupted"})
    finally:
        worker.join(timeout=5)
        with contextlib.suppress(Exception):
            await websocket.close()


@app.get("/api/knowledge/kbs/{kb_id}/export")
def knowledge_export(request: Request, kb_id: str) -> dict[str, Any]:
    """Return a portable JSON bundle of a knowledge base for download."""
    mgr = _knowledge_manager(request)
    _require_kb(mgr, kb_id)
    try:
        return mgr.export_kb(kb_id)
    except knowledge_base.KnowledgeError as e:
        raise HTTPException(
            status_code=_knowledge_status_for(e), detail=str(e)
        ) from e


class KbImportReq(BaseModel):
    # The whole exported bundle as a JSON object (no multipart).
    bundle: dict[str, Any]


@app.post("/api/knowledge/import")
def knowledge_import(request: Request, req: KbImportReq) -> dict[str, Any]:
    """Import a previously exported bundle into a new knowledge base."""
    mgr = _knowledge_manager(request)
    try:
        return mgr.import_kb(req.bundle)
    except knowledge_base.KnowledgeError as e:
        raise HTTPException(
            status_code=_knowledge_status_for(e), detail=str(e)
        ) from e


# ---------------------------------------------------------------------------
# Unified full backup (on-disk state: knowledge bases, agent history, brain)
# ---------------------------------------------------------------------------


def _backup_manager(request: Request):
    from .backup import BackupManager

    mgr = getattr(request.app.state, "backup", None)
    if mgr is None:
        mgr = BackupManager(APP_ROOT, _knowledge_manager(request))
        request.app.state.backup = mgr
    return mgr


class BackupRestoreReq(BaseModel):
    disk: dict[str, Any]
    # "merge" keeps existing conversations; "replace" wipes agent history first.
    mode: str = Field("merge", pattern="^(merge|replace)$")


@app.get("/api/backup/disk")
def backup_export_disk(request: Request) -> dict[str, Any]:
    """Return the on-disk portion of a full backup."""
    return _backup_manager(request).export_disk()


@app.post("/api/backup/disk")
def backup_import_disk(request: Request, req: BackupRestoreReq) -> dict[str, Any]:
    """Restore the on-disk portion of a full backup."""
    try:
        return _backup_manager(request).import_disk(
            req.disk, replace=(req.mode == "replace")
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:  # noqa: BLE001 - surface restore failures cleanly
        raise HTTPException(status_code=400, detail=f"恢复失败：{e}") from e


# ---------------------------------------------------------------------------
# WebDAV cloud sync — push / pull the on-disk backup bundle to self-hosted DAV
# ---------------------------------------------------------------------------


def _webdav_sync(request: Request):
    from .webdav_sync import WebDavSync

    svc = getattr(request.app.state, "webdav", None)
    if svc is None:
        svc = WebDavSync(APP_ROOT, _knowledge_manager(request))
        request.app.state.webdav = svc
    return svc


def _webdav_http(exc: Exception) -> HTTPException:
    from .webdav_sync import WebDavError

    if isinstance(exc, WebDavError):
        return HTTPException(status_code=exc.http_status, detail=exc.message)
    return HTTPException(status_code=502, detail=f"WebDAV 同步失败：{exc}")


class WebDavConfigReq(BaseModel):
    url: str = Field("", max_length=2048)
    username: str = Field("", max_length=256)
    # Empty / omitted password keeps the previously saved one (never returned).
    password: str = Field("", max_length=4096)
    remote_path: str = Field("", max_length=1024)


class WebDavPullReq(BaseModel):
    mode: str = Field("merge", pattern="^(merge|replace)$")


@app.get("/api/backup/webdav/config")
def webdav_get_config(request: Request) -> dict[str, Any]:
    """Return saved WebDAV settings without the password."""
    return _webdav_sync(request).get_config()


@app.post("/api/backup/webdav/config")
def webdav_set_config(request: Request, req: WebDavConfigReq) -> dict[str, Any]:
    try:
        return _webdav_sync(request).set_config(req.model_dump())
    except Exception as e:  # noqa: BLE001
        raise _webdav_http(e) from e


@app.post("/api/backup/webdav/test")
def webdav_test(request: Request, req: WebDavConfigReq) -> dict[str, Any]:
    """Test a connection. Empty fields fall back to the saved config so the UI
    can test the current form without first saving a half-filled password."""
    try:
        return _webdav_sync(request).test(req.model_dump())
    except Exception as e:  # noqa: BLE001
        raise _webdav_http(e) from e


@app.post("/api/backup/webdav/push")
def webdav_push(request: Request) -> dict[str, Any]:
    """Export the on-disk bundle and PUT it to the remote WebDAV collection."""
    try:
        return _webdav_sync(request).push()
    except Exception as e:  # noqa: BLE001
        raise _webdav_http(e) from e


@app.post("/api/backup/webdav/pull")
def webdav_pull(request: Request, req: WebDavPullReq) -> dict[str, Any]:
    """GET the remote bundle and import it (merge / replace)."""
    try:
        return _webdav_sync(request).pull(mode=req.mode)
    except Exception as e:  # noqa: BLE001
        raise _webdav_http(e) from e


# ---------------------------------------------------------------------------
# On-device text translation (built on the local text brain)
# ---------------------------------------------------------------------------


class TranslateReq(BaseModel):
    text: str = Field(..., min_length=1, max_length=8000)
    source_lang: str = Field("auto", max_length=16)
    target_lang: str = Field(..., min_length=1, max_length=16)
    # Optional transformers brain repo ("owner/name"); empty -> current brain.
    model: str = Field("", max_length=200)


@app.post("/api/translate")
def translate(request: Request, req: TranslateReq) -> dict[str, Any]:
    """Translate ``text`` through the local transformers brain.

    Uses the explicitly requested model when given, otherwise the currently
    selected reasoning brain. With no brain selected we return a clear guidance
    error (never a 500), mirroring the knowledge ask page.
    """
    from . import translate as tr
    from .llm_runtime import (
        BrainEngineMissing,
        BrainModelError,
        BrainParamError,
        TextBrainManager,
    )

    agent = _get_agent(request)
    repo = tr.resolve_brain_repo(req.model, agent.router.backend)
    # Scale generation budget to the input: translations are roughly the same
    # length as the source, but leave headroom and respect the runtime cap.
    max_new = min(1024, max(128, int(len(req.text) * 1.5) + 64))

    # MNN 大脑同样能翻译：路由层原先只认 transformers，导致 MNN 已加载时
    # 仍返回 409「尚未选择本地大脑模型」。MNN 是默认大脑，必须覆盖。
    mnn_ready = False
    mnn_name = ""
    if not repo:
        try:
            from . import mnn_runtime

            st = mnn_runtime.status()
            mnn_ready = bool(st.get("loaded"))
            mnn_name = str(st.get("model_name") or "mnn")
        except Exception:  # noqa: BLE001
            mnn_ready = False

    if not repo and not mnn_ready:
        raise HTTPException(
            status_code=409,
            detail="尚未选择可用的本地大脑模型：请先在「AI Agent」页选择推理大脑"
                   "（MNN 模型或 Transformers 模型），再使用翻译功能。",
        )

    def _mnn_generate(system: str, prompt: str) -> str:
        from . import mnn_runtime

        res = mnn_runtime.chat(f"{system}\n\n{prompt}", max_new_tokens=max_new)
        return str(res.get("text") or "")

    if repo:
        manager = TextBrainManager(APP_ROOT)
        model_name = repo

        def generate(system: str, prompt: str) -> str:
            return manager.generate(repo, prompt, system=system,
                                    max_new_tokens=max_new)
    else:
        model_name = mnn_name

        def generate(system: str, prompt: str) -> str:
            return _mnn_generate(system, prompt)

    try:
        result = tr.translate_text(
            generate,
            text=req.text,
            source_lang=req.source_lang,
            target_lang=req.target_lang,
        )
    except BrainEngineMissing as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    except BrainParamError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except BrainModelError as e:
        raise HTTPException(status_code=502, detail=str(e)) from e
    except tr.TranslateParamError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return {
        "translation": result,
        "source_lang": req.source_lang,
        "target_lang": req.target_lang,
        "model": model_name,
    }


# ---------------------------------------------------------------------------
# Demucs music source separation
# ---------------------------------------------------------------------------


def _demucs_manager(request: Request) -> demucs_runtime.DemucsManager:
    mgr = getattr(request.app.state, "demucs", None)
    if mgr is None:
        mgr = demucs_runtime.DemucsManager(APP_ROOT)
        request.app.state.demucs = mgr
    return mgr


@app.get("/api/separation/capabilities")
def separation_capabilities() -> dict[str, Any]:
    return demucs_runtime.capabilities(APP_ROOT)


#: 允许流式返回的音频后缀 -> MIME。RoFormer（audio-separator）默认输出 FLAC，
#: 只放行 .wav 会让它的产物一律 404。
_AUDIO_SUFFIXES = {
    ".wav": "audio/wav",
    ".flac": "audio/flac",
    ".mp3": "audio/mpeg",
    ".ogg": "audio/ogg",
    ".m4a": "audio/mp4",
}


def _separation_kwargs(model: str, device: str, shifts: int,
                       overlap: float, jobs: int) -> dict[str, Any]:
    return {
        "model": model, "device": device or "auto",
        "shifts": int(shifts), "overlap": float(overlap), "jobs": int(jobs),
    }


@app.post("/api/separation/separate")
async def separate_upload(
    request: Request,
    file: UploadFile = File(...),  # noqa: B008 — FastAPI dependency-injection pattern
    model: str = Form("htdemucs"),
    device: str = Form("auto"),
    shifts: int = Form(1),
    overlap: float = Form(0.25),
    jobs: int = Form(0),
) -> dict[str, Any]:
    mgr = _demucs_manager(request)
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="empty audio upload")
    import tempfile

    suffix = Path(file.filename or "audio").suffix or ".audio"
    try:
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tf:
            tf.write(data)
            tmp_in = Path(tf.name)
        try:
            return mgr.separate(input_path=tmp_in, **_separation_kwargs(
                model, device, shifts, overlap, jobs))
        finally:
            tmp_in.unlink(missing_ok=True)
    except demucs_runtime.DemucsError as e:
        code = 503 if isinstance(e, demucs_runtime.DemucsEngineMissing) else (
            400 if isinstance(e, demucs_runtime.DemucsParamError) else 422)
        raise HTTPException(status_code=code, detail=str(e)) from e


class SeparateLocalReq(BaseModel):
    audio_path: str
    model: str = "htdemucs"
    device: str = "auto"
    shifts: int = 1
    overlap: float = 0.25
    jobs: int = 0


@app.post("/api/separation/separate-local")
def separate_local(request: Request, req: SeparateLocalReq) -> dict[str, Any]:
    mgr = _demucs_manager(request)
    try:
        return mgr.separate(input_path=Path(req.audio_path), **_separation_kwargs(
            req.model, req.device, req.shifts, req.overlap, req.jobs))
    except demucs_runtime.DemucsError as e:
        code = 503 if isinstance(e, demucs_runtime.DemucsEngineMissing) else (
            400 if isinstance(e, demucs_runtime.DemucsParamError) else 422)
        raise HTTPException(status_code=code, detail=str(e)) from e


@app.get("/api/separation/stream")
def separation_stream(job_id: str, stem: str) -> FileResponse:
    # Hard-bound every requested file to data_root/separated/<job_id>/ to avoid
    # any path traversal; only .wav stems written by the runtime are served.
    base = (APP_ROOT / "separated" / job_id).resolve()
    sep_root = (APP_ROOT / "separated").resolve()
    if not str(base).startswith(str(sep_root)):
        raise HTTPException(status_code=400, detail="bad job id")
    target = (base / stem).resolve()
    # Demucs 只写 .wav，但 RoFormer 走 audio-separator，其默认输出是 FLAC
    # （构造参数不兼容时还会退回默认值）。只放行 .wav 会让 RoFormer 的
    # 产物一律 404，而报错只说"stem not found"，根本指不到是格式问题。
    if not str(target).startswith(str(base)) \
            or target.suffix.lower() not in _AUDIO_SUFFIXES \
            or not target.is_file():
        raise HTTPException(
            status_code=404,
            detail=f"stem not found（允许的格式：{sorted(_AUDIO_SUFFIXES)}）",
        )
    media = _AUDIO_SUFFIXES[target.suffix.lower()]
    return FileResponse(target, media_type=media, filename=target.name)


# ---------------------------------------------------------------------------
# ComfyUI 通用后端（图像 / 视频 / 音乐）
# ---------------------------------------------------------------------------
# v4.13.0 就写了 comfyui_runtime，但当时**没有接任何路由** ——
# 模块存在、测试通过，可用户侧根本调不到。这里补上真正的接线。


def _comfyui_base_url() -> str:
    """ComfyUI 地址。默认本机 8188，可用环境变量覆盖。"""
    return os.environ.get("KEVRAI_COMFYUI_URL", "").strip() \
        or comfyui_runtime.DEFAULT_BASE_URL


def _comfyui_client(base_url: str | None = None,
                    timeout: float | None = None) -> comfyui_runtime.ComfyUIClient:
    return comfyui_runtime.ComfyUIClient(
        base_url or _comfyui_base_url(),
        timeout=float(timeout) if timeout else 30.0,
    )


class ComfyUISubmitReq(BaseModel):
    workflow: dict[str, Any]
    base_url: str | None = None
    fix_seeds: bool = True
    job_class: str = "image"


class ComfyUIMusicReq(BaseModel):
    template_id: str = "ace-step-1.5-turbo"
    tags: str = ""
    lyrics: str = ""
    duration_s: float = 120.0
    bpm: int = 120
    seed: int = 0
    steps: int | None = None
    cfg: float | None = None
    language: str = "en"
    keyscale: str = "C major"
    timesignature: str = "4"
    generate_audio_codes: bool = True
    shift: float = 1.73
    filename_prefix: str = "audio/kevrai-music"
    # 只构建不执行：拿去自己改 / 存档 / 在 ComfyUI 里手动跑。
    build_only: bool = True
    base_url: str | None = None
    wait: bool = False
    timeout: float | None = None


class VllmConfigReq(BaseModel):
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None


class MagnitudeConfigReq(BaseModel):
    base_url: str | None = None
    model: str | None = None


class MagnitudePlanReq(BaseModel):
    total_weights_gb: float = 0
    active_weights_gb: float = 0
    vram_gb: float = 24
    ram_gb: float = 64
    ssd_free_gb: float = 500
    kv_gb: float = 0
    kv_vram_reserve_gb: float = 1
    ram_reserve_gb: float = 4
    is_moe: bool = True


class HybridSimReq(BaseModel):
    engine_dir: str | None = None
    layers: int = 62
    experts: int = 256
    topk: int = 8
    tokens: int = 40
    draft_len: int = 2
    prefetch_steps: int = 1
    predict_accuracy: float = 0.85
    accept_rate: float = 0.80
    route_inertia: float = 0.55
    ssd_bw_gbs: float = 3.5
    dma_bw_gbs: float = 22.0
    vram_records: int = 768
    ram_records: int = 4096
    expert_bytes: int = 8 * 1024 * 1024
    policy: str = "uncached"
    kv_mode: str = "full"
    kv_quant: str = "fp16"


class HybridSweepReq(HybridSimReq):
    drafts: list[int] | None = None
    windows: list[int] | None = None


class HybridRecommendReq(BaseModel):
    engine_dir: str | None = None
    total_weights_gb: float = 0
    active_weights_gb: float = 0
    vram_gb: float = 24
    ram_gb: float = 64
    ssd_free_gb: float = 500
    kv_gb: float = 0
    is_moe: bool = True
    layers: int = 62
    experts: int = 256
    topk: int = 8
    tokens: int = 40
    draft_len: int = 2
    prefetch_steps: int = 1
    predict_accuracy: float = 0.85
    accept_rate: float = 0.80
    route_inertia: float = 0.55
    ssd_bw_gbs: float = 3.5
    dma_bw_gbs: float = 22.0
    policy: str = "uncached"
    kv_mode: str = "full"
    kv_quant: str = "fp16"


class VllmChatReq(BaseModel):
    messages: list[dict[str, Any]]
    model: str | None = None
    temperature: float = 0.7
    max_tokens: int = 512
    base_url: str | None = None
    api_key: str | None = None
    timeout: float = 120.0


@app.get("/api/magnitude/status")
def magnitude_status(base_url: str | None = None) -> dict[str, Any]:
    """Magnitude 本地服务状态（只探测，不安装、不拉起进程）。"""
    return magnitude_runtime.status(base_url=base_url)


@app.post("/api/magnitude/config")
def magnitude_config(req: MagnitudeConfigReq) -> dict[str, Any]:
    cfg = magnitude_runtime.save_config(req.base_url, req.model)
    probe = magnitude_runtime.list_models(timeout=6.0)
    return {"ok": True, "config": cfg, "reachable": probe["ok"],
            "models": probe["models"], "error": probe.get("error", "")}


@app.get("/api/magnitude/models")
def magnitude_models(base_url: str | None = None) -> dict[str, Any]:
    return magnitude_runtime.list_models(base_url=base_url)


class HybridRunReq(BaseModel):
    """v1.0.0 real engine: a real token loop, not the policy simulator."""

    engine_dir: str | None = None
    model: str = "tiny_moe.hbe"
    prompt: str = "static int "
    n: int = 64
    spec: int = 0
    temp: float = 0.0
    seed: int = 0
    resident: bool = False
    dev_records: int = 24
    host_mb: int = 12


class HybridBenchReq(BaseModel):
    engine_dir: str | None = None
    model: str = "tiny_moe.hbe"
    prompt: str = "static int "
    n: int = 96
    specs: list[int] | None = None
    seed: int = 0
    dev_records: int = 24
    host_mb: int = 12


class HybridChatReq(BaseModel):
    """v1.1.0 Qwen2.5-0.5B chat: a real chat model, not the char-level MoE."""

    engine_dir: str | None = None
    model: str = "qwen05b.hbe"
    prompt: str = ""
    system: str | None = None
    messages: list[dict[str, str]] | None = None
    n: int = 24
    temp: float = 0.0
    top_k: int = 0
    top_p: float = 0.0
    rp: float = 1.1
    seed: int = 0
    dev_layers: int = 24
    # v1.2.0: KV 预分配上限与 prompt-lookup 投机解码草稿长度（0 = 关闭）。
    # 此前只在运行时层支持，HTTP 模型未声明会被 pydantic 丢弃。
    max_pos: int = 2048
    lookup: int = 0
    # v1.3.0 C 内核线程数 / v1.4.0 Qwen3.5 后端选择（auto | fast | numpy）
    threads: int = 2
    backend: str = "auto"


class HybridMoeReq(BaseModel):
    """v1.6.0/v1.7.0 35B MoE 对话：Qwen3.5-35B-A3B / Qwen4-35B-A3B GPTQ-Int4。

    权重目录需自备（QWEN35MOE_DIR / QWEN4MOE_DIR 或 models/ 下子目录）。
    v1.9.0 的 --act8 / --mtp 只对 qwen4moe 生效；默认关闭。
    """

    engine_dir: str | None = None
    engine_kind: str = "q35moe"
    weights_dir: str | None = None
    prompt: str = ""
    n: int = 24
    temp: float = 0.0
    seed: int = 0
    threads: int = 2
    max_pos: int = 4096
    backend: str = "auto"
    packed: str = "auto"
    prefetch: bool = True
    act8: bool = False
    mtp: int = 0
    timeout: int = 600


class HybridAsrReq(BaseModel):
    """v1.5.0 Whisper-tiny 语音转写：audio 为 base64 或 data URI。"""

    engine_dir: str | None = None
    model: str = "whisper-tiny.hbe"
    audio: str = ""
    filename: str = "audio.wav"
    lang: str | None = None


class HybridTtsReq(BaseModel):
    """v1.5.0 Piper VITS 语音合成。"""

    engine_dir: str | None = None
    text: str = ""
    lang: str = "zh"
    speed: float = 1.0


class HybridImageReq(BaseModel):
    """v1.5.0 sd-turbo 文生图（2 步，2 核 CPU 约 80 秒）。"""

    engine_dir: str | None = None
    prompt: str = ""
    steps: int = 2
    seed: int = 0
    width: int = 512
    height: int = 512


@app.post("/api/magnitude/plan")
def magnitude_plan(req: MagnitudePlanReq) -> dict[str, Any]:
    """按 GPU / RAM / SSD 做容量分层；不做速度承诺。"""
    return magnitude_runtime.plan(req.model_dump())


@app.get("/api/hybrid/status")
def hybrid_status(engine_dir: str | None = None) -> dict[str, Any]:
    """检测 hybrid-engine 仓库与 python3（仿真需要本机解释器）。"""
    return hybrid_runtime.status(base_url=engine_dir)


@app.post("/api/hybrid/config")
def hybrid_config(req: HybridSimReq) -> dict[str, Any]:
    """记住用户选的 hybrid-engine 仓库路径。"""
    if req.engine_dir:
        hybrid_runtime.save_config(req.engine_dir)
    return hybrid_runtime.status()


@app.post("/api/hybrid/simulate")
def hybrid_simulate(req: HybridSimReq) -> dict[str, Any]:
    """单次策略仿真：预取窗口 / MTP 草稿长度下的 tok/s 与命中率。

    这是仿真值，不是真机速度；接口如实带上 ``simulated=true``。
    """
    return hybrid_runtime.simulate(req.model_dump())


@app.post("/api/hybrid/sweep")
def hybrid_sweep(req: HybridSweepReq) -> dict[str, Any]:
    """扫 K × W，回答"MTP 扩窗在这台机器上是否值得"。"""
    return hybrid_runtime.sweep(req.model_dump())


@app.post("/api/hybrid/recommend")
def hybrid_recommend(req: HybridRecommendReq) -> dict[str, Any]:
    """容量规划 + 调度预览：先判断放不放得下，再估算这套调度跑多快。"""
    return hybrid_runtime.recommend(req.model_dump())


@app.post("/api/hybrid/models")
def hybrid_models(req: HybridRunReq) -> dict[str, Any]:
    """检查一个容器：层数 / 专家数 / 稠密与专家权重大小。"""
    return hybrid_runtime.inspect_model(req.model_dump())


@app.post("/api/hybrid/generate")
def hybrid_generate(req: HybridRunReq) -> dict[str, Any]:
    """真引擎生成：真权重、真 pread、真 token 循环。

    返回 ``real=true``，与仿真接口的 ``simulated=true`` 互不混用：
    这里是 2.6M 参数的字符级模型，那边是 62 层 230B 的形态估算。
    """
    return hybrid_runtime.generate(req.model_dump())


@app.post("/api/hybrid/bench")
def hybrid_bench(req: HybridBenchReq) -> dict[str, Any]:
    """同机对比 resident / stream / stream+spec（真引擎实测）。"""
    return hybrid_runtime.bench(req.model_dump())


@app.post("/api/hybrid/chat")
def hybrid_chat(req: HybridChatReq) -> dict[str, Any]:
    """Qwen2.5-0.5B-Instruct 真模型对话（runtime/qwen.py，手写前向 + KV 缓存）。

    提示词按 ChatML 拼装，与仓库自带的 runtime.chat / runtime.serve 一致；
    返回 ``real=true``，tok/s 为本机实测。
    """
    return hybrid_runtime.chat(req.model_dump())


@app.post("/api/hybrid/moe-chat")
def hybrid_moe_chat(req: HybridMoeReq) -> dict[str, Any]:
    """Qwen3.5-35B-A3B / Qwen4-35B-A3B（GPTQ-Int4）真模型对话（v1.6.0+）。

    权重需另行下载（约 24.5 GB / 67 GB），通过 QWEN35MOE_DIR / QWEN4MOE_DIR
    或 models/ 子目录发现；未找到权重时如实返回 ok=false 与缺失原因。
    """
    return hybrid_runtime.moe35_chat(req.model_dump())


@app.post("/api/hybrid/transcribe")
def hybrid_transcribe(req: HybridAsrReq) -> dict[str, Any]:
    """Whisper-tiny 真模型转写（runtime/whisper，v1.5.0+）。"""
    return hybrid_runtime.transcribe(req.model_dump())


@app.post("/api/hybrid/tts")
def hybrid_tts(req: HybridTtsReq) -> dict[str, Any]:
    """Piper VITS 真模型合成（runtime/tts，v1.5.0+），返回 wav data URI。"""
    return hybrid_runtime.tts(req.model_dump())


@app.post("/api/hybrid/image")
def hybrid_image(req: HybridImageReq) -> dict[str, Any]:
    """sd-turbo 真模型文生图（runtime/diffusion，v1.5.0+），返回 png data URI。"""
    return hybrid_runtime.text_to_image(req.model_dump())


# ===========================================================================
# LLM-as-a-Verifier — 自验证 / 概率枢轴锦标赛 best-of-N 择优（斯坦福开源框架移植）
# ===========================================================================

class VerifierConfigReq(BaseModel):
    base_url: str | None = Field(default=None, max_length=512)
    model: str | None = Field(default=None, max_length=200)
    api_key: str | None = Field(default=None, max_length=400)
    effort: str | None = Field(default=None, max_length=16)
    max_tokens: int | None = Field(default=None, ge=1024, le=65536)
    enabled: bool | None = None


class VerifierCompareReq(BaseModel):
    problem: str = Field(default="", max_length=20000)
    candidate_a: str = Field(default="", max_length=120000)
    candidate_b: str = Field(default="", max_length=120000)
    criteria: Any = None
    n_evaluations: int = 1
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None
    effort: str | None = None
    on_error: str = "tie"


class VerifierSelectReq(BaseModel):
    problem: str = Field(default="", max_length=20000)
    candidates: list[str] = Field(default_factory=list)
    criteria: Any = None
    n_evaluations: int = 2
    pivots: int = 1
    seed: int = 0
    max_workers: int = 4
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None
    effort: str | None = None
    on_error: str = "tie"


@app.get("/api/verifier/status")
def verifier_status(probe: bool = True) -> dict[str, Any]:
    """自验证择优后端状态：配置、可达性与模型列表（复用 vLLM 配置作回退）。"""
    return verifier_runtime.status(probe=probe)


@app.post("/api/verifier/config")
def verifier_config(req: VerifierConfigReq) -> dict[str, Any]:
    try:
        cfg = verifier_runtime.save_config(
            base_url=req.base_url, model=req.model, api_key=req.api_key,
            effort=req.effort, max_tokens=req.max_tokens, enabled=req.enabled,
        )
    except verifier_runtime.VerifierError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "config": cfg}


@app.post("/api/verifier/compare")
def verifier_compare(req: VerifierCompareReq) -> dict[str, Any]:
    """两条候选的细粒度成对奖励（R_a, R_b ∈ [0,1]）。"""
    return verifier_runtime.compare(
        req.problem, req.candidate_a, req.candidate_b, criteria=req.criteria,
        n_evaluations=req.n_evaluations, base_url=req.base_url, model=req.model,
        api_key=req.api_key, effort=req.effort, on_error=req.on_error,
    )


@app.post("/api/verifier/select")
def verifier_select(req: VerifierSelectReq) -> dict[str, Any]:
    """概率枢轴锦标赛：从 N 条候选中选出最优（token 消耗随 N 增长）。"""
    return verifier_runtime.select(
        req.problem, req.candidates, criteria=req.criteria,
        n_evaluations=req.n_evaluations, pivots=req.pivots, seed=req.seed,
        max_workers=req.max_workers, base_url=req.base_url, model=req.model,
        api_key=req.api_key, effort=req.effort, on_error=req.on_error,
    )


@app.post("/api/verifier/usage/reset")
def verifier_usage_reset() -> dict[str, Any]:
    return verifier_runtime.reset_usage()



@app.get("/api/engines/external-scan")
def engines_external_scan(force: bool = False) -> dict[str, Any]:
    """探测本机默认端口上的外部推理服务（vLLM / SGLang / Ollama / ComfyUI …）。

    只探各项目的官方默认地址，不扫端口；连不上就是"没在跑"。
    """
    return external_probe.scan(force=force)


@app.get("/api/vllm/status")
def vllm_status() -> dict[str, Any]:
    """vLLM / OpenAI 兼容服务状态（探活 /v1/models）。"""
    return vllm_runtime.status()


@app.post("/api/vllm/config")
def vllm_config(req: VllmConfigReq) -> dict[str, Any]:
    cfg = vllm_runtime.save_config(req.base_url, req.model, req.api_key)
    probe = vllm_runtime.list_models(timeout=8.0)
    return {"ok": True, "config": cfg, "reachable": probe["ok"],
            "models": probe["models"], "error": probe.get("error", "")}


@app.get("/api/vllm/models")
def vllm_models(base_url: str | None = None) -> dict[str, Any]:
    return vllm_runtime.list_models(base_url=base_url)


@app.post("/api/vllm/chat")
def vllm_chat(req: VllmChatReq) -> dict[str, Any]:
    try:
        return vllm_runtime.chat(
            req.messages, model=req.model, temperature=req.temperature,
            max_tokens=req.max_tokens, base_url=req.base_url,
            api_key=req.api_key, timeout=req.timeout,
        )
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"vLLM 调用失败：{e}") from e


@app.get("/api/comfyui/status")
def comfyui_status(base_url: str | None = None) -> dict[str, Any]:
    """探测 ComfyUI 是否可用，并返回系统信息。

    连不上时**返回 available=False 而不是抛 500** —— 状态探测的用途就是
    告诉用户"没连上"，抛异常会让前端拿不到任何可用信息。
    """
    url = base_url or _comfyui_base_url()
    client = _comfyui_client(url)
    try:
        stats = client.system_stats()
        return {"available": True, "base_url": url, "system": stats}
    except Exception as e:  # noqa: BLE001 — 探测失败就是"不可用"这个答案
        return {"available": False, "base_url": url, "error": str(e)}
    finally:
        client.close()


@app.get("/api/comfyui/music/templates")
def comfyui_music_templates() -> dict[str, Any]:
    """列出可用的音乐工作流模板。"""
    return {
        "templates": comfyui_music.list_templates(),
        "limits": {
            "duration_s": [comfyui_music.MIN_DURATION_S, comfyui_music.MAX_DURATION_S],
            "bpm": [comfyui_music.MIN_BPM, comfyui_music.MAX_BPM],
            "timesignature": list(comfyui_music.TIMESIGNATURES),
            "languages": list(comfyui_music.LANGUAGES),
            "keyscales": list(comfyui_music.KEYSCALES),
        },
    }


@app.post("/api/comfyui/music/build")
def comfyui_music_build(req: ComfyUIMusicReq) -> Response:
    """只构建音乐工作流，不执行。"""
    try:
        built = comfyui_music.build_music_workflow(
            req.template_id,
            tags=req.tags,
            lyrics=req.lyrics,
            duration_s=req.duration_s,
            bpm=req.bpm,
            seed=req.seed,
            steps=req.steps,
            cfg=req.cfg,
            language=req.language,
            keyscale=req.keyscale,
            timesignature=req.timesignature,
            generate_audio_codes=req.generate_audio_codes,
            shift=req.shift,
            filename_prefix=req.filename_prefix,
        )
    except comfyui_music.MusicTemplateError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return JSONResponse(built)


@app.post("/api/comfyui/music/generate")
def comfyui_music_generate(req: ComfyUIMusicReq) -> Response:
    """构建并提交音乐工作流。``wait=true`` 时同步等待结果。"""
    try:
        built = comfyui_music.build_music_workflow(
            req.template_id,
            tags=req.tags,
            lyrics=req.lyrics,
            duration_s=req.duration_s,
            bpm=req.bpm,
            seed=req.seed,
            steps=req.steps,
            cfg=req.cfg,
            language=req.language,
            keyscale=req.keyscale,
            timesignature=req.timesignature,
            generate_audio_codes=req.generate_audio_codes,
            shift=req.shift,
            filename_prefix=req.filename_prefix,
        )
    except comfyui_music.MusicTemplateError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    if req.build_only:
        return JSONResponse(built)

    client = _comfyui_client(req.base_url, req.timeout)
    try:
        prompt_id, fixes = client.submit(
            built["workflow"], fix_seeds=False, job_class="audio")
        result: dict[str, Any] = {
            "prompt_id": prompt_id,
            "seed_fixed": built["seed_fixed"] + fixes,
            "template": built["template"],
            "base_url": client.base_url,
        }
        if req.wait:
            # 注意参数名是 timeout_s（wait() 是 keyword-only）。
            # 写成 timeout= 会直接 TypeError，音乐生成的"等待完成"必然崩。
            result["result"] = client.wait(
                prompt_id,
                timeout_s=comfyui_runtime.DEFAULT_TIMEOUTS["audio"] if req.timeout is None
                else float(req.timeout),
            )
        return JSONResponse(result)
    except comfyui_runtime.ComfyUIUnavailable as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    except comfyui_runtime.ComfyUIError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    finally:
        client.close()


@app.post("/api/comfyui/submit")
def comfyui_submit(req: ComfyUISubmitReq) -> Response:
    """提交任意 ComfyUI 工作流。"""
    client = _comfyui_client(req.base_url)
    try:
        prompt_id, fixes = client.submit(
            req.workflow, fix_seeds=req.fix_seeds, job_class=req.job_class)
    except comfyui_runtime.ComfyUIUnavailable as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    except comfyui_runtime.ComfyUIError as e:
        # ComfyUI 的 400 里带着"哪个节点哪个输入不对"，必须原样透传。
        raise HTTPException(status_code=422, detail=str(e)) from e
    finally:
        client.close()
    return JSONResponse({"prompt_id": prompt_id, "seed_fixed": fixes,
                         "base_url": client.base_url})


@app.get("/api/comfyui/history/{prompt_id}")
def comfyui_history(prompt_id: str, base_url: str | None = None) -> Response:
    """查询任务结果；未完成返回 ``{"done": false}``。"""
    client = _comfyui_client(base_url)
    try:
        data = client.history(prompt_id)
    except comfyui_runtime.ComfyUIUnavailable as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    except comfyui_runtime.ComfyUIError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    finally:
        client.close()
    if data is None:
        return JSONResponse({"done": False, "prompt_id": prompt_id})
    return JSONResponse({"done": True, "prompt_id": prompt_id, "result": data})


@app.get("/api/comfyui/queue")
def comfyui_queue(base_url: str | None = None) -> Response:
    client = _comfyui_client(base_url)
    try:
        return JSONResponse(client.queue())
    except comfyui_runtime.ComfyUIUnavailable as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    finally:
        client.close()


@app.post("/api/comfyui/free")
def comfyui_free(base_url: str | None = None,
                 unload_models: bool = True,
                 free_memory: bool = True) -> Response:
    """释放 ComfyUI 显存。连续跑不同模型不释放会 OOM。"""
    client = _comfyui_client(base_url)
    try:
        ok = client.free(unload_models=unload_models, free_memory=free_memory)
    except comfyui_runtime.ComfyUIUnavailable as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    finally:
        client.close()
    return JSONResponse({"freed": bool(ok)})


# ---------------------------------------------------------------------------
# ComfyUI 图片生成（SD1.5 / SDXL 文生图，v4.15.0）
# ---------------------------------------------------------------------------

class ComfyUIImageReq(BaseModel):
    template_id: str = "sd15-txt2img"
    ckpt_name: str = ""
    prompt: str = ""
    negative_prompt: str | None = None
    steps: int | None = None
    cfg: float | None = None
    sampler_name: str | None = None
    scheduler: str | None = None
    width: int | None = None
    height: int | None = None
    batch_size: int = 1
    seed: int = 0
    filename_prefix: str = "image/kevrai"
    base_url: str | None = None
    wait: bool = False
    timeout: float | None = None
    include_images: bool = True


@app.get("/api/comfyui/checkpoints")
def comfyui_checkpoints(base_url: str | None = None) -> dict[str, Any]:
    """列出 ComfyUI 中可用的 checkpoint 文件名（供前端下拉选择）。"""
    url = base_url or _comfyui_base_url()
    client = _comfyui_client(url)
    try:
        info = client.object_info("CheckpointLoaderSimple")
    except Exception as e:  # noqa: BLE001 — 探测失败就是"不可用"
        return {"available": False, "checkpoints": [], "base_url": url, "error": str(e)}
    finally:
        client.close()
    names: list[str] = []
    node = (info or {}).get("CheckpointLoaderSimple", {})
    required = node.get("input", {}).get("required", {})
    ckpt_field = required.get("ckpt_name")
    # ComfyUI 的下拉字段是 [["a.safetensors", ...], {tooltip...}]
    if isinstance(ckpt_field, list) and ckpt_field and isinstance(ckpt_field[0], list):
        names = [str(x) for x in ckpt_field[0] if isinstance(x, (str, int, float))]
    return {"available": True, "base_url": url, "checkpoints": names}


@app.get("/api/comfyui/image/templates")
def comfyui_image_templates() -> dict[str, Any]:
    """列出图片模板及其默认参数（前端直接据此渲染表单）。"""
    return {"templates": comfyui_image.list_templates()}


@app.post("/api/comfyui/image/build")
def comfyui_image_build(req: ComfyUIImageReq) -> Response:
    """只构建文生图工作流，不执行（拿去自己改节点 / 存档）。"""
    try:
        built = comfyui_image.build_image_workflow(
            req.template_id, ckpt_name=req.ckpt_name, prompt=req.prompt,
            negative_prompt=req.negative_prompt, steps=req.steps, cfg=req.cfg,
            sampler_name=req.sampler_name, scheduler=req.scheduler,
            width=req.width, height=req.height, batch_size=req.batch_size,
            seed=req.seed, filename_prefix=req.filename_prefix,
        )
    except comfyui_image.ImageTemplateError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return JSONResponse(built)


def _history_images_to_data_urls(
    client: comfyui_runtime.ComfyUIClient, entry: dict[str, Any]
) -> list[dict[str, Any]]:
    """把 ComfyUI history 里 SaveImage 的产物下载并转成 data URL，前端可直接 <img>。"""
    out: list[dict[str, Any]] = []
    outputs = (entry or {}).get("outputs") or {}
    for _node_id, node_out in outputs.items():
        for img in (node_out or {}).get("images") or []:
            fn = img.get("filename")
            if not fn:
                continue
            sf = img.get("subfolder", "") or ""
            tp = img.get("type", "output") or "output"
            try:
                data = client.download_output(fn, sf, tp)
                b64 = base64.b64encode(data).decode("ascii")
                out.append({
                    "filename": fn, "subfolder": sf, "type": tp,
                    "url": client.view_url(fn, sf, tp),
                    "data_url": f"data:image/png;base64,{b64}",
                })
            except Exception as e:  # noqa: BLE001 — 单张取失败不拖垮整批
                out.append({"filename": fn, "subfolder": sf, "type": tp, "error": str(e)})
    return out


@app.websocket("/ws/comfyui/generate")
async def ws_comfyui_generate(websocket: WebSocket) -> None:
    """流式文生图：提交后逐帧把采样进度推给前端，完成时推最终图。

    消息协议（双向 JSON）：
      前端 → 后端：{...build_image_workflow 的参数...}
      后端 → 前端：{type:"submitted", prompt_id}
                   {type:"progress", step, max}   每步采样进度
                   {type:"done", images:[...]}    完成
                   {type:"error", message}
    """
    if not await _ws_authorize(websocket):
        return
    await websocket.accept()
    try:
        req = await websocket.receive_json()
    except Exception as e:  # noqa: BLE001
        await websocket.send_json({"type": "error", "message": f"参数解析失败：{e}"})
        return

    client: comfyui_runtime.ComfyUIClient | None = None
    try:
        built = await asyncio.to_thread(
            comfyui_image.build_image_workflow,
            req.get("template_id") or "sd15-txt2img",
            ckpt_name=req.get("ckpt_name"),
            prompt=req.get("prompt", ""),
            negative_prompt=req.get("negative_prompt"),
            steps=req.get("steps", 20),
            cfg=req.get("cfg", 7.0),
            sampler_name=req.get("sampler_name"),
            scheduler=req.get("scheduler"),
            width=req.get("width", 512),
            height=req.get("height", 512),
            batch_size=req.get("batch_size", 1),
            seed=req.get("seed", -1),
            filename_prefix=req.get("filename_prefix", "kevrai"),
        )
        client = _comfyui_client(req.get("base_url"), req.get("timeout") or 30.0)
        prompt_id, _fixes = await asyncio.to_thread(
            client.submit, built["workflow"], fix_seeds=False, job_class="image"
        )
        await websocket.send_json({"type": "submitted", "prompt_id": prompt_id})

        # 连 ComfyUI 自身的 WS，转发采样进度；它在 node=null 时表示本次跑完。
        import websockets  # noqa: PLC0415 — 延迟 import，避免启动开销

        ws_url = client.base_url.replace("http://", "ws://").replace("https://", "wss://")
        async with websockets.connect(f"{ws_url}/ws?clientId={client.client_id}",
                                      open_timeout=20) as cws:
            async for raw in cws:
                try:
                    msg = json.loads(raw)
                except Exception:  # noqa: S112, BLE001 — 非 JSON 心跳包忽略
                    continue
                mtype = msg.get("type")
                if mtype == "progress":
                    d = msg.get("data") or {}
                    await websocket.send_json({
                        "type": "progress",
                        "step": d.get("value", 0), "max": d.get("max", 1),
                    })
                elif mtype == "executing" and (msg.get("data") or {}).get("node") is None:
                    break

        entry = await asyncio.to_thread(client.wait, prompt_id)
        images = await asyncio.to_thread(_history_images_to_data_urls, client, entry)
        await websocket.send_json({"type": "done", "images": images, "params": built["params"]})
    except comfyui_runtime.ComfyUIUnavailable as e:
        await websocket.send_json({"type": "error", "message": f"连不上 ComfyUI：{e}"})
    except Exception as e:  # noqa: BLE001 — 任何错误都推给前端，不让连接静默死掉
        await websocket.send_json({"type": "error", "message": str(e)[:400]})
    finally:
        if client is not None:
            with contextlib.suppress(Exception):
                client.close()

@app.post("/api/comfyui/image/generate")
def comfyui_image_generate(req: ComfyUIImageReq) -> Response:
    """构建并提交文生图；wait=true 时同步等待并取回图片。"""
    try:
        built = comfyui_image.build_image_workflow(
            req.template_id, ckpt_name=req.ckpt_name, prompt=req.prompt,
            negative_prompt=req.negative_prompt, steps=req.steps, cfg=req.cfg,
            sampler_name=req.sampler_name, scheduler=req.scheduler,
            width=req.width, height=req.height, batch_size=req.batch_size,
            seed=req.seed, filename_prefix=req.filename_prefix,
        )
    except comfyui_image.ImageTemplateError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    client = _comfyui_client(req.base_url, req.timeout)
    try:
        prompt_id, fixes = client.submit(
            built["workflow"], fix_seeds=False, job_class="image")
        result: dict[str, Any] = {
            "prompt_id": prompt_id,
            "seed_fixed": built["seed_fixed"] + fixes,
            "template": built["template"],
            "params": built["params"],
            "base_url": client.base_url,
        }
        if req.wait:
            timeout_s = (
                comfyui_runtime.DEFAULT_TIMEOUTS["image"]
                if req.timeout is None else float(req.timeout)
            )
            entry = client.wait(prompt_id, timeout_s=timeout_s)
            if req.include_images:
                result["images"] = _history_images_to_data_urls(client, entry)
            result["history"] = entry
        return JSONResponse(result)
    except comfyui_runtime.ComfyUIUnavailable as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    except comfyui_runtime.ComfyUIError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    finally:
        client.close()


@app.get("/api/comfyui/view")
def comfyui_view(
    filename: str, subfolder: str = "",
    type: str = "output", base_url: str | None = None,
) -> Response:
    """代理取 ComfyUI 产出图，避免渲染进程直连 8188 的跨域 / 地址问题。"""
    client = _comfyui_client(base_url)
    try:
        data = client.download_output(filename, subfolder, type)
    except comfyui_runtime.ComfyUIError as e:
        raise HTTPException(status_code=502, detail=str(e)) from e
    finally:
        client.close()
    return Response(content=data, media_type="image/png")


# ---------------------------------------------------------------------------
# Piper lightweight neural TTS (v3.19.0)
# ---------------------------------------------------------------------------


def _piper_manager(request: Request) -> piper_runtime.PiperManager:
    mgr = getattr(request.app.state, "piper", None)
    if mgr is None:
        mgr = piper_runtime.PiperManager(APP_ROOT)
        request.app.state.piper = mgr
    return mgr


class PiperSynthReq(BaseModel):
    voice_id: str = "en_US-lessac-medium"
    text: str
    length_scale: float | None = 1.0
    use_cuda: bool = False
    # 声音克隆（Chatterbox）专用；Piper/Kokoro 忽略这两个字段。
    reference_audio: str | None = None
    exaggeration: float = 0.5
    cfg_weight: float = 0.5


# --- Ming-3.0 TTS（MNN，CPU 友好，语气控制）----------------------------------

class MingTTSReq(BaseModel):
    text: str
    precision: str = "int8"
    instruction: str | None = None
    seed: int = 0


@app.post("/api/tts-ming/synthesize")
def ming_tts_synthesize_route(req: MingTTSReq) -> Response:
    try:
        data = ming_tts_runtime.synthesize(
            req.text, data_root=APP_ROOT, precision=req.precision,
            instruction=req.instruction, seed=req.seed,
        )
    except ming_tts_runtime.MingTTSError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    return Response(content=data, media_type="audio/wav")

@app.get("/api/tts-piper/capabilities")
def piper_capabilities_route() -> dict[str, Any]:
    return piper_runtime.capabilities(APP_ROOT)


@app.post("/api/tts-piper/synthesize")
def piper_synthesize_route(
    request: Request, req: PiperSynthReq
) -> Response:
    mgr = _piper_manager(request)
    try:
        if piper_runtime.is_kokoro_voice(req.voice_id):
            return JSONResponse(
                mgr.synthesize_kokoro(req.voice_id, req.text)
            )
        if piper_runtime.is_chatterbox_voice(req.voice_id):
            return JSONResponse(
                mgr.synthesize_chatterbox(
                    req.voice_id,
                    req.text,
                    reference_audio=req.reference_audio,
                    exaggeration=req.exaggeration,
                    cfg_weight=req.cfg_weight,
                )
            )
        return JSONResponse(
            mgr.synthesize(
                req.voice_id,
                req.text,
                length_scale=req.length_scale,
                use_cuda=req.use_cuda,
            )
        )
    except piper_runtime.PiperError as e:
        code = 503 if isinstance(e, piper_runtime.PiperEngineMissing) else (
            400 if isinstance(e, piper_runtime.PiperParamError) else 422)
        raise HTTPException(status_code=code, detail=str(e)) from e


# --- 声音克隆档案（Chatterbox 参考音频）------------------------------------

@app.get("/api/tts-piper/clones")
def piper_list_clones_route() -> dict[str, Any]:
    """列出已保存的克隆音色档案。"""
    return {"voices": piper_runtime.list_cloned_voices(APP_ROOT)}


@app.post("/api/tts-piper/clones")
async def piper_upload_clone_route(
    name: str,
    file: UploadFile = File(...),  # noqa: B008 — FastAPI DI pattern
) -> Response:
    """上传一份参考音频，保存为可复用的克隆档案。"""
    suffix = Path(file.filename or "").suffix or ".wav"
    data = await file.read()
    try:
        saved = piper_runtime.save_reference_sample(APP_ROOT, name, data, suffix)
    except piper_runtime.PiperParamError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return JSONResponse(saved)


@app.delete("/api/tts-piper/clones/{name}")
def piper_delete_clone_route(name: str) -> dict[str, Any]:
    """删除一份克隆档案。"""
    try:
        removed = piper_runtime.delete_reference_sample(APP_ROOT, name)
    except piper_runtime.PiperParamError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    if not removed:
        raise HTTPException(status_code=404, detail=f"clone not found: {name}")
    return {"removed": True, "name": name}


@app.get("/api/tts-piper/stream")
def piper_stream_route(job_id: str) -> FileResponse:
    # Hard-bound to data_root/tts/{piper,chatterbox}/<job_id>.wav to prevent
    # traversal. 两个目录都要查：chatterbox 的克隆产物落在自己的子目录，
    # 只查 piper 会让克隆出来的音频永远 404，而错误信息还指不到原因。
    if not re.fullmatch(r"[A-Za-z0-9._-]+", job_id):
        raise HTTPException(status_code=400, detail="bad job id")
    for sub in ("piper", "chatterbox", "kokoro"):
        tts_root = (APP_ROOT / "tts" / sub).resolve()
        target = (tts_root / f"{job_id}.wav").resolve()
        if str(target).startswith(str(tts_root)) and target.is_file():
            return FileResponse(target, media_type="audio/wav", filename=target.name)
    raise HTTPException(status_code=404, detail="audio not found")


# ---------------------------------------------------------------------------
# Generic transformers multimodal (image + text) chat
# ---------------------------------------------------------------------------

def _multimodal_manager(request: Request) -> multimodal_runtime.MultimodalManager:
    mgr = getattr(request.app.state, "multimodal", None)
    if mgr is None:
        mgr = multimodal_runtime.MultimodalManager(APP_ROOT)
        request.app.state.multimodal = mgr
    return mgr


class MultimodalChatReq(BaseModel):
    model: str = ""
    # OpenAI-style messages; content may be a string or a list of parts
    # (type=text / image_url).
    messages: list[dict[str, Any]] = []
    max_tokens: int | None = 512
    stream: bool = False


class MultimodalImageReq(BaseModel):
    model: str = "janus-pro-7b"
    prompt: str = ""
    image_path: str = ""
    strength: float = 0.75
    guidance_scale: float = 5.0
    seed: int | None = None
    num_images: int = 1
    do_sample: bool = False
    width: int = 512
    height: int = 512
    num_inference_steps: int = 20
    allow_any_diffusers: bool = False


class LocalVideoReq(BaseModel):
    model: str = ""
    prompt: str = ""
    image_path: str | None = None
    width: int = 512
    height: int = 512
    num_frames: int = 16
    fps: int = 8
    num_inference_steps: int = 20
    guidance_scale: float = 5.0
    seed: int | None = None
    output_format: str = "mp4"


class LocalAudioReq(BaseModel):
    model: str = ""
    prompt: str = ""
    duration_s: float = 10.0
    num_inference_steps: int = 50
    guidance_scale: float = 3.0
    seed: int | None = None


class LocalTTSReq(BaseModel):
    model: str = ""
    text: str = ""
    speaker: str = ""
    language: str = ""
    instruct: str = ""
    reference_audio: str = ""
    reference_text: str = ""


class LocalAudioChatReq(BaseModel):
    model: str = ""
    audio_path: str = ""
    question: str = ""


class LocalDiarizeReq(BaseModel):
    model: str = ""
    audio_path: str = ""


class LocalDecideReq(BaseModel):
    model: str = ""
    text: str = ""
    labels: dict[str, list[str]] | None = None
    questions: dict[str, Any] | None = None


async def _extract_multimodal(
    messages: list[dict[str, Any]],
) -> tuple[str, list[dict[str, str]], list[str], list[str]]:
    """Parse OpenAI-style messages into (prompt, hist, images, temp_files)."""
    history: list[dict[str, str]] = []
    images: list[str] = []
    created: list[str] = []
    for msg in messages:
        role = str(msg.get("role", "user"))
        content = msg.get("content")
        text_parts: list[str] = []
        if isinstance(content, list):
            for part in content:
                if not isinstance(part, dict):
                    continue
                ptype = str(part.get("type", ""))
                if ptype == "text":
                    text_parts.append(str(part.get("text", "") or ""))
                elif ptype == "image_url":
                    url = part.get("image_url")
                    if isinstance(url, dict):
                        url = url.get("url", "")
                    img = await _media_to_local(str(url or ""), "image", created)
                    if img:
                        images.append(img)
            content = "\n".join(text_parts) if text_parts else ""
        content = str(content or "").strip()
        if not content:
            continue
        history.append({
            "role": role if role in ("user", "assistant") else "user",
            "content": content,
        })
    if not history and not images:
        for p in created:
            with contextlib.suppress(OSError):
                os.unlink(p)
        raise HTTPException(status_code=400, detail="messages 中没有可用内容")
    prompt = history[-1]["content"] if history else ""
    return prompt, history[:-1], images, created


def _cleanup_temp(paths: list[str]) -> None:
    for p in paths:
        with contextlib.suppress(OSError):
            os.unlink(p)


class OcrRecognizeReq(BaseModel):
    image_path: str = ""
    image_b64: str = ""
    language: str = "ch"
    det_model: str = ""
    rec_model: str = ""


@app.get("/api/ocr/capabilities")
def ocr_capabilities_route() -> dict[str, Any]:
    """RapidOCR (PP-OCRv6 ONNX) capability probe."""
    installed = False
    version: str | None = None
    error = ""
    try:
        from importlib import metadata

        import rapidocr  # noqa: F401
        version = metadata.version("rapidocr")
        installed = True
    except Exception as e:  # noqa: BLE001
        error = f"{type(e).__name__}: {e}"
    return {
        "engine": "rapidocr", "installed": installed, "version": version,
        "error": error, "languages": ["ch", "en"],
        "models": ["PP-OCRv6_det_small", "ch_ppocr_mobile_v2.0_cls_mobile",
                   "PP-OCRv6_rec_small"],
        "note": "RapidOCR 对中英混排、扫描件与截图均可识别；复杂版面只返回文本行。",
    }


@app.post("/api/ocr/recognize")
def ocr_recognize_route(request: Request, req: OcrRecognizeReq) -> dict[str, Any]:
    import base64
    from pathlib import Path as _Path

    if req.image_b64:
        try:
            raw = base64.b64decode(req.image_b64.split(",", 1)[-1])
        except Exception as e:  # noqa: BLE001
            raise HTTPException(status_code=400, detail=f"image_b64 解码失败：{e}") from e
    elif req.image_path:
        p = _Path(req.image_path).expanduser()
        if not p.is_file():
            raise HTTPException(status_code=400, detail=f"图片不存在：{p}")
        raw = p.read_bytes()
    else:
        raise HTTPException(status_code=400, detail="image_path 与 image_b64 至少提供一项")
    mgr = getattr(request.app.state, "ocr", None) or ocr_runtime.OCRManager(APP_ROOT)
    try:
        if req.det_model or req.rec_model:
            if not (req.det_model and req.rec_model):
                raise HTTPException(
                    status_code=400,
                    detail="PP-OCRv6 需要 det_model 与 rec_model 同时提供",
                )
            text = mgr.extract_custom(raw, req.det_model, req.rec_model)
        else:
            text = mgr.extract(raw)
    except ocr_runtime.OCREngineMissing as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    except ocr_runtime.OCRParamError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=422, detail=f"OCR 失败：{e}") from e
    return {"ok": True, "text": text, "chars": len(text), "engine": "rapidocr",
            "language": req.language}


@app.get("/api/multimodal/capabilities")
def multimodal_capabilities_route() -> dict[str, Any]:
    return multimodal_runtime.capabilities(APP_ROOT)


@app.post("/api/multimodal/chat")
async def multimodal_chat_route(
    request: Request, req: MultimodalChatReq
) -> Response:
    if not req.messages:
        raise HTTPException(status_code=400, detail="messages 不能为空")
    prompt, hist, images, created = await _extract_multimodal(req.messages)
    mgr = _multimodal_manager(request)
    model_id = req.model or "smolvlm-256"
    max_tokens = req.max_tokens or 512

    if req.stream:
        def gen():
            try:
                for delta in mgr.chat_stream(
                    model_id, prompt, hist, images, max_tokens
                ):
                    chunk = {
                        "id": f"chatcmpl-{uuid.uuid4().hex[:12]}",
                        "object": "chat.completion.chunk",
                        "created": int(time.time()),
                        "model": model_id,
                        "choices": [{"index": 0,
                                     "delta": {"content": delta},
                                     "finish_reason": None}],
                    }
                    yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"
                final = {
                    "id": f"chatcmpl-{uuid.uuid4().hex[:12]}",
                    "object": "chat.completion.chunk",
                    "created": int(time.time()),
                    "model": model_id,
                    "choices": [{"index": 0, "delta": {},
                                 "finish_reason": "stop"}],
                }
                yield f"data: {json.dumps(final, ensure_ascii=False)}\n\n"
                # [DONE] is a success terminator: never emit it from `finally`.
                yield "data: [DONE]\n\n"
            except multimodal_runtime.MultimodalError as e:
                etype = "engine_missing" if isinstance(
                    e, multimodal_runtime.MultimodalEngineMissing) else (
                    "invalid_request" if isinstance(
                        e, multimodal_runtime.MultimodalParamError)
                    else "model_error")
                log.exception("SSE multimodal stream failed")
                yield "event: error\n" + f"data: {json.dumps({'error': {'message': str(e), 'type': etype}})}\n\n"
                return
            finally:
                _cleanup_temp(created)

        return StreamingResponse(
            gen(), media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    try:
        res = await asyncio.to_thread(
            mgr.chat, model_id, prompt, hist, images, max_tokens
        )
    except multimodal_runtime.MultimodalEngineMissing as e:
        _cleanup_temp(created)
        raise HTTPException(status_code=503, detail=str(e)) from e
    except multimodal_runtime.MultimodalParamError as e:
        _cleanup_temp(created)
        raise HTTPException(status_code=400, detail=str(e)) from e
    except multimodal_runtime.MultimodalError as e:
        _cleanup_temp(created)
        raise HTTPException(status_code=422, detail=str(e)) from e
    _cleanup_temp(created)
    return JSONResponse({
        "id": f"chatcmpl-{uuid.uuid4().hex[:12]}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model_id,
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": res.get("text", "")},
            "finish_reason": "stop",
        }],
        "kevrai": {
            "elapsed_s": res.get("elapsed_s"),
            "multimodal": bool(res.get("multimodal")),
        },
    })


class LocalTransformersChatReq(BaseModel):
    model: str = ""
    question: str = ""
    system: str = ""
    max_new_tokens: int = 512


@app.post("/api/local/transformers/chat")
async def local_transformers_chat(
    request: Request, req: LocalTransformersChatReq
) -> JSONResponse:
    """Run a downloaded HF causal-LM directory through Transformers.

    This closes the "transformers engine downloads but has no load endpoint"
    gap for the catalog's non-GGUF LLMs. The model argument accepts either a
    catalog repo id or an absolute local directory registered by the download
    watcher.
    """
    model = (req.model or "").strip()
    question = (req.question or "").strip()
    if not model:
        raise HTTPException(status_code=400, detail="model required")
    if not question:
        raise HTTPException(status_code=400, detail="question required")
    if not (1 <= int(req.max_new_tokens) <= 4096):
        raise HTTPException(status_code=400, detail="max_new_tokens must be 1..4096")
    mgr = getattr(request.app.state, "local_chat", None)
    if mgr is None:
        mgr = TextBrainManager(APP_ROOT)
        request.app.state.local_chat = mgr
    try:
        answer = await asyncio.to_thread(
            mgr.answer,
            model,
            question,
            system=req.system,
            max_new_tokens=int(req.max_new_tokens),
        )
    except BrainEngineMissing as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    except BrainParamError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except BrainModelError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return JSONResponse({
        "model": model, "answer": answer,
        "engine": "transformers",
    })


@app.post("/api/local/video")
async def local_video(request: Request, req: LocalVideoReq) -> JSONResponse:
    """Generate MP4/GIF with any downloaded diffusers video pipeline."""
    model = (req.model or "").strip()
    if not model:
        raise HTTPException(status_code=400, detail="model required")
    try:
        result = await asyncio.to_thread(
            media_runtime.generate_video,
            model, req.prompt,
            image_path=req.image_path,
            width=req.width, height=req.height,
            num_frames=req.num_frames, fps=req.fps,
            num_inference_steps=req.num_inference_steps,
            guidance_scale=req.guidance_scale, seed=req.seed,
            output_format=req.output_format,
            output_dir=APP_ROOT / "outputs" / "media",
        )
    except media_runtime.MediaEngineMissing as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    except media_runtime.MediaParamError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=422, detail=str(e)[:500]) from e
    return JSONResponse(result)


@app.post("/api/local/audio")
async def local_audio(request: Request, req: LocalAudioReq) -> JSONResponse:
    """Generate WAV with any downloaded diffusers audio pipeline."""
    model = (req.model or "").strip()
    if not model:
        raise HTTPException(status_code=400, detail="model required")
    try:
        result = await asyncio.to_thread(
            media_runtime.generate_audio,
            model, req.prompt,
            duration_s=req.duration_s,
            num_inference_steps=req.num_inference_steps,
            guidance_scale=req.guidance_scale, seed=req.seed,
            output_dir=APP_ROOT / "outputs" / "media",
        )
    except media_runtime.MediaEngineMissing as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    except media_runtime.MediaParamError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=422, detail=str(e)[:500]) from e
    return JSONResponse(result)


def _raise_special(e: Exception) -> None:
    """Translate specialized-adapter errors into actionable HTTP codes."""
    if isinstance(e, special_runtime.SpecialEngineMissing):
        raise HTTPException(status_code=503, detail=str(e)) from e
    if isinstance(e, special_runtime.SpecialParamError):
        raise HTTPException(status_code=400, detail=str(e)) from e
    if isinstance(e, special_runtime.SpecialModelError):
        raise HTTPException(status_code=422, detail=str(e)) from e
    raise HTTPException(status_code=422, detail=str(e)[:500]) from e


@app.post("/api/local/tts")
async def local_tts(req: LocalTTSReq) -> JSONResponse:
    """Synthesize speech with MOSS / Dots / VoxCPM / Qwen3-TTS / Transformers."""
    try:
        result = await asyncio.to_thread(
            special_runtime.synthesize,
            req.model, req.text,
            output_dir=APP_ROOT / "outputs" / "tts",
            speaker=req.speaker, language=req.language,
            instruct=req.instruct, reference_audio=req.reference_audio,
            reference_text=req.reference_text,
        )
    except Exception as e:  # noqa: BLE001
        _raise_special(e)
    return JSONResponse(result)


@app.post("/api/local/superres")
async def local_superres(
    file: UploadFile = File(...),  # noqa: B008 — FastAPI DI pattern
    model: str = Form(...),
    outscale: int = Form(4),
) -> JSONResponse:
    """Upscale an uploaded image with a local Real-ESRGAN RRDB checkpoint."""
    data = await file.read()
    try:
        result = await asyncio.to_thread(
            special_runtime.upscale, model, data, outscale=outscale
        )
    except Exception as e:  # noqa: BLE001
        _raise_special(e)
    return JSONResponse(result)


@app.post("/api/local/vision/faces")
async def local_faces(
    file: UploadFile = File(...),  # noqa: B008 — FastAPI DI pattern
    model_dir: str = Form(...),
) -> JSONResponse:
    """Run InsightFace buffalo_l on an uploaded image."""
    data = await file.read()
    try:
        result = await asyncio.to_thread(
            special_runtime.faces, model_dir, data
        )
    except Exception as e:  # noqa: BLE001
        _raise_special(e)
    return JSONResponse(result)


@app.post("/api/local/vision/detect")
async def local_detect(
    file: UploadFile = File(...),  # noqa: B008 — FastAPI DI pattern
    model: str = Form(...),
    conf: float = Form(0.25),
) -> JSONResponse:
    """Run a YOLOv10 checkpoint on an uploaded image."""
    data = await file.read()
    try:
        result = await asyncio.to_thread(
            special_runtime.detect, model, data, conf=conf
        )
    except Exception as e:  # noqa: BLE001
        _raise_special(e)
    return JSONResponse(result)


@app.post("/api/local/audio/chat")
async def local_audio_chat(req: LocalAudioChatReq) -> JSONResponse:
    try:
        result = await asyncio.to_thread(
            special_runtime.audio_chat, req.model, req.audio_path, req.question
        )
    except Exception as e:  # noqa: BLE001
        _raise_special(e)
    return JSONResponse(result)


@app.post("/api/local/audio/diarize")
async def local_diarize(req: LocalDiarizeReq) -> JSONResponse:
    try:
        result = await asyncio.to_thread(
            special_runtime.diarize, req.model, req.audio_path
        )
    except Exception as e:  # noqa: BLE001
        _raise_special(e)
    return JSONResponse(result)


@app.post("/api/local/decide")
async def local_decide(req: LocalDecideReq) -> JSONResponse:
    try:
        if "laya" in (req.model or "").lower():
            result = await asyncio.to_thread(
                special_runtime.laya_decide,
                req.model, req.text, req.questions,
            )
        else:
            result = await asyncio.to_thread(
                special_runtime.decide,
                req.model, req.text, req.labels,
            )
    except Exception as e:  # noqa: BLE001
        _raise_special(e)
    return JSONResponse(result)


@app.post("/api/multimodal/generate-image")
async def multimodal_generate_image_route(
    request: Request, req: MultimodalImageReq
) -> JSONResponse:
    if not (req.prompt or "").strip() and not (req.image_path or "").strip():
        raise HTTPException(status_code=400, detail="prompt 不能为空（图生图可只给图片）")
    mgr = _multimodal_manager(request)
    try:
        res = await asyncio.to_thread(
            mgr.generate_image, req.model, req.prompt,
            image_path=req.image_path, strength=req.strength,
            guidance_scale=req.guidance_scale, seed=req.seed,
            num_images=req.num_images, do_sample=req.do_sample,
            width=req.width, height=req.height,
            num_inference_steps=req.num_inference_steps,
            allow_any_diffusers=req.allow_any_diffusers,
        )
    except multimodal_runtime.MultimodalEngineMissing as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    except multimodal_runtime.MultimodalParamError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except multimodal_runtime.MultimodalError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e

    outdir = APP_ROOT / "generated" / "multimodal"
    outdir.mkdir(parents=True, exist_ok=True)
    import base64
    import io

    stamp = time.strftime("%Y%m%d-%H%M%S")
    items: list[dict[str, Any]] = []
    for idx, img in enumerate(res.get("images", [])):
        name = f"{stamp}-{idx}.png"
        img.save(outdir / name, format="PNG")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        data_url = (
            "data:image/png;base64,"
            + base64.b64encode(buf.getvalue()).decode("ascii")
        )
        items.append({"file": name, "data_url": data_url})
    return JSONResponse({
        "model": req.model,
        "repo": res.get("repo"),
        "count": len(items),
        "elapsed_s": res.get("elapsed_s"),
        "output_dir": str(outdir),
        "images": items,
    })


def _music_manager(request: Request) -> music_runtime.MusicManager:
    mgr = getattr(request.app.state, "music", None)
    if mgr is None:
        mgr = music_runtime.MusicManager(APP_ROOT)
        request.app.state.music = mgr
    return mgr


class MusicGenReq(BaseModel):
    model: str = "musicgen-small"
    prompt: str = ""
    lyrics: str = ""
    duration_s: float = 15.0
    guidance_scale: float = 3.0
    seed: int | None = None
    do_sample: bool = True


@app.get("/api/music/capabilities")
def music_capabilities(request: Request) -> dict[str, Any]:
    return music_runtime.capabilities(APP_ROOT)


@app.post("/api/music/generate")
async def music_generate_route(
    request: Request, req: MusicGenReq
) -> JSONResponse:
    if not (req.prompt or "").strip():
        raise HTTPException(status_code=400, detail="prompt 不能为空")
    mgr = _music_manager(request)
    outdir = APP_ROOT / "generated" / "music"
    outdir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out_path = outdir / f"{stamp}.wav"
    try:
        res = await asyncio.to_thread(
            mgr.generate_to_file,
            req.model,
            req.prompt,
            out_path,
            duration_s=req.duration_s,
            guidance_scale=req.guidance_scale,
            seed=req.seed,
            do_sample=req.do_sample,
            lyrics=req.lyrics,
        )
    except music_runtime.MusicEngineMissing as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    except music_runtime.MusicParamError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except music_runtime.MusicError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e

    import base64

    audio_path = Path(res["audio_path"])
    data_url = (
        "data:audio/wav;base64,"
        + base64.b64encode(audio_path.read_bytes()).decode("ascii")
    )
    return JSONResponse({
        "model": req.model,
        "repo": res.get("repo"),
        "file": audio_path.name,
        "output_dir": str(outdir),
        "audio_path": str(audio_path),
        "sampling_rate": res.get("sampling_rate"),
        "duration_s": res.get("requested_s"),
        "elapsed_s": res.get("elapsed_s"),
        "data_url": data_url,
    })


async def _run_multipart_asr(
    request: Request, *, file: UploadFile, model: str, language: str | None,
    task: str, response_format: str, temperature: float, beam_size: int,
    vad_filter: bool, word_timestamps: bool,
) -> Response:
    if not file or not file.filename:
        raise HTTPException(status_code=400, detail="audio file required")
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="empty audio file")
    mgr = _asr_manager(request)
    try:
        result = mgr.transcribe(
            model, data, language=language, task=task, beam_size=beam_size,
            temperature=temperature, vad_filter=vad_filter,
            word_timestamps=word_timestamps,
        )
        body, media = asr_runtime.render_response(result, response_format)
    except asr_runtime.AsrError as e:
        raise HTTPException(status_code=_asr_status_for(e), detail=str(e)) from e
    return Response(content=body, media_type=media)


@app.post("/v1/audio/transcriptions")
async def asr_transcriptions(
    request: Request,
    file: UploadFile = File(...),  # noqa: B008 — FastAPI dependency-injection pattern
    model: str = Form(...),
    language: str | None = Form(None),
    prompt: str | None = Form(None),  # accepted for API compatibility
    response_format: str = Form("json"),
    temperature: float = Form(0.0),
    beam_size: int = Form(5),
    vad_filter: bool = Form(True),
    word_timestamps: bool = Form(False),
) -> Response:
    return await _run_multipart_asr(
        request, file=file, model=model, language=language, task="transcribe",
        response_format=response_format, temperature=temperature,
        beam_size=beam_size, vad_filter=vad_filter,
        word_timestamps=word_timestamps,
    )


@app.post("/v1/audio/translations")
async def asr_translations(
    request: Request,
    file: UploadFile = File(...),  # noqa: B008 — FastAPI dependency-injection pattern
    model: str = Form(...),
    prompt: str | None = Form(None),  # noqa: ARG001 — API compatibility
    response_format: str = Form("json"),
    temperature: float = Form(0.0),
    beam_size: int = Form(5),
    vad_filter: bool = Form(True),
    word_timestamps: bool = Form(False),
) -> Response:
    return await _run_multipart_asr(
        request, file=file, model=model, language=None, task="translate",
        response_format=response_format, temperature=temperature,
        beam_size=beam_size, vad_filter=vad_filter,
        word_timestamps=word_timestamps,
    )


# ===========================================================================
# v2.7.0 — Kevrai Agent (general-purpose AI agent layer)
# ===========================================================================
# Inspired by OpenClaw's agent architecture (gateway + runtime, pluggable
# tools, local memory, model-agnostic routing) but customised for Kevrai
# Omni's local model-management context. The agent runs in the sidecar,
# uses the local MNN LLM for reasoning when available, and falls back to a
# deterministic rule-based mode when no LLM is loaded. Complements the
# existing /v1/* OpenAI-compatible endpoints (which let external agents like
# OpenClaw call Kevrai's local models).

_AGENT_SINGLETON: dict[str, Any] = {}
# Guards the lazy first-time build of the agent singleton. The sync /api/agent/*
# endpoints run in the FastAPI thread-pool; two concurrent first-callers used to
# both miss the cache and each build an Agent (opening a second sqlite
# memory connection + skill manager), the loser's object orphaned — a resource
# leak and inconsistent in-memory state. Double-checked locking keeps the fast
# path lock-free.
_AGENT_INIT_LOCK = threading.Lock()


def _get_agent(request: Request):
    """Lazily build and cache the agent singleton for this sidecar instance."""
    if "agent" in _AGENT_SINGLETON:
        return _AGENT_SINGLETON["agent"]
    with _AGENT_INIT_LOCK:
        # Re-check under the lock: another thread may have built it already.
        if "agent" in _AGENT_SINGLETON:
            return _AGENT_SINGLETON["agent"]
        from .agent import Agent, AgentMemory, ModelRouter, ToolContext, skill_hub
        from .agent.tools import build_skill_manager
        from .agent.workspace import WorkspaceRuntime

        db_path = APP_ROOT / "agent" / "memory.sqlite3"
        memory = AgentMemory(db_path)
        router = ModelRouter(APP_ROOT / "agent" / "brain.json")
        # v2.8.0: pluggable skills; enable/disable state persists next to memory.
        skill_state = APP_ROOT / "agent" / "skills.json"
        # v2.9.0: skills imported through the skill hub are layered on top of the
        # built-in set via ``extra_skills`` — they never mutate BUILTIN_SKILLS.
        try:
            imported = skill_hub.load_imported(skill_hub.default_library_root(APP_ROOT))
        except Exception as exc:  # pragma: no cover - defensive
            log.warning("skill hub load failed: %s", exc)
            imported = []
        skill_manager = build_skill_manager(skill_state, extra_skills=imported)

        hw = _HW_CACHE["data"] or {}
        # NOTE: detect_hardware is async; we must not call it here in this sync
        # helper without awaiting (would store a coroutine instead of a dict).
        # If the cache is empty, the check_hardware tool will detect on first
        # use using a worker thread. The /api/hardware endpoint populates this
        # cache when called by the UI.
        ctx = ToolContext(
            catalog=CATALOG,
            engines_catalog=ENGINES,
            hardware_info=hw,
            memory=memory,
            settings=getattr(request.app.state, "settings", None),
            models_dir=MODELS_DIR,
            app_root=APP_ROOT,
            workspace=WorkspaceRuntime(
                APP_ROOT / "agent" / "workspace",
                state_dir=APP_ROOT / "agent",
            ),
        )
        agent = Agent(memory=memory, router=router, ctx=ctx, skill_manager=skill_manager)
        _AGENT_SINGLETON["agent"] = agent
        return agent


class AgentChatReq(BaseModel):
    message: str = Field(min_length=1, max_length=5000)
    session_id: str = Field(default="default", max_length=128)


@app.get("/api/agent/tools")
def agent_tools(request: Request) -> dict[str, Any]:
    """List all tools available to the agent."""
    agent = _get_agent(request)
    return {"tools": agent.registry.list_tools(), "count": len(agent.registry.list_names())}


@app.get("/api/agent/status")
def agent_status(request: Request) -> dict[str, Any]:
    """Agent runtime status (LLM readiness, model name, tool count)."""
    agent = _get_agent(request)
    ready, model_name = agent.router.is_ready()
    return {
        "llm_ready": ready,
        "model_name": model_name,
        "tool_count": len(agent.registry.list_names()),
        "mode": "llm" if ready else "rule_based",
    }


class BrainReq(BaseModel):
    # Compact spec: ""/"auto"/"mnn"/"transformers:owner/repo"/
    # "openai:http://host:port/v1|model".
    backend: str = Field(default="", max_length=300)
    # Convenience fields for the OpenAI-compatible deployment path.
    base_url: str = Field(default="", max_length=300)
    model: str = Field(default="", max_length=200)


@app.get("/api/agent/brain")
def agent_brain(request: Request) -> dict[str, Any]:
    """List selectable brain models and report the active backend.

    Discovery is filesystem-driven: every downloaded directory that the
    Transformers runtime can actually load is offered, not only the three
    curated defaults. ``repo`` is the absolute local path so selecting an
    entry never triggers a remote download.
    """
    from .llm_runtime import discover_local_brain_models

    agent = _get_agent(request)
    kind, repo = agent.router.backend
    options = discover_local_brain_models(MODELS_DIR)
    mnn_available = False
    try:
        from . import mnn_runtime
        mnn_available = bool(mnn_runtime.is_engine_available())
    except Exception as e:  # noqa: BLE001 - engine probe must not break model listing
        log.debug("MNN engine probe failed: %s", e)
    for option in options:
        option["available"] = (
            True if option.get("kind") != "mnn" else mnn_available
        )
    return {
        "backend": kind or "auto",
        "repo": repo,
        "spec": (f"transformers:{repo}" if kind == "transformers"
                 else (f"openai:{repo}" if kind == "openai"
                       else (f"mnn:{repo}" if kind == "mnn" and repo
                             else (kind or "auto")))),
        "models": options,
        "count": len(options),
    }


@app.post("/api/agent/brain")
def agent_set_brain(request: Request, req: BrainReq) -> dict[str, Any]:
    """Select the reasoning brain (or clear it for rule-based mode)."""
    agent = _get_agent(request)
    spec = req.backend
    if req.base_url or spec == "openai":
        if not req.base_url or not req.model:
            raise HTTPException(
                status_code=400,
                detail="OpenAI 兼容端点需要同时提供 base_url 与 model",
            )
        spec = f"openai:{req.base_url}|{req.model}"
    try:
        agent.router.configure(spec)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    kind, repo = agent.router.backend
    ready, model_name = agent.router.is_ready()
    return {"ok": True, "backend": kind or "auto", "repo": repo,
            "llm_ready": ready, "model_name": model_name}


class CompareAnswersReq(BaseModel):
    repos: list[str] = Field(default_factory=list)
    question: str = Field(default="", max_length=8000)
    max_new_tokens: int = 512


class StructuredChatReq(BaseModel):
    prompt: str = Field(..., min_length=1, max_length=12000)
    json_schema: dict[str, Any] = Field(...)
    system: str = Field(default="", max_length=4000)
    max_new_tokens: int = Field(default=512, ge=1, le=4096)


@app.post("/api/agent/structured")
def agent_structured_chat(request: Request,
                          req: StructuredChatReq) -> dict[str, Any]:
    """Ask the active brain for a JSON value validated against a schema.

    This is the product-facing entry point for structured extraction and
    machine-readable agent steps.  Token-level constrained decoding lives in
    the inference engines; this endpoint adds prompt guidance, extraction and
    one validation-driven retry so it also works on Transformers/MNN.
    """
    agent = _get_agent(request)
    result = agent.router.chat(
        req.prompt,
        system=req.system,
        max_new_tokens=req.max_new_tokens,
        schema=req.json_schema,
    )
    if not result.get("ok"):
        raise HTTPException(
            status_code=422,
            detail=result.get("error") or "structured generation failed",
        )
    return result


@app.post("/api/agent/compare-answers")
def agent_compare_answers(req: CompareAnswersReq) -> dict[str, Any]:
    """Ask one question to several local brain models and return their answers
    side by side. Per-model failures are captured, not raised."""
    from .llm_runtime import (
        COMPARE_MAX_MODELS,
        BrainParamError,
        TextBrainManager,
        compare_answers,
    )

    manager = TextBrainManager(APP_ROOT)
    try:
        results = compare_answers(
            manager, req.repos, req.question,
            max_new_tokens=req.max_new_tokens,
        )
    except BrainParamError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    return {"results": results, "count": len(results),
            "max_models": COMPARE_MAX_MODELS}


class PersonaReq(BaseModel):
    persona: str = Field(default="general", max_length=64)


@app.get("/api/agent/persona")
def agent_persona(request: Request) -> dict[str, Any]:
    """Report the selected persona and the available presets."""
    return _get_agent(request).get_persona()


@app.post("/api/agent/persona")
def agent_set_persona(request: Request, req: PersonaReq) -> dict[str, Any]:
    """Select a persona preset."""
    agent = _get_agent(request)
    try:
        return agent.set_persona(req.persona)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None


class SessionRenameReq(BaseModel):
    title: str = Field(default="", max_length=200)


@app.post("/api/agent/sessions/{session_id}/rename")
def agent_rename_session(request: Request, session_id: str,
                         req: SessionRenameReq) -> dict[str, Any]:
    """Rename a conversation."""
    agent = _get_agent(request)
    try:
        return agent.rename_session(session_id, req.title)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None


@app.get("/api/agent/sessions/{session_id}/export")
def agent_export_session(request: Request, session_id: str) -> Response:
    """Download a conversation as a Markdown transcript."""
    agent = _get_agent(request)
    try:
        md = agent.export_session_markdown(session_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="session not found") from None
    return Response(
        content=md,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition":
                 f'attachment; filename="session-{session_id[:8]}.md"'},
    )


@app.get("/api/agent/sessions/{session_id}/trace")
def agent_export_trace(request: Request, session_id: str,
                       replay: int = 0) -> Response:
    """Download a conversation as an ATIF-v1.0 trajectory (JSON).

    ``replay=1`` adds a flat, side-effect-free event timeline for review.
    """
    agent = _get_agent(request)
    try:
        payload = (agent.replay_session_trace(session_id) if replay
                   else agent.export_session_trace(session_id))
    except KeyError:
        raise HTTPException(status_code=404, detail="session not found") from None
    return Response(
        content=json.dumps(payload, ensure_ascii=False, indent=2),
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition":
                 f'attachment; filename="session-{session_id[:8]}-trace.json"'},
    )


def _resolve_model_path(path: str) -> Path:
    rel = (path or "").strip()
    if not rel:
        raise HTTPException(status_code=400, detail="path is required")
    root = MODELS_DIR.resolve()
    candidate = Path(rel)
    full = (candidate if candidate.is_absolute() else root / candidate).resolve()
    if not full.is_relative_to(root):
        raise HTTPException(status_code=400, detail="path must be inside models dir")
    if not full.exists():
        raise HTTPException(status_code=404, detail="model path not found")
    return full


@app.get("/api/chat-template/inspect")
def chat_template_inspect(request: Request, path: str = "") -> dict[str, Any]:
    """Inspect the chat template of a local model inside MODELS_DIR."""
    full = _resolve_model_path(path)
    from .chat_template import inspect_chat_template
    return inspect_chat_template(full)


class ChatTemplateRenderReq(BaseModel):
    path: str = Field(default="", max_length=1000)
    messages: list[dict[str, Any]] = Field(default_factory=list)
    add_generation_prompt: bool = True
    tools: list[dict[str, Any]] = Field(default_factory=list)
    prefer_jinja: bool = True


@app.post("/api/chat-template/render")
def chat_template_render(request: Request,
                         req: ChatTemplateRenderReq) -> dict[str, Any]:
    """Render messages with a local model's own template (Jinja sandbox first,
    reviewed family fallback second).  Never raises for template errors: the
    response carries ``method`` + ``errors`` so the caller can show them."""
    full = _resolve_model_path(req.path)
    if not req.messages:
        raise HTTPException(status_code=400, detail="messages is required")
    from .chat_template import render_auto
    try:
        return render_auto(full, req.messages,
                           add_generation_prompt=req.add_generation_prompt,
                           tools=req.tools or None,
                           prefer_jinja=req.prefer_jinja)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None


# ---------------------------------------------------------------------------
# MCP (Model Context Protocol) remote servers
# ---------------------------------------------------------------------------
class McpServerReq(BaseModel):
    name: str = Field(default="", max_length=80)
    transport: str = Field(default="streamable-http")
    url: str = Field(default="", max_length=500)
    enabled: bool = True
    command: str = Field(default="", max_length=300)
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    cwd: str = Field(default="", max_length=500)


class McpCallReq(BaseModel):
    tool_name: str = Field(default="", max_length=120)
    arguments: dict[str, Any] = Field(default_factory=dict)


@app.get("/api/mcp/servers")
def mcp_list_servers(request: Request) -> dict[str, Any]:
    """List configured MCP servers."""
    return {"servers": request.app.state.mcp.list_servers()}


@app.post("/api/mcp/servers", status_code=201)
def mcp_add_server(request: Request, req: McpServerReq) -> dict[str, Any]:
    """Add (and validate) an MCP server configuration."""
    from .mcp_manager import MCPConfigError
    try:
        server = request.app.state.mcp.add_server(
            req.name, req.transport, req.url, req.enabled,
            command=req.command, args=req.args, env=req.env, cwd=req.cwd)
    except MCPConfigError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    return server


@app.delete("/api/mcp/servers/{server_id}", status_code=200)
def mcp_remove_server(request: Request, server_id: str) -> dict[str, Any]:
    """Remove an MCP server configuration."""
    from .mcp_manager import MCPConfigError
    try:
        request.app.state.mcp.remove_server(server_id)
    except MCPConfigError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None
    return {"ok": True}


@app.put("/api/mcp/servers/{server_id}/enabled")
def mcp_set_enabled(request: Request, server_id: str,
                    req: dict[str, Any]) -> dict[str, Any]:
    """Enable or disable an MCP server."""
    from .mcp_manager import MCPConfigError
    try:
        return request.app.state.mcp.set_enabled(
            server_id, bool(req.get("enabled", True)))
    except MCPConfigError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None


@app.get("/api/mcp/servers/{server_id}/tools")
async def mcp_list_tools(request: Request, server_id: str) -> dict[str, Any]:
    """Connect to a server and list the tools it exposes."""
    from .mcp_manager import MCPConfigError, MCPConnectionError
    mgr = request.app.state.mcp
    try:
        mgr.get_server(server_id)
        tools = await mgr.a_list_tools(server_id)
    except MCPConfigError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None
    except MCPConnectionError as e:
        raise HTTPException(status_code=502, detail=str(e)) from None
    return {"tools": tools}


@app.post("/api/mcp/servers/{server_id}/call")
async def mcp_call_tool(request: Request, server_id: str,
                        req: McpCallReq) -> dict[str, Any]:
    """Call a tool on an MCP server."""
    from .mcp_manager import MCPConfigError, MCPConnectionError, MCPError
    if not req.tool_name.strip():
        raise HTTPException(status_code=400, detail="tool_name is required")
    mgr = request.app.state.mcp
    try:
        return await mgr.a_call(server_id, req.tool_name, req.arguments)
    except MCPConfigError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None
    except MCPConnectionError as e:
        raise HTTPException(status_code=502, detail=str(e)) from None
    except MCPError as e:
        raise HTTPException(status_code=502, detail=str(e)) from None



@app.post("/api/mcp/import-external")
def mcp_import_external(request: Request) -> dict[str, Any]:
    """Import MCP servers from local Claude Code / Codex / Cursor configs."""
    return request.app.state.mcp.import_external_configs()


@app.get("/api/mcp/input-requests")
def mcp_list_input_requests(request: Request) -> dict[str, Any]:
    """Pending MRTR input requests (2026-07-28 input_required) for the UI."""
    return {"requests": request.app.state.mcp.list_pending_inputs()}


class McpInputAnswerReq(BaseModel):
    action: str = Field(default="decline", max_length=16)
    content: dict[str, Any] = Field(default_factory=dict)


@app.post("/api/mcp/input-requests/{request_id}")
def mcp_respond_input(request: Request, request_id: str,
                      req: McpInputAnswerReq) -> dict[str, Any]:
    """Answer a pending MRTR request; the waiting tool call resumes."""
    from .mcp_manager import MCPConfigError
    try:
        return request.app.state.mcp.submit_input(
            request_id, req.action, req.content)
    except MCPConfigError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None


@app.get("/api/agent/skills")
def agent_skills(request: Request) -> dict[str, Any]:
    """List all pluggable skills with enabled state and bundled tool names."""
    agent = _get_agent(request)
    if agent.skills is None:
        return {"skills": [], "count": 0, "active_count": 0}
    skills = agent.skills.list_skills()
    active = sum(1 for s in skills if s["enabled"])
    return {
        "skills": skills,
        "count": len(skills),
        "active_count": active,
        "active_tool_count": len(agent.registry.list_names()),
    }


class SkillToggleReq(BaseModel):
    enabled: bool


@app.post("/api/agent/skills/reset")
def agent_reset_skills(request: Request) -> dict[str, Any]:
    """Restore default skill enablement and rebuild the registry.

    Declared before the ``{skill_id}`` route so "reset" is not captured as a
    skill id.
    """
    agent = _get_agent(request)
    if agent.skills is None:
        raise HTTPException(status_code=404, detail="skill system unavailable")
    agent.skills.reset()
    agent.reload_skills()
    return {"ok": True, "skills": agent.skills.list_skills(),
            "active_tool_count": len(agent.registry.list_names())}


class SkillHubImportReq(BaseModel):
    path: str = Field("", max_length=4096)


class SkillHubGitReq(BaseModel):
    url: str = Field("", max_length=2048)


def _skill_hub_root() -> Any:
    from .agent import skill_hub

    return skill_hub.default_library_root(APP_ROOT)


@app.get("/api/agent/skill-hub")
def agent_skill_hub_list() -> dict[str, Any]:
    """List skills imported into the local skill hub."""
    from .agent import skill_hub

    items = skill_hub.scan_library(_skill_hub_root())
    return {
        "skills": items,
        "count": len(items),
        "ok_count": sum(1 for i in items if i.get("ok")),
        "builtin_count": len(skill_hub.builtin_skill_ids()),
        "root": str(_skill_hub_root()),
    }


@app.post("/api/agent/skill-hub/import")
def agent_skill_hub_import(req: SkillHubImportReq, request: Request) -> dict[str, Any]:
    """Import a local directory holding a SKILL.md."""
    from .agent import skill_hub

    try:
        result = skill_hub.import_dir(req.path, _skill_hub_root())
    except skill_hub.SkillHubError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    _AGENT_SINGLETON.clear()
    return {"ok": True, "imported": [result], "reloaded": True}


@app.post("/api/agent/skill-hub/import-zip")
def agent_skill_hub_import_zip_path(req: SkillHubImportReq) -> dict[str, Any]:
    """Import skills from a zip archive that is **already on disk**.

    Path-based rather than multipart on purpose: the Electron shell hands the
    renderer a native file path, never the bytes, so there is nothing for a
    multipart upload to do here — and accepting one would drag in the
    ``python-multipart`` dependency (Starlette asserts on it at runtime) for a
    code path no client actually uses.
    """
    from .agent import skill_hub

    try:
        results = skill_hub.import_zip(req.path, _skill_hub_root())
    except skill_hub.SkillHubError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    _AGENT_SINGLETON.clear()
    return {"ok": True, "imported": results, "count": len(results), "reloaded": True}


@app.post("/api/agent/skill-hub/import-git")
def agent_skill_hub_import_git(req: SkillHubGitReq) -> dict[str, Any]:
    """Shallow-clone a skill repo / plugin marketplace and import its skills."""
    from .agent import skill_hub

    try:
        results = skill_hub.import_git(req.url, _skill_hub_root())
    except skill_hub.SkillHubError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    _AGENT_SINGLETON.clear()
    return {"ok": True, "imported": results, "count": len(results), "reloaded": True}


@app.delete("/api/agent/skill-hub/{skill_id}")
def agent_skill_hub_remove(skill_id: str) -> dict[str, Any]:
    """Delete an imported skill. Built-in skills are refused with 403."""
    from .agent import skill_hub

    try:
        result = skill_hub.remove_imported(skill_id, _skill_hub_root())
    except skill_hub.SkillHubError as e:
        if e.code == "builtin_protected":
            raise HTTPException(status_code=403, detail=str(e)) from e
        if e.code in ("not_found", "invalid_skill_id"):
            raise HTTPException(status_code=404, detail=str(e)) from e
        raise HTTPException(status_code=400, detail=str(e)) from e
    _AGENT_SINGLETON.clear()
    return {"ok": True, "removed": result, "reloaded": True}


@app.post("/api/agent/skills/{skill_id}")
def agent_toggle_skill(skill_id: str, req: SkillToggleReq, request: Request) -> dict[str, Any]:
    """Enable or disable a skill, persist it, and rebuild the active registry."""
    agent = _get_agent(request)
    if agent.skills is None:
        raise HTTPException(status_code=404, detail="skill system unavailable")
    if not re.fullmatch(r"[a-z][a-z0-9_]{1,63}", skill_id or ""):
        raise HTTPException(status_code=400, detail="invalid skill_id")
    try:
        spec = agent.skills.set_enabled(skill_id, bool(req.enabled))
    except KeyError:
        raise HTTPException(status_code=404, detail=f"unknown skill: {skill_id}") from None
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    # Rebuild the registry the agent dispatches to.
    agent.reload_skills()
    return {
        "ok": True,
        "skill": spec,
        "active_tool_count": len(agent.registry.list_names()),
        "active_tools": agent.registry.list_names(),
    }


@app.post("/api/agent/chat")
async def agent_chat(req: AgentChatReq, request: Request) -> dict[str, Any]:
    """Send a message to the agent and get the full result (non-streaming).

    For real-time streaming of reasoning steps, use the WebSocket endpoint
    ``/ws/agent/{session_id}`` instead.
    """
    agent = _get_agent(request)
    if not agent.ctx.hardware_info:
        with contextlib.suppress(Exception):  # hardware probe is best-effort
            from .settings import load_settings as _ls
            s = _ls()
            # detect_hardware 是 async def，必须 await；否则这里存进去的是
            # coroutine 对象，后续 agent 内部 hw.get(...) 会抛
            # AttributeError 并直接 500（且 try 之外，无法被兜住）。
            agent.ctx.hardware_info = await detect_hardware(Path(s.resolved_model_dir()))
    result = await agent.run(req.message, session_id=req.session_id)
    return {
        "ok": result.success,
        "answer": result.answer,
        "session_id": result.session_id,
        "tools_used": result.tools_used,
        "llm_used": result.llm_used,
        "model_name": result.model_name,
        "duration_ms": result.duration_ms,
        "steps": [
            {
                "iteration": s.iteration,
                "thought": s.thought,
                "action_tool": s.action_tool,
                "action_params": s.action_params,
                "observation_ok": s.observation.get("ok") if s.observation else None,
                "is_final": s.is_final,
            }
            for s in result.steps
        ],
        "error": result.error or "",
    }


@app.get("/api/agent/sessions")
def agent_sessions(request: Request, limit: int = 50) -> dict[str, Any]:
    """List agent conversation sessions (most recent first)."""
    agent = _get_agent(request)
    sessions = agent.memory.list_sessions(limit=max(1, min(limit, 200)))
    return {"sessions": sessions, "count": len(sessions)}


@app.get("/api/agent/sessions/{session_id}/messages")
def agent_session_messages(
    request: Request,
    session_id: str = PathParam(...),
    limit: int = 100,
) -> dict[str, Any]:
    """Get messages for a specific agent session."""
    agent = _get_agent(request)
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", session_id or ""):
        raise HTTPException(status_code=400, detail="invalid session_id")
    msgs = agent.memory.get_messages(session_id, limit=max(1, min(limit, 500)))
    return {"session_id": session_id, "messages": msgs, "count": len(msgs)}


@app.delete("/api/agent/sessions/{session_id}")
def agent_delete_session(request: Request, session_id: str = PathParam(...)) -> dict[str, Any]:
    """Delete an agent session and all its messages."""
    agent = _get_agent(request)
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", session_id or ""):
        raise HTTPException(status_code=400, detail="invalid session_id")
    ok = agent.memory.delete_session(session_id)
    if not ok:
        raise HTTPException(status_code=404, detail="session not found")
    return {"ok": True, "session_id": session_id}


@app.post("/api/agent/sessions/{session_id}/regenerate")
async def agent_regenerate(request: Request, session_id: str = PathParam(...)) -> dict[str, Any]:
    """Regenerate the last assistant answer.

    Drops the final user+assistant pair, then re-runs the same user message
    via the normal chat path, so the session never holds a duplicate user
    turn. Returns the fresh answer (same shape as /api/agent/chat).
    """
    agent = _get_agent(request)
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", session_id or ""):
        raise HTTPException(status_code=400, detail="invalid session_id")
    last_user = agent.memory.trim_last_exchange(session_id)
    if last_user is None:
        raise HTTPException(status_code=404, detail="no assistant message to regenerate")
    result = await agent.run(last_user, session_id=session_id)
    return {
        "ok": result.success,
        "answer": result.answer,
        "session_id": result.session_id,
        "tools_used": result.tools_used,
        "llm_used": result.llm_used,
        "model_name": result.model_name,
        "duration_ms": result.duration_ms,
        "regenerated": True,
        "error": result.error or "",
    }


@app.delete("/api/agent/sessions/{session_id}/messages/{message_id}")
def agent_delete_message(
    request: Request,
    session_id: str = PathParam(...),
    message_id: int = PathParam(...),
) -> dict[str, Any]:
    """Suffix-delete a single message and everything after it in the session.

    Trimming from ``message_id`` down keeps the session ending on a clean turn
    boundary (no orphaned half-turn). 404 when no such message exists.
    """
    agent = _get_agent(request)
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", session_id or ""):
        raise HTTPException(status_code=400, detail="invalid session_id")
    deleted = agent.memory.delete_message_from(session_id, int(message_id))
    if deleted == 0:
        raise HTTPException(status_code=404, detail="message not found")
    return {"ok": True, "session_id": session_id, "deleted": deleted}


class AgentEditMessageReq(BaseModel):
    content: str = Field(min_length=1, max_length=5000)


@app.post("/api/agent/sessions/{session_id}/messages/{message_id}/edit")
def agent_edit_message(
    req: AgentEditMessageReq,
    request: Request,
    session_id: str = PathParam(...),
    message_id: int = PathParam(...),
) -> dict[str, Any]:
    """Edit a user message in place and suffix-trim everything after it.

    The edited message becomes the latest pending turn so the renderer can
    re-send it (Cherry Studio "edit & resend"). 404 when the message does not
    exist; 400 when the target message is not a user message.
    """
    agent = _get_agent(request)
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", session_id or ""):
        raise HTTPException(status_code=400, detail="invalid session_id")
    content = req.content.strip()
    if not content:
        raise HTTPException(status_code=400, detail="content must not be empty")
    result = agent.memory.edit_user_message(session_id, int(message_id), content)
    if result is False:
        raise HTTPException(status_code=404, detail="message not found")
    if result is None:
        raise HTTPException(status_code=400, detail="only user messages can be edited")
    return {"ok": True, "session_id": session_id, "edited": True, "content": content}


@app.get("/api/agent/preferences")
def agent_get_preferences(request: Request) -> dict[str, Any]:
    """Get all stored agent preferences."""
    agent = _get_agent(request)
    return {"preferences": agent.memory.get_all_preferences()}


class AgentPreferenceReq(BaseModel):
    key: str = Field(min_length=1, max_length=128)
    value: str = Field(max_length=2000)


@app.put("/api/agent/preferences")
def agent_set_preference(req: AgentPreferenceReq, request: Request) -> dict[str, Any]:
    """Set (or update) an agent preference."""
    agent = _get_agent(request)
    agent.memory.set_preference(req.key, req.value)
    return {"ok": True, "key": req.key, "value": req.value}


class AgentCancelReq(BaseModel):
    session_id: str = Field(min_length=1, max_length=128)


@app.post("/api/agent/cancel")
def agent_cancel(req: AgentCancelReq, request: Request) -> dict[str, Any]:
    """Cooperatively cancel the in-flight agent run for a session.

    Sets the per-session cancellation token; the running ReAct loop observes it
    at the next checkpoint (loop top, before/after a tool call, after an LLM
    call) and returns a cancelled AgentResult. This endpoint is protected by the
    same Bearer-secret middleware as every other /api/* route.

    Returns ``cancelled=true`` only when a run was actually in progress; a no-op
    (``cancelled=false``) when no run is running for the session. Idempotent.
    """
    agent = _get_agent(request)
    cancelled = agent.cancel(req.session_id)
    return {"cancelled": cancelled, "session_id": req.session_id}


# ---------------------------------------------------------------------------
# Tool-call approval gate
# ---------------------------------------------------------------------------
@app.get("/api/agent/approvals")
def agent_list_approvals(request: Request) -> dict[str, Any]:
    """List pending tool-approval requests.

    The renderer polls this to render the "confirm before running" cards. Only
    *undecided* requests are returned; resolved ones are pruned server-side.
    """
    agent = _get_agent(request)
    pending = agent.approval.list_pending()
    return {"requests": pending, "count": len(pending)}


class ApprovalResolveReq(BaseModel):
    # Optional edited parameters to run the tool with on approval. When empty /
    # null the tool runs with its original parsed parameters.
    edited_params: dict[str, Any] | None = None
    # The chat that is resolving the request. When present it must match the
    # request's owning session; a background chat cannot be decided from
    # another chat window.
    session_id: str | None = Field(default=None, max_length=128)


@app.post("/api/agent/approvals/{request_id}/approve")
def agent_approve_tool_call(
    request: Request,
    request_id: str,
    req: ApprovalResolveReq,
) -> dict[str, Any]:
    """Approve a pending tool call, optionally with edited parameters.

    Wakes the blocked ReAct loop: it runs the tool with the (possibly edited)
    parameters. 404 when the request id is unknown or already resolved; 403
    when it belongs to a different chat session.
    """
    from .agent.approval import ApprovalSessionMismatch

    agent = _get_agent(request)
    try:
        resolved = agent.approval.approve(
            request_id, edited_params=req.edited_params, session_id=req.session_id)
    except ApprovalSessionMismatch as e:
        raise HTTPException(status_code=403, detail=str(e)) from None
    if resolved is None:
        raise HTTPException(status_code=404, detail="approval request not found or already resolved")
    return {
        "ok": True,
        "id": request_id,
        "decision": resolved.decision,
        "tool_params": resolved.effective_params if resolved.effective_params is not None else resolved.tool_params,
    }


@app.post("/api/agent/approvals/{request_id}/reject")
def agent_reject_tool_call(request: Request, request_id: str,
                           session_id: str = "") -> dict[str, Any]:
    """Reject a pending tool call.

    Wakes the blocked ReAct loop: it does NOT run the tool and feeds the model a
    "用户未批准" observation so it adapts or concludes. 404 when the request id
    is unknown or already resolved; 403 when it belongs to another session.
    """
    from .agent.approval import ApprovalSessionMismatch

    agent = _get_agent(request)
    try:
        resolved = agent.approval.reject(request_id, session_id=session_id or None)
    except ApprovalSessionMismatch as e:
        raise HTTPException(status_code=403, detail=str(e)) from None
    if resolved is None:
        raise HTTPException(status_code=404, detail="approval request not found or already resolved")
    return {"ok": True, "id": request_id, "decision": resolved.decision}


class ApprovalPolicyReq(BaseModel):
    session_id: str = Field(default="default", max_length=128)
    # "auto" = run every tool immediately (default); "confirm" = ask first.
    policy: str = Field(default="auto", max_length=16)


@app.get("/api/agent/approval-policy")
def agent_get_approval_policy(request: Request, session_id: str = "default") -> dict[str, Any]:
    """Read a session's tool-approval policy and the global timeout."""
    agent = _get_agent(request)
    return {
        "session_id": session_id,
        "policy": agent.approval.get_policy(session_id),
        "timeout_seconds": agent.approval.default_timeout,
    }


@app.put("/api/agent/approval-policy")
def agent_set_approval_policy(req: ApprovalPolicyReq, request: Request) -> dict[str, Any]:
    """Set a session's tool-approval policy (persisted best-effort)."""
    agent = _get_agent(request)
    try:
        mode = agent.set_tool_approval_policy(req.session_id, req.policy)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    return {"ok": True, "session_id": req.session_id, "policy": mode,
            "timeout_seconds": agent.approval.default_timeout}


class ExecutionModeReq(BaseModel):
    mode: str = Field(min_length=1, max_length=32)
    # Selecting the no-isolation shell requires an explicit risk acknowledgement.
    acknowledge_risk: bool = False
    # "auto" | "require" | "off". Empty keeps the current setting.
    sandbox: str = Field(default="", max_length=16)


class AgentWorkspaceReq(BaseModel):
    # Empty string resets to the bundled default workspace.
    root: str = Field(default="", max_length=4096)


@app.get("/api/agent/workspace")
def agent_get_workspace(request: Request) -> dict[str, Any]:
    """Return the folder the coding tools may access."""
    from .agent.workspace import WorkspaceError

    agent = _get_agent(request)
    workspace = getattr(agent.ctx, "workspace", None)
    if workspace is None:
        raise HTTPException(status_code=503, detail="workspace runtime unavailable")
    try:
        return {
            "root": str(workspace.root),
            "default_root": str(workspace.default_root),
            **workspace.describe(),
        }
    except WorkspaceError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None


@app.put("/api/agent/workspace")
def agent_set_workspace(req: AgentWorkspaceReq, request: Request) -> dict[str, Any]:
    """Select the coding workspace root (absolute existing directory).

    This is a user-facing setting, not a model tool: the renderer picks the
    folder through the native dialog and then calls this endpoint.
    """
    from .agent.workspace import WorkspaceError

    agent = _get_agent(request)
    workspace = getattr(agent.ctx, "workspace", None)
    if workspace is None:
        raise HTTPException(status_code=503, detail="workspace runtime unavailable")
    try:
        root = workspace.set_root(req.root)
    except WorkspaceError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    return {"ok": True, "root": root, **workspace.describe()}


@app.get("/api/agent/execution-mode")
def agent_get_execution_mode(request: Request) -> dict[str, Any]:
    """Return the workspace execution mode and the options shown to the user."""
    from .agent.workspace import WorkspaceError

    agent = _get_agent(request)
    workspace = getattr(agent.ctx, "workspace", None)
    if workspace is None:
        raise HTTPException(status_code=503, detail="workspace runtime unavailable")
    try:
        return workspace.describe()
    except WorkspaceError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None


@app.put("/api/agent/execution-mode")
def agent_set_execution_mode(req: ExecutionModeReq, request: Request) -> dict[str, Any]:
    """Set the workspace execution mode. Only the user-facing IPC may call this."""
    from .agent.workspace import WorkspaceError

    agent = _get_agent(request)
    workspace = getattr(agent.ctx, "workspace", None)
    if workspace is None:
        raise HTTPException(status_code=503, detail="workspace runtime unavailable")
    try:
        workspace.set_mode(req.mode, acknowledge_risk=req.acknowledge_risk)
        if req.sandbox:
            workspace.set_sandbox(req.sandbox)
    except WorkspaceError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    return {"ok": True, **workspace.describe()}



@app.post("/api/clawdchat/heartbeat")
def clawdchat_heartbeat() -> dict[str, Any]:
    """One-shot ClawdChat (虾聊) agent heartbeat for the unified scheduler.

    The renderer calls this every ~2 h. Credentials live ONLY on the sidecar
    side (``~/.clawdchat/credentials.json``); the renderer never sees the key.
    Returns HTTP 200 in every non-crash case so the scheduler stays simple:

      * not configured  -> ``{"configured": false, "reachable": false}``
        (front-end silently skips, never a 500);
      * upstream down   -> ``{"configured": true, "reachable": false}``
        (front-end retries next cycle);
      * healthy         -> agent claim/status + unread counters, never the key.

    Runs the synchronous httpx call in FastAPI's thread pool, so a slow upstream
    (≤15 s) never blocks the event loop.
    """
    return clawdchat_mod.heartbeat()


@app.websocket("/ws/agent/{session_id}")
async def ws_agent(websocket: WebSocket, session_id: str) -> None:
    """Stream agent reasoning steps in real-time.

    Protocol:
      Client sends JSON: {"message": "user query"}
      Server sends events:
        {"event": "step", "iteration": N, "thought": "...", "action_tool": "...",
         "action_params": {...}, "observation_ok": true/false}
        {"event": "answer_delta", "delta": "…"}   # final answer streaming, many
        {"event": "final", "answer": "...", "tools_used": [...], "duration_ms": N}
        {"event": "error", "message": "..."}
    """
    if not await _ws_authorize(websocket):
        return
    await websocket.accept()
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", session_id or ""):
        await websocket.send_json({"event": "error", "message": "invalid session_id"})
        await websocket.close()
        return

    class _FakeReq:
        app = websocket.app
    agent = _get_agent(_FakeReq())  # type: ignore[arg-type]

    try:
        while True:
            data = await websocket.receive_json()
            # Idle-state control frame: an explicit cancel (e.g. the user hit
            # "stop" while no run is in flight, or racing with the start of one).
            # agent.cancel is a no-op when nothing is running.
            if isinstance(data, dict) and data.get("event") == "cancel":
                agent.cancel(session_id)
                await websocket.send_json({"event": "cancelled", "session_id": session_id})
                continue
            message = str(data.get("message") or "").strip() if isinstance(data, dict) else ""
            if not message:
                await websocket.send_json({"event": "error", "message": "empty message"})
                continue
            if len(message) > 5000:
                await websocket.send_json({"event": "error", "message": "message too long (max 5000 chars)"})
                continue

            # 在 async 作用域里取一次运行中的 loop，供回调跨线程调度。
            # 此前在回调内用 asyncio.get_event_loop()：该 API 在 3.12+ 已废弃，
            # 且当回调不在 loop 线程时会抛错，被下面的 except 静默吞掉 →
            # **所有步骤流式事件都会丢失**，用户看不到思考过程。
            _ws_loop = asyncio.get_running_loop()

            _ws_loop_ref = _ws_loop

            def _on_step(step, _loop=_ws_loop_ref):
                # 默认参数把 loop 绑定到定义处，避免闭包晚绑定（B023）：
                # 否则循环下一轮重绑 _ws_loop 时，先前排队的事件可能被
                # 投递到错误的 loop。
                loop_ = _loop

                def _emit(s=step):
                    with contextlib.suppress(Exception):
                        asyncio.ensure_future(websocket.send_json({
                            "event": "step",
                            "iteration": s.iteration,
                            "thought": s.thought,
                            "action_tool": s.action_tool,
                            "action_params": s.action_params,
                            "observation_ok": (s.observation or {}).get("ok") if s.observation else None,
                            "is_final": s.is_final,
                        }))

                with contextlib.suppress(Exception):
                    loop_.call_soon_threadsafe(_emit)

            agent.set_step_callback(_on_step)

            # Approval gate streaming: push "approval_request" the moment the
            # loop parks a tool call, and "approval_resolved" when the human
            # acts (or it times out / cancels). The renderer also polls
            # GET /api/agent/approvals, so a missed frame is not fatal.
            def _on_approval(event: str, payload: dict, _loop=_ws_loop_ref):
                def _emit(ev=event, pl=payload, loop=_loop):
                    with contextlib.suppress(Exception):
                        asyncio.ensure_future(websocket.send_json({
                            "event": ev, "session_id": session_id, **pl,
                        }))
                with contextlib.suppress(Exception):
                    _loop.call_soon_threadsafe(_emit)

            agent.approval.set_callback(_on_approval)

            # Final-answer token streaming: the agent forwards each answer delta
            # as it streams from the brain, so the renderer can grow a live
            # bubble character-by-character instead of waiting for the whole
            # answer. The complete answer is still sent once in the "final"
            # event (which the renderer uses to re-render as Markdown).
            def _on_answer(delta: str, _loop=_ws_loop_ref):
                def _emit(d=delta, loop=_loop):
                    with contextlib.suppress(Exception):
                        asyncio.ensure_future(websocket.send_json({
                            "event": "answer_delta", "delta": d,
                        }))
                with contextlib.suppress(Exception):
                    _loop.call_soon_threadsafe(_emit)

            agent.set_answer_callback(_on_answer)

            # Run agent.run() on a worker thread. The ReAct body is synchronous
            # (router.chat / registry.execute block), so awaiting it inline would
            # freeze this event loop: the client could neither send a
            # {"event": "cancel"} frame nor disconnect cleanly until inference
            # finished. Offloading keeps the loop responsive; the per-session
            # threading.Event (agent.cancel) is the cooperative hand-off.
            # Boundary: a single blocking chat() call is NOT interruptible —
            # cancellation takes effect at the next ReAct checkpoint after that
            # call returns.
            # Bind the loop/iteration-scoped values as default arguments so the
            # coroutine captures THIS iteration's values and never a later
            # loop iteration's (ruff B023 closure-binding).
            async def _run_offloaded(
                _loop: asyncio.AbstractEventLoop = _ws_loop,
                _msg: str = message,
                _session_id: str = session_id,
            ):
                return await _loop.run_in_executor(
                    None, lambda: asyncio.run(agent.run(_msg, session_id=_session_id))
                )

            run_task: asyncio.Task = asyncio.ensure_future(_run_offloaded())
            # Concurrently watch for a client cancel frame / disconnect so we
            # can signal the in-flight run.
            recv_task: asyncio.Task = asyncio.ensure_future(websocket.receive_json())

            try:
                while True:
                    done, _pending = await asyncio.wait(
                        {run_task, recv_task}, return_when=asyncio.FIRST_COMPLETED
                    )
                    if recv_task in done:
                        try:
                            ctrl = recv_task.result()
                        except WebSocketDisconnect:
                            # Client dropped the socket mid-run: signal the run
                            # to stop, then drain it (bounded) so we never leak
                            # a worker thread.
                            agent.cancel(session_id)
                            with contextlib.suppress(Exception):
                                await asyncio.wait_for(asyncio.shield(run_task), timeout=30)
                            raise
                        if isinstance(ctrl, dict) and ctrl.get("event") == "cancel":
                            agent.cancel(session_id)
                            with contextlib.suppress(Exception):
                                await websocket.send_json({
                                    "event": "cancelled", "session_id": session_id,
                                })
                        # Any other control frame while a run is in flight is
                        # ignored; re-arm the reader.
                        recv_task = asyncio.ensure_future(websocket.receive_json())
                    if run_task in done:
                        # Stop the idle reader now that the run finished.
                        recv_task.cancel()
                        with contextlib.suppress(asyncio.CancelledError, Exception):
                            await recv_task
                        result = run_task.result()
                        with contextlib.suppress(Exception):
                            await websocket.send_json({
                                "event": "final",
                                "answer": result.answer,
                                "tools_used": result.tools_used,
                                "llm_used": result.llm_used,
                                "model_name": result.model_name,
                                "duration_ms": result.duration_ms,
                                "success": result.success,
                                "cancelled": result.cancelled,
                                "error": result.error or "",
                            })
                        break
            except Exception as e:  # noqa: BLE001 - mirror legacy behaviour
                log.exception("agent websocket run failed")
                # The client may already have disconnected mid-run; this secondary
                # send can itself raise. Suppress it: an error frame nobody will
                # read must not become an unhandled task exception on the server.
                if not isinstance(e, WebSocketDisconnect):
                    with contextlib.suppress(Exception):
                        await websocket.send_json({"event": "error", "message": str(e)})
            finally:
                agent.set_step_callback(None)
                agent.approval.set_callback(None)
                agent.set_answer_callback(None)
    except WebSocketDisconnect:
        pass
    finally:
        with contextlib.suppress(Exception):
            await websocket.close()


# ===========================================================================
# v4.19.0 — Open World Lab
# ===========================================================================
# 开源平替分组：Panoramax 街景、Depth Anything 单图 2.5D、声音工坊、决策游戏。
# 这些接口刻意不依赖任何闭源 API；需要本地模型/引擎时返回明确 503/409，
# 不把"没装"伪装成"生成失败"。


class OpenWorldDepthReq(BaseModel):
    image_path: str = Field(..., min_length=1, max_length=4096)
    max_side: int = Field(default=1024, ge=256, le=2048)


class OpenWorldReconstructReq(BaseModel):
    image_paths: list[str] = Field(..., min_length=1, max_length=6)
    max_points: int = Field(default=180_000, ge=10_000, le=300_000)
    max_side: int = Field(default=640, ge=256, le=2048)


class OpenWorldAudioScriptReq(BaseModel):
    mode: str = Field(default="podcast", max_length=20)
    topic: str = Field(default="", max_length=4000)
    source_text: str = Field(default="", max_length=12000)
    language: str = Field(default="zh", max_length=10)
    level: str = Field(default="intermediate", max_length=20)
    duration_min: int = Field(default=5, ge=1, le=20)
    tone: str = Field(default="", max_length=200)


class OpenWorldAudioSegment(BaseModel):
    speaker: str = Field(default="A", max_length=20)
    text: str = Field(..., min_length=1, max_length=4000)
    voice_id: str = Field(default="", max_length=120)


class OpenWorldAudioSynthReq(BaseModel):
    title: str = Field(default="", max_length=200)
    segments: list[OpenWorldAudioSegment] = Field(default_factory=list)
    voice_a: str = Field(default="", max_length=120)
    voice_b: str = Field(default="", max_length=120)
    gap_ms: int = Field(default=300, ge=0, le=3000)


class OpenWorldDecideReq(BaseModel):
    game: str = Field(default="snake", max_length=20)
    state: dict[str, Any] = Field(default_factory=dict)


class OpenWorldTurtleReq(BaseModel):
    title: str = Field(default="", max_length=120)
    surface: str = Field(default="", max_length=2000)
    secret: str = Field(default="", max_length=4000)
    question: str = Field(..., min_length=1, max_length=1000)
    history: list[dict[str, str]] = Field(default_factory=list)


def _openworld_http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, openworld_runtime.OpenWorldNotFound):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, openworld_runtime.OpenWorldParamError):
        return HTTPException(status_code=400, detail=str(exc))
    if isinstance(exc, (openworld_runtime.OpenWorldUnavailable,
                        openworld_runtime.OpenWorldNetworkError)):
        return HTTPException(status_code=503, detail=str(exc))
    return HTTPException(status_code=422, detail=str(exc))


def _openworld_brain(request: Request) -> tuple[Any, bool, str]:
    agent = _get_agent(request)
    ready, name = agent.router.is_ready()
    return agent, bool(ready), str(name or "")


@app.get("/api/openworld/status")
def openworld_status(request: Request) -> dict[str, Any]:
    """Capabilities for the Open World Lab landing page."""
    try:
        _agent, brain_ready, brain_name = _openworld_brain(request)
    except Exception as e:  # noqa: BLE001 — status must stay readable
        log.debug("openworld brain probe failed: %s", e)
        brain_ready, brain_name = False, ""
    piper = piper_runtime.capabilities(APP_ROOT)
    return {
        "version": __version__,
        "brain": {"ready": brain_ready, "model": brain_name},
        "street": {
            "source": openworld_runtime.PANORAMAX_SEARCH,
            "license": openworld_runtime.PANORAMAX_LICENSE,
            "attribution": openworld_runtime.PANORAMAX_ATTRIBUTION,
            "requires_key": False,
        },
        "depth": openworld_runtime.depth_capabilities(APP_ROOT),
        "scene": {
            "max_views": openworld_runtime.SCENE_MAX_VIEWS,
            "max_points": openworld_runtime.SCENE_MAX_POINTS,
            "format": "binary PLY (XYZ + RGB)",
        },
        "audio": {
            "piper_installed": bool(piper.get("installed")),
            "voices": piper.get("voices") or [],
            "kokoro": piper.get("kokoro") or {},
        },
        "world_models": openworld_runtime.world_model_status(APP_ROOT),
    }


@app.get("/api/openworld/pipeline/status")
def openworld_pipeline_status() -> dict[str, Any]:
    """Optional 3D world / character pipeline: what is actually runnable here."""
    return world_pipeline.pipeline_status(APP_ROOT)


class PipelineRunReq(BaseModel):
    stage_id: str
    input_path: str = ""
    prompt: str = ""
    output_dir: str = ""


@app.post("/api/openworld/pipeline/run")
def openworld_pipeline_run(req: PipelineRunReq) -> dict[str, Any]:
    """Run one pipeline stage locally (v4.19.0).

    Never executes unless code + weights + VRAM are all present; failures
    carry the real stderr tail. Sync def -> FastAPI threadpool, so a long
    generation does not block the event loop. Upper bound 600s matches the
    Electron IPC timeout clamp.
    """
    return world_pipeline.run_stage(
        req.stage_id, APP_ROOT,
        input_path=req.input_path, prompt=req.prompt,
        output_dir=req.output_dir, timeout_s=600,
    )


@app.get("/api/openworld/street/search")
def openworld_street_search(
    lat: float,
    lon: float,
    radius: int = 350,
    limit: int = 12,
) -> dict[str, Any]:
    try:
        return openworld_runtime.search_street(lat, lon, radius_m=radius, limit=limit)
    except Exception as e:  # noqa: BLE001
        raise _openworld_http_error(e) from e


@app.get("/api/openworld/street/image")
def openworld_street_image(url: str) -> Response:
    try:
        data, ctype = openworld_runtime.fetch_street_image(url)
    except Exception as e:  # noqa: BLE001
        raise _openworld_http_error(e) from e
    return Response(content=data, media_type=ctype,
                    headers={"Cache-Control": "public, max-age=86400"})


@app.post("/api/openworld/depth/model")
async def openworld_depth_model() -> dict[str, Any]:
    try:
        return await asyncio.to_thread(openworld_runtime.ensure_depth_model, APP_ROOT)
    except Exception as e:  # noqa: BLE001
        raise _openworld_http_error(e) from e


@app.post("/api/openworld/depth")
async def openworld_depth(req: OpenWorldDepthReq) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(
            openworld_runtime.estimate_depth, req.image_path, APP_ROOT,
            max_side=req.max_side,
        )
    except Exception as e:  # noqa: BLE001
        raise _openworld_http_error(e) from e


@app.post("/api/openworld/reconstruct")
async def openworld_reconstruct(req: OpenWorldReconstructReq) -> dict[str, Any]:
    """Fuse 1–6 photos with DA3 poses and write a binary PLY."""
    try:
        return await asyncio.to_thread(
            openworld_runtime.reconstruct_scene, req.image_paths, APP_ROOT,
            max_points=req.max_points, max_side=req.max_side,
        )
    except Exception as e:  # noqa: BLE001
        raise _openworld_http_error(e) from e


@app.get("/api/openworld/scene/{scene_id}.ply")
def openworld_scene_file(scene_id: str) -> FileResponse:
    try:
        target = openworld_runtime.scene_ply_path(APP_ROOT, scene_id)
    except Exception as e:  # noqa: BLE001
        raise _openworld_http_error(e) from e
    return FileResponse(target, media_type="application/octet-stream", filename=target.name)


_OPENWORLD_SCRIPT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["title", "segments"],
    "properties": {
        "title": {"type": "string"},
        "segments": {
            "type": "array",
            "minItems": 2,
            "maxItems": 40,
            "items": {
                "type": "object",
                "required": ["speaker", "text"],
                "properties": {
                    "speaker": {"type": "string", "enum": ["A", "B", "Narrator"]},
                    "text": {"type": "string"},
                },
            },
        },
        "questions": {
            "type": "array",
            "maxItems": 8,
            "items": {
                "type": "object",
                "required": ["question"],
                "properties": {
                    "question": {"type": "string"},
                    "options": {"type": "array", "items": {"type": "string"}},
                    "answer": {"type": "string"},
                },
            },
        },
    },
}


@app.post("/api/openworld/audio/script")
def openworld_audio_script(request: Request, req: OpenWorldAudioScriptReq) -> dict[str, Any]:
    """Ask the active local brain for a podcast/listening script."""
    mode = (req.mode or "podcast").strip().lower()
    if mode not in ("podcast", "listening"):
        raise HTTPException(status_code=400, detail="mode 必须是 podcast 或 listening")
    if not (req.topic.strip() or req.source_text.strip()):
        raise HTTPException(status_code=400, detail="请提供主题或原文")
    agent, ready, model_name = _openworld_brain(request)
    if not ready:
        raise HTTPException(
            status_code=409,
            detail="本地大脑未就绪：请到「AI Agent」选择一个已下载的模型，或先配置外部 OpenAI 兼容端点",
        )
    if mode == "podcast":
        instruction = (
            "你是双人播客编剧。把材料改写成自然、有来有回的中文/英文对话，"
            "两位主持人 A 与 B 分工明确，不要念稿，不要空洞吹捧。"
            f"目标时长约 {req.duration_min} 分钟，语言 {req.language}，语气 {req.tone or '自然、克制'}。"
            "只输出 JSON；segments 里 speaker 只能是 A 或 B。"
        )
    else:
        instruction = (
            "你是听力教材编辑。把材料改写成一段适合精听的独白，"
            "再出 4 道理解题（每题 3 个选项并给出 answer）。"
            f"难度 {req.level}，语言 {req.language}，目标时长约 {req.duration_min} 分钟。"
            "只输出 JSON；segments 里 speaker 用 Narrator。"
        )
    material = req.source_text.strip() or req.topic.strip()
    prompt = f"{instruction}\n\n材料：\n{material[:10000]}"
    try:
        result = agent.router.chat(
            prompt, system=instruction, max_new_tokens=2048,
            schema=_OPENWORLD_SCRIPT_SCHEMA,
        )
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=422, detail=f"脚本生成失败：{e}") from e
    if not result.get("ok"):
        raise HTTPException(status_code=422, detail=result.get("error") or "脚本生成失败")
    data = result.get("data")
    if not isinstance(data, dict):
        raise HTTPException(status_code=422, detail="模型没有返回结构化脚本")
    segments = [
        {"speaker": str(s.get("speaker") or ("A" if mode == "podcast" else "Narrator")),
         "text": str(s.get("text") or "").strip()}
        for s in (data.get("segments") or []) if isinstance(s, dict) and str(s.get("text") or "").strip()
    ]
    if len(segments) < 2:
        raise HTTPException(status_code=422, detail="模型返回的脚本段落不足")
    return {
        "ok": True,
        "mode": mode,
        "title": str(data.get("title") or req.topic or "Untitled"),
        "segments": segments[:60],
        "questions": data.get("questions") or [],
        "model": model_name,
    }


@app.post("/api/openworld/audio/synthesize")
async def openworld_audio_synthesize(
    request: Request, req: OpenWorldAudioSynthReq,
) -> dict[str, Any]:
    """Synthesize each script segment with local TTS and concatenate the WAVs."""
    if not req.segments:
        raise HTTPException(status_code=400, detail="脚本为空")
    if len(req.segments) > 60:
        raise HTTPException(status_code=400, detail="一次最多合成 60 段")
    total = sum(len(s.text) for s in req.segments)
    if total > 24000:
        raise HTTPException(status_code=400, detail="总文本超过 24000 字符")
    mgr = _piper_manager(request)
    caps = piper_runtime.capabilities(APP_ROOT)
    voices = [v.get("id") for v in (caps.get("voices") or []) if v.get("id")]
    if not caps.get("installed") or not voices:
        raise HTTPException(status_code=503, detail="Piper 未安装或没有可用音色，请先安装本地 TTS 引擎")
    voice_a = req.voice_a or voices[0]
    voice_b = req.voice_b or (voices[1] if len(voices) > 1 else voice_a)
    job_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
    out_dir = APP_ROOT / "openworld" / "audio"
    out_dir.mkdir(parents=True, exist_ok=True)
    parts: list[Path] = []
    used: list[dict[str, Any]] = []
    try:
        for seg in req.segments:
            voice = seg.voice_id or (voice_b if seg.speaker.upper() == "B" else voice_a)
            if voice not in voices:
                raise HTTPException(status_code=400, detail=f"未知音色：{voice}")
            info = await asyncio.to_thread(mgr.synthesize, voice, seg.text)
            path = Path(str(info.get("path") or ""))
            if not path.is_file():
                raise HTTPException(status_code=422, detail="TTS 没有返回音频文件")
            parts.append(path)
            used.append({
                "speaker": seg.speaker, "voice_id": voice,
                "duration_s": info.get("duration_s", 0), "path": str(path),
            })
        target = out_dir / f"{job_id}.wav"
        merged = await asyncio.to_thread(
            openworld_runtime.concat_wavs, parts, target, gap_ms=req.gap_ms,
        )
    except HTTPException:
        raise
    except piper_runtime.PiperError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    except Exception as e:  # noqa: BLE001
        raise _openworld_http_error(e) from e
    return {
        "ok": True,
        "job_id": job_id,
        "title": req.title,
        "path": merged["path"],
        "duration_s": merged["duration_s"],
        "sample_rate": merged["sample_rate"],
        "size_bytes": merged["size_bytes"],
        "segments": used,
        "url": f"/api/openworld/audio/file/{job_id}.wav",
    }


@app.get("/api/openworld/audio/file/{job_id}.wav")
def openworld_audio_file(job_id: str) -> FileResponse:
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", job_id or ""):
        raise HTTPException(status_code=400, detail="bad job id")
    root = (APP_ROOT / "openworld" / "audio").resolve()
    target = (root / f"{job_id}.wav").resolve()
    if not str(target).startswith(str(root)) or not target.is_file():
        raise HTTPException(status_code=404, detail="audio not found")
    return FileResponse(target, media_type="audio/wav", filename=target.name)


@app.post("/api/openworld/decide")
def openworld_decide(request: Request, req: OpenWorldDecideReq) -> dict[str, Any]:
    """One-step decision for a small game (currently Snake)."""
    agent, ready, model_name = _openworld_brain(request)
    if not ready:
        raise HTTPException(status_code=409, detail="本地大脑未就绪")
    if req.game != "snake":
        raise HTTPException(status_code=400, detail="目前只支持 snake")
    schema = {
        "type": "object",
        "required": ["action"],
        "properties": {"action": {"type": "string", "enum": ["up", "down", "left", "right"]}},
    }
    prompt = (
        "你在玩贪吃蛇。网格 20x20，坐标原点左上，x 向右，y 向下。"
        "蛇头为 snake[0]，身体按顺序排列，food 是食物坐标，"
        "禁止反向移动，撞墙或撞身体即失败。只输出下一步动作。\n"
        f"状态：{json.dumps(req.state, ensure_ascii=False)[:6000]}"
    )
    result = agent.router.chat(prompt, system="你是精确的游戏决策器，只输出 JSON。",
                               max_new_tokens=64, schema=schema)
    if not result.get("ok") or not isinstance(result.get("data"), dict):
        raise HTTPException(status_code=422, detail=result.get("error") or "决策失败")
    return {"ok": True, "action": result["data"].get("action"), "model": model_name}


@app.post("/api/openworld/turtle/ask")
def openworld_turtle_ask(request: Request, req: OpenWorldTurtleReq) -> dict[str, Any]:
    """Answer one yes/no question as the Turtle Soup host."""
    agent, ready, model_name = _openworld_brain(request)
    if not ready:
        raise HTTPException(status_code=409, detail="本地大脑未就绪")
    schema = {
        "type": "object",
        "required": ["verdict", "reply"],
        "properties": {
            "verdict": {"type": "string", "enum": ["yes", "no", "irrelevant", "close"]},
            "reply": {"type": "string"},
        },
    }
    history = "\n".join(
        f"Q: {h.get('question','')}\nA: {h.get('answer','')}"
        for h in req.history[-12:] if isinstance(h, dict)
    )
    prompt = (
        "你是海龟汤主持人。汤面、汤底与之前的问答如下。"
        "玩家问一个只能回答是/否/无关/接近的问题；不要泄露汤底，"
        "不要编造与汤底冲突的事实。回答要短。\n\n"
        f"汤面：{req.surface}\n汤底（只供你判断，不可直接说出）：{req.secret}\n"
        f"历史：\n{history}\n\n玩家问题：{req.question}"
    )
    result = agent.router.chat(prompt, system="你是海龟汤主持人，只输出 JSON。",
                               max_new_tokens=200, schema=schema)
    if not result.get("ok") or not isinstance(result.get("data"), dict):
        raise HTTPException(status_code=422, detail=result.get("error") or "主持失败")
    return {"ok": True, **result["data"], "model": model_name}
