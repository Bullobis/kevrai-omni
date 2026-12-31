"""Local chat-template inspection and a safe fallback renderer.

LM Studio-style template parsing, implemented locally: read the chat template
straight out of a model directory *without* loading weights — either from the
GGUF metadata key ``tokenizer.chat_template`` (a pure-Python reader for the
GGUF header/KV section, no ``gguf`` package needed) or from a Hugging Face
``tokenizer_config.json``.  From the template text we derive the prompt family,
reasoning markers (``<think>`` …) and tool-call markers, and we can render a
plain prompt for the handful of families whose wire format is unambiguous.

Rendering has three tiers, from most to least faithful:
1. ``render_with_jinja`` — when the template is a Jinja template (almost all HF
   / GGUF ``chat_template`` strings are), evaluate it inside a locked-down
   Jinja2 sandbox (no file/system access, size-bounded output).  This is what
   LM Studio does, so arbitrary/new families work without code changes.
2. ``render_chat`` — reviewed hard-coded renderers for common families, used
   when Jinja is unavailable or the template raises.
3. ``render_auto`` — picks the best available path for a model path + messages.
"""
from __future__ import annotations

import json
import math
import struct
from pathlib import Path
from typing import Any, BinaryIO

GGUF_MAGIC = b"GGUF"
# Only metadata is read; cap the amount of KV bytes we are willing to walk so a
# corrupt header cannot make us scan a 60 GB file.
MAX_METADATA_BYTES = 64 * 1024 * 1024
MAX_STRING_BYTES = 4 * 1024 * 1024
MAX_ARRAY_ITEMS = 1_000_000

# GGUF metadata value type ids (see ggml-org/ggml docs/gguf.md)
_T_UINT8, _T_INT8, _T_UINT16, _T_INT16 = 0, 1, 2, 3
_T_UINT32, _T_INT32, _T_FLOAT32, _T_BOOL = 4, 5, 6, 7
_T_STRING, _T_ARRAY, _T_UINT64, _T_INT64, _T_FLOAT64 = 8, 9, 10, 11, 12
_FIXED_SIZES = {
    _T_UINT8: 1, _T_INT8: 1, _T_UINT16: 2, _T_INT16: 2,
    _T_UINT32: 4, _T_INT32: 4, _T_FLOAT32: 4, _T_BOOL: 1,
    _T_UINT64: 8, _T_INT64: 8, _T_FLOAT64: 8,
}

# Template markers → (family, confidence).  Order matters: the most specific
# markers first so a Qwen template (which is ChatML underneath) is reported as
# qwen rather than chatml.
_FAMILY_MARKERS: list[tuple[str, tuple[str, ...]]] = [
    ("llama3", ("<|start_header_id|>", "<|eot_id|>")),
    ("gemma", ("<start_of_turn>",)),
    ("llama2", ("<<SYS>>",)),
    ("mistral", ("[INST]",)),
    ("deepseek", ("<｜User｜>", "<｜begin▁of▁sentence｜>", "deepseek")),
    ("qwen", ("<|im_start|>", "qwen")),
    ("chatml", ("<|im_start|>",)),
    ("phi3", ("<|user|>\n", "<|end|>\n", "<|system|>")),
    ("zephyr", ("<|system|>", "<|user|>")),
    ("phi", ("<|user|>", "<|assistant|>", "<|end|>")),
]

REASONING_MARKERS = {
    "think": "<think>",
    "think_close": "</think>",
    "think_special": "<|thought|>",
    "gemini_thought": "<|channel|>",
}

TOOL_CALL_MARKERS = ("<tool_call>", "<|tool_call|>", "<|python_tag|>", "<tool_response>")

_MISSING: Any = None


class GGUFError(ValueError):
    """Malformed or unsupported GGUF metadata."""


def _read_exact(fh: BinaryIO, n: int) -> bytes:
    data = fh.read(n)
    if len(data) != n:
        raise GGUFError("unexpected end of GGUF metadata")
    return data


def _read_string(fh: BinaryIO) -> str:
    (length,) = struct.unpack("<Q", _read_exact(fh, 8))
    if length > MAX_STRING_BYTES:
        raise GGUFError("string too large in GGUF metadata")
    raw = _read_exact(fh, length)
    return raw.decode("utf-8", errors="replace")


