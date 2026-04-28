# USERS.md — Target User Profiles and Use Cases

## Target User: Inpatient Hospitalist

**Role:** Hospitalist physician (attending) on a general medicine service.

**Setting:** Mid-size community hospital or academic medical center. The hospitalist is responsible for 12 inpatients admitted to their service — a mix of new overnight admissions, patients in active treatment, and patients approaching discharge.

**Experience level:** Board-certified internist, 3–15 years of practice. Comfortable with EHR systems but frustrated by the time spent navigating them. Not looking for a tool that replaces clinical judgment — looking for one that gives them their time back.

---

## A Day in the Life: The Hospitalist's Morning Workflow

Understanding when and how the agent enters the hospitalist's day is critical to designing something they would actually choose to use.

### 6:15 AM — Arrive, coffee, sign-out review

The hospitalist arrives and reviews the overnight sign-out from the nocturnist (the overnight physician). This is a printed or digital list with brief notes: "Mrs. Garcia — gave 2L NS for low BP, repeat BMP pending" or "Mr. Thompson — new A-fib overnight, started on heparin drip." The sign-out gives a narrative snapshot, but it's incomplete — it captures what the nocturnist thought was important, not necessarily what the morning labs will reveal.

### 6:30–7:30 AM — Pre-rounding (chart review)

This is where the agent lives. The hospitalist sits at a workstation and reviews each of their 12 patients before team huddle. For each patient, they need to answer: What happened overnight? Did the labs change? Are the vitals stable or trending in the wrong direction? Are there any new orders, new consults, or nursing concerns?

Today, this means opening each patient's chart in the EHR, clicking through to the lab results tab, comparing today's values to yesterday's, switching to the vitals flowsheet, checking the medication list, reading the overnight nursing notes, and then doing it all again for the next patient. For 12 patients, this takes 20–30 minutes of clicking, scrolling, and mentally synthesizing information scattered across multiple screens.

This is the moment the hospitalist is most receptive to help and the moment where the agent provides the highest value. They are not in a rush (unlike an ER physician) — they have 45–60 minutes before huddle. They are methodical. They want completeness and accuracy, not speed at the expense of missing something.

### 7:30–8:30 AM — Team huddle

The hospitalist gathers with their team — typically a resident, an intern, a pharmacist, and sometimes a social worker or case manager. They walk through each patient verbally: the overnight events, the plan for the day, any concerns. During this discussion, questions come up: "What was her creatinine trending this week?" or "When did we start the vancomycin?" These are the moments where quick, contextual follow-up questions need fast answers.

### 8:30 AM–12:00 PM — Bedside rounding

The team goes room to room. Before entering each room, there's a brief pause — sometimes at the door, sometimes at a workstation in the hallway — where the hospitalist confirms the plan. After seeing the patient, they may write orders, adjust medications, or request consults. Before writing orders, they need to verify: Does this patient have any allergies to the drug I'm about to prescribe? What's their current med list? These checks need to be fast and complete.

### Key insight: the hospitalist's workflow has three distinct moments with three different needs.

1. **Pre-rounding** (6:30–7:30 AM): Comprehensive review of all 12 patients. Tolerance for 10–15 seconds of load time. Needs completeness and accuracy above all.
2. **Huddle** (7:30–8:30 AM): Quick follow-up questions about specific patients. Needs conversational speed (3–5 seconds). Context from pre-rounding should carry over.
3. **Bedside** (8:30 AM–12:00 PM): Fast medication and allergy verification. Needs near-instant responses (2–3 seconds). Zero tolerance for incomplete med/allergy data.

---

## Use Cases

### UC-1: Pre-Rounding Summary with Acuity Triage

**The moment:** It's 6:35 AM. The hospitalist sits down at a workstation with coffee and opens the Clinical Co-Pilot. They need to review all 12 patients before huddle at 7:30.

**What the agent does:** On request, the agent generates a single prioritized summary of all 12 patients, sorted by clinical acuity — sickest first.

For each patient, the agent surfaces:

- **Overnight lab changes** with delta from the prior value (e.g., "Creatinine 2.4 ↑ from 1.8 yesterday — flagged"). This is the primary signal the hospitalist uses to assess who is getting worse.
- **Vital sign trends** with any values outside normal ranges (e.g., "Temp 101.2°F at 3 AM — new fever overnight").
- **Medication changes** made overnight by the nocturnist.
- **Active problem list** for context.
- **Discharge readiness** for stable patients — surfaced at the bottom of the list so the hospitalist can focus attention on the sickest patients first.

Patients who are stable, improving, and approaching discharge appear at the bottom. Patients with worsening labs, new critical values, or significant overnight events appear at the top.

**What the hospitalist does with the output:** They read through the summary, mentally build their plan for each patient, and annotate their paper rounding list (yes, most hospitalists still carry a printed list). They walk into huddle knowing who needs the most attention.

**Why an agent and not a dashboard?**

A dashboard can display today's lab values. A static dashboard cannot:

- **Calculate and present deltas** — showing that creatinine went from 1.8 to 2.4 is more clinically meaningful than just showing 2.4. The overnight change is the signal, not the absolute value.
- **Triage by acuity** — a dashboard shows patients in alphabetical or room-number order. The agent sorts by clinical urgency, which requires synthesizing lab trends, vital sign patterns, and clinical context across multiple data sources. This synthesis is the value.
- **Adapt to follow-up questions** — after reviewing the summary, the hospitalist might ask "show me the full trend on bed 4's potassium this week." A dashboard requires navigating to a different screen. The agent answers in context.
- **Surface what matters from unstructured data** — clinical notes from the overnight nurse contain information that no dashboard extracts: "patient pulled out IV at 2 AM" or "family requesting goals-of-care meeting." An agent can surface these from DocumentReference resources in a way a structured dashboard cannot.

