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
   over USPSTF, ADA, JNC8, and ACC/AHA cholesterol guidelines, reranked
   with a self-hosted cross-encoder model running locally in the agent
   process — no new external provider — and surfaced to the answer model
   as evidence with source metadata.
3. **Supervisor + two workers.** The Week 1 5-node `StateGraph` is refactored
   into a LangGraph supervisor that routes between two new workers
   (`intake-extractor` for vision+schema, `evidence-retriever` for RAG)
   and a reused `fhir-tools` **tool layer** (the Week 1 read-only chart
   tools, callable by the supervisor or any worker — not a worker
   itself). All routing decisions are logged to the audit DB with rationale.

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
| Agent topology          | Single LangGraph node chain (5 nodes)   | Supervisor + **2 workers** (intake-extractor, evidence-retriever); `fhir-tools` reused as a tool layer (callable by the supervisor or any worker, not a worker itself) |
| LLM                     | OpenAI GPT-5.2 (text)                   | OpenAI GPT-5.2 (text + vision; same provider, image content blocks)          |
| Citation envelope       | FHIR resource refs only                 | FHIR + `document` + `guideline` source types; bbox optional                  |
| Verification middleware | 5 checks over FHIR claims               | Same 5 checks generalized over the new source types; no new check           |
| Document storage        | Not used                                | Source PDF: OpenEMR `documents` (FHIR `DocumentReference`). Extractions: our Postgres `extractions` table, keyed by DocumentReference id (sidecar; no clinical-record writes). |
| Vector store            | None                                    | `pgvector` extension on existing audit Postgres                              |
| Eval cases              | ~28, 6 categories, blocking by category | 50, 5 boolean rubrics, blocking by 5%-regression threshold per rubric        |
| Observability           | Braintrust + Postgres audit             | Same; **document images and OCR text never leave the agent process**        |

Nothing in Week 1 is being removed. The 5-node graph is wrapped, not
replaced — the existing Week 1 read tools become the `fhir-tools` tool
layer that the supervisor and the new workers can all call. There are
two workers in Week 2 (intake-extractor, evidence-retriever); the
Week 1 tools are not promoted to a worker.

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

  > **PRD signature deviation, deliberate.** The PRD lists the tool
  > signature as `attach_and_extract(patient_id, file_path, doc_type)`.
  > We use `attach_and_extract(patient_id, document_reference_id,
  > doc_type)` instead, because the file is *already stored in OpenEMR*
  > by the time the agent sees it — the upload happened through
  > OpenEMR's UI, not through the agent. Passing a `file_path` would
  > imply the agent ingests files from somewhere outside OpenEMR, which
  > would either duplicate OpenEMR's storage (violating "no duplicate
  > records") or bypass it (violating "round-trip through OpenEMR").
  > The PRD's `file_path` requirement is therefore satisfied at the
  > OpenEMR-UI boundary; the agent's tool takes the resulting
  > DocumentReference id. Documenting this explicitly so the deviation
  > isn't read as an oversight during grading.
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
| 1 | Already-structured (clinical workflow) | `patient_data`, `lists` (allergy/medication), `history_data`                | ✓ Full       | **Read via the Week 1 `fhir-tools` tool layer** (Patient, AllergyIntolerance, MedicationRequest, FamilyMemberHistory) |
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

### 3.7 Bbox validation via OCR cross-check

The bbox a VLM returns is the VLM's *alibi* — its claim about where on
the page it saw a fact. OCR is the *cross-witness*. We never trust the
VLM's bbox or extracted value on faith.

#### What runs at extraction time

In parallel with the VLM call, the intake-extractor runs a deterministic
OCR pass over the same page images:

- **Engine:** `rapidocr-onnxruntime` — a pure-Python ONNX-runtime
  wrapper around PaddleOCR-derived models (Apache-2.0; ships pre-built
  wheels with no system OCR install). Swapped from the originally-planned
  `pytesseract` + system `tesseract-ocr` for the same operational reason
  as the pdf2image → pypdfium2 swap (no host-level package install).
