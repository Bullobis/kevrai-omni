"""Schema-guided JSON output for local LLMs.

Local models are good at prose and mediocre at strict JSON: they add code
fences, prepend an explanation, drop a closing brace, or rename a field.  This
module provides the smallest useful reliability layer around any text
generator:

1. ask the model for JSON only, embedding the schema in the prompt;
2. extract the first complete JSON value from the reply (fences, prose and
   trailing text are tolerated);
3. validate it against the caller's JSON Schema;
4. on failure, retry once with the concrete validation error appended.

It is intentionally dependency-light.  ``jsonschema`` is used when available;
without it, a conservative subset (object/array/required/type/enum) is
checked.  This is *not* token-level constrained decoding -- that belongs in
the inference engine (llama.cpp GBNF, vLLM guided decoding) -- but it makes
the feature usable on the Transformers and MNN backends that Kevrai ships.
"""
from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

MAX_SCHEMA_CHARS = 12_000
MAX_ATTEMPTS = 3


class StructuredOutputError(ValueError):
    """The model did not produce a JSON value matching the schema."""


def _schema_text(schema: Any) -> str:
    try:
        text = json.dumps(schema, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise StructuredOutputError("schema is not JSON-serialisable") from exc
    if len(text) > MAX_SCHEMA_CHARS:
        raise StructuredOutputError(
            f"schema too large ({len(text)} chars, max {MAX_SCHEMA_CHARS})"
        )
    return text


def extract_json(text: str) -> Any:
    """Return the first complete JSON value in ``text``.

    Handles ```` ```json ... ``` ```` fences and leading prose.  Raises
    :class:`StructuredOutputError` when no complete value can be decoded.
    """
    raw = str(text or "").strip()
    if not raw:
        raise StructuredOutputError("model returned empty output")
    # Prefer a fenced block when present; models often wrap the payload.
    fence = re.search(r"```(?:json)?\s*(.*?)```", raw, re.S | re.I)
    if fence:
        raw = fence.group(1).strip()
    decoder = json.JSONDecoder()
    for match in re.finditer(r"[\[{]", raw):
        try:
            value, _end = decoder.raw_decode(raw[match.start():])
            return value
        except json.JSONDecodeError:
            continue
    raise StructuredOutputError("no complete JSON value found in model output")


def _basic_validate(value: Any, schema: Any, path: str = "$") -> list[str]:
    """Conservative fallback validator used when jsonschema is absent."""
    errors: list[str] = []
    if not isinstance(schema, dict):
        return errors
    expected = schema.get("type")
    type_map: dict[str, Any] = {
        "object": dict,
        "array": list,
        "string": str,
        "number": (int, float),
        "integer": int,
        "boolean": bool,
        "null": type(None),
    }
    if isinstance(expected, str) and expected in type_map:
        py_type = type_map[expected]
        if expected == "integer" and isinstance(value, bool):
            errors.append(f"{path}: expected integer, got boolean")
        elif not isinstance(value, py_type):
            errors.append(f"{path}: expected {expected}, got {type(value).__name__}")
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: value {value!r} is not in enum")
    if isinstance(value, dict):
        for key in schema.get("required", []) or []:
            if key not in value:
                errors.append(f"{path}: missing required property {key!r}")
        props = schema.get("properties") or {}
        for key, sub in props.items():
            if key in value:
                errors.extend(_basic_validate(value[key], sub, f"{path}.{key}"))
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for i, item in enumerate(value):
            errors.extend(_basic_validate(item, schema["items"], f"{path}[{i}]"))
    return errors


def validate_json(value: Any, schema: Any) -> list[str]:
    """Return schema violations; an empty list means valid."""
    try:
        import jsonschema  # type: ignore

        validator = jsonschema.Draft202012Validator(schema)
        return [
            f"{'/'.join(str(p) for p in err.absolute_path) or '$'}: {err.message}"
            for err in sorted(validator.iter_errors(value), key=lambda e: list(e.path))
        ]
    except ImportError:
        return _basic_validate(value, schema)
    except Exception as exc:  # noqa: BLE001 - an invalid schema is a caller error
        raise StructuredOutputError(f"invalid JSON schema: {exc}") from exc


def build_json_prompt(question: str, schema: Any) -> str:
    return (
        f"{question}\n\n"
        "只输出一个 JSON 值，不要输出 Markdown 代码块、解释或前后缀。\n"
        "输出必须严格符合下面的 JSON Schema：\n"
        f"{_schema_text(schema)}"
    )


def complete_json(
    generate: Callable[[str], str],
    question: str,
    schema: Any,
    *,
    attempts: int = 2,
) -> Any:
    """Generate, extract, validate, and retry with the validation error.

    ``generate(prompt) -> text`` is the only integration point, so this works
    with Transformers, MNN, or an OpenAI-compatible HTTP backend.
    """
    attempts = max(1, min(int(attempts or 2), MAX_ATTEMPTS))
    prompt = build_json_prompt(question, schema)
    last_error = ""
    for _attempt in range(attempts):
        current = prompt
        if last_error:
            current = (
                f"{prompt}\n\n上一次输出无效：{last_error}\n"
                "请修正后重新输出完整 JSON。"
            )
        raw = generate(current)
        try:
            value = extract_json(raw)
        except StructuredOutputError as exc:
            last_error = str(exc)
            continue
        errors = validate_json(value, schema)
        if not errors:
            return value
        last_error = "; ".join(errors[:8])
    raise StructuredOutputError(
        f"模型未能在 {attempts} 次尝试内生成符合 schema 的 JSON：{last_error}"
    )


__all__ = [
    "StructuredOutputError",
    "build_json_prompt",
    "complete_json",
    "extract_json",
    "validate_json",
]
