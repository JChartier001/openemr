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
      $thread.scrollTop = $thread.scrollHeight;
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
      $thread.scrollTop = $thread.scrollHeight;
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
    body.innerHTML = renderProse(payload.response || "(no response)");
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

    if (kind === "agent" && payload.citations && payload.citations.length > 0) {
      const cites = document.createElement("div");
      cites.className = "cp-citations";
      payload.citations.forEach(function (c) {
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
      const f = document.createElement("div");
      f.className = "cp-failures";
      if (hasFailureReason(payload, "summary_answer_llm_unavailable")) {
        f.textContent =
          "Follow-up generation is unavailable. The fresh chart summary is still available above.";
        wrap.appendChild(f);
        $thread.appendChild(wrap);
        return;
      }
      const isBlocked =
        (payload.verification_status || "").toLowerCase() === "blocked";
      const prefix = isBlocked
        ? "Why the AI's draft was rejected (showing source data instead): "
        : "Verification notes: ";
      f.textContent = prefix + payload.failure_reasons.join(" | ");
      wrap.appendChild(f);
    }

    $thread.appendChild(wrap);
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
})();