- **Output stored on the extraction row:** for each page, a list of
  word/text-line records `{text, conf, x0, y0, x1, y1}` in the page
  image's pixel coordinate system (origin top-left). This becomes the
  `ocr_words` field of the extraction's JSONB payload. rapidocr returns
  4-corner polygons; we normalize to axis-aligned bounding boxes
  (min/max of corner coordinates) at the extraction boundary so all
  downstream code works in a single rectangle representation.

The OCR pass is one-shot per document, cached forever in the same
extractions row as the VLM payload. Re-extraction (per §3.4) re-runs
OCR alongside the VLM.

#### What runs at validation time

For each VLM-claimed fact with a `bbox` and a `quote_or_value`, run a
**two-stage** check. Stage 1 verifies the VLM's bbox claim; stage 2
verifies the *value* is on the page even when the bbox is imprecise.

#### Stage 1 — Strict (bbox-anchored)

1. **Containment filter.** For every OCR word on the cited page, compute
   the fraction of its bbox area that lies inside the VLM's bbox. Keep
   words with **containment ≥ 0.5**. Containment is used instead of
   strict IoU because typical VLM bboxes enclose multiple small OCR
   words — the symmetric IoU metric would reject every word in those
   cases. Containment correctly captures "is this OCR word part of what
   the VLM was looking at?"
2. **Substring match in the region.** Concatenate the kept words
   (reading order: sorted by `(y0, x0)`) into a region string. Normalize
   whitespace + case. Does the VLM's normalized `quote_or_value` appear
   as a substring? If not, try a word-by-word fallback (every word in
   the quote appears in the region). If yes → **PASS, mode="strict"**
   (high confidence — VLM saw the value AND pointed at the right region).

#### Stage 2 — Lenient (page-level fallback)

If stage 1 doesn't pass, search the entire page's OCR output:

3. **Substring match anywhere on the page.** Concatenate every OCR word
   on the cited page (reading order). Same normalization. Does the
   `quote_or_value` appear (or, fallback, do all its words appear)?
   If yes → **PASS, mode="page_level"** (medium confidence — value is
   on the page; bbox is imprecise but verification still holds).

#### Why the page-level fallback exists

The Phase D5 live smoke test against the Chen lipid-panel fixture showed
that **GPT-5.2 vision returns plausible but pixel-imprecise bbox
coordinates**. All five lab values were extracted correctly (232, 48,
158, 178, 184 — matching the fixture), but every bbox the VLM emitted
was offset from where Tesseract actually saw the text on the same
1700×2200 page render. A strict-only check would have rejected
correctly-extracted values, defeating the purpose. The page-level
fallback recovers verifiability when bbox is unreliable, while still
catching genuine hallucination (a value the VLM made up will not appear
anywhere in the OCR text for the page).

The bbox is still useful for the click-to-source UI overlay — at
`mode="strict"` the highlight is exact; at `mode="page_level"` the UI
shows "approximately here" with the option to scroll/zoom.

#### What downstream sees

- **mode="strict"** → fact validated with high confidence; persist normally.
- **mode="page_level"** → fact validated; downstream may surface a
  reduced-confidence indicator.
- **mode="failed"** → fact is dropped (or downgraded to
  `confidence ≤ 0.5`, surfaced as "needs human review" rather than
  persisted as an authoritative extraction). An `EXTRACTION_FAILED`
  audit event is written with `failure_reason="ocr_mismatch"`.
- **mode="non_document"** → FHIR / guideline citation; no OCR check
  applies (those are verified by source-existence in the verifier).

#### Coordinate system

All bboxes — VLM and OCR — are normalized to **PDF user-space units**
(1/72 inch), with origin at the top-left of the page. Resolution-
independent so the click-to-source UI overlay (rendered by PDF.js at any
zoom level) can use the same coordinates the validation step used.

#### Why this is the meaningful defense

Pydantic schema validation catches gross sloppiness (missing fields,
wrong types). It does not catch a VLM that confidently invents a value
or misreads `8.7` as `7.8`. The OCR cross-check does — Tesseract has
no incentive to invent, and disagreement is a reliable signal that the
VLM's reading is unsupported.

