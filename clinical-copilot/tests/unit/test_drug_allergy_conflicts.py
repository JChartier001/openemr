"""Unit coverage for deterministic drug-allergy family checks."""

from __future__ import annotations

from app.tools.drug_allergy_conflicts import (
    check_drug_allergy_conflict,
    is_known_drug_term,
)


def test_check_drug_allergy_conflict_matches_penicillin_family() -> None:
    result = check_drug_allergy_conflict(
        "amoxicillin",
        [{"substance": "Penicillin"}],
    )

    assert result["conflict"] is True
    assert result["proposed_drug"] == "amoxicillin"
    assert result["matched_allergy"] == "Penicillin"
    assert result["drug_class"] == "penicillin"
    assert result["source"] == "deterministic_drug_family_map"


def test_check_drug_allergy_conflict_normalizes_pcn_alias() -> None:
    result = check_drug_allergy_conflict("PCN", [{"substance": "penicillin"}])

    assert result["conflict"] is True
    assert result["proposed_drug"] == "penicillin"
    assert result["matched_allergy"] == "penicillin"


def test_check_drug_allergy_conflict_returns_false_for_known_non_conflicting_family() -> None:
    result = check_drug_allergy_conflict(
        "azithromycin",
        [{"substance": "Penicillin"}],
    )

    assert result["conflict"] is False
    assert result["matched_allergy"] is None
    assert result["drug_class"] is None
    assert result["proposed_drug"] == "azithromycin"


def test_check_drug_allergy_conflict_normalizes_erythromycin_misspelling() -> None:
    result = check_drug_allergy_conflict(
        "erythrmyocin",
        [{"substance": "Penicillin"}],
    )

    assert result["conflict"] is False
    assert result["proposed_drug"] == "erythromycin"


def test_is_known_drug_term_recognizes_aliases() -> None:
    assert is_known_drug_term("Augmentin") is True
    assert is_known_drug_term("erythromycin") is True
    assert is_known_drug_term("PCN") is True
    assert is_known_drug_term("not-a-drug") is False
