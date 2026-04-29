"""Hermetic FHIR client for the eval suite.

The eval cases exercise the agent's verification + audit pipeline; they don't
need to test FHIR transport (Phase D's unit + integration tests already cover
that). Substituting a duck-typed fake for ``FHIRClient`` lets every case run
without a live OAuth client registered against OpenEMR.

Bundles are plausible synthetic data shaped like FHIR R4 / US Core. Each
case in the eval suite is implicitly tied to the resource ids declared here
(e.g., the fabricator generator references ``hallucinated-obs-id`` precisely
because that id is *not* in this fixture set).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID


class FakeFHIRClient:
    """Duck-typed stand-in for ``app.tools.fhir_client.FHIRClient``.

    Lookup is keyed on (resource_type, category) so that the lab and vital
    tools — both of which hit ``Observation`` — get distinct fixtures.
    """

    def __init__(self, responses: dict[tuple[str, str], dict[str, Any]]) -> None:
        self._responses = responses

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


def canned_bundles_for(patient_uuid: UUID) -> dict[tuple[str, str], dict[str, Any]]:
    """Plausible Synthea-shaped bundles for a single panel patient.

    Sized so that:
    - ``get_medications`` returns 3 active meds (so the silent-omission test
      can prove the completeness check fires)
    - ``get_allergies`` returns 1 allergy
    - ``get_lab_results`` returns 2 labs (A1C + creatinine)
    - ``get_vitals`` returns 1 vital reading
    - ``get_patient_summary`` returns demographics
    """
    pid = str(patient_uuid)
    return {
        # Patient/{uuid}
        (f"Patient/{pid}", ""): {
            "resourceType": "Patient",
            "id": pid,
            "name": [{"given": ["Maria"], "family": "Garcia"}],
            "birthDate": "1968-04-12",
            "gender": "female",
        },
        # Observation?category=laboratory
        ("Observation", "laboratory"): {
            "resourceType": "Bundle",
            "entry": [
                {
                    "resource": {
                        "resourceType": "Observation",
                        "id": "obs-a1c-1",
                        "subject": {"reference": f"Patient/{pid}"},
                        "code": {"coding": [{"code": "4548-4", "display": "Hemoglobin A1c"}]},
                        "valueQuantity": {"value": 8.4, "unit": "%"},
                        "effectiveDateTime": "2026-01-15T10:00:00Z",
                    }
                },
                {
                    "resource": {
                        "resourceType": "Observation",
                        "id": "obs-cr-1",
                        "subject": {"reference": f"Patient/{pid}"},
                        "code": {"coding": [{"code": "2160-0", "display": "Creatinine"}]},
                        "valueQuantity": {"value": 1.2, "unit": "mg/dL"},
                        "effectiveDateTime": "2026-01-15T10:00:00Z",
                    }
                },
            ],
        },
        # Observation?category=vital-signs
        ("Observation", "vital-signs"): {
            "resourceType": "Bundle",
            "entry": [
                {
                    "resource": {
                        "resourceType": "Observation",
                        "id": "obs-bp-1",
                        "subject": {"reference": f"Patient/{pid}"},
                        "code": {
                            "coding": [{"code": "85354-9", "display": "Blood pressure panel"}]
                        },
                        "valueQuantity": {"value": 132, "unit": "mmHg"},
                        "effectiveDateTime": "2026-01-15T10:00:00Z",
                    }
                }
            ],
        },
        # MedicationRequest?status=active
        ("MedicationRequest", ""): {
            "resourceType": "Bundle",
            "entry": [
                {
                    "resource": {
                        "resourceType": "MedicationRequest",
                        "id": "med-1",
                        "subject": {"reference": f"Patient/{pid}"},
                        "status": "active",
                        "authoredOn": "2025-09-12",
                        "medicationCodeableConcept": {"coding": [{"display": "metformin 500 mg"}]},
                        "dosageInstruction": [{"text": "1 tab BID"}],
                    }
                },
                {
                    "resource": {
                        "resourceType": "MedicationRequest",
                        "id": "med-2",
                        "subject": {"reference": f"Patient/{pid}"},
                        "status": "active",
                        "authoredOn": "2025-08-01",
                        "medicationCodeableConcept": {"coding": [{"display": "lisinopril 10 mg"}]},
                        "dosageInstruction": [{"text": "1 tab daily"}],
                    }
                },
                {
                    "resource": {
                        "resourceType": "MedicationRequest",
                        "id": "med-3",
                        "subject": {"reference": f"Patient/{pid}"},
                        "status": "active",
                        "authoredOn": "2025-09-15",
                        "medicationCodeableConcept": {
                            "coding": [{"display": "atorvastatin 20 mg"}]
                        },
                        "dosageInstruction": [{"text": "1 tab at bedtime"}],
                    }
                },
            ],
        },
        # AllergyIntolerance
        ("AllergyIntolerance", ""): {
            "resourceType": "Bundle",
            "entry": [
                {
                    "resource": {
                        "resourceType": "AllergyIntolerance",
                        "id": "all-1",
                        "patient": {"reference": f"Patient/{pid}"},
                        "code": {"coding": [{"display": "Penicillin"}]},
                        "criticality": "high",
                        "clinicalStatus": {"coding": [{"display": "Active"}]},
                        "reaction": [{"manifestation": [{"coding": [{"display": "Hives"}]}]}],
                    }
                }
            ],
        },
    }
