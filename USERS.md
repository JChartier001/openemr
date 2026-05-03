# USERS.md — Target User Profiles and Use Cases

**Clinical Co-Pilot** is a read-only conversational agent alongside OpenEMR. It does not replace clinical judgment. Seven read-only use cases match the implemented Clinical Co-Pilot scope:

1. **Pre-visit summary** — conditions, active medications, labs, allergies, and last visit context in one scannable view.
2. **In-visit data lookup** — conversational follow-ups during the appointment (for example, an A1C trend).
3. **Medication and allergy verification** — allergies, active medications, and recent renal labs before prescribing.
4. **Encounter brief** — current encounter context from the encounter screen without leaving documentation.
5. **Draft A/P support** — source-grounded assessment/plan draft from returned encounter data, never written automatically.
6. **Close check** — read-only source-presence check before closing an encounter.
7. **Chart logistics lookup** — pending orders/results, immunizations, recent documents, and source sections already retrieved for the active chart.

The agent presents chart facts; it does not diagnose, interpret clinical significance, recommend treatment, or write to the EHR.

---

## Target User: Primary Care Physician

**Role:** Primary care physician (PCP) in a general internal medicine or family medicine practice.

**Setting:** Outpatient clinic — either independent or part of a larger health system. The PCP sees approximately 20 patients per day in scheduled 15-20 minute appointments. The patient population includes a mix of chronic disease management (diabetes, hypertension, hyperlipidemia), acute sick visits, preventive care, and medication refill reviews.

**Experience level:** Board-certified internist or family medicine physician, 3–20 years of practice. Uses the EHR for documentation, orders, and prescriptions but finds chart review between patients to be the biggest time sink of the day. Not looking for a tool that replaces clinical judgment — looking for one that gives them the 90 seconds back.

---

## A Day in the Life: The PCP's Clinic Day

Understanding when and how the agent enters the physician's day is critical to designing something they would actually choose to use.

### 7:30 AM — Arrive, review the schedule

The PCP opens the day's schedule in the EHR. Twenty patients, back to back, starting at 8:00 AM. A mix of follow-ups ("Diabetes follow-up — 3 month"), acute visits ("Sore throat — same day"), annual physicals, and medication reviews. The schedule may include patients from a colleague's panel — covering same-day visits, shared care arrangements, or reassigned appointments. The physician scans the list to get a sense of the day but doesn't have time to pre-review every chart.

### 8:00 AM–12:00 PM / 1:00–5:00 PM — Patient visits

This is where the agent lives. The core loop of the PCP's day is:

1. The medical assistant (MA) rooms the patient, takes vitals, and **performs medication reconciliation** — verifying with the patient which medications they are currently taking and updating the EHR accordingly.
2. The PCP has **60-90 seconds** between walking out of one room and into the next.
3. In that window, they need to recall: Who is this patient? Why are they here today? What are their chronic conditions? What medications are they on? When were their last labs, and were there any abnormal results? What happened at the last visit?
4. The PCP walks in, greets the patient, and starts the visit — ideally already knowing the context.

Today, that 60-90 second window means opening the patient's chart, clicking through the problem list, navigating to the medication tab, switching to the lab results section, trying to find the last visit note, and mentally stitching it all together. For a complex patient with diabetes, hypertension, CKD, and ten medications, this takes far longer than 90 seconds. The physician either walks in underprepared or runs behind schedule — and once you're behind, you stay behind for the rest of the day.

### During the visit

Questions arise that require quick data lookups. The patient says "My blood sugar has been running high" — the physician needs the A1C trend. The patient asks "When did you put me on this blood pressure medication?" — the physician needs the medication history. The patient mentions a new symptom — the physician wants to check what was documented at the last visit. These are quick, focused, single-patient questions that need answers in seconds without navigating away from the conversation.

### Before prescribing

The PCP is about to prescribe an antibiotic or adjust a medication. Before signing the order, they need to confirm: Does the patient have relevant allergies? What else are they on? What are their most recent renal labs? These checks need to be fast and complete.

