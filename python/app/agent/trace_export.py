"""ATIF-style agent trajectory export and replay.

A conversation stored in :class:`AgentMemory` is rendered into a portable,
schema-tagged JSON document (``ATIF-v1.0`` shape: an ordered list of steps,
each with source / message / tool_calls / observation) so trajectories can be
archived, reviewed offline, diffed and validated without the app.  The export
is local-only: it contains exactly what is already in the session history, no
hidden prompt or model weights.

``validate_trace`` re-checks structural invariants (step order, unique
tool-call ids, observations referencing known calls) and ``replay_trace``
turns a trace back into a flat timeline used by reviewers/UI.
"""
from __future__ import annotations

import json
import time
from typing import Any

SCHEMA_VERSION = "ATIF-v1.0"
_ALLOWED_SOURCES = ("user", "agent", "system", "tool")


def _parse_params(raw: Any) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    text = str(raw or "").strip()
    if not text:
        return {}
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return {"_raw": text}


def build_trace(
    messages: list[dict[str, Any]],
    *,
    session_id: str = "",
    title: str = "",
    created_at: float | None = None,
) -> dict[str, Any]:
    """Convert stored messages into an ATIF-v1.0 trace document.

    * A user/system message becomes its own step.
    * An assistant message that records a tool invocation becomes an ``agent``
      step with one ``tool_calls`` entry; the call id is derived from the
      message row id so it is stable across exports.
    * A ``tool`` role row (content = tool observation) is attached to the
      preceding agent step as ``observation.results`` when its ``tool_name``
      matches the outstanding call, otherwise it becomes its own tool step.
    """
    steps: list[dict[str, Any]] = []
    pending: dict[str, dict[str, Any]] = {}  # tool_name -> open call
    pending_step: dict[str, Any] | None = None

    for idx, m in enumerate(messages or []):
        role = str(m.get("role") or "user").lower()
        content = str(m.get("content") or "")
        ts = m.get("created_at")
        try:
            ts_val = float(ts) if ts is not None else None
        except (TypeError, ValueError):
            ts_val = None
        if ts_val is None and steps:
            ts_val = steps[-1].get("timestamp")

        if role == "assistant" and (m.get("tool_name") or m.get("tool_params")):
            call_id = f"call_{m.get('id', idx + 1)}"
            step: dict[str, Any] = {
                "step_id": len(steps) + 1,
                "timestamp": ts_val,
                "source": "agent",
                "message": content,
                "tool_calls": [{
                    "tool_call_id": call_id,
                    "function_name": str(m.get("tool_name") or ""),
                    "arguments": _parse_params(m.get("tool_params")),
                }],
            }
            steps.append(step)
            pending[str(m.get("tool_name") or "")] = {
                "tool_call_id": call_id, "step": step,
            }
            pending_step = step
            # Keep the call open until its result arrives (or the trace ends).
            _ = pending_step
            continue

        if role == "tool":
            tname = str(m.get("tool_name") or "")
            call = pending.pop(tname, None)
            if call is not None:
                call["step"].setdefault("observation", {"results": []})
                call["step"]["observation"]["results"].append({
                    "source_call_id": call["tool_call_id"],
                    "content": content,
                })
                if ts_val is not None and call["step"].get("timestamp") is None:
                    call["step"]["timestamp"] = ts_val
                continue
            # Orphan observation (e.g. its call was edited out): keep it visible.
            steps.append({
                "step_id": len(steps) + 1,
                "timestamp": ts_val,
                "source": "tool",
                "message": content,
                "tool_calls": [],
            })
            continue

        source = "user" if role == "user" else ("system" if role == "system" else "agent")
        steps.append({
            "step_id": len(steps) + 1,
            "timestamp": ts_val,
            "source": source,
            "message": content,
            "tool_calls": [],
        })

    return {
        "schema_version": SCHEMA_VERSION,
        "session_id": session_id,
        "title": title,
        "created_at": created_at if created_at is not None else time.time(),
        "exported_at": time.time(),
        "steps": steps,
    }


