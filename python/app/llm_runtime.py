"""Text-LLM "brain" runtime for the autonomous agent (transformers, CPU).

The agent's ReAct loop needs a reasoning model. MNN is one backend (see
``mnn_runtime``); this module adds a backend that loads a small HuggingFace
causal LM directly through Transformers (the same pip environment as the
multimodal runtime), so the agent can plan and call tools fully on-device
without a separate server.

Heavy and optional: the model is downloaded and loaded lazily on the first
chat, never just to report readiness.
"""
from __future__ import annotations

import gc
import logging
import threading
from pathlib import Path
from typing import Any

from .multimodal_runtime import import_transformers
from .settings import default_data_root
from .structured_output import complete_json

log = logging.getLogger("kevrai.brain")


class BrainError(RuntimeError):
    """Base error for the text brain."""


class BrainEngineMissing(BrainError):
    """The Transformers engine is not installed."""


class BrainModelError(BrainError):
    """The model could not be loaded or run."""


class BrainParamError(BrainError):
    """Invalid parameters supplied to the brain."""


class _StopOnSignal:
    """Transformers StoppingCriteria that trips when a cancel signal is set."""

    def __init__(self, signal) -> None:
        self._signal = signal
        self.tripped = False

    def __call__(self, input_ids, scores, **kwargs) -> bool:
        try:
            if self._signal():
                self.tripped = True
                return True
        except Exception as e:  # noqa: BLE001  never let a faulty signal stall decode
            log.debug("brain stop signal raised, ignoring: %s", e)
        return False


# Curated, verified small instruct models suitable as an on-device brain.
# (repo -> human label). Sizes are the published safetensors totals.
BRAIN_MODELS: dict[str, str] = {
    "HuggingFaceTB/SmolLM2-135M-Instruct": "SmolLM2 135M (lightest)",
    "HuggingFaceTB/SmolLM2-360M-Instruct": "SmolLM2 360M (balanced)",
    "Qwen/Qwen3-0.6B": "Qwen3 0.6B (stronger)",
}