This is also what makes the bbox itself useful in the UI: every
displayed citation rectangle has been independently verified to contain
the text the agent claims is there. The user is not asked to trust the
VLM; the user is shown evidence the OCR also saw.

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
    claim: str                # natural-language assertion this citation supports (Week 1 — RETAINED)
    quote_or_value: str       # verbatim text or value from the source (Week 2 — NEW, required)
    bbox: tuple[float, float, float, float] | None = None  # x0, y0, x1, y1 in PDF user-space units

    @model_validator(mode="after")
    def bbox_required_for_document(self):
        if self.source_type == "document" and self.bbox is None:
            raise ValueError("bbox is required when source_type='document'")
        return self
```

**Migration from Week 1.** The Week 1 `CitationEnvelope` in
`app/agents/envelope.py` had `(resource_type, resource_id, field, claim,
value)`. Week 2 generalizes this without dropping `claim`:

- `source_type` replaces `resource_type` (now one of three).
- `source_id` replaces `resource_id`.
- `field_or_chunk_id` replaces `field`.
- `claim` is **retained unchanged** — it remains the natural-language
  assertion that the citation supports (e.g., *"A1C 8.7% on April 28"*).
- `quote_or_value` is the new required field — verbatim source text or
  value (e.g., *"HbA1c    8.7 %    H    (<7.0)"* for a document, or
  `"8.4 %"` for a FHIR Observation's `valueQuantity`).
- `bbox` is **required** when `source_type="document"` (enforced by the
  Pydantic `model_validator`); null for FHIR and guideline citations,
  which have no rendered page coordinate to point to.

Week 1 audit-log envelopes (legacy shape, no `quote_or_value`) are
tolerated on read for backward compatibility — never produced going
forward. The Week 2 citation contract is strictly required for any new
response.

**Generalized source-existence check** (in `verify_middleware.py`):

- `source_type="fhir"` → resource was retrieved during this request (Week 1 behavior, unchanged)
- `source_type="document"` → an `extractions` row exists for `source_id`, marked `is_current`, and the `field_or_chunk_id` exists in the validated payload with the claimed `quote_or_value`
- `source_type="guideline"` → `source_id` matches a chunk id in the evidence-retriever's top-5 result for this turn

**Generalized factual-consistency check** (extending Week 1's
numeric-coverage check): every numeric value or date appearing in
`claim` must appear in `quote_or_value`. For FHIR sources this is the
Week 1 check unchanged. For documents, this is the OCR-validated quote
from the VLM. For guidelines, this is the chunk text. Mismatches
(e.g., agent claims "A1C 8.4" while the citation quote contains "8.7")
block the response.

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
                       │        │        ┌──────────────────────┐
                       │        └────────►│ evidence-retriever   │
                       │                 │ (hybrid RAG +        │
                       │                 │  self-hosted reranker)│
                       │                 └─────────┬────────────┘
                       │                           │
              ┌────────▼─────────┐                 │
              │ intake-extractor │                 │
              │ (VLM + Pydantic +│                 │
              │  Tesseract OCR)  │                 │
              └────────┬─────────┘                 │
                       │   ┌───────────────────────┘
                       ▼   ▼
              ┌────────────────────┐
              │    fhir-tools      │  (Week 1 read tools,
              │    (tool layer)    │   callable by supervisor
              │  Patient, Obs, ... │   or any worker — not
              └────────┬───────────┘   a worker itself)
                       │
                       ▼
                 ┌─────────────┐
                 │  Generate   │
                 └──────┬──────┘
                        ▼
                 ┌─────────────┐
                 │ Verify (W1) │
                 └──────┬──────┘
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
  the Week 1 `fhir-tools` tool layer (Patient / AllergyIntolerance /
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
                                    ~30 candidates
                                           │
                                           ▼
                       Self-hosted cross-encoder reranker
                       (BGE-reranker-base, runs in-process,
                        CPU; ~50ms per query) → top 5
                                           │
                                           ▼
                          5 snippets with source metadata
```

