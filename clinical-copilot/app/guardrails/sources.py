"""Source context — the universe of citable sources for one request.

The Week 2 verifier (``verify_w2``) checks that every Citation in the
response refers to a source that was actually surfaced during this
request. A ``SourceContext`` captures that universe across the three
source types::

- ``fhir``: chart resources retrieved by the Week 1 fhir-tools layer.
- ``document``: extractions persisted by the intake-extractor worker.
- ``guideline``: chunks returned by the evidence-retriever worker.

Cross-patient defense lives here too (Week 1's check generalized for the
W2 envelope) — for FHIR citations only; document and guideline sources
are anchored at retrieval time, not at citation time.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from uuid import UUID


@dataclass(frozen=True)
class ExtractedDocumentSource:
    """One uploaded document available for citation this turn.

    ``available_field_ids`` enumerates the ``field_or_chunk_id`` values
    that exist in the extraction payload (e.g. ``"results[0]"``,
    ``"demographics"``, ``"medications[Lisinopril]"``). The verifier
    checks each Citation's ``field_or_chunk_id`` against this set so the
    LLM can't cite a field that wasn't actually extracted.
    """

    document_reference_id: str
    available_field_ids: frozenset[str]


@dataclass(frozen=True)
class FHIRResourceRef:
    """One FHIR resource retrieved this turn, with the patient it belongs to.

    The ``patient_uuid`` is used by the cross-patient check — every
    cited FHIR resource must belong to the request's active patient.
    Resources unconnected to a patient (Practitioner, Organization)
    have ``patient_uuid=None`` and are exempt from the check.
    """

    resource_type: str
    resource_id: str
    patient_uuid: UUID | None = None


@dataclass(frozen=True)
class SourceContext:
    """What can be cited this turn. Frozen so it can't drift after capture."""

    # FHIR resources retrieved by Week 1's fhir-tools.
    fhir_resources: frozenset[FHIRResourceRef] = field(default_factory=frozenset)
    # The request's authorized patient — used by the cross-patient check.
    active_patient_uuid: UUID | None = None
    # Documents whose extraction was loaded this turn (cache hit or fresh).
    extracted_documents: tuple[ExtractedDocumentSource, ...] = ()
    # Guideline chunk_ids returned by the evidence-retriever this turn.
    retrieved_guideline_chunks: frozenset[str] = field(default_factory=frozenset)

    # -- query helpers used by the verifier ---------------------------------

    def has_fhir_resource(self, resource_id: str) -> bool:
        """True iff a FHIR resource with this id was retrieved this turn.

        Note: matches by ``resource_id`` alone — the W2 Citation model
        carries the bare id without resource_type. Type is implied by
        which tool retrieved it.
        """
        return any(r.resource_id == resource_id for r in self.fhir_resources)

    def fhir_resource_patient(self, resource_id: str) -> UUID | None:
        """Return the patient_uuid for a retrieved FHIR resource, or None
        when the resource isn't patient-scoped (Practitioner / Organization)."""
        for r in self.fhir_resources:
            if r.resource_id == resource_id:
                return r.patient_uuid
        return None

    def has_document_field(self, document_reference_id: str, field_id: str) -> bool:
        """True iff the given document was extracted this turn AND the
        named ``field_or_chunk_id`` exists in its extraction payload."""
        for doc in self.extracted_documents:
            if doc.document_reference_id == document_reference_id:
                return field_id in doc.available_field_ids
        return False

    def has_guideline_chunk(self, chunk_id: str) -> bool:
        """True iff the chunk was in the retriever's top-K this turn."""
        return chunk_id in self.retrieved_guideline_chunks
