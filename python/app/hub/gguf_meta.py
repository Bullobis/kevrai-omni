"""Read the leading GGUF metadata without downloading model weights.

Community GGUF repos sometimes omit both ``pipeline_tag`` and any usable task
tag. Guessing from the repo name is unsafe: a GGUF file can hold a quantized
text model, a diffusion backbone, or an audio component. The GGUF header itself
is authoritative enough to distinguish the common cases, so this module parses
the small metadata prefix fetched with an HTTP Range request.

Only the first few metadata pairs are inspected. Anything truncated, unknown, or
ambiguous returns ``None``; callers must keep the model unlabelled rather than
guess.
"""
from __future__ import annotations

import struct
from collections.abc import Mapping
from typing import Any

# GGUF spec: https://github.com/ggerganov/ggml/blob/master/docs/gguf.md
_GGUF_MAGIC = b"GGUF"
_GGUF_MAX_STRING = 16 * 1024 * 1024
_GGUF_MAX_ARRAY = 10_000

# `general.architecture` values supported by llama.cpp's LLM_ARCH_NAMES.
# This is deliberately a conservative text/embedding subset: clip, t5,
# wavtokenizer and TTS architectures are excluded so they never get llama.cpp
# merely because they share the container. New architectures stay unlabelled
# until added here.
_LLAMA_TEXT_ARCHS = frozenset({
    "llama", "llama4", "qwen", "qwen2", "qwen2moe", "qwen2vl", "qwen3",
    "qwen3moe", "qwen3next", "qwen3vl", "qwen3vlmoe", "qwen35", "qwen35moe",
    "qwen4exp", "mistral3", "mistral4", "mistral-large4", "gemma", "gemma2",
    "gemma3", "gemma3n", "gemma4", "phi2", "phi3", "phimoe", "deepseek",
    "deepseek2", "deepseek32", "deepseek4", "deepseek41", "glm4", "glm4moe",
    "command-r", "cohere2", "cohere2moe", "jamba", "mamba", "mamba2", "dbrx",
    "olmo", "olmo2", "olmoe", "granite", "granitemoe", "exaone", "exaone4",
    "gpt-oss", "lfm2", "lfm2moe", "lfm3", "nemotron", "internlm2",
    "minicpm", "minicpm3", "minimax-01", "minimax-m2", "minimax-m3",
    "kimi-k3", "step35", "smollm3", "hunyuan-dense", "hunyuan-moe",
})

# stable-diffusion.cpp top-level architectures seen in real GGUF files.
_DIFFUSION_ARCHS = frozenset({
    "flux", "sd1", "sdxl", "sd3", "wan", "hunyuan", "qwen_image",
})

_GGUF_TYPE_UINT8 = 0
_GGUF_TYPE_INT8 = 1
_GGUF_TYPE_UINT16 = 2
_GGUF_TYPE_INT16 = 3
_GGUF_TYPE_UINT32 = 4
_GGUF_TYPE_INT32 = 5
_GGUF_TYPE_FLOAT32 = 6
_GGUF_TYPE_BOOL = 7
_GGUF_TYPE_STRING = 8
_GGUF_TYPE_ARRAY = 9
_GGUF_TYPE_UINT64 = 10
_GGUF_TYPE_INT64 = 11
_GGUF_TYPE_FLOAT64 = 12


class _Truncated(Exception):
    """The prefix ended before the requested field was complete."""


def _read_str(data: bytes, pos: int) -> tuple[str, int]:
    if pos + 8 > len(data):
        raise _Truncated
    (n,) = struct.unpack_from("<Q", data, pos)
    pos += 8
    if n > _GGUF_MAX_STRING or pos + n > len(data):
        raise _Truncated
    return data[pos:pos + n].decode("utf-8", "replace"), pos + n


def _read_value(data: bytes, pos: int, value_type: int) -> tuple[Any, int]:
    if value_type == _GGUF_TYPE_STRING:
        return _read_str(data, pos)
    if value_type == _GGUF_TYPE_ARRAY:
        if pos + 12 > len(data):
            raise _Truncated
        subtype, count = struct.unpack_from("<IQ", data, pos)
        pos += 12
        if count > _GGUF_MAX_ARRAY:
            raise _Truncated
        values: list[Any] = []
        for _ in range(count):
            value, pos = _read_value(data, pos, subtype)
            values.append(value)
        return values, pos
    widths = {
        _GGUF_TYPE_UINT8: 1, _GGUF_TYPE_INT8: 1,
        _GGUF_TYPE_UINT16: 2, _GGUF_TYPE_INT16: 2,
        _GGUF_TYPE_UINT32: 4, _GGUF_TYPE_INT32: 4, _GGUF_TYPE_FLOAT32: 4,
        _GGUF_TYPE_BOOL: 1,
        _GGUF_TYPE_UINT64: 8, _GGUF_TYPE_INT64: 8, _GGUF_TYPE_FLOAT64: 8,
    }
    width = widths.get(value_type)
    if width is None or pos + width > len(data):
        raise _Truncated
    if width == 1:
        value = data[pos]
    elif width == 2:
        value = struct.unpack_from("<H", data, pos)[0]
    elif width == 4:
        value = struct.unpack_from("<I", data, pos)[0]
    else:
        value = struct.unpack_from("<Q", data, pos)[0]
    return value, pos + width


def parse_metadata_prefix(data: bytes, max_keys: int = 64) -> dict[str, Any]:
    """Return the readable leading metadata pairs from a GGUF byte prefix.

    A short/truncated prefix is normal (tokenizer arrays can be huge); partial
    metadata is returned instead of raising. ``general.architecture`` is the
    first key in every real GGUF writer we have seen, but the parser does not
    assume that ordering.
    """
    if not data.startswith(_GGUF_MAGIC) or len(data) < 24:
        return {}
    version, tensor_count, kv_count = struct.unpack_from("<IQQ", data, 4)
    if version not in (2, 3) or kv_count <= 0:
        return {}
    pos = 24
    out: dict[str, Any] = {}
    for _ in range(min(kv_count, max_keys)):
        try:
            key, pos = _read_str(data, pos)
            if pos + 4 > len(data):
                break
            value_type = struct.unpack_from("<I", data, pos)[0]
            pos += 4
            value, pos = _read_value(data, pos, value_type)
        except (_Truncated, struct.error, ValueError):
            break
        if key:
            out[key] = value
    return out


def stage_engine_from_metadata(metadata: Mapping[str, Any]) -> str:
    """Return an engine id for unambiguous GGUF metadata, else ``""``."""
    arch = str(metadata.get("general.architecture", "") or "").strip().lower()
    if not arch:
        return ""
    if arch in _LLAMA_TEXT_ARCHS:
        return "llama.cpp"
    if arch in _DIFFUSION_ARCHS:
        return "comfyui"
    return ""
