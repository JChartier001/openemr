"""Deterministic medication-allergy family conflict checks.

This is a deliberately small safety map for demo/submission scope. Production
should replace or augment it with RxNorm/RxClass or a certified medication
knowledge base.
"""

from __future__ import annotations

import re
from typing import TypedDict


class DrugAllergyConflict(TypedDict):
    conflict: bool
    proposed_drug: str
    matched_allergy: str | None
    drug_class: str | None
    source: str
    message: str


_TOKEN_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9-]*")

_PENICILLIN_CLASS_TERMS = frozenset(
    {
        "amoxicillin",
        "amox",
        "ampicillin",
        "augmentin",
        "amoxicillin-clavulanate",
        "dicloxacillin",
        "nafcillin",
        "oxacillin",
        "pcn",
        "penicillin",
        "piperacillin",
        "ticarcillin",
    }
)
_MACROLIDE_CLASS_TERMS = frozenset(
    {
        "azithro",
        "azithromycin",
        "clarithromycin",
        "erythro",
        "erythromycin",
        "erythrmyocin",
        "erthromycin",
    }
)
_DRUG_CLASSES = {
    "penicillin": _PENICILLIN_CLASS_TERMS,
    "macrolide": _MACROLIDE_CLASS_TERMS,
}
_DRUG_ALIASES = {
    "amox": "amoxicillin",
    "augmentin": "amoxicillin-clavulanate",
    "azithro": "azithromycin",
    "erythro": "erythromycin",
    "erythrmyocin": "erythromycin",
    "erthromycin": "erythromycin",
    "pcn": "penicillin",
}
_KNOWN_DRUG_TERMS = frozenset(_DRUG_ALIASES).union(
    term for family_terms in _DRUG_CLASSES.values() for term in family_terms
)


def check_drug_allergy_conflict(
    proposed_drug: str,
    allergies: list[object],
) -> DrugAllergyConflict:
    """Check whether a proposed drug conflicts with listed allergy families."""
    normalized_drug = _normalize_drug(proposed_drug)
    if not normalized_drug:
        return _no_conflict(proposed_drug, "No proposed medication was recognized.")

    for allergy in allergies:
        allergy_label = _allergy_label(allergy)
        allergy_class = _matching_class(allergy_label)
        if allergy_class is None:
            continue
        family_terms = _DRUG_CLASSES[allergy_class]
        if normalized_drug in family_terms:
            return {
                "conflict": True,
                "proposed_drug": _display_drug(normalized_drug),
                "matched_allergy": allergy_label,
                "drug_class": allergy_class,
                "source": "deterministic_drug_family_map",
                "message": (
                    f"{_display_drug(normalized_drug)} is mapped to the "
                    f"{allergy_class} class, and the chart lists "
                    f"{allergy_label} as an allergy."
                ),
            }

    return _no_conflict(
        _display_drug(normalized_drug),
        "No deterministic drug-family allergy conflict was found.",
    )


def is_known_drug_term(value: str) -> bool:
    """Return whether the safety map recognizes this token as a drug term."""
    return _normalize_drug(value) in _KNOWN_DRUG_TERMS


def _no_conflict(proposed_drug: str, message: str) -> DrugAllergyConflict:
    return {
        "conflict": False,
        "proposed_drug": proposed_drug.strip(),
        "matched_allergy": None,
        "drug_class": None,
        "source": "deterministic_drug_family_map",
        "message": message,
    }


def _matching_class(label: str) -> str | None:
    tokens = {_normalize_drug(token) for token in _tokens(label)}
    for drug_class, family_terms in _DRUG_CLASSES.items():
        if tokens.intersection(family_terms):
            return drug_class
    return None


def _normalize_drug(value: str) -> str:
    normalized = value.strip().lower()
    normalized = normalized.replace("/", "-").replace(" ", "-")
    return _DRUG_ALIASES.get(normalized, normalized)


def _display_drug(value: str) -> str:
    if value == "amoxicillin-clavulanate":
        return "amoxicillin-clavulanate"
    return value


def _tokens(value: str) -> list[str]:
    return [match.group(0) for match in _TOKEN_RE.finditer(value.lower())]


def _allergy_label(value: object) -> str:
    if isinstance(value, str):
        return value.strip()
    if not isinstance(value, dict):
        return ""
    for key in ("substance", "display", "title", "allergy", "allergen", "text"):
        raw = value.get(key)
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    return ""