### Key insight: the PCP's workflow has one dominant pattern with three variations.

The core pattern is always the same: recall patient context quickly. The variations are:

1. **Pre-visit** (60-90 seconds): Rapid summary before walking into the room. Needs speed above all — the patient is already waiting.
2. **In-visit** (during the appointment): Follow-up questions about trends, history, and specifics. Needs conversational context and fast response.
3. **Pre-prescribe** (before signing orders): Medication and allergy verification. Needs completeness — missing a drug or allergy is a safety event.

This is the scenario the assignment describes: _"A physician has 90 seconds between patient rooms. In that window, they need to recall who they're seeing, why, what changed since the last visit, what's on file, and what actually matters today."_ The PCP with a 20-patient day is that physician.

---

## Use Cases

### UC-1: Pre-visit summary

**The moment:** It's 9:42 AM. The PCP just finished with a patient and is walking to the next room. They have about 90 seconds. They pull up the Clinical Co-Pilot and ask for a summary of the next patient.

**What the agent does:** The agent retrieves the next patient from today's appointment schedule and generates a focused summary:

- **Visit reason** from the appointment (e.g., "Diabetes follow-up — 3 month")
- **Active problem list** — chronic conditions and recent diagnoses (from Condition resources)
- **Active medications** — the SMART/OAuth path retrieves FHIR MedicationRequest
  resources with `status=active`. The embedded OpenEMR-session drawer uses
  read-only OpenEMR chart tables after OpenEMR has already authorized the
  current patient chart.
- **Recent lab results** with dates and values — most recent results for labs relevant to the conditions (e.g., "A1C: 8.4 (Jan 15, 2026), Creatinine: 1.2 (Jan 15, 2026)")
- **Allergies** — complete list (from AllergyIntolerance resources)
- **Last visit summary** — date and key points from the most recent encounter note (from DocumentReference), if a meaningful note is available. If the note content is sparse, the agent falls back to structured encounter data: visit date, diagnoses recorded, and procedures performed.

The agent presents data — values, dates, and trends. The physician interprets clinical significance. The agent does not flag, highlight, or characterize any value as normal, abnormal, or critical. A physician knows what an A1C of 8.4 means.

**What the PCP does with the output:** They glance at the summary in 30-60 seconds, absorb the key context, and walk into the room ready to have an informed conversation.

**Why an agent and not a dashboard?**

A dashboard can display today's lab values. A static dashboard cannot:

- **Synthesize across data types in one view** — the PCP needs problems, meds, labs, allergies, and last visit notes in one consolidated summary. The EHR stores these in six different sections.
- **Present what's relevant to today's visit** — a dashboard shows everything equally. The agent can organize the summary around the visit reason.
- **Adapt to follow-up questions** — after the summary, the PCP might ask "what was her A1C a year ago?" A dashboard requires navigating to a different screen.
- **Surface what matters from unstructured notes** — the last visit summary might note "patient considering insulin, discuss at next visit." That context lives in a DocumentReference, not in any structured field.

The agent is the right shape because the 90-second window demands synthesis — pulling together structured data (problems, meds, labs) and unstructured data (last visit note) into a single, scannable summary.

---

### UC-2: In-visit data lookup

**The moment:** It's 10:05 AM during a visit. Mrs. Garcia, a diabetic patient, mentions her blood sugar has been running high at home. The PCP wants to see the A1C trend.

**What the agent does:** The PCP asks: "Show me Mrs. Garcia's A1C trend over the past two years." The agent retrieves the Observation history for hemoglobin A1C and presents the values with dates and deltas: "Jan 2025: 7.2, Jul 2025: 7.8, Jan 2026: 8.4." The physician sees the trend and interprets what it means.

The PCP follows up: "What about her creatinine?" The agent maintains conversational context — it knows the current patient is Mrs. Garcia — and retrieves the relevant lab history without the physician needing to re-specify the patient.

**What the PCP does with the output:** They use the data in the conversation with the patient. "Your A1C has gone from 7.2 to 8.4 over the past year — let's talk about what's changed." Then they make a clinical decision about medication adjustment informed by the lab data.