The agent is the right shape because the pre-rounding workflow is fundamentally about synthesis — pulling together structured data (labs, vitals, meds) and unstructured data (notes) into a prioritized, actionable view. That synthesis is exactly what a language model does well, and it's exactly what a static dashboard does poorly.

---

### UC-2: Patient-Specific Deep Dive

**The moment:** It's 7:45 AM during huddle. The team is discussing Mrs. Garcia, whose creatinine jumped overnight. The resident asks: "What's the trend over the last few days? Was it already climbing before last night?"

**What the agent does:** The hospitalist asks the agent: "Show me Mrs. Garcia's creatinine trend over the past 5 days." The agent retrieves the Observation history for that lab, presents the values with dates and deltas, and may flag the rate of change if it suggests acute kidney injury versus a more gradual trend.

The hospitalist follows up: "What about her fluid intake and urine output?" The agent maintains conversational context — it knows the current patient is Mrs. Garcia — and retrieves the relevant data without the physician needing to re-specify the patient.

**What the hospitalist does with the output:** The team uses the data to make a clinical decision — adjust fluids, hold nephrotoxic medications, order a renal ultrasound. The agent provided the data; the team made the plan.

**Why an agent and not a better chart view?**

The EHR already has a lab trend view. But:

- **It requires navigating away from the current workflow.** During huddle, the hospitalist would need to open the EHR, find the patient, navigate to labs, select the right lab, set the date range, and read the chart. That takes 30–60 seconds of clicking and interrupts the team's discussion flow.
- **It doesn't support follow-up questions.** After seeing the creatinine trend, asking about fluid balance requires navigating to a different section of the chart. The agent handles the pivot conversationally.
- **It doesn't carry context.** The agent knows the team has been discussing Mrs. Garcia's renal function. When the hospitalist says "what about her BUN?" the agent doesn't need to be told which patient or why — it continues the clinical thread.

A conversational agent is the right shape because huddle is inherently conversational. The team is talking through patients, and questions arise organically. An agent that can answer those questions in the flow of conversation — without forcing the physician to leave the discussion and navigate an EHR — fits the workflow in a way that no chart view can.

---

### UC-3: Medication and Allergy Cross-Check

**The moment:** It's 9:15 AM. The hospitalist is at a workstation outside Mr. Thompson's room, about to write an order for ceftriaxone. Before entering the order, they want to confirm: does this patient have any documented cephalosporin allergies? What else is he on that might interact?

**What the agent does:** The hospitalist asks: "Does Mr. Thompson have any allergies to cephalosporins?" The agent retrieves the complete AllergyIntolerance record and responds with the full allergy list, highlighting any cephalosporin or beta-lactam entries. If the patient has a documented penicillin allergy, the agent flags the known cross-reactivity risk with cephalosporins.

If asked, the agent also provides the complete active medication list — every drug, dose, route, and frequency. It never summarizes or abbreviates the list; omitting a medication is a patient safety risk.

**What the hospitalist does with the output:** They confirm it's safe to order the antibiotic and proceed. Or they see the allergy flag and choose an alternative.

**Why an agent and not the EHR's allergy field?**

The EHR already has an allergy section. But:

- **The EHR shows allergies; it doesn't cross-reference them against what you're about to order** (unless a full clinical decision support system is integrated, which many EHRs implement poorly). The agent proactively flags the conflict between a documented allergy and the implicit intent of the query.
- **The EHR's allergy list is in a fixed location in the chart.** Accessing it requires navigating to it. The agent provides it in the workflow the physician is already in — at the moment of prescribing.
- **The agent provides completeness verification.** When the hospitalist asks for the med list, the agent returns the entire list from FHIR data with source attribution. The physician can trust that what they see is what's in the record — not a summary, not a filtered view.

An agent is the right shape because the medication safety check happens at the point of action — when the physician is about to write an order. The agent meets them there, in the conversational interface they're already using, rather than requiring a context switch to a different part of the EHR.

---

## What the Agent Must Refuse to Do

Defining what the agent does not do is as important as defining what it does. The following boundaries are hard constraints, not soft guidelines:

- **Never diagnose.** The agent does not interpret lab values clinically. It reports "creatinine is 2.4, up from 1.8" — it does not say "this suggests acute kidney injury."
- **Never recommend treatment.** The agent does not suggest medications, dosage changes, or interventions. It provides data; the physician decides.
- **Never write to the EHR.** The agent has read-only access to patient data via FHIR API scopes. It cannot enter orders, modify records, or take any action in the medical record.
- **Never speculate.** If data is missing or unavailable, the agent states that explicitly. It does not fill gaps with inference.
- **Never show data for unauthorized patients.** The agent enforces panel-based access control. If a patient is not on the physician's current panel, the agent denies the request — even if OpenEMR's own access controls would technically allow it.

---

## Why This User, Why This Workflow

The hospitalist rounding on 12 admissions was chosen for three reasons:

1. **The problem is real and specific.** The 20–30 minutes spent on manual pre-rounding chart review every morning is a well-documented pain point in hospital medicine. It's not a hypothetical problem — it's a daily workflow inefficiency that every hospitalist experiences.

2. **The workflow has clear, distinct moments** where the agent provides value — pre-rounding, huddle, and bedside. Each moment has different latency requirements, different data needs, and different interaction patterns. This specificity constrains the design in productive ways.

3. **Clinical nursing background provides domain grounding.** Having worked in clinical settings as a nurse, the use cases, verification requirements, and failure modes in this document are informed by firsthand experience with patient care workflows — not theoretical assumptions about how hospitals work. While not direct hospitalist experience, the nursing background provides a strong understanding of patient safety, lab interpretation, medication management, and the consequences of clinical data errors.
