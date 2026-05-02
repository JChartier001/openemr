"""LangChain ``@tool`` wrappers for the patient-data tools (BUILD_PLAN §H.2).

The Phase D tool functions take ~7 dependencies — pool, fhir_client, token,
audit_logger, request_id, openemr_tz, plus the physician_id from the
authenticated principal. The ReAct loop in ``graph.call_tools_node`` invokes
tools as the LLM requests them, so we need a way to expose the tools to the
LLM with only their *clinical* parameters visible (``patient_uuid``) while
the *infrastructure* parameters travel through closure.

``make_tools(...)`` returns a list of LangChain ``StructuredTool`` instances
bound to a single request's deps. Each is callable both directly (for unit
tests) and via ``ChatModel.bind_tools(...).ainvoke(...)`` (the production
path).

Authorization is unchanged: each underlying tool re-checks
``is_authorized_by_uuid(physician_id, patient_uuid)`` — so even if the LLM
hallucinates a different patient_uuid, the per-tool auth check fails and
``NotAuthorizedError`` propagates.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import aiomysql
from langchain_core.tools import BaseTool, tool

from app.audit.logger import AuditLogger
from app.tools.allergies import Allergy, get_allergies
from app.tools.documents import DocumentEntry, get_recent_documents
from app.tools.encounter_sources import EncounterDraftSources, get_encounter_draft_sources
from app.tools.fhir_client import FHIRClient
from app.tools.immunizations import ImmunizationEntry, get_immunizations
from app.tools.lab_results import get_lab_results
from app.tools.medications import ActiveMedication, get_medications
from app.tools.orders import OrderEntry, get_pending_results, get_recent_orders
from app.tools.patient_summary import PatientSummary, get_patient_summary
from app.tools.source_sections import SourceSection, get_source_section_from_bundle
from app.tools.vitals import get_vitals

from ._observation_helpers_imported import ObservationEntry


def make_tools(
    *,
    physician_id: int,
    pool: aiomysql.Pool,
    fhir_client: FHIRClient,
    token: str,
    audit_logger: AuditLogger,
    request_id: UUID,
    openemr_tz: str,
    encounter_id: int | None = None,
    source_bundle: Any | None = None,
) -> list[BaseTool]:
    """Build a list of LangChain tools bound to this request's deps.

    LLM-visible parameters: only ``patient_uuid`` (UUID string). All other
    deps are captured via closure so the LLM cannot influence them.
    """
    base_kwargs: dict[str, Any] = {
        "physician_id": physician_id,
        "pool": pool,
        "fhir_client": fhir_client,
        "token": token,
        "audit_logger": audit_logger,
        "request_id": request_id,
        "openemr_tz": openemr_tz,
    }

    @tool
    async def get_patient_summary_tool(patient_uuid: str) -> PatientSummary | None:
        """Get a one-line demographic summary for a patient: name, DOB, sex, MRN.

        Use this once per session to confirm patient identity. Args:
            patient_uuid: FHIR Patient resource UUID for the active patient.
        """
        return await get_patient_summary(patient_uuid=UUID(patient_uuid), **base_kwargs)

    @tool
    async def get_lab_results_tool(patient_uuid: str) -> list[ObservationEntry]:
        """Get recent laboratory results for a patient (FHIR Observations,
        category=laboratory). Returns a list with id, code, value, unit, date.

        Args:
            patient_uuid: FHIR Patient resource UUID for the active patient.
        """
        return await get_lab_results(patient_uuid=UUID(patient_uuid), **base_kwargs)

    @tool
    async def get_vitals_tool(patient_uuid: str) -> list[ObservationEntry]:
        """Get recent vital signs for a patient (FHIR Observations,
        category=vital-signs). Returns a list with id, code, value, unit, date.

        Args:
            patient_uuid: FHIR Patient resource UUID for the active patient.
        """
        return await get_vitals(patient_uuid=UUID(patient_uuid), **base_kwargs)

    @tool
    async def get_medications_tool(patient_uuid: str) -> list[ActiveMedication]:
        """Get the patient's active medications (FHIR MedicationRequest,
        status=active). Returns id, medication name, status, authored_on,
        and dosage instructions.

        Args:
            patient_uuid: FHIR Patient resource UUID for the active patient.
        """
        return await get_medications(patient_uuid=UUID(patient_uuid), **base_kwargs)

    @tool
    async def get_recent_orders_tool(patient_uuid: str) -> list[OrderEntry]:
        """Get recent lab/procedure/imaging orders for the active patient.

        Use for questions about what was ordered recently or what changed.
        Args:
            patient_uuid: FHIR Patient resource UUID for the active patient.
        """
        return await get_recent_orders(patient_uuid=UUID(patient_uuid), **base_kwargs)

    @tool
    async def get_pending_results_tool(patient_uuid: str) -> list[OrderEntry]:
        """Get orders that appear to be pending or not fully resulted.

        Use for questions about pending results or encounter close-check source
        presence. Args:
            patient_uuid: FHIR Patient resource UUID for the active patient.
        """
        return await get_pending_results(patient_uuid=UUID(patient_uuid), **base_kwargs)

    @tool
    async def get_immunizations_tool(patient_uuid: str) -> list[ImmunizationEntry]:
        """Get immunization records for the active patient.

        Use for vaccine history, pediatric pre-visit review, and questions
        about when a vaccine was last documented. Args:
            patient_uuid: FHIR Patient resource UUID for the active patient.
        """
        return await get_immunizations(patient_uuid=UUID(patient_uuid), **base_kwargs)

    @tool
    async def get_recent_documents_tool(patient_uuid: str) -> list[DocumentEntry]:
        """Get recent patient document metadata without reading document bodies.

        Use for questions about outside records, consult notes, scanned
        reports, attachments, and documents received recently. Args:
            patient_uuid: FHIR Patient resource UUID for the active patient.
        """
        return await get_recent_documents(patient_uuid=UUID(patient_uuid), **base_kwargs)

    @tool
    async def get_encounter_draft_sources_tool(patient_uuid: str) -> EncounterDraftSources:
        """Get current encounter source data for Draft A/P and Close Check.

        The active encounter id is supplied by the embedded OpenEMR context,
        not by the model. Returns encounter metadata, SOAP/clinical note
        text, encounter vitals, encounter orders, and missing source sections.
        Args:
            patient_uuid: FHIR Patient resource UUID for the active patient.
        """
        return await get_encounter_draft_sources(
            patient_uuid=UUID(patient_uuid),
            encounter_id=encounter_id,
            **base_kwargs,
        )

    @tool
    async def get_allergies_tool(patient_uuid: str) -> list[Allergy]:
        """Get the patient's allergies and intolerances (FHIR
        AllergyIntolerance). Returns id, substance, criticality, reaction,
        and clinical_status.

        Args:
            patient_uuid: FHIR Patient resource UUID for the active patient.
        """
        return await get_allergies(patient_uuid=UUID(patient_uuid), **base_kwargs)

    @tool
    async def get_source_section_tool(section: str) -> SourceSection:
        """Return a named source section already retrieved for this patient.

        Use when the clinician asks where an answer came from or asks to see
        the source data behind a section. Does not fetch new records. Args:
            section: one of patient, labs, vitals, medications, allergies,
            immunizations, recent_orders, pending_results, recent_documents,
            encounter_sources.
        """
        return get_source_section_from_bundle(source_bundle, section)

    return [
        get_patient_summary_tool,
        get_lab_results_tool,
        get_vitals_tool,
        get_medications_tool,
        get_recent_orders_tool,
        get_pending_results_tool,
        get_immunizations_tool,
        get_recent_documents_tool,
        get_encounter_draft_sources_tool,
        get_allergies_tool,
        get_source_section_tool,
    ]


# Stable mapping from LangChain tool name to underlying tool name used in
# ``ToolResultLog`` and ``CapturedToolResult``. Stripping the "_tool" suffix
# keeps audit / verification keys aligned with Phase D's naming.
TOOL_NAME_TO_AUDIT_NAME: dict[str, str] = {
    "get_patient_summary_tool": "get_patient_summary",
    "get_lab_results_tool": "get_lab_results",
    "get_vitals_tool": "get_vitals",
    "get_medications_tool": "get_medications",
    "get_recent_orders_tool": "get_recent_orders",
    "get_pending_results_tool": "get_pending_results",
    "get_immunizations_tool": "get_immunizations",
    "get_recent_documents_tool": "get_recent_documents",
    "get_encounter_draft_sources_tool": "get_encounter_draft_sources",
    "get_allergies_tool": "get_allergies",
    "get_source_section_tool": "get_source_section",
}

# FHIR resource type each tool's results map to.
TOOL_NAME_TO_RESOURCE_TYPE: dict[str, str] = {
    "get_patient_summary_tool": "Patient",
    "get_lab_results_tool": "Observation",
    "get_vitals_tool": "Observation",
    "get_medications_tool": "MedicationRequest",
    "get_recent_orders_tool": "ServiceRequest",
    "get_pending_results_tool": "ServiceRequest",
    "get_immunizations_tool": "Immunization",
    "get_recent_documents_tool": "DocumentReference",
    "get_encounter_draft_sources_tool": "Encounter",
    "get_allergies_tool": "AllergyIntolerance",
    "get_source_section_tool": "Basic",
}
