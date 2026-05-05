"""Embeddings client — thin wrapper over OpenAI's embeddings API.

Used by ``rag/index.py`` (corpus indexing) and the runtime retriever
(query embedding). Defined as a Protocol so tests can substitute a
deterministic fake without going through LangChain or hitting the
network.

Default model: ``text-embedding-3-small`` (1536 dimensions). Configurable
via ``COPILOT_EMBEDDING_MODEL`` env var per W2_ARCHITECTURE.md §10.
"""

from __future__ import annotations

import os
from typing import Protocol

EMBEDDING_DIM = 1536
"""Pinned to match sql/rag_init.sql: vector(1536). Switching models with
a different dim requires bumping the column type."""


class Embedder(Protocol):
    """Async batch-embedding interface.

    Implementations:
    - ``OpenAIEmbedder`` (production) — calls openai.embeddings.create
    - test fakes — return deterministic vectors (no network)
    """

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        """Embed every text in ``texts``; return one vector per input,
        in the same order. Length of each vector must equal
        ``EMBEDDING_DIM``."""
        ...


class OpenAIEmbedder:
    """Production embedder via the OpenAI SDK."""

    def __init__(
        self,
        *,
        model: str | None = None,
        api_key: str | None = None,
    ) -> None:
        # Lazy import keeps the test path off the openai dep when
        # the test substitutes a fake embedder.
        from openai import AsyncOpenAI

        resolved_key = api_key or os.environ.get("COPILOT_LLM_API_KEY") or os.environ.get(
            "OPENAI_API_KEY"
        )
        self._client = AsyncOpenAI(api_key=resolved_key)
        self._model = (
            model
            or os.environ.get("COPILOT_EMBEDDING_MODEL")
            or "text-embedding-3-small"
        )

    @property
    def model(self) -> str:
        return self._model

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        response = await self._client.embeddings.create(
            model=self._model, input=texts
        )
        return [list(item.embedding) for item in response.data]
