"""Index guideline corpus rows into Postgres.

This MVP script creates the Week 2 guideline table and upserts text rows. Dense
embeddings can be backfilled later by setting the ``embedding`` column; the
table and retrieval contract are already in place.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

import asyncpg


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dsn", required=True)
    parser.add_argument("--corpus", default="rag/corpus/guidelines.jsonl")
    args = parser.parse_args()

    sql_path = Path(__file__).resolve().parents[1] / "sql" / "rag_init.sql"
    corpus_path = Path(args.corpus)
    if not corpus_path.is_absolute():
        corpus_path = Path(__file__).resolve().parents[1] / corpus_path

    conn = await asyncpg.connect(args.dsn)
    try:
        await conn.execute(sql_path.read_text(encoding="utf-8"))
        with corpus_path.open("r", encoding="utf-8") as handle:
            for line in handle:
                if not line.strip():
                    continue
                row = json.loads(line)
                await conn.execute(
                    """
                    INSERT INTO guideline_chunks (
                        chunk_id,
                        source_name,
                        source_url,
                        guideline_year,
                        section,
                        chunk_text
                    ) VALUES ($1, $2, $3, $4, $5, $6)
                    ON CONFLICT (chunk_id) DO UPDATE SET
                        source_name = EXCLUDED.source_name,
                        source_url = EXCLUDED.source_url,
                        guideline_year = EXCLUDED.guideline_year,
                        section = EXCLUDED.section,
                        chunk_text = EXCLUDED.chunk_text
                    """,
                    row["chunk_id"],
                    row["source_name"],
                    row["source_url"],
                    row.get("guideline_year"),
                    row["section"],
                    row["chunk_text"],
                )
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(main())

