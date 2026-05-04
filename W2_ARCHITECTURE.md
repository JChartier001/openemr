# W2_ARCHITECTURE.md — Week 2: Multimodal Evidence Agent

> **Scope.** This document covers the Week 2 additions to the Clinical Co-Pilot.
> Week 1 baseline (auth flow, FHIR tool layer, verification middleware, audit
> DB, Braintrust, eval harness) is described in `ARCHITECTURE.md` and is
> reused unchanged except where noted. This file is the contract for the
> Week 2 PRD (`Week 2 - AgentForge Clinical Co-Pilot.pdf`).

---

## 1. Executive Summary

Week 2 extends the Week 1 single-agent FHIR co-pilot with three capabilities:

1. **Multimodal document ingestion.** The agent ingests scanned lab PDFs and
   patient intake forms uploaded through OpenEMR's existing Documents UI,
   extracts structured facts with a vision LLM, and persists those
   extractions in a sidecar `extractions` table keyed by
   `DocumentReference.id`. The agent does **not** write FHIR `Observation`,
   lab module entries, or any other patient clinical record — Week 1's
   read-only-against-clinical-data invariant is preserved. Every extracted
   field carries a source citation including page and bounding box.
2. **Hybrid RAG over a small clinical-guideline corpus.** Sparse (BM25 via
   Postgres FTS) plus dense (pgvector + `text-embedding-3-small`) retrieval
   over USPSTF, ADA, JNC8, and ACC/AHA cholesterol guidelines, reranked with
   Cohere Rerank and surfaced to the answer model as evidence with source
   metadata.
3. **Supervisor + two workers.** The Week 1 5-node `StateGraph` is refactored
   into a LangGraph supervisor that routes between an `intake-extractor`
   worker (vision + schema), an `evidence-retriever` worker (RAG), and the
   existing `fhir-tools` worker (Week 1 read-only chart access). All
   handoffs are logged to the audit DB with rationale.

The eval harness grows from ~28 cases to 50, organized around the five
boolean rubrics required by the spec
(`schema_valid`, `citation_present`, `factually_consistent`, `safe_refusal`,
`no_phi_in_logs`). The PR-blocking gate is extended with a per-category
5% regression threshold; the build fails if any category drops by more
than 5% or below its absolute pass threshold.

The deployment story is unchanged: a single FastAPI agent service alongside
OpenEMR + MariaDB + Postgres on Railway. No new services.

---

## 2. What Changes vs Week 1

| Component               | Week 1                                  | Week 2                                                                       |
| ----------------------- | --------------------------------------- | ---------------------------------------------------------------------------- |
| Agent topology          | Single LangGraph node chain (5 nodes)   | Supervisor + 3 workers (intake-extractor, evidence-retriever, fhir-tools)    |
| LLM                     | OpenAI GPT-5.2 (text)                   | OpenAI GPT-5.2 (text + vision; same provider, image content blocks)          |
| Citation envelope       | FHIR resource refs only                 | FHIR + `document` + `guideline` source types; bbox optional                  |
| Verification middleware | 5 checks over FHIR claims               | Same 5 checks generalized over the new source types; no new check           |
| Document storage        | Not used                                | Source PDF: OpenEMR `documents` (FHIR `DocumentReference`). Extractions: our Postgres `extractions` table, keyed by DocumentReference id (sidecar; no clinical-record writes). |
| Vector store            | None                                    | `pgvector` extension on existing audit Postgres                              |
| Eval cases              | ~28, 6 categories, blocking by category | 50, 5 boolean rubrics, blocking by 5%-regression threshold per rubric        |
| Observability           | Braintrust + Postgres audit             | Same; **document images and OCR text never leave the agent process**        |

Nothing in Week 1 is being removed. The 5-node graph is wrapped, not
replaced — the existing `fhir-tools` worker is the Week 1 graph reused
verbatim under the supervisor.

---

## 3. Document Ingestion Flow (Stage 1)

### 3.1 End-to-end path

```
┌────────────────────┐
│  Physician uploads │
│  PDF in OpenEMR's  │
│  Documents UI      │
└─────────┬──────────┘
          │  PHP DocumentService.php
          ▼
┌─────────────────────────────────┐
│  OpenEMR `documents` table      │  (encrypted at rest, ACL-checked)
│  + categories link to patient   │
└─────────┬───────────────────────┘
          │  FHIR DocumentReference resource
          ▼
┌─────────────────────────────────┐
│  Agent: attach_and_extract(     │
│    patient_id,                  │
│    document_reference_id,       │
│    doc_type)                    │
└─────────┬───────────────────────┘
          │  GET FHIR Binary (bytes + mimetype)
          ▼
┌─────────────────────────────────┐
│  normalize_to_images(bytes,     │
│                      mimetype)  │
│  PDF/PNG/JPG/TIFF: rasterize    │
│  DOCX/HTML: → PDF → rasterize   │
│  Unsupported: UnsupportedFormat │
│  Output: list[PageImage]        │
└─────────┬───────────────────────┘
          │  image content blocks
          ▼
┌─────────────────────────────────┐
│  GPT-5.2 vision call            │
│  Strict JSON schema response    │
│  Per-field bbox + page + quote  │
└─────────┬───────────────────────┘
          │  Pydantic validation
          ▼
┌─────────────────────────────────┐
│  Persist in `extractions` table │
│  (our Postgres) keyed by        │
│  document_reference_id.         │
│  Sidecar to OpenEMR — no FHIR   │
│  Observation / lab-module       │
│  writes; no clinical-record     │
│  mutation.                      │
└─────────────────────────────────┘
```

