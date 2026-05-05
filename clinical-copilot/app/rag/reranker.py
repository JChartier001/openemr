"""Self-hosted cross-encoder reranker (W2_ARCHITECTURE.md §6.3).

Takes the deduplicated candidate set from ``hybrid_retrieve`` (~30
chunks) and re-scores each (query, chunk) pair with a small, fast
cross-encoder model. The reranker is the **quality gate** — it picks
the top 5 chunks the answer model actually sees.

Model: ``BAAI/bge-reranker-base`` by default (configurable via
``COPILOT_RERANKER_MODEL``). ~280 MB ONNX/PyTorch weights, CPU
inference (~50ms per query for 30 candidates).

Self-hosted by design — running the reranker locally avoids adding a
third LLM provider (no Cohere Rerank API), which is what makes the
"no new external providers" claim in the architecture actually hold.

**Fallback path.** If the reranker model fails to load (corrupt
download, OOM at startup, model-id typo), the reranker logs a warning
and returns the candidates in their RRF order, truncated to ``top_k``.
The caller can detect the degradation via the absence of ``rerank_score``
on the returned chunks and emit a ``RAG_RERANKER_DEGRADED`` audit event.
"""

from __future__ import annotations

import logging
import os
import threading
from dataclasses import replace
from typing import Protocol

from app.rag.retriever import RetrievedChunk

logger = logging.getLogger(__name__)

DEFAULT_RERANKER_MODEL = "BAAI/bge-reranker-base"
DEFAULT_TOP_K = 5


class RerankerModel(Protocol):
    """Minimum surface a cross-encoder must expose for our reranker."""

    def predict(self, pairs: list[tuple[str, str]]) -> list[float]:
        """Score every (query, candidate_text) pair; return one float each."""
        ...


# Process-wide lazy-load (heavy weights → load once).
_load_lock = threading.Lock()


class Reranker:
    """Cross-encoder reranker over a fixed candidate set."""

    def __init__(
        self,
        *,
        model: RerankerModel | None = None,
        model_id: str | None = None,
    ) -> None:
        self._model: RerankerModel | None = model
        self._model_id: str = (
            model_id
            or os.environ.get("COPILOT_RERANKER_MODEL")
            or DEFAULT_RERANKER_MODEL
        )
        self._load_failed: bool = False

    @property
    def model_id(self) -> str:
        return self._model_id

    @property
    def degraded(self) -> bool:
        """True iff a load attempt failed and we're in fallback mode."""
        return self._load_failed

    def _ensure_model(self) -> RerankerModel | None:
        """Load weights on first use; cached thereafter."""
        if self._model is not None:
            return self._model
        if self._load_failed:
            return None
        with _load_lock:
            if self._model is not None:
                return self._model
            if self._load_failed:
                return None
            try:
                # Lazy import — keeps unit-test environments off the
                # sentence-transformers dep when a fake model is injected.
                from sentence_transformers import CrossEncoder

                self._model = CrossEncoder(self._model_id)
                logger.info("loaded reranker model %s", self._model_id)
            except Exception as exc:
                self._load_failed = True
                logger.warning(
                    "reranker model %s failed to load: %s; "
                    "rerank() will fall back to RRF order",
                    self._model_id,
                    exc,
                )
                return None
        return self._model

    def rerank(
        self,
        query: str,
        candidates: list[RetrievedChunk],
        *,
        top_k: int = DEFAULT_TOP_K,
    ) -> list[RetrievedChunk]:
        """Score each (query, candidate.text) pair; return top-k by score.

        Returned chunks carry ``rerank_score`` set. On model-load failure,
        returns the input ``candidates[:top_k]`` unchanged (no
        ``rerank_score`` set) — caller can detect degradation by
        checking ``Reranker.degraded``.
        """
        if not candidates:
            return []
        if top_k <= 0:
            return []

        model = self._ensure_model()
        if model is None:
            # Fallback: trust the upstream RRF order.
            return candidates[:top_k]

        pairs = [(query, c.text) for c in candidates]
        raw_scores = model.predict(pairs)
        scored = sorted(
            (
                (chunk, float(score))
                for chunk, score in zip(candidates, raw_scores, strict=True)
            ),
            key=lambda item: -item[1],
        )
        return [replace(chunk, rerank_score=score) for chunk, score in scored[:top_k]]