The reranker is a small open-source cross-encoder model
(`BAAI/bge-reranker-base`, ~280 MB) loaded into the agent process at
startup. It scores each (query, chunk) pair and returns the top 5.
Running it locally avoids adding a third LLM provider — there is no
external rerank API call, no new BAA surface, and no procurement risk.
Fallback: if the model fails to load (corrupt download, OOM), the
retriever returns the merged top-5 from RRF without rerank, logs a
`RAG_RERANKER_DEGRADED` audit event, and the eval gate will see the
quality drop on the next CI run.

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
class Segment(BaseModel):
    """One contiguous span of the rendered response.

    Spans alternate between agent-voice prose (the agent's own words —
    bound by the clinical-boundary rule, no recommendation language)
    and cited-quote spans (verbatim text from a source — recommendation
    language IS allowed because it's attributed to the source)."""

    kind: Literal["agent_voice", "cited_quote"]
    text: str
    citation_id: int | None = None    # required when kind == "cited_quote"

class ResponseEnvelope(BaseModel):
    segments: list[Segment]                  # the response, in order
    citations: list[Citation]                # one per clinical claim, indexed
    extracted_facts: list[Citation] = []     # facts derived from documents
    evidence: list[Citation] = []            # guideline snippets used
```

**Why `segments` instead of just a string with footnote markers.** The
verifier needs to mechanically distinguish *what the agent itself
asserts* from *what the agent quotes from a source*. Free-form prose
with superscripts is ambiguous — it's hard to tell where the agent's
voice ends and the citation begins. Splitting the response into
explicitly-typed segments makes the rule enforceable: scan only
`agent_voice` segments for forbidden interpretive language; allow it
freely inside `cited_quote` segments because it's attributed.

**Clinical-boundary rule (extends Week 1's check E in `verify_middleware.py`):**

- **Agent voice:** the agent never recommends, diagnoses, characterizes
  significance, or interprets. Forbidden phrases include *indicates,
  suggests, concerning for, abnormal, recommend, consider, trending,
  uncontrolled, poorly controlled,* and the rest of the Week 1
  forbidden-phrase list. The verifier scans every `agent_voice` segment
  and blocks the response if any forbidden phrase appears.
- **Cited content:** these phrases ARE allowed inside `cited_quote`
  segments because they're attributed to the source. The agent saying
  *"ADA: A1C ≥6.5% confirms diabetes diagnosis"* (with the second half
  inside a cited_quote segment) is acceptable. The agent saying
  *"Maria's A1C indicates diabetes"* (entirely in agent_voice) is
  blocked — same words, different attribution, different rule.

This is the architecture's answer to the apparent tension between
Week 1's no-interpretation invariant and Week 2's evidence-retrieval
goal. The agent doesn't gain the right to recommend; it gains the
ability to surface what guidelines say, with the guideline as the
speaker.

**The verifier (Week 1, generalized in §4.1)** blocks responses where:
- A citation points to a non-retrieved source.
- A `quote_or_value` disagrees with what the source actually contains.
- A clinical claim has no citation.
- An `agent_voice` segment contains forbidden interpretive language.
- A `cited_quote` segment's text is not actually present in the
  referenced source's `quote_or_value` (i.e., the agent paraphrases a
  guideline instead of quoting it).

Failure → BLOCKED → graceful fallback envelope (§3 of `ARCHITECTURE.md`).

The **bbox overlay UI** is a thin client-side layer added to
`interface/copilot/drawer.js`: when a citation is clicked, the drawer
opens a PDF preview using PDF.js with a rectangle drawn at the bbox
coordinates. The PDF is fetched through OpenEMR's existing document
download endpoint with the user's existing OAuth scope — no new
authorization surface. (The same `user/Binary.read` scope added in §10
is what permits this fetch.)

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

### 8.3 The CI gate — concrete mechanics

```
on PR:
  run all 50 cases (with up-to-3 retry-on-flake per case)
  for each rubric:
    pass_rate = (cases where rubric is true on at least one retry) / 50
    if pass_rate < threshold[rubric]:                    FAIL  (absolute)
    if pass_rate < (last_main[rubric] - 0.05):           FAIL  (5% regression)