class TextBrainManager:
    """Loads and runs a small causal LM via Transformers."""

    def __init__(self, data_root: Path | None = None) -> None:
        self.data_root = Path(data_root) if data_root is not None else default_data_root()
        self._repo: str | None = None
        self._model: Any = None
        self._tokenizer: Any = None
        self._torch: Any = None
        self._tf: Any = None
        # Loading and generation are not safe to run concurrently on one model;
        # serialize brain use across agent sessions/threads.
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    def _open(self, repo: str) -> None:
        if self._model is not None and self._repo == repo:
            return
        if not isinstance(repo, str) or not repo.strip():
            raise BrainParamError("brain model must be an 'owner/name' repo id or local path")
        repo = repo.strip()
        local = Path(repo).expanduser()
        is_local = local.is_dir()
        if not is_local and "/" not in repo:
            raise BrainParamError("brain model must be an 'owner/name' repo id or local path")
        try:
            tf = import_transformers(self.data_root)
            import torch  # engine torch, resolvable after the path bootstrap

            tokenizer_kw: dict[str, Any] = {}
            if is_local:
                tokenizer_kw["local_files_only"] = True
            tokenizer = tf.AutoTokenizer.from_pretrained(repo, **tokenizer_kw)
            # Use GPU when available; device_map="auto" also shards a model too
            # large for one card. It needs accelerate, so fall back to CPU if
            # that optional dependency is absent.
            load_kw: dict[str, Any] = {"torch_dtype": "auto"}
            if is_local:
                load_kw["local_files_only"] = True
            cuda_ok = bool(
                getattr(getattr(torch, "cuda", None), "is_available", lambda: False)()
            )
            if cuda_ok:
                load_kw["device_map"] = "auto"
            try:
                model = tf.AutoModelForCausalLM.from_pretrained(repo, **load_kw)
            except Exception:
                if "device_map" not in load_kw:
                    raise
                load_kw.pop("device_map", None)
                model = tf.AutoModelForCausalLM.from_pretrained(repo, **load_kw)
            model.eval()
            if not cuda_ok and hasattr(model, "to"):
                model.to("cpu")
        except ImportError as e:
            raise BrainEngineMissing(
                "Transformers 引擎未安装：请先在「多模态对话」页安装引擎。"
            ) from e
        except Exception as e:  # noqa: BLE001
            raise BrainModelError(f"无法加载模型 {repo}: {e}") from e
        self._torch = torch
        self._tf = tf
        self._tokenizer = tokenizer
        self._model = model
        self._repo = repo

    # ------------------------------------------------------------------
    def _context_size(self) -> int:
        """Best-effort maximum context the loaded model supports."""
        candidates: list[Any] = [
            getattr(self._tokenizer, "model_max_length", None),
            getattr(getattr(self._model, "config", None),
                    "max_position_embeddings", None),
        ]
        for cand in candidates:
            if cand is None:
                continue
            try:
                value = int(cand)
            except (TypeError, ValueError):
                continue
            # Tokenizers sometimes expose a huge sentinel (e.g. 1e30).
            if 128 <= value <= 2_000_000:
                return value
        return 4096

    def generate(
        self,
        repo: str,
        prompt: str,
        *,
        system: str = "",
        max_new_tokens: int = 1024,
        should_stop=None,
    ) -> str:
        if not prompt or not str(prompt).strip():
            raise BrainParamError("prompt is empty")
        max_new_tokens = int(max_new_tokens)
        if not (1 <= max_new_tokens <= 4096):
            raise BrainParamError("max_new_tokens must be within [1,4096]")
        with self._lock:
            self._open(repo)
            try:
                torch = self._torch
                tokenizer = self._tokenizer
                sys_text = (
                    f"{system}\n\n" if system and str(system).strip() else ""
                )
                full_text = f"{sys_text}{prompt}"
                ids = tokenizer(full_text)["input_ids"]
                budget = self._context_size() - max_new_tokens
                if budget < 64:
                    raise BrainParamError(
                        "max_new_tokens too large for the model context window"
                    )
                if len(ids) > budget:
                    # Keep the (short) system prefix plus the most recent
                    # scratchpad — drop the oldest intermediate steps so the
                    # trailing "Thought:" anchor survives.
                    if sys_text:
                        sys_ids = tokenizer(sys_text)["input_ids"]
                        if len(sys_ids) < budget:
                            p_ids = tokenizer(
                                prompt, add_special_tokens=False
                            )["input_ids"]
                            ids = sys_ids + p_ids[-(budget - len(sys_ids)):]
                        else:
                            ids = sys_ids[-budget:]
                    else:
                        ids = ids[-budget:]
                    log.info(
                        "brain prompt exceeded context; truncated to %d tokens",
                        len(ids),
                    )
                input_ids = torch.tensor([ids], dtype=torch.long)
                # Cooperative mid-generation stop: check the cancel signal after
                # each token so Stop is responsive even within one long CPU turn.
                stopping = None
                if should_stop is not None:
                    criteria = _StopOnSignal(should_stop)
                    stopping = self._tf.StoppingCriteriaList([criteria])
                # The agent pre-assembles a full ReAct prompt (system
                # instructions + scratchpad, ending in "Thought: "), so we
                # continue it as a raw completion. Wrapping an instruct model's
                # chat template would make it answer conversationally instead
                # of emitting the next Thought/Action. A mild repetition
                # penalty keeps greedy decoding from falling into token loops.
                with torch.no_grad():
                    output = self._model.generate(
                        input_ids,
                        max_new_tokens=max_new_tokens,
                        do_sample=False,
                        stopping_criteria=stopping,
                        repetition_penalty=1.1,
                    )
                generated = output[0][len(ids):]
                return tokenizer.decode(
                    generated, skip_special_tokens=True
                ).strip()
            except BrainError:
                raise
            except Exception as e:  # noqa: BLE001
                raise BrainModelError(f"大脑生成失败: {e}") from e

    # ------------------------------------------------------------------
    def answer_json(
        self,
        repo: str,
        question: str,
        schema: dict[str, Any],
        *,
        system: str = "",
        max_new_tokens: int = 512,
        should_stop=None,
        attempts: int = 2,
    ) -> Any:
        """Answer with a JSON value validated against ``schema``.

        The model is asked for JSON only; the reply is extracted, validated,
        and retried once with the concrete validation error.  This is the
        backend-agnostic reliability layer for tool arguments, structured
        extraction, and machine-readable knowledge-base answers.
        """
        if not isinstance(schema, dict) or not schema:
            raise BrainParamError("schema must be a non-empty JSON object")

        def _generate(prompt: str) -> str:
            return self.answer(
                repo,
                prompt,
                system=system or (
                    "你是严格的结构化输出引擎。只输出 JSON，不要解释。"
                ),
                max_new_tokens=max_new_tokens,
                should_stop=should_stop,
            )

        return complete_json(_generate, question, schema, attempts=attempts)

    # ------------------------------------------------------------------
    def unload(self) -> None:
        """Release the loaded model/tokenizer (used between compare runs so we
        never hold several models in RAM at once)."""
        with self._lock:
            self._model = None
            self._tokenizer = None
            self._repo = None
            self._torch = None
            self._tf = None
        gc.collect()

    def answer(
        self,
        repo: str,
        question: str,
        *,
        system: str = "",
        max_new_tokens: int = 512,
        should_stop=None,
    ) -> str:
        """Answer a standalone user question using the model's chat template
        (as opposed to ``generate``, which continues a raw ReAct scratchpad).

        ``should_stop`` is a zero-arg callable polled after every generated
        token, matching :meth:`generate`. Before v4.17.8 this kwarg was missing
        while ``ModelRouter.chat`` always passed it, so a Transformers brain
        raised ``TypeError`` on every autonomous turn.
        """
        if not question or not str(question).strip():
            raise BrainParamError("question is empty")
        max_new_tokens = int(max_new_tokens)
        if not (1 <= max_new_tokens <= 4096):
            raise BrainParamError("max_new_tokens must be within [1,4096]")
        with self._lock:
            self._open(repo)
            try:
                torch = self._torch
                tok = self._tokenizer
                messages: list[dict[str, str]] = []
                if system and str(system).strip():
                    messages.append({"role": "system", "content": system})
                messages.append({"role": "user", "content": question})
                prompt_text = tok.apply_chat_template(
                    messages, tokenize=False, add_generation_prompt=True
                )
                ids = tok(prompt_text, add_special_tokens=False)["input_ids"]
                budget = self._context_size() - max_new_tokens
                if budget < 64:
                    raise BrainParamError(
                        "max_new_tokens too large for the model context window"
                    )
                if len(ids) > budget:
                    ids = ids[-budget:]
                input_ids = torch.tensor([ids], dtype=torch.long)
                stopping = None
                if should_stop is not None:
                    stopping = self._tf.StoppingCriteriaList(
                        [_StopOnSignal(should_stop)])
                with torch.no_grad():
                    output = self._model.generate(
                        input_ids,
                        max_new_tokens=max_new_tokens,
                        do_sample=False,
                        stopping_criteria=stopping,
                    )
                generated = output[0][len(ids):]
                return strip_reasoning(
                    tok.decode(generated, skip_special_tokens=True)
                )
            except BrainError:
                raise
            except Exception as e:  # noqa: BLE001
                raise BrainModelError(f"回答生成失败: {e}") from e

    # ------------------------------------------------------------------
    def answer_stream(
        self,
        repo: str,
        question: str,
        *,
        system: str = "",
        max_new_tokens: int = 512,
        should_stop=None,
    ):
        """Stream a standalone answer token-by-token (chat template).

        Mirrors :meth:`answer` prompt construction (system + user through the
        model's chat template) but yields incremental text deltas as they decode,
        via a Transformers ``TextIteratorStreamer`` running ``generate`` on a
        background thread (``skip_prompt=True``). The leading ``<think>…``
        reasoning block a Qwen3-style model emits is held back — it is NOT
        streamed — and only the post-``</think>`` answer is yielded, matching
        :func:`strip_reasoning`.

        Returns a generator: iterate it to receive ``str`` deltas; the generator's
        return value (``StopIteration.value``) is the full, reasoning-stripped
        answer. ``should_stop`` (a callable -> bool) is polled after each token
        so a cancel request interrupts decode promptly.
        """
        if not question or not str(question).strip():
            raise BrainParamError("question is empty")
        max_new_tokens = int(max_new_tokens)
        if not (1 <= max_new_tokens <= 4096):
            raise BrainParamError("max_new_tokens must be within [1,4096]")
        return self._answer_stream_iter(
            repo, question, system=system,
            max_new_tokens=max_new_tokens, should_stop=should_stop,
        )

    def _answer_stream_iter(
        self,
        repo: str,
        question: str,
        *,
        system: str,
        max_new_tokens: int,
        should_stop,
    ):
        with self._lock:
            self._open(repo)
            try:
                torch = self._torch
                tf = self._tf
                tok = self._tokenizer
                messages: list[dict[str, str]] = []
                if system and str(system).strip():
                    messages.append({"role": "system", "content": system})
                messages.append({"role": "user", "content": question})
                # The final user-facing answer should stream straight away: a
                # Qwen3-style model otherwise opens a long ``<think>…`` block
                # that (especially on CPU) can swallow the whole token budget
                # before closing, so nothing becomes visible. Ask the template
                # to skip reasoning; templates that do not support the kwarg
                # fall back to the plain template (the incremental strip below
                # still holds any leading reasoning back).
                try:
                    prompt_text = tok.apply_chat_template(
                        messages, tokenize=False, add_generation_prompt=True,
                        enable_thinking=False,
                    )
                except TypeError:
                    prompt_text = tok.apply_chat_template(
                        messages, tokenize=False, add_generation_prompt=True
                    )
                ids = tok(prompt_text, add_special_tokens=False)["input_ids"]
                budget = self._context_size() - max_new_tokens
                if budget < 64:
                    raise BrainParamError(
                        "max_new_tokens too large for the model context window"
                    )
                if len(ids) > budget:
                    ids = ids[-budget:]
                input_ids = torch.tensor([ids], dtype=torch.long)

                streamer = tf.TextIteratorStreamer(
                    tok, skip_prompt=True, skip_special_tokens=True
                )
                stopping = None
                if should_stop is not None:
                    criteria = _StopOnSignal(should_stop)
                    stopping = tf.StoppingCriteriaList([criteria])

                err_holder: dict[str, BaseException] = {}

                def _run() -> None:
                    try:
                        with torch.no_grad():
                            self._model.generate(
                                input_ids,
                                max_new_tokens=max_new_tokens,
                                do_sample=False,
                                repetition_penalty=1.1,
                                stopping_criteria=stopping,
                                streamer=streamer,
                            )
                    except BaseException as e:  # surface to the consumer thread
                        err_holder["e"] = e

                worker = threading.Thread(target=_run, daemon=True)
                worker.start()

                # Incremental reasoning stripping: while the model is still
                # inside an (unclosed) <think> block we hold everything back and
                # yield nothing; once </think> arrives we stream the suffix. If
                # there is no think block at all we stream straight away.
                def visible(full: str) -> str:
                    if "</think>" in full:
                        return full.split("</think>", 1)[1]
                    if full.lstrip().startswith("<think"):
                        return ""  # still reasoning — hidden for now
                    return full

                pending = ""
                emitted = 0
                try:
                    for chunk in streamer:
                        if should_stop is not None:
                            try:
                                if should_stop():
                                    break
                            except Exception as e:  # noqa: BLE001
                                log.debug("answer stop signal raised: %s", e)
                        pending += chunk
                        vis = visible(pending)
                        if len(vis) > emitted:
                            delta = vis[emitted:]
                            emitted = len(vis)
                            yield delta
                        if "e" in err_holder:
                            break
                finally:
                    worker.join(timeout=30)
                if "e" in err_holder:
                    raise BrainModelError(
                        f"回答流式生成失败: {err_holder['e']}"
                    ) from err_holder["e"]
                # Reconcile with strip_reasoning: if the model never emitted a
                # closing </think> (max tokens mid-reasoning), strip_reasoning
                # would return the whole buffer — emit whatever we held back so
                # the streamed total equals the persisted answer.
                final = strip_reasoning(pending)
                if len(final) > emitted:
                    yield final[emitted:]
                return final
            except BrainError:
                raise
            except Exception as e:  # noqa: BLE001
                raise BrainModelError(f"回答流式生成失败: {e}") from e