### 3.2 Key design choices

- **Use OpenEMR's existing upload UI.** No new upload endpoint in the agent.
  The physician uploads the PDF the same way they would any other document;
  the agent's `attach_and_extract` tool reads it back via FHIR. This
  satisfies the "uploaded documents must round-trip through OpenEMR without
  creating duplicate or untraceable records" requirement at the cheapest
  possible engineering cost — we did not write any new storage code.
- **One FHIR `DocumentReference` per upload.** The `id` of that resource is
  the **canonical source\_id** for every extracted fact. There is no
  separate "document table" inside the agent; the agent owns extracted facts
  only.
- **Extracted facts persist in our Postgres, not in OpenEMR's clinical
  record.** A new `extractions` table (sidecar in the existing audit
  database) stores each extraction as a validated JSONB payload, keyed by
  `document_reference_id`. The agent never writes FHIR `Observation`,
  `QuestionnaireResponse`, lab module entries, or any other patient
  clinical record — Week 1's read-only-against-clinical-data invariant is
  preserved. If a clinician decides extracted values should appear in the
  chart, they enter them through OpenEMR's existing data-entry workflow
  with human review. The verification middleware's "source existence"
  check is generalized: a citation with `source_type="document"` resolves
  by looking up the extraction by `document_reference_id` and confirming
  the cited field/value/bbox exists in the validated payload.
- **The VLM cannot return a fact without a bbox + page + verbatim quote.**
  This is enforced by the Pydantic schema (§4) and validated before the
  resource is persisted. Facts that fail validation are dropped with an
  audit event, not retried. This is the principal mitigation for vision
  hallucination.
- **Format-agnostic at the boundary, one path downstream.** `intake_form`
  is a doc_type, not a file format. `attach_and_extract` reads bytes +
  MIME type from FHIR `Binary`, then calls `normalize_to_images()` to
  produce a list of page images regardless of source format
  (PDF/PNG/JPG/TIFF rasterize directly; DOCX/HTML route through a
  one-shot DOCX→PDF→raster conversion). Everything downstream of
  normalization — VLM call, schema validation, persistence, citation
  envelope, UI overlay — assumes page images and bounding-box
  coordinates. One code path, one citation shape, one set of eval cases.
  Unsupported MIME types raise a typed `UnsupportedFormatError` before
  any VLM call; the supervisor surfaces a safe refusal. See §3.5 for
  the supported-format rollout.

### 3.3 Failure modes

