// Clinical Co-Pilot drawer — embedded in OpenEMR patient and encounter views.
// Reads patient context from window.CLINICAL_COPILOT_CONTEXT and talks to the
// deployed agent via fetch().

(function () {
  "use strict";

  const ctx = window.CLINICAL_COPILOT_CONTEXT;
  if (!ctx || !ctx.patientUuid || !ctx.agentBaseUrl) {
    // No patient context — nothing to do. The dashboard might be
    // rendering for an unselected patient or an error state.
    return;
  }

  const drawer = document.getElementById("copilot-drawer");
  const toggle = document.getElementById("copilot-toggle");
  if (!drawer || !toggle) {
    return;
  }

  if (!ctx.canReadPatientData) {
    toggle.remove();
    drawer.remove();
    return;
  }

  const $thread = drawer.querySelector(".cp-thread");
  const $form = drawer.querySelector(".cp-composer");
  const $query = drawer.querySelector(".cp-query");
  const $send = drawer.querySelector(".cp-send");
  const $reset = drawer.querySelector(".cp-reset");
  const $close = drawer.querySelector(".cp-close");
  let copilotSessionId = null;
  let loadedInitialSummary = false;
  let drawerOpenedAtMs = null;

  // W2 (Phase H1) — per-turn citation registry. Inline markers carry a
  // turn id + index; the click handler looks the citation back up here
  // and dispatches to the source-detail panel by source_type.
  const turnCitations = new Map(); // turnId -> Citation[]
  let nextTurnId = 1;
  const $sourcePanel = ensureSourcePanel(drawer);

  // Session ID is patient + day (+ encounter when present) so multi-turn
  // checkpointer state stays scoped to the current clinical workspace.
  const today = new Date().toISOString().slice(0, 10);
  const sessionPrefix =
    "openemr-" +
    (ctx.pid || "x") +
    (ctx.encounterId ? "-enc-" + ctx.encounterId : "") +
    "-" +
    today;
  let sessionId = sessionPrefix + "-" + randSuffix();

  function randSuffix() {
    return Math.random().toString(36).slice(2, 8);
  }

  // ---------- Open / close ----------

  function openDrawer() {
    drawer.classList.add("open");
    toggle.style.display = "none";
    if (drawerOpenedAtMs === null) {
      drawerOpenedAtMs = performance.now();
    }
  }
  function closeDrawer() {
    drawer.classList.remove("open");
    toggle.style.display = "";
    closeSourcePanel();
  }

  toggle.addEventListener("click", function () {
    openDrawer();
    if (ctx.autoOpen === false && !loadedInitialSummary) {
      loadedInitialSummary = true;
      loadFreshSummary();
    }
  });
  if ($close) $close.addEventListener("click", closeDrawer);

  if (ctx.autoOpen !== false) {
    // Auto-open after the dashboard has rendered. Encounter pages opt out so
    // documentation is not interrupted.
    window.requestAnimationFrame(function () {
      setTimeout(function () {
        openDrawer();
        loadFreshSummary();
      }, 200);
    });
  }

  // ---------- Quick actions ----------

  drawer.querySelectorAll(".cp-quick-actions [data-query]").forEach(function (
    btn,
  ) {
    btn.addEventListener("click", function () {
      if (
        btn.dataset.query === "Summarize this patient" ||
        btn.dataset.query === "Summarize this encounter"
      ) {
        loadFreshSummary();
        return;
      }
      $query.value = btn.dataset.query;
      $form.requestSubmit();
    });
  });

  if ($reset) {
    $reset.addEventListener("click", function () {
      sessionId = sessionPrefix + "-" + randSuffix();
      $thread.innerHTML =
        '<div class="cp-empty">New session — ask a question to begin.</div>';
      turnCitations.clear();
      closeSourcePanel();
      scrollToLatest();
    });
  }

  // W2 (Phase H1) — click delegation for citation markers (inline
  // superscripts and the per-turn footnote rows). Both carry the same
  // dataset attributes so the same handler resolves either one.
  $thread.addEventListener("click", function (ev) {
    const trigger = ev.target.closest("[data-cite-turn][data-cite-index]");
    if (!trigger) return;
    ev.preventDefault();
    const turnId = trigger.getAttribute("data-cite-turn");
    const idx = parseInt(trigger.getAttribute("data-cite-index"), 10);
    const cites = turnCitations.get(turnId);
    if (!cites || isNaN(idx) || !cites[idx]) return;
    openSourcePanel(cites[idx], idx);
    drawer
      .querySelectorAll(".cp-cite.is-active")
      .forEach(function (n) {
        n.classList.remove("is-active");
      });
    if (trigger.classList.contains("cp-cite")) {
      trigger.classList.add("is-active");
    }
  });

  // ---------- Chat submit ----------

  $form.addEventListener("submit", async function (e) {
    e.preventDefault();
    const query = ($query.value || "").trim();
    if (!query) return;

    clearEmpty();
    appendTurn("user", { response: query });
    appendTurn("agent", {
      response: "Loading response…",
      verification_status: "pending",
      citations: [],
      failure_reasons: [],
      gaps: [],
    });
    $query.value = "";
    setBusy(true);

    try {
      let resp = await postChat(query);
      if (resp.status === 401) {
        replaceLastAgentTurn({
          response:
            "Connecting Clinical Co-Pilot to your current OpenEMR session…",
          verification_status: "pending",
          citations: [],
          failure_reasons: [],
          gaps: [],
        });
        await bootstrapOpenEmrSession(true);
        replaceLastAgentTurn({
          response: "Connection refreshed. Continuing…",
          verification_status: "pending",
          citations: [],
          failure_reasons: [],
          gaps: [],
        });
        resp = await postChat(query);
        replaceLastAgentTurn({
          response: "Loading response…",
          verification_status: "pending",
          citations: [],
          failure_reasons: [],
          gaps: [],
        });
      }
      if (!resp.ok) {
        const text = await resp.text();
        replaceLastAgentTurn(errorTurnForResponse(resp.status, text));
        return;
      }
      const data = await resp.json();
      data.query = query;
      replaceLastAgentTurn(data);
    } catch (err) {
      replaceLastAgentTurn({
        response: "Network error: " + err,
        verification_status: "blocked",
        citations: [],
        failure_reasons: [String(err)],
        gaps: [],
      });
    } finally {
      setBusy(false);
      scrollToLatest();
    }
  });

  // ---------- Helpers ----------

  function postChat(query) {
    return fetch(ctx.agentBaseUrl + "/chat", {
      method: "POST",
      credentials: "include",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({
        patient_uuid: ctx.patientUuid,
        query: query,
        session_id: sessionId,
        encounter_id: ctx.encounterId || null,
      }),
    });
  }

  async function loadFreshSummary() {
    clearEmpty();
    const summaryStartedAtMs = performance.now();
    appendTurn("agent", {
      response: "Loading fresh chart summary…",
      verification_status: "pending",
      citations: [],
      failure_reasons: [],
      gaps: [],
    });
    setBusy(true);
    try {
      const params = new URLSearchParams({
        patient_uuid: ctx.patientUuid,
        session_id: sessionId,
      });
      if (ctx.encounterId) {
        params.set("encounter_id", String(ctx.encounterId));
      }
      const resp = await fetch(
        ctx.agentBaseUrl + "/summary?" + params.toString(),
        {
          method: "GET",
          credentials: "include",
          headers: authHeaders(),
        },
      );
      if (resp.status === 401) {
        replaceLastAgentTurn({
          response:
            "Connecting Clinical Co-Pilot to your current OpenEMR session…",
          verification_status: "pending",
          citations: [],
          failure_reasons: [],
          gaps: [],
        });
        await bootstrapOpenEmrSession(true);
        await loadFreshSummary();
        return;
      }
      if (!resp.ok) {
        const text = await resp.text();
        replaceLastAgentTurn(errorTurnForResponse(resp.status, text));
        return;
      }
      const data = await resp.json();
      data.client_latency_ms = Math.round(performance.now() - summaryStartedAtMs);
      if (drawerOpenedAtMs !== null) {
        data.open_to_summary_ms = Math.round(performance.now() - drawerOpenedAtMs);
      }
      data.refreshed_at = new Date().toISOString();
      replaceLastAgentTurn(renderSummaryPayload(data));
    } catch (err) {
      replaceLastAgentTurn({
        response: "Network error: " + err,
        verification_status: "blocked",
        citations: [],
        failure_reasons: [String(err)],
        gaps: [],
      });
    } finally {
      setBusy(false);
      scrollToLatest();
    }
  }

  async function bootstrapOpenEmrSession(force) {
    if (copilotSessionId && !force) {
      return;
    }
    if (force) {
      copilotSessionId = null;
    }
    const form = new URLSearchParams();
    form.set("csrf_token_form", ctx.csrfToken || "");
    form.set("pid", String(ctx.pid || ""));
    form.set("patient_uuid", ctx.patientUuid || "");
    if (ctx.encounterId) {
      form.set("encounter_id", String(ctx.encounterId));
    }
    const openemrResp = await fetch(ctx.bootstrapUrl, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: form,
    });
    if (!openemrResp.ok) {
      throw new Error("OpenEMR bootstrap failed: " + openemrResp.status);
    }
    const bootstrap = await openemrResp.json();
    const agentResp = await fetch(ctx.agentBaseUrl + "/session/bootstrap", {
      method: "POST",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ assertion: bootstrap.assertion }),
    });
    if (!agentResp.ok) {
      throw new Error("Co-Pilot bootstrap failed: " + agentResp.status);
    }
    const session = await agentResp.json();
    copilotSessionId = session.session_id;
  }

  function authHeaders(headers) {
    const next = headers || {};
    if (copilotSessionId) {
      next["X-Copilot-Session"] = copilotSessionId;
    }
    return next;
  }

  function errorTurnForResponse(status, text) {
    let response = "Clinical Co-Pilot could not complete this request.";
    let reason = "http_" + status;
    if (status === 401) {
      response = [
        "Clinical Co-Pilot could not verify your current OpenEMR session.",
        "Please retry from the patient chart.",
      ].join(" ");
      reason = "openemr_session_expired";
    } else if (status === 403) {
      response = [
        "Clinical Co-Pilot could not confirm that your OpenEMR account",
        "can read this patient's chart.",
      ].join(" ");
      reason = "patient_access_denied";
    } else if (status >= 500) {
      response = [
        "Clinical Co-Pilot is temporarily unavailable.",
        "The patient chart was not summarized.",
      ].join(" ");
      reason = "agent_unavailable";
    }
    return {
      response: response,
      verification_status: "blocked",
      citations: [],
      failure_reasons: [reason, responseFailureDetail(text)],
      gaps: [],
      action:
        status === 401 || status >= 500
          ? {
              label: "Retry Connection",
              handler: function () {
                loadFreshSummary();
              },
            }
          : undefined,
    };
  }

  function responseFailureDetail(text) {
    if (!text) {
      return "empty_response";
    }
    try {
      const parsed = JSON.parse(text);
      if (parsed && typeof parsed.detail === "string") {
        return parsed.detail;
      }
      if (parsed && typeof parsed.error === "string") {
        return parsed.error;
      }
    } catch (_err) {
      // Keep details machine-readable without exposing raw HTML/error pages.
    }
    return "unexpected_response";
  }

  function clearEmpty() {
    const empty = $thread.querySelector(".cp-empty");
    if (empty) empty.remove();
  }

  function replaceLastAgentTurn(payload) {
    const turns = $thread.querySelectorAll(".cp-turn.agent");
    const last = turns[turns.length - 1];
    if (last) last.remove();
    appendTurn("agent", payload);
  }

  function scrollToLatest() {
    window.requestAnimationFrame(function () {
      $thread.scrollTop = $thread.scrollHeight;
    });
  }

  function setBusy(busy) {
    $send.disabled = busy;
    $send.innerHTML = busy
      ? '<span class="cp-spinner"></span>Thinking…'
      : "Send";
  }

  function appendTurn(kind, payload) {
    const turnId = "t" + nextTurnId++;
    const wrap = document.createElement("article");
    wrap.className = "cp-turn " + kind;
    wrap.setAttribute("data-turn-id", turnId);

    const label = document.createElement("div");
    label.className = "cp-turn-label";
    if (kind === "user") {
      label.textContent = "You";
    } else {
      label.appendChild(document.createTextNode("Co-Pilot"));
      const status = (payload.verification_status || "").toLowerCase();
      if (status) {
        const badge = document.createElement("span");
        badge.className = "cp-badge " + status;
        badge.textContent = status;
        label.appendChild(badge);
      }
    }
    wrap.appendChild(label);

    const body = document.createElement("div");
    body.className = "cp-turn-body";
    // W2 envelope: render segments inline with citation superscripts.
    // Otherwise (W1 path or non-agent turn) fall back to plain prose.
    const cites = Array.isArray(payload.citations) ? payload.citations : [];
    if (kind === "agent" && Array.isArray(payload.segments)) {
      turnCitations.set(turnId, cites);
      body.innerHTML = renderSegments(payload.segments, cites, turnId);
    } else {
      body.innerHTML = renderProse(payload.response || "(no response)");
    }
    wrap.appendChild(body);

    if (kind === "agent" && payload.gaps && payload.gaps.length > 0) {
      const gaps = document.createElement("div");
      gaps.className = "cp-gaps";
      gaps.textContent =
        "Some data unavailable: " +
        payload.gaps
          .map(function (g) {
            return g.tool_name + " (" + g.reason + ")";
          })
          .join("; ");
      wrap.appendChild(gaps);
    }

    if (kind === "agent" && payload.action) {
      const action = document.createElement("button");
      action.type = "button";
      action.className = "cp-action";
      action.textContent = payload.action.label || "Continue";
      action.addEventListener("click", payload.action.handler);
      wrap.appendChild(action);
    }

    if (kind === "agent" && cites.length > 0) {
      const isW2 = cites.every(function (c) {
        return c && c.source_type;
      });
      if (isW2) {
        if (!turnCitations.has(turnId)) turnCitations.set(turnId, cites);
        wrap.appendChild(renderSourcesRow(cites, turnId));
      } else {
        const chipBox = document.createElement("div");
        chipBox.className = "cp-citations";
        cites.forEach(function (c) {
          const tag = document.createElement("span");
          tag.className = "cp-chip";
          tag.textContent = chipLabel(c);
          tag.title =
            c.resource_type +
            "/" +
            c.resource_id +
            " — " +
            (c.field || "") +
            (c.value ? " — " + c.value : "");
          chipBox.appendChild(tag);
        });
        wrap.appendChild(chipBox);
      }
    }

    if (kind === "agent" && shouldShowFeedback(payload)) {
      const feedback = document.createElement("div");
      feedback.className = "cp-feedback";
      const helpful = document.createElement("button");
      helpful.type = "button";
      helpful.className = "cp-feedback-btn";
      helpful.textContent = "Helpful";
      helpful.addEventListener("click", function () {
        submitFeedback(payload, "helpful", feedback);
      });
      const notHelpful = document.createElement("button");
      notHelpful.type = "button";
      notHelpful.className = "cp-feedback-btn";
      notHelpful.textContent = "Not helpful";
      notHelpful.addEventListener("click", function () {
        const comment = window.prompt("What should be improved?") || "";
        submitFeedback(payload, "not_helpful", feedback, comment);
      });
      feedback.appendChild(helpful);
      feedback.appendChild(notHelpful);
      wrap.appendChild(feedback);
    }

    if (
      kind === "agent" &&
      payload.failure_reasons &&
      payload.failure_reasons.length > 0
    ) {
      if (hasFailureReason(payload, "summary_answer_llm_unavailable")) {
        const f = document.createElement("div");
        f.className = "cp-failures";
        f.textContent =
          "Follow-up generation is unavailable. The fresh chart summary is still available above.";
        wrap.appendChild(f);
        $thread.appendChild(wrap);
        scrollToLatest();
        return;
      }
      console.info("Clinical Co-Pilot verification notes", payload.failure_reasons);
    }

    $thread.appendChild(wrap);
    scrollToLatest();
  }

  function shouldShowFeedback(payload) {
    const status = (payload.verification_status || "").toLowerCase();
    return Boolean(payload.request_id && status && status !== "pending");
  }

  async function submitFeedback(payload, rating, container, comment) {
    container.textContent = "Saving feedback…";
    try {
      const resp = await fetch(ctx.agentBaseUrl + "/feedback", {
        method: "POST",
        credentials: "include",
        headers: authHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({
          request_id: payload.request_id,
          patient_uuid: ctx.patientUuid,
          rating: rating,
          comment: comment || null,
          session_id: sessionId,
          encounter_id: ctx.encounterId || null,
          verification_status: payload.verification_status || null,
          failure_reasons: payload.failure_reasons || [],
        }),
      });
      container.textContent = resp.ok
        ? "Feedback saved."
        : "Feedback could not be saved.";
    } catch (_err) {
      container.textContent = "Feedback could not be saved.";
    }
    scrollToLatest();
  }

  function hasFailureReason(payload, reason) {
    return Boolean(
      payload.failure_reasons &&
        payload.failure_reasons.some(function (value) {
          return value === reason;
        }),
    );
  }

  function renderSummaryPayload(data) {
    const s = data.summary || {};
    const gapBySection = {};
    (data.gaps || []).forEach(function (g) {
      gapBySection[g.section] = g.reason || "unavailable";
    });
    const lines = ["**Fresh chart summary**"];
    if (data.source_status === "partial" || (data.gaps && data.gaps.length)) {
      lines.push(
        "Some chart sections could not be loaded. Available sections are shown below.",
      );
    }
    if (s.narrative) {
      lines.push(s.narrative);
    } else if (s.patient) {
      const patientBits = [
        s.patient.name,
        s.patient.gender,
        s.patient.birth_date,
      ].filter(Boolean);
      lines.push("Patient: " + patientBits.map(formatDateOnly).join(" · "));
    }
    addSection(
      lines,
      "Active medications",
      "medications",
      s.active_medications,
      gapBySection,
      function (m) {
        return [m.medication, m.dosage, formatDateOnly(m.authored_on)]
          .filter(Boolean)
          .join(" · ");
      },
    );
    addSection(
      lines,
      "Allergies",
      "allergies",
      s.allergies,
      gapBySection,
      function (a) {
        return [a.substance, a.reaction, a.criticality]
          .filter(Boolean)
          .join(" · ");
      },
    );
    addSection(
      lines,
      "Recent labs",
      "labs",
      s.recent_labs,
      gapBySection,
      function (o) {
        return [
          cleanLoincName(o.display, o.code),
          formatObservationValue(o.value, o.unit),
          formatDateOnly(o.effective_date),
        ]
          .filter(Boolean)
          .join(" · ");
      },
    );
    addSection(
      lines,
      "Recent vitals",
      "vitals",
      s.recent_vitals,
      gapBySection,
      function (o) {
        return [
          cleanLoincName(o.display, o.code),
          formatObservationValue(o.value, o.unit),
          formatDateOnly(o.effective_date),
        ]
          .filter(Boolean)
          .join(" · ");
      },
    );
    addSection(
      lines,
      "Conditions",
      "conditions",
      s.conditions,
      gapBySection,
      function (c) {
        return [c.display, c.clinical_status, formatDateOnly(c.onset_date)]
          .filter(Boolean)
          .join(" · ");
      },
    );
    addSection(
      lines,
      "Current encounter",
      "current_encounter",
      s.current_encounter ? [s.current_encounter] : [],
      gapBySection,
      function (e) {
        return [
          formatDateOnly(e.period_start),
          e.reason || e.class_display,
          e.status,
        ]
          .filter(Boolean)
          .join(" · ");
      },
    );
    addSection(
      lines,
      "Recent encounters",
      "encounters",
      s.recent_encounters,
      gapBySection,
      function (e) {
        return [
          formatDateOnly(e.period_start),
          e.reason || e.class_display,
          e.status,
        ]
          .filter(Boolean)
          .join(" · ");
      },
    );
    addSection(
      lines,
      "Clinical notes",
      "clinical_notes",
      s.clinical_notes,
      gapBySection,
      function (n) {
        return [formatDateOnly(n.date), n.type_display, n.description]
          .filter(Boolean)
          .join(" · ");
      },
    );
    if (data.gaps && data.gaps.length) {
      lines.push("");
      lines.push(
        "Unavailable: " +
          data.gaps
            .map(function (g) {
              return g.section + " (" + g.reason + ")";
            })
            .join("; "),
      );
    }
    return {
      request_id: data.request_id,
      query: "Fresh chart summary",
      response: lines.join("\n"),
      verification_status:
        data.source_status === "partial" || (data.gaps && data.gaps.length)
          ? "partial"
          : data.verification_status || "verified",
      citations: data.citations || [],
      failure_reasons: [],
      gaps: (data.gaps || []).map(function (g) {
        return {
          tool_name: g.section,
          reason: g.reason,
          exception_class: "SummaryGap",
        };
      }),
    };
  }

  function addSection(lines, label, section, items, gapBySection, formatter) {
    lines.push("");
    lines.push(label + ":");
    if (gapBySection[section]) {
      lines.push("Could not load from source: " + gapBySection[section]);
      return;
    }
    if (!items || items.length === 0) {
      lines.push("No source data returned.");
      return;
    }
    items.slice(0, 6).forEach(function (item) {
      lines.push("• " + formatter(item));
    });
  }

  function formatDateOnly(value) {
    if (!value) {
      return "";
    }
    const text = String(value);
    const match = text.match(/^(\d{4})-(\d{2})-(\d{2})/);
    if (!match) return text;
    // Treat sentinel zero-dates as missing so .filter(Boolean) drops them.
    if (match[1] === "0000" || match[2] === "00" || match[3] === "00") {
      return "";
    }
    return match[1] + "-" + match[2] + "-" + match[3];
  }

  // Strip LOINC's verbose annotations from an Observation display name.
  // "Platelet [Entitic mean volume] in Blood by Automated count" -> "Platelet"
  // "Cholesterol in HDL [Mass/volume] in Serum or Plasma" -> "Cholesterol in HDL"
  // "Generalized anxiety disorder 7 item (GAD-7) total score [Reported.PHQ]" -> "GAD-7"
  function cleanLoincName(display, code) {
    let name = String(display || code || "").trim();
    if (!name) return "(unnamed)";
    // Prefer a parenthesized acronym (PHQ-2, GAD-7, AUDIT-C) when present.
    const acronym = name.match(/\(([A-Z][A-Z0-9-]{1,10})\)/);
    if (acronym) return acronym[1];
    // Cut at the first LOINC bracketed annotation.
    const bracketIdx = name.indexOf(" [");
    if (bracketIdx > 0) name = name.slice(0, bracketIdx);
    // Drop sample/method suffixes that physicians don't read.
    name = name
      .replace(/\s+in\s+(Serum or Plasma|Serum|Plasma|Blood|Urine|Red Blood Cells|RBC|Whole blood)\b.*$/i, "")
      .replace(/\s+by\s+Automated count\b.*$/i, "")
      .replace(/\s+by\s+Direct assay\b.*$/i, "");
    return name.trim();
  }

  // Render an Observation's value + unit cleanly: round noisy floats to one
  // decimal, swallow UCUM placeholder units like {score}/{nominal}/{count},
  // and prettify common power-of-10 units.
  function formatObservationValue(value, unit) {
    if (value == null || value === "") return "";
    let valStr;
    const num = Number(value);
    if (Number.isFinite(num)) {
      valStr = (Math.round(num * 10) / 10).toString();
    } else {
      valStr = String(value);
    }
    let u = unit ? String(unit) : "";
    if (/^\{.+\}$/.test(u)) u = ""; // drop {score}, {nominal}, {count}, etc.
    if (u) {
      u = u
        .replace(/10\*3\/uL/i, "×10³/µL")
        .replace(/10\*6\/uL/i, "×10⁶/µL")
        .replace(/\buL\b/g, "µL");
    }
    return u ? valStr + " " + u : valStr;
  }

  function chipLabel(c) {
    if (c.section) return c.section + ":" + c.resource_type;
    const id = (c.resource_id || "").split("-").slice(0, 2).join("-");
    return c.resource_type + ":" + id;
  }

  function renderProse(text) {
    let html = escapeHtml(text);
    html = html.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    html = html.replace(/\n/g, "<br>");
    return html;
  }

  function escapeHtml(s) {
    return String(s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  // ============================================================
  // W2 (Phase H1): segment rendering + source-detail panel
  // ============================================================

  // Render ResponseEnvelope.segments inline. cited_quote spans get a
  // pigment-underline + a clickable superscript marker; agent_voice
  // spans render as plain prose (no glue characters between segments).
  function renderSegments(segments, citations, turnId) {
    const parts = [];
    for (let i = 0; i < segments.length; i++) {
      const seg = segments[i];
      if (seg.kind === "cited_quote" && Number.isInteger(seg.citation_id)) {
        const cite = citations[seg.citation_id];
        const sourceType = cite ? cite.source_type : "fhir";
        parts.push(
          '<span class="cp-quote cp-quote--' +
            esc(sourceType) +
            '">' +
            renderInlineProse(seg.text || "") +
            renderMarker(seg.citation_id, sourceType, turnId) +
            "</span>",
        );
      } else {
        parts.push(
          '<span class="cp-voice">' +
            renderInlineProse(seg.text || "") +
            "</span>",
        );
      }
    }
    return parts.join("");
  }

  function renderMarker(idx, sourceType, turnId) {
    const n = idx + 1;
    return (
      '<button type="button" class="cp-cite cp-cite--' +
      esc(sourceType) +
      '" data-cite-turn="' +
      esc(turnId) +
      '" data-cite-index="' +
      idx +
      '" aria-label="View source ' +
      n +
      " (" +
      esc(sourceType) +
      ')"><sup>' +
      n +
      "</sup></button>"
    );
  }

  function renderSourcesRow(citations, turnId) {
    const wrap = document.createElement("div");
    wrap.className = "cp-sources";

    const header = document.createElement("div");
    header.className = "cp-sources-head";
    header.textContent = "Sources";
    const tally = document.createElement("span");
    tally.className = "cp-sources-tally";
    tally.textContent = countByType(citations);
    header.appendChild(tally);
    wrap.appendChild(header);

    const list = document.createElement("ol");
    list.className = "cp-sources-list";
    citations.forEach(function (c, idx) {
      const li = document.createElement("li");
      li.className = "cp-source cp-source--" + (c.source_type || "fhir");

      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "cp-source-btn";
      btn.setAttribute("data-cite-turn", turnId);
      btn.setAttribute("data-cite-index", String(idx));

      const num = document.createElement("span");
      num.className = "cp-source-num";
      num.textContent = idx + 1;
      btn.appendChild(num);

      const meta = document.createElement("span");
      meta.className = "cp-source-meta";

      const kind = document.createElement("span");
      kind.className = "cp-source-kind";
      kind.textContent = sourceLabel(c);
      meta.appendChild(kind);

      const claim = document.createElement("span");
      claim.className = "cp-source-claim";
      claim.textContent = c.claim || c.quote_or_value || "(no claim)";
      meta.appendChild(claim);

      btn.appendChild(meta);
      li.appendChild(btn);
      list.appendChild(li);
    });
    wrap.appendChild(list);
    return wrap;
  }

  function countByType(citations) {
    const tally = { document: 0, fhir: 0, guideline: 0 };
    citations.forEach(function (c) {
      if (tally[c.source_type] !== undefined) tally[c.source_type]++;
    });
    const parts = [];
    if (tally.fhir) parts.push(tally.fhir + " chart");
    if (tally.document) parts.push(tally.document + " document");
    if (tally.guideline) parts.push(tally.guideline + " guideline");
    return parts.join(" · ");
  }

  function sourceLabel(c) {
    if (c.source_type === "fhir") {
      const parts = (c.source_id || "").split("/");
      const tail = parts[parts.length - 1] || c.source_id || "resource";
      const resource = parts.length > 1 ? parts[0] : "Resource";
      return resource + " · " + truncate(tail, 24);
    }
    if (c.source_type === "document") {
      const page = c.page_or_section != null ? "p. " + c.page_or_section : "";
      return ["Document", page].filter(Boolean).join(" · ");
    }
    if (c.source_type === "guideline") {
      return "Guideline · " + (c.page_or_section || "section");
    }
    return c.source_type || "source";
  }

  // ----- Source-detail panel ---------------------------------------

  function ensureSourcePanel(root) {
    let panel = root.querySelector(".cp-src");
    if (panel) return panel;
    panel = document.createElement("aside");
    panel.className = "cp-src";
    panel.setAttribute("aria-label", "Source detail");
    panel.innerHTML =
      '<header class="cp-src-head">' +
      '  <span class="cp-src-eyebrow">Source</span>' +
      '  <button type="button" class="cp-src-close" aria-label="Close source detail">&times;</button>' +
      "</header>" +
      '<div class="cp-src-body"></div>';
    root.appendChild(panel);
    panel
      .querySelector(".cp-src-close")
      .addEventListener("click", closeSourcePanel);
    return panel;
  }

  function openSourcePanel(citation, idx) {
    $sourcePanel.dataset.sourceType = citation.source_type || "fhir";
    $sourcePanel.querySelector(".cp-src-body").innerHTML = renderSourceDetail(
      citation,
      idx,
    );
    $sourcePanel.classList.add("open");
    drawer.classList.add("source-open");
  }

  function closeSourcePanel() {
    if (!$sourcePanel) return;
    $sourcePanel.classList.remove("open");
    drawer.classList.remove("source-open");
    drawer.querySelectorAll(".cp-cite.is-active").forEach(function (n) {
      n.classList.remove("is-active");
    });
  }

  function renderSourceDetail(c, idx) {
    if (c.source_type === "document") return renderDocumentSource(c, idx);
    if (c.source_type === "fhir") return renderFhirSource(c, idx);
    if (c.source_type === "guideline") return renderGuidelineSource(c, idx);
    return '<div class="cp-src-empty">Unknown source type.</div>';
  }

  function renderDocumentSource(c, idx) {
    const page = c.page_or_section != null ? c.page_or_section : "?";
    const bboxLabel = c.bbox
      ? "[" + c.bbox.map(roundOne).join(", ") + "]"
      : "—";
    return (
      sectionHeader("Document extraction", c.source_type, idx) +
      '<div class="cp-src-grid">' +
      kvRow("Document", c.source_id) +
      kvRow("Page", page) +
      kvRow("Field", c.field_or_chunk_id) +
      kvRow("Region", "<code>" + esc(bboxLabel) + "</code>") +
      "</div>" +
      claimBlock(c.claim) +
      quoteBlock(c.quote_or_value, "From the document") +
      pagePreview(c) +
      '<p class="cp-src-foot">Click-through to the original PDF with bbox overlay lands in Phase H2 (PDF.js).</p>'
    );
  }

  function renderFhirSource(c, idx) {
    const parts = (c.source_id || "").split("/");
    const resource = parts.length > 1 ? parts[0] : "Resource";
    const id = parts.length > 1 ? parts.slice(1).join("/") : c.source_id;
    return (
      sectionHeader("Chart resource", c.source_type, idx) +
      '<div class="cp-src-grid">' +
      kvRow("Resource", resource) +
      kvRow("ID", "<code>" + esc(id || "—") + "</code>") +
      kvRow("Field", "<code>" + esc(c.field_or_chunk_id || "—") + "</code>") +
      "</div>" +
      claimBlock(c.claim) +
      quoteBlock(c.quote_or_value, "Verbatim value")
    );
  }

  function renderGuidelineSource(c, idx) {
    const section = c.page_or_section || "(section)";
    return (
      sectionHeader("Clinical guideline", c.source_type, idx) +
      '<div class="cp-src-grid">' +
      kvRow("Source", c.source_id) +
      kvRow("Section", section) +
      kvRow("Chunk", "<code>" + esc(c.field_or_chunk_id || "—") + "</code>") +
      "</div>" +
      claimBlock(c.claim) +
      '<blockquote class="cp-src-quote cp-src-quote--guideline">' +
      esc(c.quote_or_value || "") +
      "</blockquote>"
    );
  }

  function sectionHeader(label, sourceType, idx) {
    return (
      '<div class="cp-src-banner cp-src-banner--' +
      esc(sourceType) +
      '">' +
      '<span class="cp-src-num">' +
      ((idx != null ? idx + 1 : 0) || "?") +
      "</span>" +
      '<span class="cp-src-kind">' +
      esc(label) +
      "</span>" +
      "</div>"
    );
  }

  function kvRow(k, v) {
    return (
      '<div class="cp-kv"><dt>' +
      esc(k) +
      "</dt><dd>" +
      v +
      "</dd></div>"
    );
  }

  function claimBlock(claim) {
    if (!claim) return "";
    return (
      '<div class="cp-src-claim">' +
      '<span class="cp-src-claim-eyebrow">Claim</span>' +
      "<p>" +
      esc(claim) +
      "</p></div>"
    );
  }

  function quoteBlock(text, eyebrow) {
    if (!text) return "";
    return (
      '<div class="cp-src-quote-wrap">' +
      '<span class="cp-src-quote-eyebrow">' +
      esc(eyebrow || "Quote") +
      "</span>" +
      '<blockquote class="cp-src-quote">' +
      esc(text) +
      "</blockquote>" +
      "</div>"
    );
  }

  // CSS-rendered "page silhouette" with a translucent rectangle drawn at
  // the bbox y-coordinates. Placeholder until Phase H2 wires PDF.js.
  function pagePreview(c) {
    if (!c.bbox) {
      return (
        '<div class="cp-page cp-page--no-bbox"><span>Region not available</span></div>'
      );
    }
    const PAGE_W = 1000;
    const PAGE_H = 1300;
    const x0 = clamp01(c.bbox[0] / PAGE_W);
    const y0 = clamp01(c.bbox[1] / PAGE_H);
    const x1 = clamp01(c.bbox[2] / PAGE_W);
    const y1 = clamp01(c.bbox[3] / PAGE_H);
    const left = (x0 * 100).toFixed(2);
    const top = (y0 * 100).toFixed(2);
    const width = Math.max(1.5, (x1 - x0) * 100).toFixed(2);
    const height = Math.max(0.6, (y1 - y0) * 100).toFixed(2);
    return (
      '<figure class="cp-page" aria-label="Approximate position of the cited region on the page">' +
      '<div class="cp-page-canvas">' +
      '<span class="cp-page-marker" style="left:' +
      left +
      "%;top:" +
      top +
      "%;width:" +
      width +
      "%;height:" +
      height +
      '%"></span>' +
      "</div>" +
      '<figcaption>Approximate position on page ' +
      (c.page_or_section != null ? esc(String(c.page_or_section)) : "?") +
      "</figcaption>" +
      "</figure>"
    );
  }

  function clamp01(n) {
    if (!isFinite(n)) return 0;
    if (n < 0) return 0;
    if (n > 1) return 1;
    return n;
  }
  function roundOne(n) {
    return Math.round(n * 10) / 10;
  }
  function truncate(s, n) {
    s = String(s || "");
    return s.length > n ? s.slice(0, n - 1) + "…" : s;
  }
  function esc(s) {
    return escapeHtml(String(s == null ? "" : s));
  }
  function renderInlineProse(text) {
    let html = escapeHtml(text);
    html = html.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    return html;
  }

  // ----- Demo mode --------------------------------------------------
  // ?cp_demo=1 (or window.CLINICAL_COPILOT_DEMO=true) injects a fixture
  // turn that exercises all three source types so the design can be
  // reviewed without needing the agent to emit W2 envelopes yet.

  const _demoParams = new URLSearchParams(window.location.search);
  const _demoMode =
    window.CLINICAL_COPILOT_DEMO === true ||
    _demoParams.get("cp_demo") === "1";
  if (_demoMode) {
    window.requestAnimationFrame(function () {
      setTimeout(function () {
        clearEmpty();
        appendTurn("user", {
          response: "What should I pay attention to with Maria today?",
        });
        appendTurn("agent", _demoEnvelope());
        scrollToLatest();
      }, 350);
    });
  }

  function _demoEnvelope() {
    return {
      verification_status: "verified",
      segments: [
        {
          kind: "agent_voice",
          text: "Maria's most recent lab from May 4 shows an LDL of ",
        },
        { kind: "cited_quote", text: "168 mg/dL", citation_id: 0 },
        {
          kind: "agent_voice",
          text:
            ", which is above the diagnostic threshold for diabetes-coexisting dyslipidemia. Her active medication list includes ",
        },
        {
          kind: "cited_quote",
          text: "metformin 1000 mg BID",
          citation_id: 1,
        },
        {
          kind: "agent_voice",
          text:
            ", but no statin is currently prescribed. The 2018 ACC/AHA cholesterol guideline recommends that ",
        },
        {
          kind: "cited_quote",
          text:
            "in adults 40–75 years of age with diabetes mellitus, regardless of estimated 10-year ASCVD risk, moderate-intensity statin therapy is indicated.",
          citation_id: 2,
        },
      ],
      citations: [
        {
          source_type: "document",
          source_id: "DocumentReference/lab-may4-lipid-panel",
          page_or_section: 1,
          field_or_chunk_id: "results[2].value",
          claim: "LDL 168 mg/dL on May 4 lipid panel",
          quote_or_value: "LDL Cholesterol     168 mg/dL    (H)   <100",
          bbox: [120, 540, 720, 580],
        },
        {
          source_type: "fhir",
          source_id: "MedicationRequest/med-metformin-active",
          page_or_section: null,
          field_or_chunk_id: "medicationCodeableConcept.text",
          claim: "Active prescription for metformin 1000 mg BID",
          quote_or_value: "Metformin HCl 1000 MG Oral Tablet",
        },
        {
          source_type: "guideline",
          source_id: "acc-aha-2018-cholesterol",
          page_or_section: "Recommendation 4.1",
          field_or_chunk_id: "chunk_acc-aha_diabetes_statin",
          claim:
            "ACC/AHA 2018 recommends moderate-intensity statin for adults 40–75 with diabetes",
          quote_or_value:
            "In adults 40 to 75 years of age with diabetes mellitus, regardless of estimated 10-year ASCVD risk, moderate-intensity statin therapy is indicated.",
        },
      ],
      gaps: [],
      failure_reasons: [],
    };
  }
})();
