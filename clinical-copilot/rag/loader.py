"""Corpus loader — parses guideline chunk files (YAML frontmatter + markdown body).

Each chunk file is a markdown document with YAML frontmatter::

    ---
    chunk_id: ada-2025-glycemic-targets-a1c-goal
    source: ada
    source_version: "2025"
    section: "Glycemic Targets"
    tags: [diabetes, a1c]
    ---

    Body text...

This module is pure parsing — no DB, no embeddings — so it's trivially
unit-testable. The indexer (``rag/index.py``) calls into the loader to
discover and parse chunks before embedding + upserting.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import yaml

# Frontmatter delimiter regex — accepts \n or \r\n line endings, matches the
# leading ``---`` on its own line and a closing ``---`` on its own line.
_FRONTMATTER_RE = re.compile(
    r"^---\s*\n(?P<frontmatter>.*?)\n---\s*\n(?P<body>.*)$",
    re.DOTALL,
)

SourceName = Literal["ada", "usptsf", "jnc8", "acc_aha"]
"""Mirrors sql/rag_init.sql CHECK constraint on guideline_chunks.source."""

ALLOWED_SOURCES: frozenset[str] = frozenset({"ada", "usptsf", "jnc8", "acc_aha"})


class CorpusError(ValueError):
    """A chunk file is malformed (bad frontmatter, missing fields, invalid source, etc.)."""


@dataclass(frozen=True)
class GuidelineChunk:
    """One parsed corpus chunk, ready to embed + upsert."""

    chunk_id: str
    source: str
    source_version: str
    section: str | None
    text: str
    tags: tuple[str, ...] = ()
    path: Path | None = None  # source file, for error messages


def parse_chunk(content: str, *, path: Path | None = None) -> GuidelineChunk:
    """Parse one chunk's text content. Raises ``CorpusError`` on malformed input."""
    match = _FRONTMATTER_RE.match(content)
    if not match:
        raise CorpusError(
            "missing or malformed YAML frontmatter (expected leading and "
            "closing ``---`` lines)" + (f" in {path}" if path else "")
        )

    try:
        frontmatter = yaml.safe_load(match.group("frontmatter"))
    except yaml.YAMLError as exc:
        raise CorpusError(f"invalid YAML in frontmatter: {exc}") from exc
    if not isinstance(frontmatter, dict):
        raise CorpusError("frontmatter must be a YAML mapping")

    chunk_id = _require_str(frontmatter, "chunk_id", path)
    source = _require_str(frontmatter, "source", path)
    if source not in ALLOWED_SOURCES:
        raise CorpusError(
            f"unknown source {source!r}; allowed: {sorted(ALLOWED_SOURCES)}"
            + (f" in {path}" if path else "")
        )
    source_version = _require_str(frontmatter, "source_version", path)
    section = frontmatter.get("section")
    if section is not None and not isinstance(section, str):
        raise CorpusError("section must be a string when present")

    raw_tags = frontmatter.get("tags") or []
    if not isinstance(raw_tags, list) or not all(isinstance(t, str) for t in raw_tags):
        raise CorpusError("tags must be a list of strings when present")

    text = match.group("body").strip()
    if not text:
        raise CorpusError("chunk body is empty")

    return GuidelineChunk(
        chunk_id=chunk_id,
        source=source,
        source_version=source_version,
        section=section,
        text=text,
        tags=tuple(raw_tags),
        path=path,
    )


def load_chunk_file(path: Path) -> GuidelineChunk:
    """Read and parse one chunk file."""
    return parse_chunk(path.read_text(encoding="utf-8"), path=path)


def discover_chunks(corpus_root: Path) -> list[GuidelineChunk]:
    """Recursively find and parse every ``*.md`` file under ``corpus_root``.

    Skips ``README.md`` and any file whose name starts with an underscore.
    Sorts results by ``chunk_id`` for deterministic ordering.
    """
    if not corpus_root.is_dir():
        raise CorpusError(f"corpus root {corpus_root} is not a directory")

    chunks: list[GuidelineChunk] = []
    seen_ids: set[str] = set()
    for md_file in sorted(corpus_root.rglob("*.md")):
        if md_file.name.lower() == "readme.md" or md_file.name.startswith("_"):
            continue
        chunk = load_chunk_file(md_file)
        if chunk.chunk_id in seen_ids:
            raise CorpusError(
                f"duplicate chunk_id {chunk.chunk_id!r} in {md_file}"
            )
        seen_ids.add(chunk.chunk_id)
        chunks.append(chunk)
    return sorted(chunks, key=lambda c: c.chunk_id)


def _require_str(d: dict[str, Any], key: str, path: Path | None) -> str:
    value = d.get(key)
    if not isinstance(value, str) or not value.strip():
        raise CorpusError(
            f"frontmatter field {key!r} is required and must be a non-empty string"
            + (f" in {path}" if path else "")
        )
    return value
