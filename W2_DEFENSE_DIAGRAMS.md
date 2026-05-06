# W2 Architecture Defense — Diagrams

Two diagrams for the architecture defense:

1. **One-turn flow** — what happens when a physician asks a question (the story version).
2. **System components** — where the pieces live and what talks to what (the structural version).

Both are provided in **Mermaid** (renders in Notion, GitHub, Mermaid Live, most slide tools) and **ASCII** (drops into anything).

To render Mermaid: copy the code block into <https://mermaid.live> for a PNG/SVG export.

---

## Diagram 1 — One-turn flow

> A single physician question, end-to-end. Donna asks *"what should I pay attention to with Maria today?"* — every box is something the system actually does in response.

### Mermaid

```mermaid
sequenceDiagram
    actor Donna
    participant Drawer
    participant Agent
    participant Sup as Supervisor
    participant FT as fhir-tools<br/>(Week 1)
    participant IE as intake-extractor<br/>(new)
    participant ER as evidence-retriever<br/>(new)
    participant Gen as Generate
    participant Ver as Verify
    participant Audit as Audit DB

    Donna->>Drawer: "What should I pay attention to?"
    Drawer->>Agent: HTTPS POST /chat
    Agent->>Agent: Auth + ACL (Week 1)
    Agent->>Sup: route()

    Sup->>FT: read chart
    FT-->>Sup: chart data + 2 unread docs
    Sup->>Audit: SUPERVISOR_ROUTE (chart-first)

    Sup->>IE: extract documents
    Note over IE: cache miss →<br/>fetch FHIR Binary →<br/>normalize to images →<br/>GPT-5.2 vision →<br/>OCR cross-check →<br/>persist
    IE->>Audit: EXTRACTION_CREATED ×2
    IE-->>Sup: validated lab + intake facts

    Sup->>ER: retrieve guideline evidence
    Note over ER: hybrid search<br/>(BM25 + pgvector) →<br/>local reranker →<br/>top 5 chunks
    ER->>Audit: RAG_RETRIEVED
    ER-->>Sup: 5 guideline chunks

    Sup->>Gen: build answer
    Gen->>Ver: response + citations
    Note over Ver: 5 checks:<br/>source existence,<br/>cross-patient,<br/>numeric coverage,<br/>clinical boundary,<br/>completeness
    Ver->>Audit: VERIFIED
    Ver-->>Drawer: response envelope
    Drawer-->>Donna: rendered with click-to-source

    Donna->>Drawer: clicks A1C citation
    Drawer-->>Donna: PDF preview + yellow bbox overlay
```

### ASCII

```
Donna ──► Drawer ──► Agent
                       │
                       ▼
                    Auth + ACL  (Week 1)
                       │
                       ▼
                  ┌─────────┐
                  │ Super-  │ ◄────── logs rationale to audit DB
                  │ visor   │         on every routing decision
                  └────┬────┘
                       │
        ┌──────────────┼─────────────────┐
        ▼              ▼                 ▼
    fhir-tools   intake-extractor   evidence-retriever
    (Week 1)     (new W2 worker)    (new W2 worker)
    7 read tools     │                   │
        │            │                   │
        │       cache check          BM25 search
        │            │                   │
        │       fetch FHIR Binary    pgvector search
        │            │                   │
        │       normalize→images     merge (RRF)
        │            │                   │
        │       GPT-5.2 vision       local reranker
        │            │                   │
        │       Tesseract OCR        top 5 chunks
        │       cross-check              │
        │            │                   │
        │       persist                  │
        │            │                   │
        └──────┬─────┴───────────────────┘
               ▼
          ┌─────────┐
          │ Super-  │ ◄── decision: sufficient info → finalize
          │ visor   │
          └────┬────┘
               ▼
            Generate  (LLM with strict response envelope)
               │
               ▼
            Verify  (5 mechanical checks)
               │
        ┌──────┴──────┐
       pass         fail
        │              │
        │              ▼
        │         Fallback envelope
        │              │
        ▼              ▼
            Drawer (with click-to-source)
                       │
        ┌──────────────┼──────────────┐
        ▼              ▼              ▼
    PDF preview    FHIR resource   Guideline chunk
    + bbox          view             view
```

---

## Diagram 2 — System components

> Where things actually live. What's reused from Week 1, what's new in Week 2, what's external.

### Mermaid

