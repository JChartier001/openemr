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
  let sourceImageUrl = null;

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
        $query.value = preVisitBriefQuery();
        $form.requestSubmit();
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
      scrollToLatest();
    });
  }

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
    const query = preVisitBriefQuery();
    appendTurn("agent", {
      response: "Loading pre-visit brief…",
      verification_status: "pending",
      citations: [],
      failure_reasons: [],
      gaps: [],
    });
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
        resp = await postChat(query);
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
  }

  function preVisitBriefQuery() {
    return ctx.encounterId
      ? "Give me the pre-visit brief for this encounter."
      : "Give me the pre-visit brief.";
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
    const wrap = document.createElement("article");
    wrap.className = "cp-turn " + kind;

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
    body.innerHTML = renderProse(
      payload.response || "(no response)",
      kind === "agent" ? payload.citations || [] : [],
    );
    body.querySelectorAll(".cp-inline-source-button").forEach(function (button) {
      button.addEventListener("click", function () {
        const index = Number(button.dataset.citationIndex);
        const citation = payload.citations && payload.citations[index];
        if (citation) {
          openSourceCitation(citation);
        }
      });
    });
    wrap.appendChild(body);

    if (kind === "agent" && payload.gaps && payload.gaps.length > 0) {
      const gaps = document.createElement("div");
      gaps.className = "cp-gaps";
      gaps.textContent =
        "Some data unavailable: " +
        payload.gaps
          .map(function (g) {
            const source = g.tool_name || g.section || g.resource_type || "source";
            const reason = g.reason || g.failure_reason || "unavailable";
            return source + " (" + reason + ")";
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

    const bottomCitations =
      kind === "agent"
        ? bottomCitationsForResponse(
            payload.response || "",
            payload.citations || [],
          )
        : [];
    if (bottomCitations.length > 0) {
      const cites = document.createElement("div");
      cites.className = "cp-citations";
      bottomCitations.forEach(function (c) {
        const tag = isDocumentSourceCitation(c)
          ? document.createElement("button")
          : document.createElement("span");
        tag.className = isDocumentSourceCitation(c)
          ? "cp-chip cp-chip-source"
          : "cp-chip";
        if (tag.tagName === "BUTTON") {
          tag.type = "button";
          tag.addEventListener("click", function () {
            openSourceCitation(c);
          });
        }
        tag.textContent = chipLabel(c);
        tag.title =
          c.resource_type +
          "/" +
          c.resource_id +
          " — " +
          (c.field || "") +
          (c.value ? " — " + c.value : "");
        cites.appendChild(tag);
      });
      wrap.appendChild(cites);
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
          o.display || o.code,
          o.value,
          o.unit,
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
          o.display || o.code,
          o.value,
          o.unit,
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
      return value;
    }
    const text = String(value);
    const match = text.match(/^(\d{4}-\d{2}-\d{2})/);
    return match ? match[1] : text;
  }

  function chipLabel(c) {
    if (c.section) return c.section + ":" + c.resource_type;
    const id = (c.resource_id || "").split("-").slice(0, 2).join("-");
    return c.resource_type + ":" + id;
  }

  function isDocumentSourceCitation(c) {
    return Boolean(
      c &&
        c.resource_type === "DocumentReference" &&
        c.resource_id &&
        c.page &&
        Array.isArray(c.bbox) &&
        c.bbox.length === 4,
    );
  }

  async function openSourceCitation(citation) {
    const viewer = getSourceViewer();
    const stage = viewer.querySelector(".cp-source-stage");
    const img = viewer.querySelector(".cp-source-image");
    const box = viewer.querySelector(".cp-source-box");
    const status = viewer.querySelector(".cp-source-status");
    const title = viewer.querySelector(".cp-source-title");
    title.textContent = chipLabel(citation) + " · page " + citation.page;
    status.textContent = "Loading source page…";
    box.hidden = true;
    viewer.hidden = false;

    try {
      const params = new URLSearchParams({
        patient_uuid: ctx.patientUuid,
        document_reference_id: citation.resource_id,
        page: String(citation.page),
      });
      const resp = await fetch(
        ctx.agentBaseUrl + "/documents/source/page?" + params.toString(),
        {
          method: "GET",
          credentials: "include",
          headers: authHeaders(),
        },
      );
      if (!resp.ok) {
        status.textContent = "Source page could not be loaded.";
        return;
      }
      const blob = await resp.blob();
      if (sourceImageUrl) {
        URL.revokeObjectURL(sourceImageUrl);
      }
      sourceImageUrl = URL.createObjectURL(blob);
      img.onload = function () {
        const canvas = viewer.querySelector(".cp-source-canvas") || stage;
        positionSourceBox(stage, canvas, img, box, citation.bbox);
        status.textContent = citation.value || citation.claim || "Source highlighted.";
      };
      img.src = sourceImageUrl;
    } catch (_err) {
      status.textContent = "Source page could not be loaded.";
    }
  }

  function getSourceViewer() {
    let viewer = drawer.querySelector(".cp-source-viewer");
    if (viewer) {
      return viewer;
    }
    viewer = document.createElement("section");
    viewer.className = "cp-source-viewer";
    viewer.hidden = true;
    viewer.innerHTML =
      '<div class="cp-source-head">' +
      '<div class="cp-source-title">Source</div>' +
      '<button type="button" class="cp-source-close" aria-label="Close source">×</button>' +
      "</div>" +
      '<div class="cp-source-stage">' +
      '<div class="cp-source-canvas">' +
      '<img class="cp-source-image" alt="Source document page">' +
      '<div class="cp-source-box" hidden></div>' +
      "</div>" +
      "</div>" +
      '<div class="cp-source-status"></div>';
    viewer
      .querySelector(".cp-source-close")
      .addEventListener("click", function () {
        viewer.hidden = true;
      });
    drawer.insertBefore(viewer, drawer.querySelector(".cp-composer"));
    return viewer;
  }

  function positionSourceBox(stage, canvas, img, box, bbox) {
    const normalized = normalizeSourceBbox(bbox, img);
    const x1 = clamp(normalized[0], 0, 1);
    const y1 = clamp(normalized[1], 0, 1);
    const x2 = clamp(normalized[2], x1, 1);
    const y2 = clamp(normalized[3], y1, 1);
    const width = canvas.clientWidth || img.clientWidth;
    const height = canvas.clientHeight || img.clientHeight;
    box.style.left = x1 * width + "px";
    box.style.top = y1 * height + "px";
    box.style.width = (x2 - x1) * width + "px";
    box.style.height = (y2 - y1) * height + "px";
    box.hidden = false;
    stage.scrollTop = Math.max(0, y1 * height - stage.clientHeight * 0.35);
    stage.scrollLeft = Math.max(0, x1 * width - stage.clientWidth * 0.2);
  }

  function normalizeSourceBbox(bbox, img) {
    const values = bbox.map(function (value) {
      return Number(value);
    });
    if (
      values.some(function (value) {
        return value > 1;
      }) &&
      img.naturalWidth > 0 &&
      img.naturalHeight > 0
    ) {
      return [
        values[0] / img.naturalWidth,
        values[1] / img.naturalHeight,
        values[2] / img.naturalWidth,
        values[3] / img.naturalHeight,
      ];
    }
    return values;
  }

  function clamp(value, min, max) {
    if (!Number.isFinite(value)) {
      return min;
    }
    return Math.max(min, Math.min(max, value));
  }

  function renderProse(text, citations) {
    let html = escapeHtml(text);
    html = html.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    html = html.replace(
      /\[\[([A-Za-z0-9_.:-]+)\]\]/g,
      function (_match, label) {
        return inlineSourceHtml(label, citations || []);
      },
    );
    html = html.replace(/\n/g, "<br>");
    return html;
  }

  function inlineSourceHtml(label, citations) {
    const citationIndex = citationIndexForInlineLabel(label, citations);
    if (citationIndex >= 0 && isDocumentSourceCitation(citations[citationIndex])) {
      return (
        '<button type="button" class="cp-inline-source cp-inline-source-button" ' +
        'data-citation-index="' +
        citationIndex +
        '">' +
        escapeHtml(label) +
        "</button>"
      );
    }
    return '<span class="cp-inline-source">' + escapeHtml(label) + "</span>";
  }

  function bottomCitationsForResponse(response, citations) {
    if (!citations || citations.length === 0) {
      return [];
    }
    const inlineLabels = inlineLabelsInResponse(response);
    if (inlineLabels.size === 0) {
      return citations;
    }
    return citations.filter(function (citation) {
      return !citationHasInlineLabel(citation, inlineLabels);
    });
  }

  function inlineLabelsInResponse(response) {
    const labels = new Set();
    String(response || "").replace(
      /\[\[([A-Za-z0-9_.:-]+)\]\]/g,
      function (_match, label) {
        labels.add(String(label).toLowerCase());
        return _match;
      },
    );
    return labels;
  }

  function citationHasInlineLabel(citation, inlineLabels) {
    return inlineCitationLabels(citation).some(function (label) {
      return inlineLabels.has(String(label).toLowerCase());
    });
  }

  function citationIndexForInlineLabel(label, citations) {
    const normalizedLabel = String(label || "").toLowerCase();
    for (let i = 0; i < citations.length; i += 1) {
      const aliases = inlineCitationLabels(citations[i]).map(function (value) {
        return value.toLowerCase();
      });
      if (aliases.indexOf(normalizedLabel) !== -1) {
        return i;
      }
    }
    return -1;
  }

  function inlineCitationLabels(citation) {
    if (!citation) {
      return [];
    }
    const labels = [];
    if (citation.section) {
      labels.push(String(citation.section));
    }
    if (citation.resource_type) {
      labels.push(String(citation.resource_type));
    }
    if (citation.resource_type && citation.resource_id) {
      const resourceType = String(citation.resource_type);
      const resourceId = String(citation.resource_id);
      labels.push(resourceType + ":" + resourceId);
      labels.push(resourceType + ":" + resourceId.slice(0, 8));
      labels.push(resourceType + ":" + resourceId.split("-").slice(0, 2).join("-"));
    }
    return labels;
  }

  function escapeHtml(s) {
    return String(s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }
})();