def validate_trace(trace: dict[str, Any]) -> list[str]:
    """Return a list of structural problems (empty list == valid)."""
    issues: list[str] = []
    if not isinstance(trace, dict):
        return ["trace is not an object"]
    if trace.get("schema_version") != SCHEMA_VERSION:
        issues.append(f"unexpected schema_version: {trace.get('schema_version')!r}")
    steps = trace.get("steps")
    if not isinstance(steps, list):
        return issues + ["steps is not a list"]
    call_ids: set[str] = set()
    last_id = 0
    for i, step in enumerate(steps):
        if not isinstance(step, dict):
            issues.append(f"step {i} is not an object")
            continue
        sid = step.get("step_id")
        if not isinstance(sid, int) or sid <= last_id:
            issues.append(f"step_id out of order at index {i}: {sid!r}")
        else:
            last_id = sid
        src = step.get("source")
        if src not in _ALLOWED_SOURCES:
            issues.append(f"step {sid}: invalid source {src!r}")
        calls = step.get("tool_calls") or []
        if not isinstance(calls, list):
            issues.append(f"step {sid}: tool_calls is not a list")
            calls = []
        for call in calls:
            cid = (call or {}).get("tool_call_id")
            if not cid:
                issues.append(f"step {sid}: tool call without tool_call_id")
            elif cid in call_ids:
                issues.append(f"step {sid}: duplicate tool_call_id {cid!r}")
            else:
                call_ids.add(cid)
            if not (call or {}).get("function_name"):
                issues.append(f"step {sid}: tool call without function_name")
        obs = step.get("observation") or {}
        for res in (obs.get("results") or []) if isinstance(obs, dict) else []:
            ref = (res or {}).get("source_call_id")
            if ref and ref not in call_ids:
                issues.append(f"step {sid}: observation references unknown call {ref!r}")
    return issues


def replay_trace(trace: dict[str, Any]) -> list[dict[str, Any]]:
    """Flatten a trace into an ordered timeline for review/replay.

    Each event: ``{index, step_id, kind, source, text, tool_name?, tool_args?,
    call_id?, status?}``.  Deterministic and side-effect free — it does not
    re-run any tool.
    """
    events: list[dict[str, Any]] = []
    for step in trace.get("steps") or []:
        sid = step.get("step_id")
        source = step.get("source") or "agent"
        msg = str(step.get("message") or "")
        calls = step.get("tool_calls") or []
        if msg.strip() or not calls:
            events.append({
                "index": len(events), "step_id": sid, "kind": "message",
                "source": source, "text": msg,
                "tool_name": "", "tool_args": None, "call_id": "",
                "status": "",
            })
        elif calls:
            # An agent step whose only payload is a tool call still appears as a
            # (possibly empty) message event when it carries text; handled above.
            pass
        for call in calls:
            events.append({
                "index": len(events), "step_id": sid, "kind": "tool_call",
                "source": "agent",
                "text": str(call.get("function_name") or ""),
                "tool_name": str(call.get("function_name") or ""),
                "tool_args": call.get("arguments"),
                "call_id": str(call.get("tool_call_id") or ""),
                "status": "",
            })
        obs = step.get("observation") or {}
        results = obs.get("results") if isinstance(obs, dict) else None
        for res in results or []:
            events.append({
                "index": len(events), "step_id": sid, "kind": "observation",
                "source": "tool", "text": str((res or {}).get("content") or ""),
                "tool_name": "", "tool_args": None,
                "call_id": str((res or {}).get("source_call_id") or ""),
                "status": "ok",
            })
    return events


def export_trace_json(trace: dict[str, Any], *, indent: int = 2) -> str:
    return json.dumps(trace, ensure_ascii=False, indent=indent) + "\n"


def trace_summary(trace: dict[str, Any]) -> dict[str, Any]:
    """Small counters for list views and health checks."""
    steps = trace.get("steps") or []
    calls = sum(len(s.get("tool_calls") or []) for s in steps)
    bots = sum(1 for s in steps if s.get("source") == "agent")
    users = sum(1 for s in steps if s.get("source") == "user")
    return {
        "schema_version": trace.get("schema_version"),
        "steps": len(steps),
        "user_steps": users,
        "agent_steps": bots,
        "tool_calls": calls,
        "issues": len(validate_trace(trace)),
    }


__all__ = [
    "SCHEMA_VERSION",
    "build_trace",
    "export_trace_json",
    "replay_trace",
    "trace_summary",
    "validate_trace",
]
