# Clinical-guideline RAG corpus

Per `W2_ARCHITECTURE.md §6`, the corpus is a small set of clinical
guideline excerpts indexed for retrieval by the `evidence-retriever`
worker. Tightly scoped to primary-care diabetes / hypertension / lipids
to match the Donna Lee user persona from the PRD scenario.

## Sources

| Subdirectory | Source                                                              | Version | Chunks |
|--------------|---------------------------------------------------------------------|---------|:------:|
| `ada/`       | American Diabetes Association — Standards of Care in Diabetes       | 2025    | 5      |
| `usptsf/`    | U.S. Preventive Services Task Force                                 | current | 3      |
| `jnc8/`      | Eighth Joint National Committee — Hypertension Management            | 2014    | 3      |
| `acc-aha/`   | ACC/AHA Cholesterol Clinical Practice Guideline                     | 2018    | 4      |

Total: ~15 chunks. The MVP target per the architecture is ~150; this
corpus is the starter set, expandable without code changes by adding
more `.md` files in the appropriate subdirectory and re-running
`rag/index.py`.

## Chunk format

Each chunk is a markdown file with YAML frontmatter:

```markdown
---
chunk_id: <stable-unique-id>      # used in citation source_id
source: <ada|usptsf|jnc8|acc_aha> # matches sql/rag_init.sql CHECK constraint
source_version: "<year-or-tag>"
section: "<human-readable section name>"
tags: [<topic>, <topic>]          # informational; not used for filtering yet
---

The chunk body. ~300-500 tokens of guideline text. Single-topic — if a
section covers two distinct recommendations, split into two chunks so
retrieval ranks them independently.
```

## Provenance and licensing

These chunks paraphrase publicly-available clinical guidelines for
educational / research use in this project. They are not verbatim
reproductions of copyrighted source material. The factual claims
(thresholds, drug classes, screening criteria) are accurate to the
cited source version.

For production deployment (out of scope for Week 2), corpus content
should be reviewed by a clinical reviewer and licensed appropriately —
see `W2_ARCHITECTURE.md §6.1` for the corpus-management discussion.

## Re-indexing

After adding/editing chunks, re-run the indexer to update Postgres:

```bash
python -m clinical-copilot.rag.index
```

The indexer is idempotent — it upserts on `chunk_id`. To prune deleted
chunks, also pass `--purge-stale` (deletes any DB row whose `chunk_id`
isn't in the on-disk corpus).