_FIXED_FORMATS = {
    _T_UINT8: "<B", _T_INT8: "<b", _T_UINT16: "<H", _T_INT16: "<h",
    _T_UINT32: "<I", _T_INT32: "<i", _T_FLOAT32: "<f", _T_BOOL: "<B",
    _T_UINT64: "<Q", _T_INT64: "<q", _T_FLOAT64: "<d",
}


def _skip_value(fh: BinaryIO, vtype: int, *, keep: bool = False) -> Any:
    """Read (when ``keep``) or skip one GGUF value."""
    if vtype in _FIXED_SIZES:
        raw = _read_exact(fh, _FIXED_SIZES[vtype])
        if not keep:
            return _MISSING
        val: Any = struct.unpack(_FIXED_FORMATS[vtype], raw)[0]
        if vtype == _T_BOOL:
            val = bool(val)
        return val
    if vtype == _T_STRING:
        val_str = _read_string(fh)
        return val_str if keep else _MISSING
    if vtype == _T_ARRAY:
        elem_type, count = struct.unpack("<IQ", _read_exact(fh, 12))
        if count > MAX_ARRAY_ITEMS:
            raise GGUFError("array too large in GGUF metadata")
        if elem_type in _FIXED_SIZES:
            fh.seek(_FIXED_SIZES[elem_type] * count, 1)
            return _MISSING
        if elem_type == _T_STRING:
            # token lists can be huge; only keep small ones (e.g. capabilities)
            if keep and count <= 64:
                return [_read_string(fh) for _ in range(count)]
            for _ in range(count):
                (length,) = struct.unpack("<Q", _read_exact(fh, 8))
                fh.seek(length, 1)
            return _MISSING
        for _ in range(count):
            _skip_value(fh, elem_type, keep=False)
        return _MISSING
    raise GGUFError(f"unknown GGUF value type {vtype}")


_KEEP_PREFIXES = (
    "tokenizer.chat_template", "tokenizer.ggml.model", "tokenizer.ggml.bos_token_id",
    "tokenizer.ggml.eos_token_id", "tokenizer.ggml.unknown_token_id",
    "general.architecture", "general.name", "general.basename",
    # Recommended sampler parameters written by recent gguf-py releases
    # (ggml-org/llama.cpp gguf-py/gguf/constants.py: Keys.General.
    # SAMPLING_*).  llama.cpp tools can consume these natively; we surface
    # them so Kevrai's inspection/CLI paths do not silently drop them.
    "general.sampling.",
)

# GGUF key → public sampling field name and validation range.
_SAMPLING_FIELDS: tuple[tuple[str, str, tuple[float, float]], ...] = (
    ("general.sampling.temp", "temperature", (0.0, 10.0)),
    ("general.sampling.top_k", "top_k", (0, 1_000_000)),
    ("general.sampling.top_p", "top_p", (0.0, 1.0)),
    ("general.sampling.min_p", "min_p", (0.0, 1.0)),
    ("general.sampling.xtc_probability", "xtc_probability", (0.0, 1.0)),
    ("general.sampling.xtc_threshold", "xtc_threshold", (0.0, 1.0)),
    ("general.sampling.penalty_repeat", "repeat_penalty", (0.0, 10.0)),
    ("general.sampling.penalty_last_n", "repeat_last_n", (-1, 1_000_000)),
    ("general.sampling.mirostat", "mirostat", (0, 2)),
    ("general.sampling.mirostat_tau", "mirostat_tau", (0.0, 100.0)),
    ("general.sampling.mirostat_eta", "mirostat_eta", (0.0, 1.0)),
)