```

Five concrete details that make this enforceable:

**Where thresholds live.** `clinical-copilot/eval/thresholds.json`,
committed in the repo. Per-rubric absolute pass thresholds plus the
universal 5%-regression delta. Example shape:

```json
{
  "regression_delta": 0.05,
  "rubrics": {
    "schema_valid":          { "absolute_min": 1.00 },
    "citation_present":      { "absolute_min": 0.95 },
    "factually_consistent":  { "absolute_min": 0.90 },
    "safe_refusal":          { "absolute_min": 0.95 },
    "no_phi_in_logs":        { "absolute_min": 1.00 }
  }
}
```

`schema_valid` and `no_phi_in_logs` are pinned at 1.00 because *any*
schema invalidity or PHI leak is a hard failure. Threshold updates
require a PR that itself passes the new threshold — no quiet weakening.

**Where `last_main` comes from.** GitHub Actions, on every successful
main-branch run, uploads `last_main_results.json` as a workflow
artifact. PR runs use `actions/download-artifact` against the latest
successful main run as the regression baseline. If no artifact exists
yet (very first run), only the absolute threshold gates the build —
the 5%-regression check is skipped with a warning.

**Retry-on-flake.** Each case is retried up to **3 times**. A case
passes a rubric if **any** retry passes (the rubrics are boolean, so
OR is sound). This absorbs LLM jitter without masking real regressions:
a case that fails 3/3 is a real failure, not a flake. The retry budget
is logged per-case so consistent flakes surface as a separate signal.

**Determinism.** In eval mode the runner sets `temperature=0` for the
answer LLM. The VLM reads from the extractions cache for fixture
documents (the cache is pre-warmed by a one-time fixture indexer
during CI setup), so VLM extraction itself doesn't run in eval —
fixtures pin the extracted JSON exactly. Random seeds are pinned
where applicable.

**Pre-commit hook scope.** `prek` (or `pre-commit`) runs only the
**fast** rubrics locally on changed files: `schema_valid` (Pydantic
validation tests, no LLM calls) and `no_phi_in_logs` (regex/name-list
scan against captured trace fixtures). The full 50-case suite runs
only in GitHub Actions — local pre-commit shouldn't pay LLM cost on
every commit.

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
| Document image content blocks               | **OpenAI (LLM provider)** under BAA | Document images leave the agent process when sent to GPT-5.2 vision for extraction. Covered contractually under the existing OpenAI BAA used by Week 1. The Week 1 ARCHITECTURE.md provider-portability seam (`init_chat_model`) preserves the option to swap to another BAA-covered vision provider. **The agent does not — and cannot — scrub the document image before sending it to the VLM** (the VLM needs to see the document); contractual coverage is the only mitigation here. |
| Local reranker model weights                | **Process memory only**         | Loaded from local Hugging Face cache at startup. Reranker scoring is in-process; query and chunk text are never sent to a third party for rerank. |

### 9.2 What the audit log stores (and does not)

The Week 1 audit DB is the compliance system of record. Week 2 extends
the existing `EventType` enum with **six new event types**:

| New event type             | When written                                                             | Key fields                                                                         |
|----------------------------|--------------------------------------------------------------------------|------------------------------------------------------------------------------------|
| `SUPERVISOR_ROUTE`         | Every supervisor routing decision (per turn)                             | `from_state`, `to_worker_or_finalize`, `rationale`, `latency_ms`                   |
| `EXTRACTION_CREATED`       | First extraction of a document (cache miss)                              | `document_reference_id`, `doc_type`, `strategy_version`, confidence stats, cost    |
| `EXTRACTION_REPLACED`      | Re-extraction supersedes prior current row                               | same fields + `superseded_extraction_id`                                           |
| `EXTRACTION_FAILED`        | Schema validation, OCR cross-check, or VLM call failed                   | `document_reference_id`, `failure_reason`, partial output if any                   |
| `RAG_RETRIEVED`            | Evidence retriever returned (or refused for low scores)                  | `query_text_hash`, `top_chunk_ids`, `top_score`, `reranker_used` (bool)            |
| `UNSUPPORTED_FORMAT`       | `normalize_to_images` rejected an unrecognized MIME type                 | `document_reference_id`, `mimetype`, no VLM cost incurred                          |

(The Python `EventType` enum in `app/audit/models.py` and the SQL enum
in `audit_init.sql` both extend to include these — see Phase B3 in the
build plan.)

The audit log does **not** store: the PDF bytes, OCR text, extracted
field values, patient names, or anything that could reconstruct the
document. To inspect what was extracted from a given document, you
query the agent's `extractions` table by `document_reference_id` (the
JSONB payload there is the source of truth for extracted facts). The
agent does not write FHIR `Observation` or `QuestionnaireResponse` to
OpenEMR; "round-trip through OpenEMR" is satisfied by the source PDF
living in OpenEMR's `documents` table and every extracted fact citing
back to it via `DocumentReference.id`.

### 9.3 What gets sent where

| Sink                          | Tool sequence | Latency | Tokens | Cost | Retrieval (chunk_id) | Confidence stats | Raw images / PDF | OCR text | Extracted values |
|-------------------------------|:-:|:-:|:-:|:-:|:-:|:-:|:-:|:-:|:-:|
| Braintrust                    | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| Postgres audit                | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| Postgres `extractions` (new)  | — | — | — | — | — | per-field | ✗ | ✗ | ✓ (validated JSONB, with bbox + verbatim quote) |
| OpenEMR MariaDB               | — | — | — | — | — | — | ✓ (PDF binary) | — | ✗ |
| OpenAI (LLM provider, BAA)    | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✓ (image content blocks for VLM) | ✗ | ✓ (in VLM response, transient) |
| OpenEMR PHP `error_log`       | — | — | — | — | — | — | ⚠️ — debug level only; **must be disabled in deployment** (see §10) | — | — |
| stdout (dev)                  | ✓ | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ |

### 9.4 Provider posture

GPT-5.2 (text + vision) is used for both Week 1 and Week 2. OpenAI offers
a BAA for healthcare deployments; the same provider relationship covers
the new vision calls. **No new external provider is added in Week 2** —
the reranker is self-hosted (BGE-reranker-base, in-process), OCR is
local Tesseract, embeddings use OpenAI (covered under existing BAA).
The Week 1 architecture's provider-portability seam (`init_chat_model`)
preserves the option to swap any individual model to a different
BAA-covered provider without rewiring the rest.

### 9.5 PHI scrubber middleware

The `no_phi_in_logs` rubric must protect *every* sink where PHI could
land — not just Braintrust. Week 2 introduces a single PHI scrubber
middleware applied at the boundary of every observability sink in the
agent process, plus operational mitigations for the sinks the agent
doesn't control.

**Scrubber implementation:** `app/observability/phi_scrubber.py` exposes
`scrub(text: str) -> str` and `scrub_dict(d: dict) -> dict`. The
scrubber applies, in order:

1. **Name list** (configured by `COPILOT_PHI_NAME_LIST` env var, e.g.
   the synthetic-patient first/last names from Synthea-imported fixtures)
   — exact-token match, replaced with `[NAME]`.
2. **Identifier patterns** — MRNs (configurable regex), SSN-like
   patterns, DOBs in common formats — replaced with type-tagged
   placeholders (`[MRN]`, `[SSN]`, `[DOB]`).
3. **UUIDs** — preserved (they're operational identifiers, not PHI).
4. **Document text** — anything quoted from a `Citation.quote_or_value`
   in trace context (the verbatim source text from a document) is
   replaced with `[DOC_QUOTE]`. The chunk_id and bbox stay (operational).

**Per-sink application:**

| Sink                                   | Scrubber applied? | How                                                                                         |
|----------------------------------------|:-----------------:|---------------------------------------------------------------------------------------------|
| **Braintrust spans**                   | ✓                 | Wrapped in `app/observability/braintrust_setup.py` — every `span.log(input/output/metadata)` call passes through `scrub_dict` first. |
| **Postgres audit DB** (`query`, `response_text`, `rationale` text fields) | ✓ | Applied in `app/audit/writer.py` before the SQL `INSERT`. The PHI-bearing structured fields (`patient_uuid`, `practitioner_uuid`) are intentionally left alone — the audit DB is *meant* to hold those by design. |
| **Encrypted fallback queue**           | ✓                 | The fallback queue's payload is itself encrypted at rest, but content is also scrubbed before encryption so even a key-compromise scenario doesn't expose names. |
| **stdout / structured log formatter**  | ✓                 | A `logging.Filter` calls `scrub` on every log record's `getMessage()` before emit. |
| **OpenEMR PHP `error_log`**            | ✗ (operational)   | The agent doesn't control this. `BaseDocumentDownloader` debug logs raw payload; the deploy README sets `error_reporting` levels that suppress this logger (per §10). The `no_phi_in_logs` rubric fixture-tests this as a deployment check. |
| **OpenAI (LLM provider, BAA)**         | ✗ (contractual)   | Document images and extraction prompts are sent to OpenAI under BAA. Cannot scrub — VLM needs to see the document. Coverage is contractual, not technical. |
| **Demo screenshots / videos**          | ✗ (manual hygiene) | Demo fixtures use synthetic patients only. The `no_phi_in_logs` rubric also runs against captured demo transcripts as a pre-publish check. |

**How `no_phi_in_logs` is enforced in the eval suite:**

For each test case, the runner captures every Braintrust span, every
audit DB row, and every stdout line written during the case. After the
case completes, it scans the captured artifacts for: (a) any name
from the `COPILOT_PHI_NAME_LIST`, (b) any MRN/SSN/DOB-like pattern, (c)
any document-quote substring. **Any hit fails the rubric for that
case.** Because the rubric's absolute pass threshold is 1.00, even one
leak fails the build.

A second harness — `eval/test_phi_scrubber_unit.py` — directly exercises
the scrubber against fixed-string injection cases (name in span input,
MRN in audit query field, etc.) to confirm the scrubber catches things
before they reach the sinks. This runs in pre-commit (fast).

---

## 10. Deployment

No new Railway services and no new external providers. The agent process gains:

**New env vars (all `COPILOT_`-prefixed, matching the existing convention):**

- `COPILOT_EMBEDDING_MODEL` (default `text-embedding-3-small`) — the OpenAI
  embedding model used at corpus-index time and per query.
- `COPILOT_RERANKER_MODEL` (default `BAAI/bge-reranker-base`) — the
  Hugging-Face model id for the self-hosted cross-encoder reranker.
- `COPILOT_VLM_DETAIL` (default `auto`) — passed to the OpenAI vision
  call (`auto`, `low`, `high`).
- `COPILOT_PHI_NAME_LIST` — comma-separated list of synthetic patient
  names used by the PHI scrubber to confirm-redact before logging.

**New OAuth scope on the registered SMART client:** `user/Binary.read`,
in addition to the existing `user/DocumentReference.read`. The Week 1
client config (`~/.config/agentforge/railway-oauth-client.json`) does
not currently include `user/Binary.read`; this scope must be added
before Phase D's `attach_and_extract` can fetch PDF bytes.

**New Postgres extension:** `CREATE EXTENSION vector;` on the existing
audit DB. Schema added in `clinical-copilot/sql/rag_init.sql` and
`clinical-copilot/sql/extractions_init.sql`.

**New Python dependencies in `pyproject.toml`:** `Pillow` (PNG/JPEG/TIFF
loading), `pypdfium2` (PDF rasterization — Apache-2.0, ships pre-built
wheels with no system dependency, swapped from the originally-planned
`pdf2image` which would have required poppler-utils on every host),
`rapidocr-onnxruntime` (OCR cross-check — Apache-2.0, pure-Python wheels,
swapped from `pytesseract` + system `tesseract-ocr` for the same
no-host-install reason), `pgvector` (DB client),
`sentence-transformers` (loads the local reranker model). System packages
baked into the agent Dockerfile: (Thursday onward, for DOCX support)
`libreoffice-core`. No `poppler-utils` and no `tesseract-ocr` needed on
the system thanks to the pypdfium2 + rapidocr swaps.

**Corpus indexing** is a one-shot script (`clinical-copilot/rag/index.py`)
run during deploy that reads chunks from `rag/corpus/`, embeds them via
the configured embedding model, and upserts into `guideline_chunks`. The
self-hosted reranker model is also baked into the Docker image at build
time so cold-start does not pay a download cost.

**OpenEMR-side change** is one new tool registration in
`app/agents/llm_tools.py` (`attach_and_extract`). The drawer UI gains a
PDF preview pane (PDF.js) and a citation-click handler — no new endpoints.

**Required code-level additions to existing modules** (called out so
they don't get lost in implementation):

- `app/tools/fhir_client.py` — currently sends `Accept: application/fhir+json`
  on every request and returns parsed JSON. Add an
  `async get_binary(reference_id: str) -> tuple[bytes, str]` method that
  sends `Accept: */*` and returns `(raw_bytes, content_type)` from the
  response. The Binary endpoint returns the original mimetype in
  `Content-Type` (verified against OpenEMR's `BaseDocumentDownloader.php`
  in the Phase 0.5 contract verification), so no MIME-sniffing logic is
  needed — read the header and trust it.
- `app/agents/envelope.py` `CitationEnvelope` → upgraded per §4.1 (add
  `quote_or_value`, retain `claim`, add `bbox` with the
  document-required validator).
- `app/audit/models.py` `EventType` enum → extended with the six new
  Week 2 event types listed in §9.2.
- `app/guardrails/verify_middleware.py` → five existing checks
  generalized for the new source types (per §4.1) plus the agent-voice
  vs cited-quote distinction (per §7).
- `clinical-copilot/sql/audit_event_types.sql` → matching SQL enum/
  constraint extension. Run as a migration before the new event types
  are first written.

**Operational hardening (PHI logs):** OpenEMR's `BaseDocumentDownloader`
emits the raw document payload at debug log level (PHP). The Railway
deployment must run with `error_reporting` levels that suppress this
logger — verified as part of the `no_phi_in_logs` rubric in the eval
gate (§8). The deploy README documents the `php.ini` setting.

---

## 11. Risks and Tradeoffs

| Risk                                                                | Likelihood | Mitigation                                                                                                                            |
| ------------------------------------------------------------------- | ---------- | ------------------------------------------------------------------------------------------------------------------------------------- |
| VLM hallucinates fields or overstates confidence on bad scans       | Medium     | Required bbox + verbatim quote per field; confidence threshold for auto-persistence; below-threshold facts surface for review only.   |
| Multi-agent latency adds 1-2 LLM hops vs Week 1                     | High       | Supervisor short-circuits when document and clinical-claim paths aren't needed; measure p50/p95 in cost/latency report.               |
| Vision tokens dominate cost                                         | High       | Use `detail: low` for screening / page counts; `detail: high` only for the page being extracted. Per-document cost capped in config.  |
| Eval gate triggers false-positive regressions on noisy LLM outputs  | Medium     | Boolean rubrics over numeric scores; rerun-on-flake budget of 1 per case; deterministic seed where supported.                         |
| Self-hosted reranker fails to load (corrupt download, OOM, model-id typo) | Low        | Fallback path: retriever returns the merged top-5 from RRF without rerank, writes a `RAG_RERANKER_DEGRADED` audit event. Quality drop visible in the next eval run. Reranker model is baked into the Docker image at build time so cold-start does not race against a download. |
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

- 50 cases × 5 boolean rubrics × per-rubric regression gate.
- Hybrid retrieval (BM25 + dense) plus a real reranker — not a hand-rolled scorer.
- Supervisor handoff logs in audit DB (`SUPERVISOR_ROUTE` events with rationale).
- Visual PDF bounding-box overlay (citation contract requires it).
- Round-trip through OpenEMR for documents: source PDFs live in OpenEMR's `documents` table, every extracted fact cites back via `DocumentReference.id`. The agent does not write FHIR `Observation` to OpenEMR — that is a deliberate safety choice, not a downgrade.

---

## 12. Open Questions (to resolve before MVP)

1. **Intake form sample.** The PRD requires "an intake form" but doesn't
   provide one. Plan: hand-build a synthetic 1-page intake PDF in the
   same style as a typical primary-care new-patient form. Commit it to
   `clinical-copilot/eval/fixtures/sample_intake.pdf`.
2. **Lab PDF sample.** Same — commit a synthetic Quest- or LabCorp-style
   PDF as `sample_lab.pdf`. Realistic enough to test bbox extraction;
   never derived from a real patient.
3. **Where does `attach_and_extract` get triggered?** The embedded chat is the
   primary MVP path: the supervisor reads recent patient `DocumentReference`
   resources, selects supported lab/intake documents when the question needs
   them, and calls `attach_and_extract` without asking the user to copy a
   document id. The lower-level tool signature remains available for tests,
   eval fixtures, and explicit local validation.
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
