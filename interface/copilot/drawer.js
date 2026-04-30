// Clinical Co-Pilot drawer — embedded in OpenEMR's Medical Record
// Dashboard. Reads patient context from window.CLINICAL_COPILOT_CONTEXT
// (injected by demographics.php) and talks to the deployed agent via
// fetch(). Phase 1 routes through /demo/chat (auth-bypassed).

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

  const $thread = drawer.querySelector(".cp-thread");
  const $form = drawer.querySelector(".cp-composer");
  const $query = drawer.querySelector(".cp-query");
  const $send = drawer.querySelector(".cp-send");
  const $reset = drawer.querySelector(".cp-reset");
  const $close = drawer.querySelector(".cp-close");

  // Session ID is patient + day so multi-turn checkpointer keeps
  // state for one physician/patient encounter.
  const today = new Date().toISOString().slice(0, 10);
  let sessionId =
    "openemr-" + (ctx.pid || "x") + "-" + today + "-" + randSuffix();

  function randSuffix() {
    return Math.random().toString(36).slice(2, 8);
  }

  // ---------- Open / close ----------

  function openDrawer() {
    drawer.classList.add("open");
    toggle.style.display = "none";
  }
  function closeDrawer() {
    drawer.classList.remove("open");
    toggle.style.display = "";
  }

  toggle.addEventListener("click", openDrawer);
  if ($close) $close.addEventListener("click", closeDrawer);

  // Auto-open after the dashboard has rendered.
  window.requestAnimationFrame(function () {
    setTimeout(openDrawer, 200);
  });

  // ---------- Quick actions ----------

  drawer.querySelectorAll(".cp-quick-actions [data-query]").forEach(function (
    btn,
  ) {
    btn.addEventListener("click", function () {
      $query.value = btn.dataset.query;
      $form.requestSubmit();
    });
  });

  if ($reset) {
    $reset.addEventListener("click", function () {
      sessionId =
        "openemr-" + (ctx.pid || "x") + "-" + today + "-" + randSuffix();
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
    $query.value = "";
    setBusy(true);

    try {
      const resp = await fetch(ctx.agentBaseUrl + "/demo/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          patient_uuid: ctx.patientUuid,
          query: query,
          session_id: sessionId,
        }),
      });
      if (!resp.ok) {
        const text = await resp.text();
        appendTurn("agent", {
          response: "Error: " + resp.status + " — " + text,
          verification_status: "blocked",
          citations: [],
          failure_reasons: [text],
          gaps: [],
        });
        return;
      }
      const data = await resp.json();
      appendTurn("agent", data);
    } catch (err) {
      appendTurn("agent", {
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

  function clearEmpty() {
    const empty = $thread.querySelector(".cp-empty");
    if (empty) empty.remove();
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
      label.textContent = "Physician";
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

    if (
      kind === "agent" &&
      payload.failure_reasons &&
      payload.failure_reasons.length > 0
    ) {
      const f = document.createElement("div");
      f.className = "cp-failures";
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

  function chipLabel(c) {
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
