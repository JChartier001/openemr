"""Unit tests for the corpus loader."""

from __future__ import annotations

from pathlib import Path

import pytest

from rag.loader import (
    ALLOWED_SOURCES,
    CorpusError,
    discover_chunks,
    load_chunk_file,
    parse_chunk,
)

VALID_CHUNK = """\
---
chunk_id: ada-2025-glycemic-targets-a1c-goal
source: ada
source_version: "2025"
section: "Glycemic Targets"
tags: [diabetes, a1c, glycemic-control]
---

For most non-pregnant adults with diabetes, an A1C goal of less than 7%
is reasonable.
"""


def test_parse_valid_chunk() -> None:
    chunk = parse_chunk(VALID_CHUNK)
    assert chunk.chunk_id == "ada-2025-glycemic-targets-a1c-goal"
    assert chunk.source == "ada"
    assert chunk.source_version == "2025"
    assert chunk.section == "Glycemic Targets"
    assert chunk.tags == ("diabetes", "a1c", "glycemic-control")
    assert "A1C goal of less than 7%" in chunk.text


def test_parse_strips_body_whitespace() -> None:
    chunk = parse_chunk(VALID_CHUNK)
    assert chunk.text == chunk.text.strip()
    assert chunk.text  # not empty


def test_parse_section_optional() -> None:
    raw = """\
---
chunk_id: x
source: ada
source_version: "2025"
---
Body.
"""
    chunk = parse_chunk(raw)
    assert chunk.section is None


def test_parse_tags_optional() -> None:
    raw = """\
---
chunk_id: x
source: ada
source_version: "2025"
section: "Sec"
---
Body.
"""
    chunk = parse_chunk(raw)
    assert chunk.tags == ()


def test_parse_rejects_missing_frontmatter() -> None:
    with pytest.raises(CorpusError, match="missing or malformed YAML"):
        parse_chunk("Just some body text without frontmatter.")


def test_parse_rejects_unclosed_frontmatter() -> None:
    raw = """\
---
chunk_id: x
source: ada
Body.
"""
    with pytest.raises(CorpusError, match="missing or malformed YAML"):
        parse_chunk(raw)


def test_parse_rejects_missing_chunk_id() -> None:
    raw = """\
---
source: ada
source_version: "2025"
---
Body.
"""
    with pytest.raises(CorpusError, match="chunk_id"):
        parse_chunk(raw)


def test_parse_rejects_unknown_source() -> None:
    raw = """\
---
chunk_id: x
source: who_knows
source_version: "2025"
---
Body.
"""
    with pytest.raises(CorpusError, match="unknown source"):
        parse_chunk(raw)


def test_parse_rejects_empty_body() -> None:
    raw = """\
---
chunk_id: x
source: ada
source_version: "2025"
---

"""
    with pytest.raises(CorpusError, match="empty"):
        parse_chunk(raw)


def test_parse_rejects_invalid_yaml() -> None:
    raw = """\
---
chunk_id: [unclosed list
source: ada
---
Body.
"""
    with pytest.raises(CorpusError, match="invalid YAML"):
        parse_chunk(raw)


def test_parse_rejects_non_list_tags() -> None:
    raw = """\
---
chunk_id: x
source: ada
source_version: "2025"
tags: "not a list"
---
Body.
"""
    with pytest.raises(CorpusError, match="tags must be"):
        parse_chunk(raw)


def test_parse_rejects_non_string_section() -> None:
    raw = """\
---
chunk_id: x
source: ada
source_version: "2025"
section: 42
---
Body.
"""
    with pytest.raises(CorpusError, match="section must be"):
        parse_chunk(raw)


def test_load_chunk_file_round_trip(tmp_path: Path) -> None:
    p = tmp_path / "test.md"
    p.write_text(VALID_CHUNK)
    chunk = load_chunk_file(p)
    assert chunk.path == p
    assert chunk.chunk_id == "ada-2025-glycemic-targets-a1c-goal"


# -- discover_chunks ---------------------------------------------------------


def _write_chunk(tmp: Path, name: str, chunk_id: str, source: str = "ada") -> Path:
    content = f"""\
---
chunk_id: {chunk_id}
source: {source}
source_version: "2025"
---
Body for {chunk_id}.
"""
    p = tmp / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content)
    return p


def test_discover_finds_chunks_recursively(tmp_path: Path) -> None:
    _write_chunk(tmp_path / "ada", "a.md", "ada-1")
    _write_chunk(tmp_path / "ada", "b.md", "ada-2")
    _write_chunk(tmp_path / "jnc8", "c.md", "jnc8-1", source="jnc8")
    chunks = discover_chunks(tmp_path)
    assert {c.chunk_id for c in chunks} == {"ada-1", "ada-2", "jnc8-1"}


def test_discover_sorts_by_chunk_id(tmp_path: Path) -> None:
    _write_chunk(tmp_path, "z.md", "z-id")
    _write_chunk(tmp_path, "a.md", "a-id")
    _write_chunk(tmp_path, "m.md", "m-id")
    chunks = discover_chunks(tmp_path)
    assert [c.chunk_id for c in chunks] == ["a-id", "m-id", "z-id"]


def test_discover_skips_readme(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text("# Corpus\n\nThis is a readme.")
    _write_chunk(tmp_path, "real.md", "real-1")
    chunks = discover_chunks(tmp_path)
    assert len(chunks) == 1
    assert chunks[0].chunk_id == "real-1"


def test_discover_skips_underscore_prefixed_files(tmp_path: Path) -> None:
    (tmp_path / "_draft.md").write_text("draft")
    _write_chunk(tmp_path, "real.md", "real-1")
    chunks = discover_chunks(tmp_path)
    assert len(chunks) == 1


def test_discover_rejects_duplicate_chunk_ids(tmp_path: Path) -> None:
    _write_chunk(tmp_path, "a.md", "dup-id")
    _write_chunk(tmp_path / "subdir", "b.md", "dup-id")
    with pytest.raises(CorpusError, match="duplicate chunk_id"):
        discover_chunks(tmp_path)


def test_discover_rejects_non_directory(tmp_path: Path) -> None:
    f = tmp_path / "file.txt"
    f.write_text("not a dir")
    with pytest.raises(CorpusError, match="not a directory"):
        discover_chunks(f)


def test_allowed_sources_constant() -> None:
    """Pin the allowed sources to catch silent drift from the SQL CHECK."""
    assert {"ada", "usptsf", "jnc8", "acc_aha"} == ALLOWED_SOURCES


def test_real_corpus_loads_cleanly() -> None:
    """The shipped clinical-copilot/rag/corpus/ must parse without errors."""
    corpus_root = Path(__file__).resolve().parents[2] / "rag" / "corpus"
    chunks = discover_chunks(corpus_root)
    assert len(chunks) >= 12, f"expected at least 12 corpus chunks, got {len(chunks)}"
    sources = {c.source for c in chunks}
    assert sources == {"ada", "usptsf", "jnc8", "acc_aha"}
