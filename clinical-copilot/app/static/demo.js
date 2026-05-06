// Clinical Co-Pilot demo — two-pane drawer UI (Architecture §4).
//
// Left pane: patient chart card — rendered from /demo/patient-record on
// patient select. Mirrors what OpenEMR's record dashboard would show.
// Right pane: co-pilot drawer — conversation thread + composer + quick
// actions. Multi-turn state held by the server's H.4 checkpointer keyed
// on a per-tab session_id.

(function () {
  const $patient = document.getElementById("patient");
  const $record = document.getElementById("record");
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

  // ---------- Panel load ----------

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
      // Auto-load the first patient's chart.
      loadPatientRecord($patient.value);
    })
    .catch((err) => {
      $patient.innerHTML = "";
      const opt = document.createElement("option");
      opt.textContent = "Failed to load panel: " + err;
      opt.disabled = true;
      $patient.appendChild(opt);
    });

  $patient.addEventListener("change", () => {
    loadPatientRecord($patient.value);
    // New patient = new conversation. Rotate the session so prior
    // turns about a different patient don't bleed in.
    sessionId = newSessionId();
    renderSessionId();
    $thread.innerHTML = "";
  });

  // ---------- Patient chart card ----------

  function loadPatientRecord(patientUuid) {
    if (!patientUuid) return;
    $record.innerHTML = '<div class="record-empty">Loading chart…</div>';
    fetch("/demo/patient-record?patient_uuid=" + encodeURIComponent(patientUuid))
      .then((r) => r.json())
      .then(renderPatientRecord)
      .catch((err) => {
        $record.innerHTML =
          '<div class="record-empty">Failed to load chart: ' +
          escapeHtml(String(err)) +
          "</div>";
      });
  }

  function renderPatientRecord(data) {
    $record.innerHTML = "";

    // Headline
    const headline = document.createElement("div");
    headline.className = "record-headline";
    const p = data.patient || {};
    const name = p.name || "(unknown patient)";
    const dob = p.birth_date ? "DOB " + p.birth_date : "";
    const sex = p.gender || "";
    headline.innerHTML =
      '<span class="name">' +
      escapeHtml(name) +
      "</span>" +
      (sex ? '<span class="meta">' + escapeHtml(sex) + "</span>" : "") +
      (dob ? '<span class="meta">' + escapeHtml(dob) + "</span>" : "");
    $record.appendChild(headline);

    // Medications
    $record.appendChild(
      cardList(
        "Active medications",
        (data.medications || []).map((m) => ({
          name: m.medication || "(unnamed medication)",
          meta:
            (m.dosage ? "Dosage: " + m.dosage : "") +
            (m.authored_on
              ? (m.dosage ? " · " : "") + "Started: " + m.authored_on
              : "") +
            (m.status ? " · " + m.status : ""),
        })),
        "No active medications on file.",
      ),
    );

    // Allergies
    $record.appendChild(
      cardList(
        "Allergies",
        (data.allergies || []).map((a) => ({
          name: a.substance || "(unnamed allergen)",
          meta:
            (a.reaction ? "Reaction: " + a.reaction : "") +
            (a.criticality
              ? (a.reaction ? " · " : "") + "Criticality: " + a.criticality
              : "") +
            (a.clinical_status
              ? " · " + a.clinical_status
              : ""),
        })),
        "No allergies on file.",
      ),
    );

    // Labs
    $record.appendChild(
      cardList(
        "Recent labs",
        (data.labs || []).map((o) => ({
          name: o.display || o.code || "(unnamed lab)",
          meta:
            (o.value || "") +
            (o.unit ? " " + o.unit : "") +
            (o.effective_date ? "  ·  " + shortDate(o.effective_date) : ""),
        })),
        "No recent labs on file.",
      ),
    );

    // Vitals
    $record.appendChild(
      cardList(
        "Vitals",
        (data.vitals || []).map((o) => ({
          name: o.display || o.code || "(unnamed vital)",
          meta:
            (o.value || "") +
            (o.unit ? " " + o.unit : "") +
            (o.effective_date ? "  ·  " + shortDate(o.effective_date) : ""),
        })),
        "No vitals on file.",
      ),
    );
  }

  function cardList(title, items, emptyMsg) {
    const wrap = document.createElement("section");
    wrap.className = "record-card";
    const h = document.createElement("h3");
    h.textContent = title;
    wrap.appendChild(h);
    if (!items || items.length === 0) {
      const e = document.createElement("div");
      e.className = "record-empty-section";
      e.textContent = emptyMsg;
      wrap.appendChild(e);
      return wrap;
    }
    const ul = document.createElement("ul");
    items.forEach((it) => {
      const li = document.createElement("li");
      const n = document.createElement("div");
      n.className = "name";
      n.textContent = it.name;
      li.appendChild(n);
      if (it.meta) {
        const m = document.createElement("div");
        m.className = "meta";
        m.textContent = it.meta;
        li.appendChild(m);
      }
      ul.appendChild(li);
    });
    wrap.appendChild(ul);
    return wrap;
  }

  function shortDate(s) {
    // "2026-01-15T10:00:00Z" -> "2026-01-15"
    if (!s) return "";
    const m = String(s).match(/^\d{4}-\d{2}-\d{2}/);
    return m ? m[0] : s;
  }

  // ---------- Quick actions ----------

  document.querySelectorAll(".quick-actions [data-query]").forEach((btn) => {
    btn.addEventListener("click", () => {
      $query.value = btn.dataset.query;
      $form.requestSubmit();
    });
  });

  // ---------- Submit a query ----------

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
      scrollToLatest();
    }
  });

  // ---------- New session button ----------

  $reset.addEventListener("click", () => {
    sessionId = newSessionId();
    renderSessionId();
    $thread.innerHTML = "";
    scrollToLatest();
  });

  // ---------- Helpers ----------

  function setBusy(busy) {
    $send.disabled = busy;
    $send.innerHTML = busy ? '<span class="spinner"></span>Thinking…' : "Send";
  }

  function scrollToLatest() {
    window.requestAnimationFrame(function () {
      $thread.scrollTop = $thread.scrollHeight;
    });
  }

  function appendTurn(kind, payload) {
    const wrap = document.createElement("article");
    wrap.className = "turn " + kind;

    const label = document.createElement("div");
    label.className = "turn-label";
    if (kind === "user") {
      label.textContent = "Physician";
    } else {
      label.appendChild(document.createTextNode("Co-Pilot"));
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
    body.innerHTML = renderProse(payload.response || "(no response)");
    wrap.appendChild(body);

    if (kind === "agent" && payload.gaps && payload.gaps.length > 0) {
      const gaps = document.createElement("div");
      gaps.className = "gaps";
      gaps.textContent =
        "Some data unavailable: " +
        payload.gaps
          .map((g) => {
            const source = g.tool_name || g.section || g.resource_type || "source";
            const reason = g.reason || g.failure_reason || "unavailable";
            return source + " (" + reason + ")";
          })
          .join("; ");
      wrap.appendChild(gaps);
    }

    if (kind === "agent" && payload.citations && payload.citations.length > 0) {
      const cites = document.createElement("div");
      cites.className = "citations";
      payload.citations.forEach((c) => {
        const tag = document.createElement("span");
        tag.className = "citation-chip";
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
      console.info("Clinical Co-Pilot verification notes", payload.failure_reasons);
    }

    $thread.appendChild(wrap);
    scrollToLatest();
  }

  function chipLabel(c) {
    // Compact label like "Observation:obs-a1c" → "Observation:obs-a1c"
    // (truncate the patient-uuid suffix if present, since every chip would
    // otherwise share it).
    const id = (c.resource_id || "").split("-").slice(0, 2).join("-");
    return c.resource_type + ":" + id;
  }

  // ---------- Lightweight markdown rendering ----------
  //
  // The LLM occasionally emits **bold** for section headers ("Active
  // medications:", "Allergies:") even though we tell it not to use
  // markdown. Render those as <strong> rather than literal asterisks.
  // Also linkify newlines.

  function renderProse(text) {
    let html = escapeHtml(text);
    // **bold**
    html = html.replace(
      /\*\*([^*]+)\*\*/g,
      '<strong>$1</strong>',
    );
    // Newlines -> <br> (preserve paragraph spacing in the chat bubble)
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