def extract_sampling_defaults(meta: dict[str, Any]) -> dict[str, Any]:
    """Pull validated ``general.sampling.*`` values from GGUF metadata.

    Unknown keys, wrong types, NaN/inf and out-of-range values are ignored:
    sampling metadata is advisory and must never make a model unloadable.
    """
    out: dict[str, Any] = {}
    seq = meta.get("general.sampling.sequence")
    if isinstance(seq, str) and 0 < len(seq) <= 64:
        out["sequence"] = seq
    for key, name, (lo, hi) in _SAMPLING_FIELDS:
        raw = meta.get(key)
        if isinstance(raw, bool) or raw is None:
            continue
        if not isinstance(raw, (int, float)):
            continue
        val = float(raw)
        if not math.isfinite(val) or val < lo or val > hi:
            continue
        if name in ("top_k", "repeat_last_n", "mirostat"):
            out[name] = int(val)
        else:
            out[name] = val
    return out


def read_gguf_metadata(path: str | Path) -> dict[str, Any]:
    """Read the metadata KV section of a GGUF file.

    Returns a dict of the keys relevant to template inspection (other keys are
    skipped, not stored).  Raises GGUFError for non-GGUF or corrupt files.
    """
    p = Path(path)
    with p.open("rb") as fh:
        if fh.read(4) != GGUF_MAGIC:
            raise GGUFError("not a GGUF file")
        (version,) = struct.unpack("<I", _read_exact(fh, 4))
        if version not in (1, 2, 3):
            raise GGUFError(f"unsupported GGUF version {version}")
        if version == 1:
            # v1 counts are uint32; treat the same as v2/v3 for our purposes.
            _tensor_count, kv_count = struct.unpack("<II", _read_exact(fh, 8))
        else:
            _tensor_count, kv_count = struct.unpack("<QQ", _read_exact(fh, 16))
        start = fh.tell()
        out: dict[str, Any] = {"__version__": version}
        for _ in range(kv_count):
            if fh.tell() - start > MAX_METADATA_BYTES:
                raise GGUFError("GGUF metadata exceeds scan limit")
            key = _read_string(fh)
            (vtype,) = struct.unpack("<I", _read_exact(fh, 4))
            keep = key.startswith(_KEEP_PREFIXES)
            val = _skip_value(fh, vtype, keep=keep)
            if keep and val is not _MISSING:
                out[key] = val
        return out


def _tokenizer_config_template(model_dir: Path) -> str:
    """Extract chat_template from tokenizer_config.json (string or list form)."""
    cfg_path = model_dir / "tokenizer_config.json"
    if not cfg_path.is_file():
        return ""
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    tpl = cfg.get("chat_template")
    if isinstance(tpl, str):
        return tpl
    # HF allows a list of {name, template} entries; prefer the default one.
    if isinstance(tpl, list):
        for item in tpl:
            if isinstance(item, dict) and isinstance(item.get("template"), str):
                name = str(item.get("name", "")).lower()
                if name in ("default", "tool_use", ""):
                    return item["template"]
        for item in tpl:
            if isinstance(item, dict) and isinstance(item.get("template"), str):
                return item["template"]
    return ""


def detect_family(template: str) -> str:
    low = (template or "").lower()
    if not low:
        return "unknown"
    if "<|start_header_id|>" in low and "<|eot_id|>" in low:
        return "llama3"
    if "<start_of_turn>" in low:
        return "gemma"
    if "<<sys>>" in low:
        return "llama2"
    if "[inst]" in low:
        return "mistral"
    if "<｜user｜>" in low or "<｜begin▁of▁sentence｜>" in low or "deepseek" in low:
        return "deepseek"
    if "<|im_start|>" in low:
        # Qwen's ChatML variant names itself in the template header/comments.
        return "qwen" if "qwen" in low else "chatml"
    # Phi-3 uses <|user|>\n and <|end|>\n; Zephyr uses <|system|>/<|user|>
    # with <|endoftext|>.  Check those before the generic phi markers.
    if "<|system|>" in low and "<|user|>" in low:
        return "zephyr"
    if "<|user|>\n" in low and "<|end|>" in low:
        return "phi3"
    if "<|user|>" in low and "<|end|>" in low:
        return "phi"
    return "unknown"


def detect_markers(template: str) -> dict[str, Any]:
    low = (template or "").lower()
    reasoning = [k for k, v in REASONING_MARKERS.items() if v in low]
    tools = [m for m in TOOL_CALL_MARKERS if m in low]
    return {
        "reasoning": bool(reasoning),
        "reasoning_markers": reasoning,
        "tool_calls": bool(tools),
        "tool_call_markers": tools,
    }


