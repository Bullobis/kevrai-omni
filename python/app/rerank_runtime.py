"""Optional cross-encoder reranking for the local knowledge base.

Retrieval (dense / BM25 / hybrid) is cheap and high-recall; a cross-encoder is
expensive and high-precision.  This module keeps the second stage optional and
lazy: the model is loaded on first use, cached per (repo, device), and any
failure is reported to the caller so retrieval can fall back to the first-stage
ranking instead of failing the request.

The public shape mirrors ``EmbeddingManager`` so the knowledge base can accept
either a real manager or a deterministic test double.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from .embedding_runtime import (
    EmbeddingEngineMissing,
    import_sentence_transformers,
    resolve_model_source,
)
from .settings import default_data_root

log = logging.getLogger("kevrai.rerank")


class RerankError(RuntimeError):
    """Base error for reranking."""


class RerankEngineMissing(RerankError):
    """sentence-transformers / torch could not be loaded."""


class RerankModelError(RerankError):
    """The reranker model could not be loaded or run."""


class RerankManager:
    """Loads and caches ``sentence_transformers.CrossEncoder`` models."""

    def __init__(self, data_root: Path | str | None = None) -> None:
        self.data_root = Path(data_root) if data_root is not None else default_data_root()
        self._cache: dict[tuple[str, str], Any] = {}
        self._device: str | None = None

    def _select_device(self) -> str:
        if self._device is not None:
            return self._device
        try:
            import torch  # type: ignore

            if getattr(torch.cuda, "is_available", lambda: False)():
                self._device = "cuda"
            elif getattr(getattr(torch, "backends", None), "mps", None) and \
                    torch.backends.mps.is_available():
                self._device = "mps"
            else:
                self._device = "cpu"
        except Exception:  # noqa: BLE001 - optional accelerator probe
            self._device = "cpu"
        return self._device

    def load(self, repo: str, *, device: str = "auto") -> Any:
        if not isinstance(repo, str) or "/" not in repo:
            raise RerankModelError("reranker must be an 'owner/name' repo id")
        used = self._select_device() if device in ("", "auto") else str(device)
        key = (repo, used)
        if key in self._cache:
            return self._cache[key]
        try:
            st = import_sentence_transformers(self.data_root)
            source = resolve_model_source(repo, self.data_root)
            model = st.CrossEncoder(str(source), device=used)
        except EmbeddingEngineMissing as exc:
            raise RerankEngineMissing(str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            raise RerankModelError(f"无法加载重排模型 {repo}: {exc}") from exc
        self._cache[key] = model
        return model

    def rerank(
        self,
        repo: str,
        query: str,
        documents: list[str],
        *,
        device: str = "auto",
    ) -> dict[str, Any]:
        """Score ``(query, document)`` pairs, best first.

        Returns ``{"model", "device", "scores", "order"}`` where ``scores``
        aligns with the input order and ``order`` is the descending index
        permutation.  Scores are raw cross-encoder logits; only their order is
        meaningful across models.
        """
        query = str(query or "").strip()
        docs = [str(d or "") for d in documents]
        if not query:
            raise RerankModelError("query is empty")
        if not docs:
            return {"model": repo, "device": device, "scores": [], "order": []}
        if len(docs) > 256:
            raise RerankModelError("too many candidates (max 256)")
        model = self.load(repo, device=device)
        try:
            raw = model.predict([(query, doc) for doc in docs])
        except Exception as exc:  # noqa: BLE001
            raise RerankModelError(f"重排失败: {exc}") from exc
        scores = [float(x) for x in list(raw)]
        order = sorted(range(len(scores)), key=lambda i: (-scores[i], i))
        return {
            "model": repo,
            "device": device,
            "scores": scores,
            "order": order,
        }


__all__ = [
    "RerankEngineMissing",
    "RerankError",
    "RerankManager",
    "RerankModelError",
]