```mermaid
flowchart LR
    subgraph Browser
        UI[OpenEMR UI<br/>+ Co-Pilot Drawer]
    end

    subgraph Railway[Railway deployment]
        OE[OpenEMR<br/>PHP + Apache]
        OEDB[(MariaDB<br/>chart + documents)]
        AG[Agent service<br/>FastAPI + LangGraph]
        PG[(Postgres<br/>audit + extractions<br/>+ pgvector guidelines)]

        OE --- OEDB
    end

    subgraph External[External services]
        OAI[OpenAI GPT-5.2<br/>text + vision]
        BT[Braintrust<br/>PHI-scrubbed traces]
    end

    UI <-->|HTTPS| OE
    UI <-->|HTTPS| AG
    AG <-->|FHIR R4 + OAuth| OE
    AG <--> PG
    AG -->|under BAA| OAI
    AG -->|metadata only<br/>no PHI| BT

    classDef week1 fill:#e8f4f8,stroke:#0288d1
    classDef week2 fill:#fff4e6,stroke:#f57c00
    classDef external fill:#f3e5f5,stroke:#7b1fa2
    class OE,OEDB,UI week1
    class AG,PG week2
    class OAI,BT external
```

### ASCII

```
┌──────────────────────────────────────────────────────────────┐
│                          Browser                             │
│  ┌────────────────────────────────────────────────────────┐  │
│  │  OpenEMR UI  +  Co-Pilot Drawer                        │  │
│  └────────────────────────┬───────────────────────────────┘  │
└───────────────────────────┼──────────────────────────────────┘
                            │ HTTPS
       ┌────────────────────┼─────────────────────┐
       │                    │                     │
       ▼                    ▼                     │
┌─────────────┐    ┌────────────────┐             │
│  OpenEMR    │    │  Agent service │             │
│  (PHP)      │    │  FastAPI +     │◄────────────┘
│             │◄──►│  LangGraph     │
│             │FHIR│                │
└──────┬──────┘    │  • Supervisor  │
       │           │  • 2 workers:  │
       ▼           │    intake-     │
┌─────────────┐    │    extractor   │
│  MariaDB    │    │    evidence-   │
│  (Week 1)   │    │    retriever   │
│  chart +    │    │  • fhir-tools  │
│  documents  │    │    (W1, reused)│
└─────────────┘    │  • Verifier    │
                   └───┬────┬───┬───┘
                       │    │   │
       ┌───────────────┘    │   └─────────┐
       ▼                    ▼             ▼
┌─────────────┐     ┌──────────────┐ ┌──────────────┐
│ Postgres    │     │  OpenAI      │ │ Braintrust   │
│ (W2)        │     │  GPT-5.2     │ │ traces       │
│             │     │  text+vision │ │ (PHI-scrubbed│
│ • audit DB  │     │  (under BAA) │ │  by middleware)
│ • extractions│    └──────────────┘ └──────────────┘
│   table     │
│ • pgvector  │
│   guidelines│
└─────────────┘

  Legend:
  ┌────┐ Week 1 (reused unchanged)
  ┌────┐ Week 2 additions
  ┌────┐ External services
```

---

## Talking points to pair with the diagrams

When walking through Diagram 1 in the defense, the order to hit:

1. **Supervisor as router, not generator.** Every routing decision is logged with rationale to the audit DB. The agent's choices are inspectable.
2. **Workers have one job each.** intake-extractor turns a document into structured facts. evidence-retriever finds relevant guideline text. Both feed the Supervisor; the Supervisor decides what to call.
3. **Two hallucination defenses on extraction:** (a) strict Pydantic schema, (b) Tesseract OCR cross-check on the bbox the VLM claims. The bbox is the VLM's alibi; OCR is the cross-witness.
4. **Cache makes follow-ups cheap.** First turn pays the VLM cost; turns 2..N read from the extractions table.
5. **Verifier is the safety boundary.** 5 mechanical checks. Pass → ship. Fail → graceful fallback. Donna never sees an unverified response.
6. **Three citation source types → three click-to-source views** (document w/ bbox, FHIR resource, guideline chunk). Every claim is one click from its source.

When walking through Diagram 2:

1. **No new infrastructure.** Same Railway project as Week 1. We added pgvector to the existing Postgres; that's it.
2. **OpenEMR data stays in OpenEMR.** Original PDFs, FHIR resources, chart data — all in OpenEMR's MariaDB. The agent reads via FHIR; never writes to clinical data.
3. **Our Postgres holds operational data only.** Audit log, extraction cache, guideline corpus. No new patient clinical records.
4. **One LLM provider** (OpenAI, under BAA) for text and vision. Reranker is self-hosted (no Cohere) so "no new external providers" actually holds.
5. **Braintrust is debugging, not compliance.** PHI is scrubbed before write. The audit DB is the compliance system of record.