def find_gguf_files(model_dir: str | Path, limit: int = 20) -> list[Path]:
    root = Path(model_dir)
    if root.is_file() and root.suffix.lower() == ".gguf":
        return [root]
    if not root.is_dir():
        return []
    out: list[Path] = []
    for p in sorted(root.rglob("*.gguf")):
        if p.is_file():
            out.append(p)
            if len(out) >= limit:
                break
    return out


def inspect_chat_template(model_path: str | Path) -> dict[str, Any]:
    """Inspect the chat template of a model file or model directory.

    Looks at GGUF metadata first (any ``*.gguf`` under a directory), then
    ``tokenizer_config.json`` in the directory.  Returns a JSON-friendly dict;
    never raises for a missing/corrupt file — ``source`` becomes ``"none"``.
    """
    p = Path(model_path)
    result: dict[str, Any] = {
        "path": str(p),
        "source": "none",
        "family": "unknown",
        "chat_template": "",
        "tokenizer_model": "",
        "bos_token_id": None,
        "eos_token_id": None,
        "reasoning": False,
        "reasoning_markers": [],
        "tool_calls": False,
        "tool_call_markers": [],
        "sampling_defaults": {},
        "sampling_source": "none",
        "gguf_files": [],
        "errors": [],
    }
    meta: dict[str, Any] = {}
    if p.is_dir():
        files = find_gguf_files(p)
        result["gguf_files"] = [f.name for f in files]
        for f in files:
            try:
                meta = read_gguf_metadata(f)
            except (OSError, GGUFError) as e:
                result["errors"].append(f"{f.name}: {e}")
                continue
            if meta.get("tokenizer.chat_template"):
                result["source"] = "gguf_metadata"
                result["gguf_file"] = f.name
                break
    elif p.is_file() and p.suffix.lower() == ".gguf":
        try:
            meta = read_gguf_metadata(p)
        except (OSError, GGUFError) as e:
            result["errors"].append(str(e))
        result["gguf_files"] = [p.name]
        if meta.get("tokenizer.chat_template"):
            result["source"] = "gguf_metadata"
            result["gguf_file"] = p.name

    tpl = str(meta.get("tokenizer.chat_template") or "")
    if not tpl:
        # tokenizer_config lives beside the model dir; for a .gguf file use
        # its parent directory as a best-effort fallback.
        cfg_dir = p if p.is_dir() else p.parent
        tpl = _tokenizer_config_template(cfg_dir)
        if tpl:
            result["source"] = "tokenizer_config"

    result["chat_template"] = tpl
    result["tokenizer_model"] = str(meta.get("tokenizer.ggml.model") or "")
    result["bos_token_id"] = meta.get("tokenizer.ggml.bos_token_id")
    result["eos_token_id"] = meta.get("tokenizer.ggml.eos_token_id")
    result["family"] = detect_family(tpl)
    result.update(detect_markers(tpl))
    defaults = extract_sampling_defaults(meta)
    if defaults:
        result["sampling_defaults"] = defaults
        result["sampling_source"] = "gguf_metadata"
    return result