COMPARE_MAX_MODELS = 4


def strip_reasoning(text: str) -> str:
    """Drop a Qwen3-style ``<think>…</think>`` reasoning block, leaving the
    final answer. If no closing tag is present the text is returned as-is."""
    s = str(text or "")
    if "</think>" in s:
        s = s.split("</think>", 1)[1]
    return s.strip()


def compare_answers(
    manager: TextBrainManager,
    repos: list[str],
    question: str,
    *,
    system: str = "",
    max_new_tokens: int = 512,
) -> list[dict[str, Any]]:
    """Ask one question to several local models and return their answers.

    Models run sequentially and are unloaded after each (the host may have only
    a few GB of RAM). A failure for one model is captured, not raised, so the
    other answers still come back."""
    if not isinstance(repos, (list, tuple)) or not repos:
        raise BrainParamError("select at least one model to compare")
    if len(repos) > COMPARE_MAX_MODELS:
        raise BrainParamError(
            f"at most {COMPARE_MAX_MODELS} models can be compared at once"
        )
    if not question or not str(question).strip():
        raise BrainParamError("question is empty")
    results: list[dict[str, Any]] = []
    for repo in repos:
        try:
            ans = manager.answer(
                repo, question, system=system,
                max_new_tokens=max_new_tokens,
            )
            results.append({"repo": repo, "answer": ans, "error": None})
        except BrainError as e:
            results.append({"repo": repo, "answer": "", "error": str(e)})
        finally:
            unload = getattr(manager, "unload", None)
            if callable(unload):
                unload()  # real unload frees the model and never raises
    return results
