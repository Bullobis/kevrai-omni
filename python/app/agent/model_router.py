"""Model router — selects and invokes the reasoning LLM for the agent.

The agent is model-agnostic: the reasoning "brain" can be

* a locally-loaded MNN model (default, same runtime as the drama agent), or
* a small HuggingFace causal LM run through Transformers on CPU
  (``llm_runtime``), which needs no separate server.

If no brain is configured/available, :meth:`is_ready` reports not-ready and the
agent falls back to its deterministic rule-based mode for simple tool queries.

The chosen brain is persisted as a small JSON state file so it survives sidecar
restarts.
"""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

from ..structured_output import complete_json

log = logging.getLogger("kevrai.agent")


def _looks_like_model_ref(repo: str) -> bool:
    """Whether ``repo`` is a HuggingFace id or a local model path.

    Local paths must not be rejected just because they use Windows
    backslashes: the desktop app supports Windows, and a downloaded model
    selected from the UI is an absolute path there.
    """
    value = str(repo or "").strip()
    if not value:
        return False
    if "/" in value or "\\" in value:
        return True
    try:
        return Path(value).expanduser().is_dir()
    except OSError:
        return False


class ModelRouter:
    """Routes agent reasoning to a configured local LLM backend."""

    def __init__(self, state_path: str | Path | None = None) -> None:
        self._state_path = Path(state_path) if state_path else None
        # brain spec: None (auto → MNN) or ("mnn", None) /
        # ("transformers", "owner/repo").
        self._backend: tuple[str | None, str | None] = self._load_state()
        self._last_model_name: str = ""
        # A single shared brain manager so the (lazily loaded) model is loaded
        # once and reused across ReAct turns, not reloaded on every turn.
        self._brain_manager: Any = None

    def _brain(self) -> Any:
        if self._brain_manager is None:
            from ..llm_runtime import TextBrainManager

            self._brain_manager = TextBrainManager()
        return self._brain_manager

    # ------------------------------------------------------------------
    # State persistence
    # ------------------------------------------------------------------
    def _load_state(self) -> tuple[str | None, str | None]:
        if not self._state_path or not self._state_path.exists():
            return (None, None)
        try:
            data = json.loads(self._state_path.read_text(encoding="utf-8"))
            kind = str(data.get("type") or "").strip()
            repo = data.get("repo")
            if kind == "transformers" and isinstance(repo, str) and _looks_like_model_ref(repo):
                return ("transformers", repo)
            if kind == "openai" and isinstance(repo, str) and "|" in repo:
                return ("openai", repo)
            if kind == "mnn":
                if isinstance(repo, str) and Path(repo).expanduser().is_dir():
                    return ("mnn", repo)
                return ("mnn", None)
        except Exception as e:  # noqa: BLE001
            log.warning("brain state unreadable, ignoring: %s", e)
        return (None, None)

    def _save_state(self) -> None:
        if not self._state_path:
            return
        kind, repo = self._backend
        self._state_path.parent.mkdir(parents=True, exist_ok=True)
        payload: dict[str, Any] = {"type": kind or "auto"}
        if kind == "transformers":
            payload["repo"] = repo
        if kind == "openai":
            payload["repo"] = repo
        if kind == "mnn" and repo:
            payload["repo"] = repo
        self._state_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # ------------------------------------------------------------------
    # Configuration
    # ------------------------------------------------------------------
    def configure(self, spec: str | None) -> None:
        """Set the brain from a compact spec.

        ``None``/``""``/``"auto"`` → auto (MNN if loaded, otherwise rule mode),
        ``"mnn"`` → use the currently loaded MNN model,
        ``"mnn:/abs/path"`` → load that downloaded MNN model on first chat,
        ``"transformers:owner/repo"`` → run that HF causal LM on CPU,
        ``"openai:http://host:port/v1|model"`` → an OpenAI-compatible server
        (llama.cpp, vLLM, SGLang, Ollama), typically on a GPU box.
        """
        spec = (spec or "").strip()
        if spec in ("", "auto"):
            self._backend = (None, None)
        elif spec == "mnn" or spec.startswith("mnn:"):
            repo = spec.split(":", 1)[1].strip() if ":" in spec else ""
            if repo:
                p = Path(repo).expanduser()
                if not p.is_dir():
                    raise ValueError("mnn brain needs an existing model directory")
                repo = str(p)
            self._backend = ("mnn", repo or None)
        elif spec.startswith("transformers:"):
            repo = spec.split(":", 1)[1].strip()
            if not _looks_like_model_ref(repo):
                raise ValueError(
                    "transformers brain needs an 'owner/repo' id or local path")
            self._backend = ("transformers", repo)
        elif spec.startswith("openai:"):
            rest = spec.split(":", 1)[1].strip()
            if "|" not in rest:
                raise ValueError(
                    "openai brain needs 'openai:<base_url>|<model>'")
            base_url, model = rest.rsplit("|", 1)
            if not base_url.startswith(("http://", "https://")) or not model:
                raise ValueError(
                    "openai brain needs 'openai:<http(s)://...>|<model>'")
            self._backend = ("openai", f"{base_url}|{model}")
        else:
            raise ValueError(f"unknown brain spec: {spec!r}")
        self._save_state()

    @property
    def backend(self) -> tuple[str | None, str | None]:
        return self._backend

    # ------------------------------------------------------------------
    # MNN
    # ------------------------------------------------------------------
    def _check_mnn(self) -> tuple[bool, str]:
        try:
            from .. import mnn_runtime

            status = mnn_runtime.status()
            loaded = bool(status.get("loaded"))
            name = str(status.get("model_name") or "")
            return loaded, name
        except Exception as e:  # noqa: BLE001
            log.debug("MNN runtime check failed: %s", e)
            return False, ""

    # ------------------------------------------------------------------
    def is_ready(self) -> tuple[bool, str]:
        """Return (ready, model_name).

        A Transformers brain reports ready as soon as it is configured — the
        weights download/load lazily on first chat, so readiness must not pay
        that cost. MNN/auto uses the actual loaded-state check.
        """
        kind, repo = self._backend
        if kind == "transformers":
            name = f"transformers:{repo}"
            self._last_model_name = name
            # A selected local directory that has since been moved or deleted
            # must not claim readiness: the agent would enter LLM mode and
            # then fail on its first turn. Remote ids stay lazy (they may be
            # downloaded on first use).
            if repo and os.path.isabs(repo) and not Path(repo).expanduser().is_dir():
                return False, name
            return True, name
        if kind == "openai":
            model = (repo or "").rsplit("|", 1)[-1]
            name = f"openai:{model}"
            self._last_model_name = name
            return True, name
        if kind == "mnn" and repo:
            name = f"mnn:{Path(repo).name}"
            self._last_model_name = name
            try:
                from .. import mnn_runtime
                if not Path(repo).expanduser().is_dir():
                    return False, name
                mnn_runtime.validate_model_dir(repo)
                return bool(mnn_runtime.is_engine_available()), name
            except Exception as e:  # noqa: BLE001
                log.debug("MNN model check failed: %s", e)
                return False, name
        loaded, name = self._check_mnn()
        if kind == "mnn":
            self._last_model_name = name
            return loaded, name
        # auto
        self._last_model_name = name
        return loaded, name

    # ------------------------------------------------------------------
    def chat(
        self,
        prompt: str,
        system: str = "",
        max_new_tokens: int = 2048,
        should_stop=None,
        schema: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Traced wrapper around the backend-specific implementation."""
        from ..ai_trace import record

        started = time.monotonic()
        try:
            result = self._chat(prompt, system, max_new_tokens,
                               should_stop, schema)
        except Exception as exc:  # noqa: BLE001 - record then re-raise
            record("brain_chat", backend=self._backend[0] or "auto",
                   model=self._backend[1], structured=schema is not None,
                   duration_ms=int((time.monotonic() - started) * 1000),
                   ok=False, error_type=type(exc).__name__)
            raise
        record("brain_chat", backend=self._backend[0] or "auto",
               model=self._backend[1], structured=schema is not None,
               duration_ms=int((time.monotonic() - started) * 1000),
               ok=bool(result.get("ok")),
               error_type=result.get("error_type"),
               output_chars=len(result.get("text") or ""))
        return result

    def _chat(
        self,
        prompt: str,
        system: str = "",
        max_new_tokens: int = 2048,
        should_stop=None,
        schema: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Invoke the reasoning LLM; returns ``{"ok": ..., "text": ...}``.

        When ``schema`` is supplied the backend is asked for a JSON value that
        validates against it; the parsed value is returned under ``data`` and
        serialised into ``text`` for callers that only expect text.
        """
        kind, repo = self._backend
        full = f"{system}\n\n{prompt}" if system else prompt

        if kind == "transformers":
            try:
                manager = self._brain()
                if schema is not None:
                    if not hasattr(manager, "answer_json"):
                        return {"ok": False,
                                "error": "当前大脑不支持结构化输出",
                                "error_type": "StructuredUnsupported"}
                    data = manager.answer_json(
                        repo or "", prompt, schema, system=system,
                        max_new_tokens=max_new_tokens,
                        should_stop=should_stop,
                    )
                    return {"ok": True, "text": json.dumps(
                        data, ensure_ascii=False),
                        "data": data, "model_name": f"transformers:{repo}"}
                # 用 chat template 包住 ReAct 指令；instruct 模型直接续写裸
                # 文本会退化成符号串（SmolLM2 实测输出「；；；」）。
                if hasattr(manager, "answer"):
                    text = (manager.answer(repo or "", prompt, system=system,
                                           max_new_tokens=max_new_tokens,
                                           should_stop=should_stop)
                            or "").strip()
                else:  # 兼容旧 manager / 测试替身
                    text = (manager.generate(repo or "", prompt,
                                             max_new_tokens=max_new_tokens,
                                             should_stop=should_stop)
                            or "").strip()
                if not text:
                    return {"ok": False, "error": "LLM returned empty text",
                            "error_type": "EmptyOutput"}
                return {"ok": True, "text": text,
                        "model_name": f"transformers:{repo}"}
            except Exception as e:  # noqa: BLE001
                log.warning("transformers brain chat failed: %s", e)
                return {"ok": False, "error": str(e),
                        "error_type": type(e).__name__}

        # OpenAI-compatible server (llama.cpp / vLLM / SGLang / Ollama).
        if kind == "openai":
            try:
                from .. import openai_runtime
                base_url, model = (repo or "").rsplit("|", 1)
                res = openai_runtime.chat(
                    base_url, model, prompt, system=system,
                    max_tokens=max_new_tokens, schema=schema,
                    api_key=os.environ.get("KEVRAI_OPENAI_API_KEY", ""),
                )
                if not res.get("ok"):
                    return {"ok": False,
                            "error": res.get("error") or "OpenAI 端点调用失败",
                            "error_type": res.get("error_type", "OpenAIError"),
                            "model_name": f"openai:{model}"}
                return {**res, "model_name": f"openai:{model}"}
            except Exception as e:  # noqa: BLE001
                log.warning("openai-compatible brain chat failed: %s", e)
                return {"ok": False, "error": str(e),
                        "error_type": type(e).__name__}

        # MNN (forced, a selected downloaded model, or auto).
        kind, selected_mnn = self._backend
        if kind == "mnn" and selected_mnn:
            try:
                from .. import mnn_runtime
                status = mnn_runtime.status()
                current = str(status.get("model_dir") or "")
                same = bool(current) and Path(current).resolve() == Path(selected_mnn).resolve()
                if not status.get("loaded") or not same:
                    mnn_runtime.load_model(selected_mnn)
            except Exception as e:  # noqa: BLE001
                log.warning("selected MNN brain failed to load: %s", e)
                return {"ok": False, "error": str(e),
                        "error_type": type(e).__name__,
                        "model_name": f"mnn:{Path(selected_mnn).name}"}
        ready, name = self._check_mnn()
        if not ready:
            return {
                "ok": False,
                "error": (
                    "对话 AI 未就绪：可在 Agent 页选择一个本地「大脑」模型进入自主模式，"
                    "或在「MNN 引擎」页加载对话模型。未就绪时 Agent 仍可执行确定性工具操作。"
                ),
                "error_type": "LlmNotReady",
                "model_name": name,
            }
        try:
            from .. import mnn_runtime

            if schema is not None:
                def _mnn_json_text(p: str) -> str:
                    asked = f"{system}\n\n{p}" if system else p
                    return str(mnn_runtime.chat(
                        asked, max_new_tokens=max_new_tokens).get("text") or "")

                data = complete_json(_mnn_json_text, prompt, schema)
                return {"ok": True, "text": json.dumps(data, ensure_ascii=False),
                        "data": data, "model_name": name}

            res = mnn_runtime.chat(full, max_new_tokens=max_new_tokens)
            text = str(res.get("text") or "").strip()
            if not text:
                return {"ok": False, "error": "LLM returned empty text",
                        "error_type": "EmptyOutput"}
            return {"ok": True, "text": text, "model_name": name}
        except Exception as e:  # noqa: BLE001
            log.exception("agent LLM call failed")
            return {"ok": False, "error": str(e),
                    "error_type": type(e).__name__}

    # ------------------------------------------------------------------
    def answer_stream(
        self,
        question: str,
        *,
        system: str = "",
        max_new_tokens: int = 512,
        should_stop=None,
    ):
        """Stream the *final answer* as an iterator of ``str`` deltas.

        The transformers brain streams token-by-token (chat template, reasoning
        block held back). Backends without streaming (MNN, or a router that does
        not support it) degrade to a single-chunk generator over the blocking
        answer, so callers can iterate uniformly. The generator's return value is
        the complete answer text.
        """
        kind, repo = self._backend
        if kind == "transformers":
            manager = self._brain()
            if hasattr(manager, "answer_stream"):
                return manager.answer_stream(
                    repo or "", question, system=system,
                    max_new_tokens=max_new_tokens, should_stop=should_stop,
                )
            return manager.generate_stream(
                repo or "", question,
                max_new_tokens=max_new_tokens, should_stop=should_stop,
            )
        # Non-streaming fallback: run the blocking chat() and emit it as one
        # chunk so the agent's final-answer path still has something to forward.
        res = self.chat(question, system=system, max_new_tokens=max_new_tokens,
                        should_stop=should_stop)
        text = ""
        if isinstance(res, dict):
            text = str(res.get("text") or "")

        def _single_chunk():
            if text:
                yield text
            return text

        return _single_chunk()