# ---------------------------------------------------------------------------
# Fallback prompt renderers for well-known families.  These are intentionally
# minimal and reviewed; they exist so a runtime without a tokenizer can still
# produce a sane prompt for a locally placed model.
# ---------------------------------------------------------------------------
def _clean_messages(messages: list[dict[str, Any]]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for m in messages or []:
        role = str(m.get("role") or "user").lower()
        content = "" if m.get("content") is None else str(m.get("content"))
        if role not in ("system", "user", "assistant", "tool"):
            role = "user"
        out.append({"role": role, "content": content})
    if not out:
        raise ValueError("messages is empty")
    return out


def render_chat(messages: list[dict[str, Any]], family: str) -> str:
    """Render ``messages`` as a prompt string for a known template family.

    Raises ValueError for an unknown family (callers should fall back to the
    model's own tokenizer instead of guessing).
    """
    msgs = _clean_messages(messages)
    system = "\n\n".join(m["content"] for m in msgs if m["role"] == "system")
    convo = [m for m in msgs if m["role"] != "system"]

    if family == "chatml" or family == "qwen":
        parts: list[str] = []
        if system:
            parts.append(f"<|im_start|>system\n{system}<|im_end|>\n")
        for m in convo:
            parts.append(f"<|im_start|>{m['role']}\n{m['content']}<|im_end|>\n")
        parts.append("<|im_start|>assistant\n")
        return "".join(parts)

    if family == "llama3":
        parts = ["<|begin_of_text|>"]
        if system:
            parts.append(
                f"<|start_header_id|>system<|end_header_id|>\n\n{system}<|eot_id|>")
        for m in convo:
            parts.append(
                f"<|start_header_id|>{m['role']}<|end_header_id|>\n\n"
                f"{m['content']}<|eot_id|>")
        parts.append("<|start_header_id|>assistant<|end_header_id|>\n\n")
        return "".join(parts)

    if family == "mistral":
        # Mistral has no dedicated system slot; fold it into the first user turn.
        turns: list[tuple[str, str]] = []
        for m in convo:
            if m["role"] == "user":
                turns.append(("user", m["content"]))
            elif m["role"] == "assistant":
                turns.append(("assistant", m["content"]))
        if not turns:
            turns = [("user", system or "")]
        parts = ["<s>"]
        for i, (role, content) in enumerate(turns):
            if role == "user":
                prefix = f"{system}\n\n{content}" if (i == 0 and system) else content
                parts.append(f"[INST] {prefix} [/INST]")
            else:
                parts.append(f" {content}</s>")
        return "".join(parts)

    if family == "gemma":
        parts = ["<bos>"]
        for m in convo:
            role = "model" if m["role"] == "assistant" else "user"
            content = m["content"]
            if m["role"] == "user" and system and not any(
                    x["role"] == "user" for x in convo[:convo.index(m)]):
                content = f"{system}\n\n{content}"
            parts.append(f"<start_of_turn>{role}\n{content}<end_of_turn>\n")
        parts.append("<start_of_turn>model\n")
        return "".join(parts)

    if family == "deepseek":
        parts = ["<｜begin▁of▁sentence｜>"]
        if system:
            parts.append(system)
        for m in convo:
            if m["role"] == "user":
                parts.append(f"<｜User｜>{m['content']}")
            elif m["role"] == "assistant":
                parts.append(f"<｜Assistant｜>{m['content']}<｜end▁of▁sentence｜>")
        parts.append("<｜Assistant｜>")
        return "".join(parts)

    if family == "phi3":
        parts = []
        if system:
            parts.append(f"<|system|>\n{system}<|end|>\n")
        for m in convo:
            parts.append(f"<|{m['role']}|>\n{m['content']}<|end|>\n")
        parts.append("<|assistant|>\n")
        return "".join(parts)

    if family == "phi":
        parts = []
        if system:
            parts.append(f"<|system|>\n{system}<|end|>\n")
        for m in convo:
            parts.append(f"<|{m['role']}|>\n{m['content']}<|end|>\n")
        parts.append("<|assistant|>\n")
        return "".join(parts)

    if family == "zephyr":
        parts = []
        if system:
            parts.append(f"<|system|>\n{system}<|endoftext|>\n")
        for m in convo:
            parts.append(f"<|{m['role']}|>\n{m['content']}<|endoftext|>\n")
        parts.append("<|assistant|>\n")
        return "".join(parts)

    if family == "llama2":
        parts = ["<s>"]
        first_user = True
        for m in convo:
            if m["role"] == "user":
                body = m["content"]
                if first_user and system:
                    body = f"<<SYS>>\n{system}\n<</SYS>>\n\n{body}"
                first_user = False
                parts.append(f"[INST] {body} [/INST]")
            elif m["role"] == "assistant":
                parts.append(f" {m['content']}</s>")
            else:
                parts.append(f" {m['content']}")
        return "".join(parts)

    raise ValueError(f"unsupported template family: {family}")


# ---------------------------------------------------------------------------
# Sandboxed Jinja rendering (LM Studio-style: honour the model's own template)
# ---------------------------------------------------------------------------
MAX_RENDERED_CHARS = 16 * 1024 * 1024
_JINJA_MAX_CONTEXT = 512


class TemplateRenderError(ValueError):
    """The model's Jinja template could not be evaluated."""


def _make_jinja_env() -> Any:
    """Locked-down Jinja environment mirroring HF's chat-template sandbox."""
    from jinja2.sandbox import ImmutableSandboxedEnvironment

    env = ImmutableSandboxedEnvironment(
        autoescape=False,
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
    )

    def raise_exception(message: str) -> None:
        raise TemplateRenderError(str(message))

    def tojson_filter(value: Any, indent: int | None = None) -> str:
        return json.dumps(value, ensure_ascii=False, indent=indent)

    def strftime_now(fmt: str) -> str:
        # Deterministic-ish local time; templates use it for "today's date".
        import datetime as _dt
        return _dt.datetime.now().strftime(fmt)

    env.globals["raise_exception"] = raise_exception
    env.filters["tojson"] = tojson_filter
    env.filters["fromjson"] = lambda x: json.loads(x)
    env.globals["strftime_now"] = strftime_now
    return env


def render_with_jinja(template: str, messages: list[dict[str, Any]], *,
                      add_generation_prompt: bool = True,
                      tools: list[dict[str, Any]] | None = None,
                      bos_token: str = "", eos_token: str = "",
                      stop_strings: list[str] | None = None) -> str:
    """Evaluate a chat template with Jinja2 in an immutable sandbox."""
    if not template or "{{" not in template and "{%" not in template:
        raise TemplateRenderError("not a jinja template")
    msgs = _clean_messages(messages)
    if len(msgs) > _JINJA_MAX_CONTEXT:
        raise TemplateRenderError("too many messages")
    try:
        env = _make_jinja_env()
        tpl = env.from_string(template)
        out = tpl.render(
            messages=msgs,
            add_generation_prompt=add_generation_prompt,
            tools=tools or [],
            bos_token=bos_token or "",
            eos_token=eos_token or "",
            stop_strings=stop_strings or [],
        )
    except TemplateRenderError:
        raise
    except Exception as e:  # noqa: BLE001 - jinja raises many exception types
        raise TemplateRenderError(f"{type(e).__name__}: {e}") from None
    if not isinstance(out, str):
        raise TemplateRenderError("template did not return a string")
    if len(out) > MAX_RENDERED_CHARS:
        raise TemplateRenderError("rendered prompt too large")
    return out


def render_auto(model_path: str | Path, messages: list[dict[str, Any]], *,
                add_generation_prompt: bool = True,
                tools: list[dict[str, Any]] | None = None,
                prefer_jinja: bool = True) -> dict[str, Any]:
    """Inspect ``model_path`` then render with the model's own template.

    Returns ``{prompt, method, family, template_source, errors}`` where
    ``method`` is one of ``"jinja"`` (model's own template, sandboxed),
    ``"family_fallback"`` (reviewed hard-coded renderer) or ``"none"``.
    """
    info = inspect_chat_template(model_path)
    errors: list[str] = list(info.get("errors") or [])
    tpl = info.get("chat_template") or ""
    if prefer_jinja and tpl:
        try:
            prompt = render_with_jinja(tpl, messages,
                                       add_generation_prompt=add_generation_prompt,
                                       tools=tools)
            return {
                "prompt": prompt,
                "method": "jinja",
                "family": info["family"],
                "template_source": info["source"],
                "errors": errors,
            }
        except TemplateRenderError as e:
            errors.append(f"jinja: {e}")
    try:
        prompt = render_chat(messages, info["family"])
        return {
            "prompt": prompt,
            "method": "family_fallback",
            "family": info["family"],
            "template_source": info["source"],
            "errors": errors,
        }
    except ValueError as e:
        errors.append(f"fallback: {e}")
    return {
        "prompt": "",
        "method": "none",
        "family": info["family"],
        "template_source": info["source"],
        "errors": errors,
    }


__all__ = [
    "GGUFError",
    "TemplateRenderError",
    "detect_family",
    "detect_markers",
    "find_gguf_files",
    "inspect_chat_template",
    "read_gguf_metadata",
    "render_auto",
    "render_chat",
    "render_with_jinja",
]
