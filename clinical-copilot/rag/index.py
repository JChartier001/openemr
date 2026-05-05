"""Corpus indexer — embed every chunk and upsert into Postgres.

One-shot script run during deploy (see ``RAILWAY_DEPLOY.md``). Idempotent:
re-running with the same corpus + same model is a no-op (the upsert
overwrites with identical content). Add ``--purge-stale`` to delete DB
rows whose ``chunk_id`` is no longer present on disk.

Programmatic entry: ``index_chunks(chunks, embedder, pool)``. CLI
entry: ``python -m rag.index [--corpus-root PATH] [--purge-stale] [--dry-run]``.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path

import asyncpg

from rag.embedder import EMBEDDING_DIM, Embedder, OpenAIEmbedder
from rag.loader import GuidelineChunk, discover_chunks

logger = logging.getLogger(__name__)

DEFAULT_BATCH_SIZE = 32
"""How many chunks to embed per OpenAI API call. text-embedding-3-small
accepts up to 2048 inputs per call; 32 is a conservative default that
keeps individual requests small for retry/timeout reasons."""

DEFAULT_CORPUS_ROOT = Path(__file__).resolve().parent / "corpus"

# UPSERT idempotently. text_tsv is computed by Postgres directly so we
# don't have to mirror the FTS configuration in Python.
_UPSERT_SQL = """
INSERT INTO guideline_chunks (
    chunk_id, source, source_version, section, text, text_tsv, embedding, indexed_at
) VALUES (
    $1, $2, $3, $4, $5, to_tsvector('english', $5), $6::vector, NOW()
)
ON CONFLICT (chunk_id) DO UPDATE SET
    source         = EXCLUDED.source,
    source_version = EXCLUDED.source_version,
    section        = EXCLUDED.section,
    text           = EXCLUDED.text,
    text_tsv       = EXCLUDED.text_tsv,
    embedding      = EXCLUDED.embedding,
    indexed_at     = NOW()
"""

_LIST_IDS_SQL = "SELECT chunk_id FROM guideline_chunks"
_DELETE_SQL = "DELETE FROM guideline_chunks WHERE chunk_id = ANY($1::text[])"


async def index_chunks(
    chunks: list[GuidelineChunk],
    *,
    embedder: Embedder,
    pool: asyncpg.Pool,
    batch_size: int = DEFAULT_BATCH_SIZE,
    purge_stale: bool = False,
) -> dict[str, int]:
    """Embed and upsert every chunk. Returns a counter dict for logging.

    Args:
        chunks: parsed chunks from ``rag.loader.discover_chunks``.
        embedder: ``Embedder`` implementation (real or test fake).
        pool: asyncpg pool against the Postgres carrying ``guideline_chunks``.
        batch_size: how many chunks to embed per API call.
        purge_stale: when true, delete DB rows whose chunk_id isn't in ``chunks``.

    Returns:
        ``{"upserted": int, "stale_deleted": int, "embedded": int}``.
    """
    if not chunks:
        logger.warning("index_chunks called with empty chunk list")
        return {"upserted": 0, "stale_deleted": 0, "embedded": 0}

    # Embed in batches.
    embedded = 0
    embeddings: list[list[float]] = []
    for i in range(0, len(chunks), batch_size):
        batch = chunks[i : i + batch_size]
        vectors = await embedder.embed_batch([c.text for c in batch])
        if len(vectors) != len(batch):
            raise RuntimeError(
                f"embedder returned {len(vectors)} vectors for {len(batch)} inputs"
            )
        for vec in vectors:
            if len(vec) != EMBEDDING_DIM:
                raise RuntimeError(
                    f"embedding dim mismatch: got {len(vec)}, expected {EMBEDDING_DIM}"
                )
        embeddings.extend(vectors)
        embedded += len(batch)
        logger.info("embedded batch %d-%d (%d chunks)", i, i + len(batch), len(batch))

    # Upsert each chunk in a single transaction so an indexer crash
    # mid-run doesn't leave the corpus partially refreshed.
    upserted = 0
    stale_deleted = 0
    async with pool.acquire() as conn, conn.transaction():
        for chunk, embedding in zip(chunks, embeddings, strict=True):
            await conn.execute(
                _UPSERT_SQL,
                chunk.chunk_id,
                chunk.source,
                chunk.source_version,
                chunk.section,
                chunk.text,
                _format_vector(embedding),
            )
            upserted += 1

        if purge_stale:
            on_disk_ids = {c.chunk_id for c in chunks}
            db_ids = {row["chunk_id"] for row in await conn.fetch(_LIST_IDS_SQL)}
            stale = sorted(db_ids - on_disk_ids)
            if stale:
                await conn.execute(_DELETE_SQL, stale)
                stale_deleted = len(stale)
                logger.info("purged %d stale chunk(s): %s", stale_deleted, stale)

    return {"upserted": upserted, "stale_deleted": stale_deleted, "embedded": embedded}


def _format_vector(vec: list[float]) -> str:
    """Render a Python float list as the pgvector text format: '[v1,v2,...]'.

    asyncpg's pgvector codec accepts lists directly when registered, but
    rather than register the codec on every pool acquire we send the
    text representation. Postgres's ::vector cast in the SQL handles
    parsing.
    """
    return "[" + ",".join(repr(float(x)) for x in vec) + "]"


# -- CLI ---------------------------------------------------------------------


def _build_dsn() -> str:
    return os.environ.get(
        "COPILOT_POSTGRES_DSN",
        "postgres://copilot:copilot_dev_password@localhost:5432/copilot_audit",
    )


async def _cli_main(args: argparse.Namespace) -> int:
    chunks = discover_chunks(args.corpus_root)
    logger.info("discovered %d chunks under %s", len(chunks), args.corpus_root)

    if args.dry_run:
        for c in chunks:
            print(f"  {c.chunk_id}  ({c.source}/{c.source_version})  {c.section or '-'}")
        return 0

    embedder = OpenAIEmbedder()
    pool = await asyncpg.create_pool(_build_dsn(), min_size=1, max_size=2)
    try:
        counts = await index_chunks(
            chunks,
            embedder=embedder,
            pool=pool,
            purge_stale=args.purge_stale,
        )
    finally:
        await pool.close()

    print(
        f"upserted={counts['upserted']}  embedded={counts['embedded']}  "
        f"stale_deleted={counts['stale_deleted']}"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="Index the clinical-guideline RAG corpus.")
    parser.add_argument(
        "--corpus-root",
        type=Path,
        default=DEFAULT_CORPUS_ROOT,
        help=f"Directory containing chunk markdown files (default: {DEFAULT_CORPUS_ROOT}).",
    )
    parser.add_argument(
        "--purge-stale",
        action="store_true",
        help="Delete DB rows whose chunk_id is no longer in the corpus.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="List discovered chunks and exit; do not embed or write.",
    )
    args = parser.parse_args(argv)
    return asyncio.run(_cli_main(args))


if __name__ == "__main__":
    sys.exit(main())
