"""Shared parsing for FHIR Observation resources (labs and vitals)."""

from __future__ import annotations

from typing import Any, TypedDict


class ObservationEntry(TypedDict):
    id: str
    code: str
    display: str | None
    value: str | None
    unit: str | None
    effective_date: str | None


def parse_observation(resource: dict[str, Any]) -> ObservationEntry:
    """Reduce a FHIR Observation to the fields a clinician needs to read.

    Drops everything else — referenceRanges, interpretation, performer — to
    keep the LLM input compact and to avoid passing along structured data
    the agent doesn't act on.
    """
    code_block = resource.get("code", {}) or {}
    coding = (code_block.get("coding") or [{}])[0]
    code = str(coding.get("code") or "")
    display = coding.get("display") or code_block.get("text")

    value_str: str | None = None
    unit: str | None = None
    if "valueQuantity" in resource:
        vq = resource["valueQuantity"]
        if vq.get("value") is not None:
            value_str = str(vq["value"])
        unit = vq.get("unit") or vq.get("code")
    elif "valueString" in resource:
        value_str = str(resource["valueString"])
    elif "valueCodeableConcept" in resource:
        cc = resource["valueCodeableConcept"]
        cc_coding = (cc.get("coding") or [{}])[0]
        value_str = cc_coding.get("display") or cc.get("text")

    return ObservationEntry(
        id=str(resource.get("id", "")),
        code=code,
        display=display,
        value=value_str,
        unit=unit,
        effective_date=resource.get("effectiveDateTime") or resource.get("issued"),
    )


def extract_observations(bundle: dict[str, Any]) -> list[ObservationEntry]:
    entries = bundle.get("entry") or []
    return [parse_observation(e["resource"]) for e in entries if e.get("resource")]
