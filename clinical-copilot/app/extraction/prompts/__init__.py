"""VLM extraction prompts (one file per doc_type per version).

Prompt files are version-pinned (``<doc_type>_v<N>.txt``) so the strategy
version (see ``app/extraction/strategy.py``) bumps when a prompt changes,
invalidating cached extractions automatically.
"""

from __future__ import annotations

from importlib.resources import files


def load_prompt(doc_type: str, version: str) -> str:
    """Load a prompt file by doc_type + version (e.g. 'lab_pdf', 'v1')."""
    filename = f"{doc_type}_{version}.txt"
    return files(__name__).joinpath(filename).read_text(encoding="utf-8")
