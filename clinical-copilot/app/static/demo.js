// Clinical Co-Pilot demo — single-file front-end (BUILD_PLAN §H.6).
//
// Three flows:
//   1. On load: GET /demo/panel populates the patient <select>.
//   2. On submit: POST /demo/chat with {patient_uuid, query, session_id}.
//   3. On "New session": rotate session_id so multi-turn context resets.

(function () {
  const $patient = document.getElementById("patient");
  const $thread = document.getElementById("thread");
  const $form = document.getElementById("composer");
  const $query = document.getElementById("query");
  const $send = document.getElementById("send");
  const $reset = document.getElementById("reset");
  const $sessionId = document.getElementById("session-id");

  let sessionId = newSessionId();
  renderSessionId();

  function newSessionId() {
    return "demo-" + Math.random().toString(36).slice(2, 10);
  }

  function renderSessionId() {
    $sessionId.textContent = "session: " + sessionId;
  }

  // ---- Panel load -------------------------------------------------------

  fetch("/demo/panel")
    .then((r) => r.json())
    .then((data) => {
      $patient.innerHTML = "";
      if (!data.panel || data.panel.length === 0) {
        const opt = document.createElement("option");
        opt.textContent = "No panel patients found for physician 6";
        opt.disabled = true;
        $patient.appendChild(opt);
        return;
      }
      data.panel.forEach((p) => {
        const opt = document.createElement("option");
        opt.value = p.patient_uuid;
        opt.textContent = p.label || p.patient_uuid;
        $patient.appendChild(opt);
      });
      $patient.disabled = false;
    })
    .catch((err) => {
      $patient.innerHTML = "";
      const opt = document.createElement("option");
      opt.textContent = "Failed to load panel: " + err;
      opt.disabled = true;
      $patient.appendChild(opt);
    });

  // ---- Submit a query ---------------------------------------------------

  $form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const patientUuid = $patient.value;
    const query = $query.value.trim();
    if (!patientUuid || !query) return;

    appendTurn("user", { response: query });
    $query.value = "";
    setBusy(true);

    try {
      const resp = await fetch("/demo/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          patient_uuid: patientUuid,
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

  // ---- New session button ----------------------------------------------

  $reset.addEventListener("click", () => {
    sessionId = newSessionId();
    renderSessionId();
    $thread.innerHTML = "";
  });

  // ---- Helpers ---------------------------------------------------------

  function setBusy(busy) {
    $send.disabled = busy;
    $send.innerHTML = busy ? '<span class="spinner"></span>Thinking…' : "Send";
  }

  function appendTurn(kind, payload) {
    const wrap = document.createElement("article");
    wrap.className = "turn " + kind;

    const label = document.createElement("div");
    label.className = "turn-label";
    if (kind === "user") {
      label.textContent = "Physician";
    } else {
      label.appendChild(document.createTextNode("Agent"));
      const status = (payload.verification_status || "").toLowerCase();
      if (status) {
        const badge = document.createElement("span");
        badge.className = "badge " + status;
        badge.textContent = status;
        label.appendChild(badge);
      }
    }
    wrap.appendChild(label);

    const body = document.createElement("div");
    body.className = "turn-body";
    body.textContent = payload.response || "(no response)";
    wrap.appendChild(body);

    if (kind === "agent" && payload.gaps && payload.gaps.length > 0) {
      const gaps = document.createElement("div");
      gaps.className = "gaps";
      gaps.textContent =
        "Some data unavailable: " +
        payload.gaps
          .map((g) => g.tool_name + " (" + g.reason + ")")
          .join("; ");
      wrap.appendChild(gaps);
    }

    if (kind === "agent" && payload.citations && payload.citations.length > 0) {
      const cites = document.createElement("div");
      cites.className = "citations";
      payload.citations.forEach((c) => {
        const tag = document.createElement("span");
        tag.className = "citation";
        tag.textContent = c.resource_type + "/" + c.resource_id;
        tag.title = c.field + " — " + (c.value || "");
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
      f.className = "failures";
      const isBlocked = (payload.verification_status || "").toLowerCase() === "blocked";
      const label = isBlocked
        ? "Why the AI's draft was rejected (you're seeing source data instead): "
        : "Verification notes: ";
      f.textContent = label + payload.failure_reasons.join(" | ");
      wrap.appendChild(f);
    }

    $thread.appendChild(wrap);
  }
})();
