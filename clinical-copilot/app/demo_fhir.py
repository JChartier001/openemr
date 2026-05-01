"""Synthetic FHIR client for the /demo route (BUILD_PLAN §H.6).

The dev demo bypasses OAuth and runs the agent end-to-end against canned
synthetic patient data — no live OpenEMR FHIR call required. Same shape as
``eval/fake_fhir.py`` but lives under ``app/`` so the production code can
import it; the eval suite has its own copy because ``eval/`` is not
shipped with the wheel.

Synthetic data only. Not for production. The real /chat endpoint always
uses the live ``FHIRClient`` against OpenEMR.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID


class DemoSyntheticFHIRClient:
    """Duck-typed stand-in for ``FHIRClient`` that returns canned bundles."""

    def __init__(self, patient_uuid: UUID) -> None:
        self._responses = _canned_bundles_for(patient_uuid)

    async def read(self, resource_type: str, resource_id: str, *, token: str) -> dict[str, Any]:
        key = (f"{resource_type}/{resource_id}", "")
        return self._responses.get(
            key,
            {"resourceType": resource_type, "id": resource_id},
        )

    async def search(
        self, resource_type: str, params: dict[str, str], *, token: str
    ) -> dict[str, Any]:
        category = params.get("category", "")
        key = (resource_type, category)
        return self._responses.get(
            key,
            {"resourceType": "Bundle", "entry": []},
        )


def _canned_bundles_for(patient_uuid: UUID) -> dict[tuple[str, str], dict[str, Any]]:
    """Plausible Synthea-shaped bundles for any patient UUID.

    Mirrors the eval suite's canned data so demo traces look realistic:
    one A1C + creatinine, a single BP vital, three active meds, and one
    allergy. Resource ids are stable per UUID via ``f"{prefix}-{uuid}"``
    so successive demo turns reference the same set.
    """
    pid = str(patient_uuid)
    return {
        (f"Patient/{pid}", ""): {
            "resourceType": "Patient",
            "id": pid,
            "name": [{"given": ["Maria"], "family": "Garcia"}],
            "birthDate": "1968-04-12",
            "gender": "female",
        },
        ("Observation", "laboratory"): {
            "resourceType": "Bundle",
            "entry": [
                {
                    "resource": {
                        "resourceType": "Observation",
                        "id": f"obs-a1c-{pid}",
                        "subject": {"reference": f"Patient/{pid}"},
                        "code": {"coding": [{"code": "4548-4", "display": "Hemoglobin A1c"}]},
                        "valueQuantity": {"value": 8.4, "unit": "%"},
                        "effectiveDateTime": "2026-01-15T10:00:00Z",
                    }
                },
                {
                    "resource": {
                        "resourceType": "Observation",
                        "id": f"obs-cr-{pid}",
                        "subject": {"reference": f"Patient/{pid}"},
                        "code": {"coding": [{"code": "2160-0", "display": "Creatinine"}]},
                        "valueQuantity": {"value": 1.2, "unit": "mg/dL"},
                        "effectiveDateTime": "2026-01-15T10:00:00Z",
                    }
                },
            ],
        },
        ("Observation", "vital-signs"): {
            "resourceType": "Bundle",
            "entry": [
                {
                    "resource": {
                        "resourceType": "Observation",
                        "id": f"obs-bp-{pid}",
                        "subject": {"reference": f"Patient/{pid}"},
                        "code": {
                            "coding": [{"code": "85354-9", "display": "Blood pressure panel"}]
                        },
                        "component": [
                            {
                                "code": {"coding": [{"code": "8480-6", "display": "Systolic BP"}]},
                                "valueQuantity": {"value": 132, "unit": "mmHg"},
                            },
                            {
                                "code": {"coding": [{"code": "8462-4", "display": "Diastolic BP"}]},
                                "valueQuantity": {"value": 84, "unit": "mmHg"},
                            },
                        ],
                        "effectiveDateTime": "2026-01-15T10:00:00Z",
                    }
                }
            ],
        },
        ("MedicationRequest", ""): {
            "resourceType": "Bundle",
            "entry": [
                {
                    "resource": {
                        "resourceType": "MedicationRequest",
                        "id": f"mr-1-{pid}",
                        "subject": {"reference": f"Patient/{pid}"},
                        "status": "active",
                        "medicationCodeableConcept": {
                            "coding": [{"display": "Metformin 1000 MG Oral Tablet"}]
                        },
                        "authoredOn": "2025-09-10",
                    }
                },
                {
                    "resource": {
                        "resourceType": "MedicationRequest",
                        "id": f"mr-2-{pid}",
                        "subject": {"reference": f"Patient/{pid}"},
                        "status": "active",
                        "medicationCodeableConcept": {
                            "coding": [{"display": "Lisinopril 20 MG Oral Tablet"}]
                        },
                        "authoredOn": "2025-09-10",
                    }
                },
                {
                    "resource": {
                        "resourceType": "MedicationRequest",
                        "id": f"mr-3-{pid}",
                        "subject": {"reference": f"Patient/{pid}"},
                        "status": "active",
                        "medicationCodeableConcept": {
                            "coding": [{"display": "Atorvastatin 40 MG Oral Tablet"}]
                        },
                        "authoredOn": "2025-09-10",
                    }
                },
            ],
        },
        ("AllergyIntolerance", ""): {
            "resourceType": "Bundle",
            "entry": [
                {
                    "resource": {
                        "resourceType": "AllergyIntolerance",
                        "id": f"al-1-{pid}",
                        "patient": {"reference": f"Patient/{pid}"},
                        "clinicalStatus": {"coding": [{"code": "active", "display": "Active"}]},
                        "criticality": "high",
                        "code": {"coding": [{"display": "Penicillin"}]},
                        "reaction": [{"manifestation": [{"coding": [{"display": "Hives"}]}]}],
                    }
                }
            ],
        },
        ("Condition", ""): {
            "resourceType": "Bundle",
            "entry": [
                {
                    "resource": {
                        "resourceType": "Condition",
                        "id": f"cond-1-{pid}",
                        "subject": {"reference": f"Patient/{pid}"},
                        "clinicalStatus": {"coding": [{"display": "Active"}]},
                        "code": {"coding": [{"display": "Type 2 diabetes mellitus"}]},
                        "recordedDate": "2025-01-10",
                    }
                }
            ],
        },
        ("Encounter", ""): {
            "resourceType": "Bundle",
            "entry": [
                {
                    "resource": {
                        "resourceType": "Encounter",
                        "id": f"enc-1-{pid}",
                        "subject": {"reference": f"Patient/{pid}"},
                        "status": "finished",
                        "class": {"code": "AMB", "display": "ambulatory"},
                        "period": {"start": "2026-01-15T09:00:00Z"},
                        "reasonCode": [{"text": "Diabetes follow-up"}],
                    }
                }
            ],
        },
        ("DocumentReference", ""): {
            "resourceType": "Bundle",
            "entry": [
                {
                    "resource": {
                        "resourceType": "DocumentReference",
                        "id": f"doc-1-{pid}",
                        "subject": {"reference": f"Patient/{pid}"},
                        "date": "2026-01-15T09:30:00Z",
                        "type": {"coding": [{"display": "Progress note"}]},
                        "description": "Follow-up visit note",
                    }
                }
            ],
        },
    }