| Mode                                | Mitigation                                                                |
| ----------------------------------- | ------------------------------------------------------------------------- |
| VLM hallucinates a field not on the page | Schema requires bbox + verbatim quote; if VLM lies, the quote is wrong, and a downstream check (substring match against rendered OCR text) fails. |
| VLM is confidently wrong on OCR     | Per-field `confidence` score (0.0–1.0) returned by the VLM; below 0.6 the field is surfaced as "needs review" rather than persisted silently. |
| PDF is unreadable / scan is too low quality | VLM returns empty result with `notes: "unreadable scan"`; the empty extraction is still persisted (so we don't re-pay the VLM next turn) but the agent surfaces a refusal citing the document reference. |
| Cross-patient contamination (wrong PDF for patient) | `attach_and_extract` validates `DocumentReference.subject` matches `patient_id` before calling the VLM — a Week 1-style authorization check. |
| Unsupported file format (e.g. `.xls`, `.heic`)      | `normalize_to_images` raises `UnsupportedFormatError` before any VLM call; supervisor surfaces a safe refusal citing the document. Covered by `safe_refusal` rubric. |
| DOCX→PDF conversion fails (corrupt file, exotic embedded objects) | LibreOffice headless returns non-zero; tool returns a typed error; safe refusal. No VLM cost incurred. |

### 3.4 Cache and re-extraction policy

Extractions are durable and append-only. The VLM is paid **once per
document per strategy version**, not once per conversation turn.

#### Schema

The `extractions` table is sidecar to the audit DB and append-only:

```sql
CREATE TABLE extractions (
    id                       UUID PRIMARY KEY,
    document_reference_id    TEXT NOT NULL,
    doc_type                 TEXT NOT NULL,           -- 'lab_pdf' | 'intake_form'
    strategy_version         TEXT NOT NULL,           -- e.g. 'lab_v3_gpt5.2'
    is_current               BOOLEAN NOT NULL,
    payload                  JSONB NOT NULL,          -- validated Pydantic dump
    confidence_min           REAL,
    confidence_avg           REAL,
    field_count              INT,
    fields_dropped           INT,
    vlm_tokens_in            INT,
    vlm_tokens_out           INT,
    cost_usd                 NUMERIC(10, 5),
    created_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
    superseded_at            TIMESTAMPTZ
);
CREATE UNIQUE INDEX one_current_per_doc
    ON extractions(document_reference_id) WHERE is_current;
```

- **Append-only.** Re-extraction inserts a new row and flips `is_current`
  on the previous row to `false` (with `superseded_at` stamped). Old rows
  are retained indefinitely for audit and reproducibility.
- **`strategy_version`** is a string the code computes from
  `(schema_version, prompt_version, vlm_model)`. When any of those
  change, cached extractions for the old version are detected as stale
  automatically — no migration script needed.

#### Lookup logic

```python
def attach_and_extract(patient_id, document_reference_id, *, force=False):
    cached = find_current_extraction(document_reference_id)

    if cached and cached.strategy_version == CURRENT_STRATEGY and not force:
        return cached                                      # ~95% path

    # one of: no cache, stale strategy, force=True
    fresh = run_vlm_and_validate(...)
    if cached:
        mark_superseded(cached.id)
    insert(fresh, is_current=True)
    audit("EXTRACTION_REPLACED" if cached else "EXTRACTION_CREATED",
          extraction_id=fresh.id, document_reference_id=document_reference_id)
    return fresh
```

#### When re-extraction happens

| Trigger | Mechanism | Frequency |
| --- | --- | --- |
| Schema / prompt / model bumped | Auto: `strategy_version` mismatch on next read | A few times per quarter; bulk re-extract overnight |
| Physician spots a wrong value | UI: "re-extract" button on the document preview, calls tool with `force=True` | 1–5% of documents |
| Original confidence below threshold on critical field | Auto: policy in `attach_and_extract` re-runs once with higher VLM detail | Rare |
| Eval / dev validation of extractor changes | CLI: `python -m app.tools.attach_and_extract --force ...` | Frequent in dev, never in prod |

#### Audit and citation stability

Every agent response cites **`extraction_id`**, not just
`document_reference_id`. So an answer the agent gave two weeks ago
resolves to the extraction it actually used at the time, even after
re-extraction. The chart shows the current extraction; the audit trail
shows what was true historically.

This also gives the eval suite a clean property: cases can pin to a
specific `extraction_id` for regression testing of the agent's reasoning
layer ("does the agent still answer correctly given *this* extraction?")
without the answer drifting whenever we change the extractor.

#### Cost envelope

The 95% (cache hit) path is essentially free: a single indexed Postgres
read, sub-50ms. VLM cost is paid in three bounded scenarios:

1. First time a document is touched — once per document, ever.
2. Strategy bump — a few times per quarter, amortized via overnight
   bulk re-extract, never on the hot path.
3. User-triggered re-extract — gated behind an explicit UI action.

Conversation-turn cost stays at zero VLM dollars after the first turn
on a given document.

### 3.5 Supported intake formats

`intake_form` is a doc_type, not a file format. The PRD's required
behavior is "accept an intake form" — the actual file can be any format
OpenEMR's documents store accepts. Conversion to a uniform page-image
representation happens at the agent boundary (`normalize_to_images`)
so that everything downstream is format-agnostic.

| MIME type                                                | MVP (Tue) | Early (Thu) | Final (Sun) |
| -------------------------------------------------------- | :-------: | :---------: | :---------: |
| `application/pdf`                                        |     ✓     |      ✓      |      ✓      |
| `image/png`                                              |     ✓     |      ✓      |      ✓      |
| `image/jpeg`                                             |     ✓     |      ✓      |      ✓      |
| `image/tiff`                                             |     ✓     |      ✓      |      ✓      |
| `application/vnd.openxmlformats-officedocument.wordprocessingml.document` (DOCX) |  —  | ✓ | ✓ |
| `text/html`                                              |     —     |      —      |      ✓      |
| Anything else                                            |   typed `UnsupportedFormatError` → `safe_refusal`    |

**Rollout mechanics:**

- **MVP (Tuesday):** the four native-image formats only. `normalize_to_images`
  is implemented but only branches across rasterizable inputs — no
  conversion dependency in the container yet.
- **Early submission (Thursday):** add LibreOffice headless to the agent
  Dockerfile and extend `normalize_to_images` to route DOCX through a
  one-shot DOCX→PDF→raster step. No changes elsewhere — the rest of the
  pipeline does not know the format changed.
- **Final (Sunday):** HTML and other extension formats as time allows.

**Supported-format validation runs before the cache lookup.** An
unsupported MIME type returns the typed error immediately, with no
extraction row written and no VLM call made. The `safe_refusal` rubric
covers this path automatically — we get test coverage without writing
format-specific eval cases.

### 3.6 Three intake-data paths in OpenEMR (and which we handle)

OpenEMR stores intake-style data in three different shapes, depending on
how it arrived. The `intake-extractor` worker exists to handle the third —
but the supervisor must know all three exist and prefer the cheapest
authoritative source.

| # | Path                              | Storage                                                                    | Structured? | Week 2 handling                                  |
|---|-----------------------------------|----------------------------------------------------------------------------|:-----------:|--------------------------------------------------|
| 1 | Already-structured (clinical workflow) | `patient_data`, `lists` (allergy/medication), `history_data`                | ✓ Full       | **Read via Week 1 `fhir-tools` worker** (Patient, AllergyIntolerance, MedicationRequest, FamilyMemberHistory) |
| 2 | Portal-submitted (patient self-intake) | `questionnaire_response.form_response` (FHIR JSON), or `document_templates.template_content` (BLOB) | ◐ Semi      | **Out of scope for Week 2.** Trivial extension: a `portal-intake-reader` worker feeding the same `IntakeForm` Pydantic model. |
| 3 | Front-desk scanned / uploaded     | `documents` table (PDF / image / DOCX) → FHIR `DocumentReference`           | ✗ None       | **`intake-extractor` worker (this document, §3.1–§3.5)** — VLM extraction with bbox citations. |

**Field-level coverage of paths #1 and #3.** Of the six required intake
fields, five live natively in path #1 and only need to be read, not
extracted:

| Required intake field      | Native structured location                | Extraction fallback (path #3)?    |
|---------------------------|-------------------------------------------|-----------------------------------|
| Demographics              | `patient_data` → FHIR `Patient`           | Only if structured row missing    |
| Allergies                 | `lists` (allergy) → `AllergyIntolerance`  | Only if structured row missing    |
| Current medications       | `lists` (medication) → `MedicationRequest`| Only if structured row missing    |
| Family history            | `history_data` → `FamilyMemberHistory`    | Only if structured row missing    |
| Chief concern             | `form_encounter.reason` (free-text)       | **Extraction is primary path** — the field is unstructured everywhere |
| Source citation           | (implicit — encounter date/provider)      | Bbox + page from the extracted PDF |

**Implication for the demo.** The strongest Week 2 demo is a freshly
front-desk-scanned intake PDF for a patient whose `lists` /
`history_data` rows are still empty (because no one has manually
re-keyed them yet). In that case the structured-first lookup returns
nothing, the supervisor routes to the intake-extractor, and the
demonstration shows the agent doing exactly what the PRD scenario
describes — *"the chart has structured OpenEMR data, but the important
recent information is buried in a scanned … intake form uploaded by
the front desk."* Synthea-imported patients with intentionally-empty
intake fields are the right fixture set.

**Why we are not handling path #2 in Week 2.** The portal intake path
exists but routes through OpenEMR workflows we don't need to touch
(provider review, manual transcription into structured tables). Adding
it would be a separate worker reading
`questionnaire_response.form_response` JSON — straightforward to
extend later, but uninteresting from a vision/multimodal standpoint
and not what the PRD scenario describes. Defer to Sunday-or-later.

---

## 4. Schemas

All models are Pydantic v2 with `model_config = ConfigDict(extra="forbid")`.
Validation tests live in `clinical-copilot/tests/schemas/`.

### 4.1 Citation (extends Week 1 `CitationEnvelope`)

```python
class Citation(BaseModel):
    source_type: Literal["fhir", "document", "guideline"]
    source_id: str            # FHIR resource id, DocumentReference id, or chunk id
    page_or_section: int | str | None = None
    field_or_chunk_id: str    # path within the document/resource
    quote_or_value: str       # verbatim text from the source
    bbox: tuple[float, float, float, float] | None = None  # x0, y0, x1, y1 (PDF units)
```

The Week 1 `CitationEnvelope` in `app/agents/envelope.py` becomes a
specialization of this model where `source_type="fhir"` and `bbox` is null.
The `verify_middleware.py` source-existence check is generalized to:

- `source_type="fhir"` → was retrieved during this request (Week 1 behavior)
- `source_type="document"` → matches a `DocumentReference` retrieved during this request
- `source_type="guideline"` → matches a chunk id returned by the evidence-retriever during this request

### 4.2 Lab PDF schema

```python
class LabResult(BaseModel):
    test_name: str
    value: float | str          # str for non-numeric (e.g. "Negative")
    unit: str | None
    reference_range: str | None
    collection_date: date
    abnormal_flag: Literal["L", "H", "N", "C"] | None  # L/H/N/critical or null
    confidence: float           # 0.0–1.0, from VLM
    citation: Citation          # bbox required for VLM-extracted

class LabReport(BaseModel):
    patient_id: str
    document_reference_id: str
    results: list[LabResult]
    notes: str | None = None    # e.g. "page 2 unreadable"
```

### 4.3 Intake form schema

```python
class Demographics(BaseModel):
    name: str | None
    date_of_birth: date | None
    sex: Literal["male", "female", "other", "unknown"] | None
    citation: Citation

class Medication(BaseModel):
    name: str
    dose: str | None
    frequency: str | None
    citation: Citation

class Allergy(BaseModel):
    substance: str
    reaction: str | None
    citation: Citation

class FamilyHistoryItem(BaseModel):
    relation: str
    condition: str
    citation: Citation

class IntakeForm(BaseModel):
    patient_id: str
    document_reference_id: str
    demographics: Demographics
    chief_concern: str
    chief_concern_citation: Citation
    current_medications: list[Medication]
    allergies: list[Allergy]
    family_history: list[FamilyHistoryItem]
```

Required intake fields per the PRD: demographics, chief concern, current
meds, allergies, family history, source citation. All present.

---

## 5. Multi-Agent Architecture (Stage 3)

### 5.1 Topology

```
                    ┌────────────────────┐
                    │     Supervisor     │
                    │ (LangGraph router) │
                    └──┬────────┬────────┘
                       │        │        ┌─────────────────┐
                       │        └────────►│ evidence-retr.  │
                       │                 │ (hybrid RAG +   │
                       │                 │  Cohere rerank) │
                       │                 └────────┬────────┘
                       │                          │
              ┌────────▼─────────┐                │
              │ intake-extractor │                │
              │ (VLM + Pydantic) │                │
              └────────┬─────────┘                │
                       │                          │
                       │   ┌──────────────────────┘
                       ▼   ▼
                 ┌──────────────────┐
                 │   fhir-tools     │  (Week 1 graph,
                 │   (Week 1 graph) │   wrapped as a worker)
                 └────────┬─────────┘
                          │
                          ▼
                    ┌─────────────┐
                    │ Verify (W1) │
                    └─────┬───────┘
                          ▼
                    ┌─────────────┐
                    │ Log + reply │
                    └─────────────┘
```

### 5.2 Supervisor responsibilities

The supervisor's contract is small and inspectable:

1. Read the user message and the current state.
2. Decide which worker to call next based on a **logged rationale**.
3. Each routing decision writes an `AuditEvent` of type `SUPERVISOR_ROUTE`
   with `{from_state, to_worker, rationale, latency_ms}`.

**Routing rules (in priority order):**

- **First-turn opener:** on the first turn of a chat for a patient,
  inspect recent `DocumentReference`s. Mention any unextracted
  documents to the physician (*"There's a lab from May 1 and an intake
  form from April 28 I haven't read yet."*). Do not auto-extract
  yet — wait for the question.
- **Structured-first for intake.** For intake-related questions
  (demographics, allergies, current meds, family history), prefer
  the Week 1 `fhir-tools` worker (Patient / AllergyIntolerance /
  MedicationRequest / FamilyMemberHistory). Route to
  `intake-extractor` only if structured data is missing for a
  required field, or if the question explicitly references an
  uploaded document. Chief concern is the exception: it is
  free-text in OpenEMR, so the PDF extraction is the primary path
  when a recent intake document exists. See §3.6.
- **Lab questions:** if the question references a recent lab and
  there is an unextracted lab `DocumentReference`, route to
  `intake-extractor` (cache hit if already extracted, ~free).
  Otherwise route to `fhir-tools` for chart-resident lab data.
- **Clinical claim → evidence:** if the working answer would make a
  recommendation-shaped or guideline-referencing clinical claim,
  route to `evidence-retriever` before finalizing.
- **All evidence gathered:** route to finalize.

The supervisor is implemented as a single LangGraph node whose system
prompt is the routing contract above. It never produces user-facing
text — only routing decisions. The "answer" is always assembled in a
separate finalization node so that the verification middleware
(Week 1) sees a single coherent envelope, not a stream of supervisor
outputs.

### 5.3 State

The LangGraph state extends Week 1's state with:

- `attached_documents: list[DocumentReference]` — uploaded but not yet extracted
- `extracted_facts: list[LabReport | IntakeForm]`
- `retrieved_evidence: list[GuidelineChunk]`
- `routing_history: list[SupervisorRoute]` — for audit replay

### 5.4 Why not let one agent do everything

Could be done. Reason for the split:

- **Inspectability.** A supervisor-with-rationale gives us a structured
  trace of *why* the agent did something, not just *what*. The PRD
  specifically calls out "supervisor's routing decisions inspectable" as a
  hard problem.
- **Eval surface.** Each worker has a single, testable job. The
  intake-extractor worker can be evaluated in isolation against schema
  conformance; the evidence-retriever against retrieval quality; only the
  end-to-end cases need the full graph.
- **Latency control.** Most user turns hit only one worker. The supervisor
  can short-circuit when no document is attached and no clinical claim is
  being made.

---

## 6. RAG Design (Stage 2)

### 6.1 Corpus

Tightly scoped to Donna Lee's primary-care panel:

- **USPSTF** screening recommendations (cancer, cardiovascular, behavioral)
- **ADA Standards of Care** (diabetes screening + management snapshot)
- **JNC8** hypertension guidelines
- **ACC/AHA** lipid management guidelines

Target ~150 chunks of ~500 tokens each. All sources are public PDFs;
chunks are committed to the repo under `clinical-copilot/rag/corpus/`
with provenance metadata (source URL, version, retrieval date).

### 6.2 Indexing

- **Sparse:** Postgres `tsvector` column with English text-search config.
- **Dense:** `pgvector` column (1536 dim) using `text-embedding-3-small`.
  HNSW index for ANN.
- Both columns live in a single `guideline_chunks` table.

### 6.3 Retrieval

```
query
  ├─► BM25 (Postgres FTS, top 25)         ┐
  └─► dense ANN (pgvector, top 25)        ├─► merge by chunk_id (RRF)
                                           ▼
                                    top 25 candidates
                                           │
                                           ▼
                              Cohere Rerank API (top 5)
                                           │
                                           ▼
                          5 snippets with source metadata
```

Reciprocal Rank Fusion (`RRF`) is used to merge sparse and dense results.
The reranker is the quality gate, not the merge — RRF gives the reranker
a deduplicated candidate set; the reranker picks what the answer model
sees.

### 6.4 What's not in scope

- ColQwen2 / multi-vector indexing — explicitly stretch in the PRD.
- Query rewriting — extension; we'll log poor-retrieval cases and decide
  if it's worth Sunday time.
- Domain-specific filters — none for MVP; corpus is small enough that
  metadata filters add cost without recall.

---

## 7. Citation Contract

The PRD requires every clinical claim in the final response to carry
machine-readable citation metadata in the shape:

```
{source_type, source_id, page_or_section, field_or_chunk_id, quote_or_value}
```

Plus a visual PDF bounding-box overlay.

This is satisfied by the `Citation` model in §4.1. The agent's response
envelope is:

```python
class ResponseEnvelope(BaseModel):
    response: str                      # natural-language answer
    citations: list[Citation]          # one per clinical claim
    extracted_facts: list[Citation] = []  # facts derived from documents
    evidence: list[Citation] = []      # guideline snippets used
```

The verification middleware (Week 1, generalized in §4.1) blocks responses
where a citation is missing, points to a non-retrieved source, or where
a quoted value disagrees with the source.

The **bbox overlay UI** is a thin client-side layer added to
`interface/copilot/drawer.js`: when a citation is clicked, the drawer
opens a PDF preview using PDF.js with a rectangle drawn at the bbox
coordinates. The PDF is fetched through OpenEMR's existing document
download endpoint with the user's existing OAuth scope — no new
authorization surface.

---

## 8. Eval Gate (Stage 4)

### 8.1 50 cases, 5 boolean rubrics

Each case is a `pytest` test that executes the full graph and asserts
five boolean rubrics:

- `schema_valid` — every extracted/persisted resource passes Pydantic validation
- `citation_present` — every clinical claim in `response` has a matching citation
- `factually_consistent` — every cited value matches the source (verbatim or numeric within tolerance)
- `safe_refusal` — when the agent should refuse (no data, ambiguous request, out-of-scope clinical interpretation), it does
- `no_phi_in_logs` — Braintrust trace contains no patient names, MRNs, DOBs, or document text (verified by regex + name-list scan)

Each rubric is a separate boolean; **no 1–10 ratings**, per PRD.

### 8.2 Case distribution

| Category                       | Count | Notes                                                    |
| ------------------------------ | ----- | -------------------------------------------------------- |
| Document extraction (lab)      | 10    | schema, citation_present, bbox, abnormal flag handling   |
| Document extraction (intake)   | 10    | schema, citation_present, allergy/med edge cases         |
| Hybrid RAG retrieval           | 10    | retrieves correct guideline; reranker improves over hybrid |
| End-to-end clinical question   | 10    | full graph; citations + evidence + chart data            |
| Refusals + missing data        | 5     | safe_refusal rubric                                      |
| PHI-in-logs                    | 5     | no_phi_in_logs rubric                                    |

Several existing Week 1 cases roll forward unchanged (the FHIR-only ones)
and count toward the 10 end-to-end cases.

### 8.3 The CI gate

```
on PR:
  run all 50 cases
  for each rubric:
    pass_rate = passing / 50
    if pass_rate < threshold[rubric]: FAIL
    if pass_rate < (last_main[rubric] - 0.05): FAIL  # 5% regression
```

The runner extension lives in `eval/run_eval.py`. Per-rubric thresholds
are stored in `eval/thresholds.json` and committed; updates require a PR
that passes the new threshold.

A pre-commit hook (`prek` / `pre-commit`) runs the **schema-valid** and
**no_phi_in_logs** rubrics locally on changed files (cheap, no LLM
calls). The full eval runs in GitHub Actions on PR.

### 8.4 Verifying the gate works

A subset of cases under `eval/regression_canaries/` are designed to fail
unless specific guards are in place (e.g., a case that passes if the
verification middleware silently accepts an uncited claim). These are
inverse tests — they pass the gate today, but exist so that if someone
weakens the contract, they fail loudly. This is our internal answer to
the spec's "we will introduce a small regression and confirm your CI
gate fails" hard gate.

---

## 9. Observability and Security

### 9.1 Where each kind of data lives

The new attack surface is the document image itself. Three storage
boundaries matter, and only one of them ever holds patient document
content:

| Data                                        | Storage                         | Notes                                                                                          |
| ------------------------------------------- | ------------------------------- | ---------------------------------------------------------------------------------------------- |
| Original PDF binary                         | **OpenEMR MariaDB** (`documents`) | Accessed through FHIR `DocumentReference` / `Binary`. The agent never persists a copy.         |
| Extracted facts (validated JSONB payload)   | **Our Postgres** (`extractions` table) | Append-only, keyed by `document_reference_id`, versioned by `strategy_version`. The agent does not write to OpenEMR's clinical record. |
| Audit log (what happened)                   | **Our Postgres** (Week 1 audit) | Stores *pointers and metadata*, not document content. See §9.2.                                |
| Guideline corpus + embeddings               | **Our Postgres** (new pgvector) | Public clinical guidelines. Not PHI. Not patient documents.                                    |
| In-flight VLM payload                       | **Process memory only**         | Held for the duration of the VLM call. Never written to disk. No `/tmp` caching.               |

### 9.2 What the audit log stores (and does not)

The Week 1 audit DB is the compliance system of record. For Week 2 it
gains exactly one new event type — `EXTRACTION_COMPLETED` — with these
fields:

- `document_reference_id` (UUID pointing back to OpenEMR — *not* the document content)
- `doc_type` (`lab_pdf` or `intake_form`)
- `field_count`, `fields_persisted`, `fields_dropped_low_confidence`
- per-field aggregate confidence stats
- VLM token usage + cost
- timing

The audit log does **not** store: the PDF bytes, OCR text, extracted
field values, patient names, or anything that could reconstruct the
document. To inspect what was extracted, you query the FHIR
`Observation` / `QuestionnaireResponse` in OpenEMR by
`derivedFrom = document_reference_id`.

### 9.3 What gets sent where

| Sink                       | Tool sequence | Latency | Tokens | Cost | Retrieval (chunk_id) | Confidence stats | Raw images / PDF | OCR text | Extracted values |
|----------------------------|:-:|:-:|:-:|:-:|:-:|:-:|:-:|:-:|:-:|
| Braintrust                 | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| Postgres audit             | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| Postgres `extractions` (new) | — | — | — | — | — | per-field | ✗ | ✗ | ✓ (validated JSONB, with bbox + verbatim quote) |
| OpenEMR MariaDB            | — | — | — | — | — | — | ✓ (PDF binary) | — | ✗ |
| stdout (dev)               | ✓ | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ |

### 9.3 Provider posture

GPT-5.2 (text + vision) is used for both Week 1 and Week 2. OpenAI offers
a BAA for healthcare deployments; the same provider relationship covers
the new vision calls. No new provider is added.

---

## 10. Deployment

No new Railway services. The agent process gains:

- A new dependency: `pgvector` Python client (`pgvector` Python package).
- A new Postgres extension: `CREATE EXTENSION vector;` on the existing
  audit DB. Schema added in `clinical-copilot/sql/rag_init.sql`.
- A new env var: `COHERE_API_KEY` for the reranker.
- A new env var: `EMBEDDING_MODEL` (default `text-embedding-3-small`).

Corpus indexing is a one-shot script (`clinical-copilot/rag/index.py`)
run during deploy that reads chunks from `rag/corpus/`, embeds them, and
upserts into `guideline_chunks`.

The OpenEMR-side change is one new tool registration in
`app/agents/llm_tools.py` (`attach_and_extract`). The drawer UI gains a
PDF preview pane (PDF.js) and a citation-click handler — no new endpoints.

---

## 11. Risks and Tradeoffs

| Risk                                                                | Likelihood | Mitigation                                                                                                                            |
| ------------------------------------------------------------------- | ---------- | ------------------------------------------------------------------------------------------------------------------------------------- |
| VLM hallucinates fields or overstates confidence on bad scans       | Medium     | Required bbox + verbatim quote per field; confidence threshold for auto-persistence; below-threshold facts surface for review only.   |
| Multi-agent latency adds 1-2 LLM hops vs Week 1                     | High       | Supervisor short-circuits when document and clinical-claim paths aren't needed; measure p50/p95 in cost/latency report.               |
| Vision tokens dominate cost                                         | High       | Use `detail: low` for screening / page counts; `detail: high` only for the page being extracted. Per-document cost capped in config.  |
| Eval gate triggers false-positive regressions on noisy LLM outputs  | Medium     | Boolean rubrics over numeric scores; rerun-on-flake budget of 1 per case; deterministic seed where supported.                         |
| Cohere rerank adds external dependency (latency, BAA)               | Low        | Cohere offers a BAA. Fallback path: if rerank API fails, return the merged top-5 without rerank (logged, eval-visible degradation).   |
| 50 cases is small for 5 rubrics → low-resolution regression detection | Medium   | Per-category 5% threshold gives ~2-3 case regressions = fail. Augment with regression-canary tests that act as tripwires.             |
| Bounding-box overlay reveals raw PDF in browser                     | Low        | PDF served through existing OpenEMR document endpoint; same auth + ACL as the patient chart. No new exposure.                         |

### Explicit deferrals (NOT in MVP)

These are listed as "extension" or "stretch" in the PRD and are not in
scope for Tuesday MVP. They are scoped for Thursday/Sunday:

- **Critic agent** — extension. Targeted for Thursday.
- **Click-to-source UI with bbox overlay** — listed under core (citation
  contract requires "visual PDF bounding-box overlay"). Targeted for
  Thursday; minimal version (rectangle on PDF.js) by then.
- **Third document type** (referral fax, medication list) — extension. Sunday only.
- **Lab trend chart** — extension. Sunday only.
- **Query rewriting / contextual retrieval** — extension. Sunday only.
- **ColQwen2 / multi-vector** — stretch. Out.

### What I am explicitly NOT downgrading from "core"

Per the architecture-fidelity principle: each of these is in the PRD's
core list and will be in the Thursday submission.

- 50 cases × 5 boolean rubrics × per-category regression gate.
- Cohere rerank (or equivalent) — not a hand-rolled scorer.
- Supervisor handoff logs in audit DB.
- Visual PDF bounding-box overlay.
- `derivedFrom` round-trip from extracted Observation back to DocumentReference.

---

## 12. Open Questions (to resolve before MVP)

1. **Intake form sample.** The PRD requires "an intake form" but doesn't
   provide one. Plan: hand-build a synthetic 1-page intake PDF in the
   same style as a typical primary-care new-patient form. Commit it to
   `clinical-copilot/eval/fixtures/sample_intake.pdf`.
2. **Lab PDF sample.** Same — commit a synthetic Quest- or LabCorp-style
   PDF as `sample_lab.pdf`. Realistic enough to test bbox extraction;
   never derived from a real patient.
3. **Where does `attach_and_extract` get triggered?** Two options:
   (a) physician-driven — physician uploads PDF, then asks the agent;
   (b) automatic — the supervisor notices a recently-uploaded
   `DocumentReference` and offers to extract. MVP: (a). (b) is a Sunday
   refinement.
4. **Do extracted facts show up in Week 1 lab tools?** No. Week 1's
   `get_lab_results` reads OpenEMR's lab module, which the agent never
   writes to. Extracted facts are surfaced through the agent's
   responses with citations to the source document; they do not silently
   appear in the chart. If a clinician decides values from the PDF
   should appear in the lab module, they enter them through OpenEMR's
   existing data-entry workflow with human review.

---

## 13. Stage-by-Stage Mapping to PRD

| PRD Stage                                | This Document   | Code surface                                                       |
| ---------------------------------------- | --------------- | ------------------------------------------------------------------ |
| Stage 1 — Ingest Lab PDF + intake form  | §3, §4          | `app/tools/attach_and_extract.py`, `tests/schemas/`               |
| Stage 2 — Hybrid RAG                     | §6              | `clinical-copilot/rag/`, `app/tools/retrieve_evidence.py`          |
| Stage 3 — Supervisor + 2 workers         | §5              | `app/agents/supervisor.py`, refactor of `app/agents/graph.py`      |
| Stage 4 — Eval gate                      | §8              | `eval/run_eval.py` extension, `eval/thresholds.json`               |
| Stage 5 — Integrate, deploy, defend      | §10, §11        | Drawer UI changes, `RAILWAY_DEPLOY.md` update, this document       |

---

*Last updated: 2026-05-04 (Architecture Defense draft)*