**Why an agent and not a better chart view?**

- **It requires navigating away from the visit.** During a face-to-face appointment, clicking through the EHR takes 20-30 seconds while the patient watches.
- **It doesn't support follow-up questions.** After seeing the A1C trend, asking about creatinine requires navigating to a different lab.
- **It doesn't carry context.** The agent knows the visit is about diabetes management.

A conversational agent fits because the visit is a conversation. Questions arise organically. The agent answers in the flow of that conversation.

---

### UC-3: Medication and allergy verification

**The moment:** It's 10:15 AM. The PCP is about to prescribe a new statin for Mrs. Garcia. They want to confirm: Does she have any documented statin allergies or intolerances? What else is she on? What are her most recent creatinine and eGFR results?

**What the agent does:** The PCP asks: "What are Mrs. Garcia's allergies and active medications?" The SMART/OAuth path retrieves the complete AllergyIntolerance record and active MedicationRequest resources from FHIR. The embedded OpenEMR-session drawer retrieves the same chart categories through read-only OpenEMR tables after current-chart authorization. Stopped and completed medications are excluded from the default active-medication view.

If the physician asks "what's her most recent creatinine and eGFR?" the agent retrieves and presents the values with dates. The physician determines whether those values affect their prescribing decision.

**What the PCP does with the output:** They confirm it's safe to prescribe and sign the order. Or they see a relevant allergy or lab value and choose an alternative.

**Why an agent and not the EHR's allergy field?**

- **The EHR's allergy list is in a fixed location.** Accessing it requires navigating away from prescribing.
- **The agent provides completeness verification.** The physician gets the full allergy list and active medication list from FHIR, with source attribution.

The agent meets the physician at the point of action rather than requiring a context switch.

---

### UC-4: Encounter brief

**The moment:** The PCP opens an active encounter and needs to remember why the
visit was started, what has already been documented, and whether there are
encounter-specific vitals, orders, or notes worth reviewing before continuing.

**What the agent does:** The physician asks: "Give me an encounter brief." The
agent uses the current OpenEMR encounter context and retrieves returned
encounter metadata, SOAP or clinical note text, vitals, and orders. It
summarizes only source data from that encounter. If no current-encounter source
data is returned, it states that clearly instead of backfilling from another
visit.

**What the PCP does with the output:** They reorient quickly inside the
encounter screen before continuing documentation or speaking with the patient.

**Why an agent and not the encounter tab alone?**

- **The source data is spread across sections.** Encounter metadata, vitals,
  notes, and orders are often in different panels.
- **It must stay current-chart scoped.** The agent uses the active OpenEMR
  encounter context rather than accepting an arbitrary encounter ID from the
  model.
- **It is faster than navigation.** A short encounter brief keeps the physician
  in the documentation workflow.

---

### UC-5: Draft A/P support

**The moment:** The PCP has documented subjective/objective details and wants a
source-grounded starting point for the assessment and plan. They do not want the
agent to invent a diagnosis or silently write into OpenEMR.

**What the agent does:** The physician asks: "Draft assessment and plan from
this encounter." The agent reads the returned encounter note/source sections and
formats the assessment and plan text already present in those sources. If there
is no assessment or plan source text, it says so and may show the returned
encounter reason, but it does not generate new assessment or plan content.

**What the PCP does with the output:** They use it as a read-only drafting aid,
then decide what, if anything, belongs in the official note.

**Why an agent and not copy/paste templates?**

- **Templates are generic.** The agent can reformat encounter-specific source
  data without adding unsupported clinical claims.
- **The clinician remains accountable.** The agent never signs, closes, orders,
  or writes. It presents source-grounded text for physician review.
- **Verification is fail-closed.** Unsupported assessment, diagnosis, or plan
  terms are blocked instead of displayed as clinical prose.

---

### UC-6: Close check

