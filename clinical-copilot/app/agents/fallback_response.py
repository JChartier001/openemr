"""Deterministic structured envelope from captured tool data.

Two callers:

1. **Verification fallback** (BUILD_PLAN.md §E.6) — when verification
   blocks the LLM response, replace it with a structured list of the
   underlying source data so the physician still gets the verified
   facts.
2. **UC-1 pre-visit summary fast path** (Architecture §14) — for
   ``Summarize this patient`` style queries, skip the LLM call entirely
   and present the same structured view directly. The agent's role for
   UC-1 is "present data, not interpret"; an LLM round-trip just adds
   ~12s of token-generation latency without adding clinical value.
"""

from __future__ import annotations

from typing import Any

from .envelope import Citation, CitationEnvelope

PER_RESOURCE_CAP = 25
LAB_CAP = 10

VERIFICATION_FALLBACK_HEADER = "I couldn't verify a generated answer. Source data:"
PRE_VISIT_SUMMARY_HEADER = "Pre-visit summary:"


def build_fallback_envelope(
    captured_resources: list[dict[str, Any]],
    *,
    gap_notes: tuple[str, ...] = (),
    header: str = VERIFICATION_FALLBACK_HEADER,
) -> CitationEnvelope:
    """Build a structured CitationEnvelope from captured tool data.

    Each entry in ``captured_resources`` is a dict with keys:
    ``tool_name``, ``resource_type``, and ``items`` (list of typed-dict-shaped
    entries the corresponding tool returned).

    ``gap_notes`` (BUILD_PLAN §H.3) is a tuple of canonical "X unavailable:
    <reason>" strings produced by ``ToolGap.as_note()``. They're prepended to
    the response so the physician sees what data was unavailable; the
    verifier exempts them from the numeric/date coverage check.

    ``header`` (Architecture §14) overrides the leading line so the same
    formatter can produce both verification fallbacks and the UC-1 fast
    path; defaults to the verification-failure phrasing.
    """
    lines: list[str] = [header]
    citations: list[Citation] = []

    if gap_notes:
        lines.append("")
        lines.append("Some data unavailable:")
        for note in gap_notes:
            lines.append(f"  - {note}")

    for block in captured_resources:
        tool_name = block.get("tool_name", "")
        resource_type = block.get("resource_type", "")
        items: list[dict[str, Any]] = block.get("items") or []
        cap = LAB_CAP if tool_name == "get_lab_results" else PER_RESOURCE_CAP
        capped = items[:cap]
        if not capped:
            continue
        lines.append(f"\n{_label_for(tool_name)} (showing {len(capped)} of {len(items)}):")
        for item in capped:
            line, citation = _render_item(item, tool_name, resource_type)
            lines.append(f"  - {line}")
            if citation is not None:
                citations.append(citation)

    return CitationEnvelope(response="\n".join(lines), citations=citations)


def _label_for(tool_name: str) -> str:
    return {
        "get_medications": "Active medications",
        "get_allergies": "Allergies",
        "get_lab_results": "Recent labs",
        "get_vitals": "Vitals",
        "get_patient_summary": "Patient",
    }.get(tool_name, tool_name)


def _render_item(
    item: dict[str, Any],
    tool_name: str,
    resource_type: str,
) -> tuple[str, Citation | None]:
    rid = str(item.get("id", ""))
    if tool_name == "get_medications":
        text = f"{item.get('medication', '')} ({item.get('dosage') or 'no dosage recorded'})"
        return text, _citation(rid, resource_type, "medicationCodeableConcept", text)
    if tool_name == "get_allergies":
        text = f"{item.get('substance', '')} - {item.get('reaction') or 'no reaction recorded'}"
        return text, _citation(rid, resource_type, "code.coding[0].display", text)
    if tool_name in {"get_lab_results", "get_vitals"}:
        display = item.get("display") or item.get("code", "")
        value = item.get("value") or ""
        unit = item.get("unit") or ""
        date = item.get("effective_date") or ""
        text = f"{display}: {value} {unit} ({date})".strip()
        return text, _citation(rid, resource_type, "valueQuantity.value", str(value))
    return str(item), None


def _citation(rid: str, resource_type: str, field: str, value: str) -> Citation | None:
    if not rid or not resource_type:
        return None
    return Citation(
        claim=value,
        resource_type=resource_type,
        resource_id=rid,
        field=field,
        value=value,
    )