**The moment:** Before ending the encounter, the PCP wants to know whether key
source sections were returned: current encounter metadata, assessment text,
plan text, recent vitals, recent labs, medications, and allergies.

**What the agent does:** The physician asks: "What is missing before I close
this encounter?" The agent reports source presence and absence only. It can say
"Assessment text: not returned" or "Recent vitals: returned." It does not
decide whether the encounter is clinically complete, billable, coded correctly,
or ready to sign.

**What the PCP does with the output:** They use the checklist to decide whether
to review the chart, update documentation, or proceed according to their own
clinical workflow.

**Why an agent and not a hard-coded validation rule?**

- **The agent can inspect multiple source sections.** Encounter notes, vitals,
  labs, medication lists, and allergy lists all matter to the physician's
  review.
- **It stays read-only.** It surfaces gaps but cannot close, sign, or alter the
  encounter.
- **It handles partial data.** Tool failures or unavailable sections are shown
  as gaps rather than hidden.

---

### UC-7: Chart logistics lookup

**The moment:** During or after a visit, the PCP needs quick chart logistics:
pending orders, missing results, vaccine history, outside documents, or source
data behind a prior answer.

**What the agent does:** The physician asks questions such as "What orders are
still pending?", "What vaccines has this child had?", "What outside documents
are recent?", or "Show me the source section for allergies." The agent routes
to read-only tools for pending results, immunizations, recent document
metadata, or already retrieved source sections. It does not open all patients'
orders, retrieve unrelated charts, or expose document bodies beyond the
implemented read-only metadata scope.

**What the PCP does with the output:** They decide whether to follow up on
pending results, review scanned records, update preventive care, or inspect the
source data behind the agent's answer.

**Why an agent and not chart search?**

- **The physician asks in workflow language.** "What is still pending?" maps to
  order/result state without requiring the physician to know the table or tab.
- **It keeps patient scope explicit.** The tools are bound to the authorized
  current patient and reject cross-patient requests.
- **It supports source inspection.** The source-section tool lets the physician
  see the retrieved data behind a response without a new model guess.

---

## What the Agent Must Refuse to Do

- **Never diagnose or clinically interpret.** The agent presents data — values, dates, trends. It does not characterize significance, flag abnormalities, or name conditions. The physician interprets.
- **Never recommend treatment or imply dosing guidance.** It provides lab values and medication data; the physician determines clinical implications.
- **Never write to the EHR.** Read-only FHIR API scopes. Cannot enter orders, modify records, or take any action.
- **Never speculate.** If data is missing, the agent states that explicitly.
- **Never show data for unauthorized patients.** In the embedded OpenEMR drawer,
  access requires the current OpenEMR session, valid CSRF token, matching chart
  patient context, and OpenEMR patient clinical-read permission. Co-Pilot is not
  physician-only; nurses, MAs, residents, and other OpenEMR users can use it
  only when OpenEMR says they can read the current patient chart. Panel
  (`patient_data.providerID`) and today's schedule
  (`openemr_postcalendar_events.pc_aid`) are still used when the agent performs
  independent workflow authorization outside the current-chart drawer context.
- **Never bypass verification.** If a stated fact cannot be verified against the retrieved FHIR data for the correct patient and timestamp, the synthesized response is blocked and source-aligned data is offered instead (the agent verifies facts, not clinical meaning).

---

## Why This User, Why This Workflow

1. **It is the assignment's scenario.** The brief describes "a physician with 90 seconds between patient rooms." The PCP with a 20-patient day is that physician, word for word.

2. **OpenEMR's data model supports it.** OpenEMR is outpatient-oriented. Its database tables, FHIR mappings, and Synthea-generated data are built around primary care: longitudinal encounters, chronic conditions, medication management, and lab monitoring over time.

3. **`providerID` provides a clean primary panel source.** For most PCP scenarios, `providerID` IS the panel. Supplemented by today's appointment schedule for same-day coverage. No ADT integration needed.

4. **Clinical nursing background provides domain grounding.** Use cases, verification requirements, and failure modes are informed by firsthand clinical experience — not theoretical assumptions.
