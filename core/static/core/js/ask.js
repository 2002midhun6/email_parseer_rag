(() => {
  const form = document.getElementById("ask-form");
  const box = document.getElementById("question");
  const btn = document.getElementById("ask-btn");
  const statusEl = document.getElementById("ask-status");
  const out = document.getElementById("result");

  // Build DOM nodes with textContent only: model output is never interpreted as HTML.
  const el = (tag, opts = {}, ...kids) => {
    const n = document.createElement(tag);
    if (opts.cls) n.className = opts.cls;
    if (opts.text !== undefined) n.textContent = opts.text;
    kids.flat().forEach(k => k && n.appendChild(k));
    return n;
  };

  const STATUS = {
    answered: "Answered", partially_answered: "Partially answered",
    unsupported: "Not supported by the sources", failed: "Failed",
  };

  function sourceLabel(ev) {
    if (ev.email_message) {
      const m = ev.email_message;
      return `Email message ${m.chronological_index + 1}${m.is_latest ? " (latest)" : ""} · ${m.sender} · ${m.sent}`;
    }
    const pages = ev.pages && ev.pages.length ? `p. ${ev.pages.join(", ")}` : "";
    const section = ev.section_path && ev.section_path.length ? ev.section_path.join(" › ") : "";
    return [ev.kind, pages, section].filter(Boolean).join(" · ");
  }

  function render(r) {
    out.replaceChildren();
    const evById = Object.fromEntries((r.evidence || []).map(e => [e.evidence_id, e]));
    const v = r.verification || {};

    const head = el("div", { cls: "card" },
      el("p", {}, el("span", { cls: `badge ${r.status}`, text: STATUS[r.status] || r.status }),
        el("span", { cls: "muted", text: `  ${r.llm_model} · ${(r.latency_ms / 1000).toFixed(1)} s` })),
      el("p", { cls: "muted", text: `Q: ${r.question}` }),
      el("p", { cls: "answer", text: r.answer || r.error || "(no answer)" }));
    if (r.error) head.appendChild(el("p", { cls: "error", text: r.error }));
    const idx = (r.usage || {}).index;
    if (idx && idx.state !== "ready") {
      head.appendChild(el("p", { cls: "notice", text: `Index state when asked: ${idx.message}` }));
    }
    if (v.issues && v.issues.length) {
      head.appendChild(el("div", { cls: "notice" }, el("strong", { text: "Verification issues" }),
        el("ul", {}, v.issues.map(i => el("li", { text: i })))));
    } else if (r.status !== "failed" && r.claims && r.claims.length) {
      head.appendChild(el("p", { cls: "success", text: "✓ All citations, quoted values and calculations checked." }));
    }
    out.appendChild(head);

    if (r.claims && r.claims.length) {
      const rows = r.claims.map((c, i) => {
        const chk = (v.claims || [])[i];
        return el("tr", {},
          el("td", { text: c.text }),
          el("td", { text: c.kind }),
          el("td", {}, ...(c.evidence_ids || []).map(id =>
            el("div", { cls: "cite", text: `${id}: ${evById[id] ? sourceLabel(evById[id]) : "unknown"}` }))),
          el("td", { text: chk ? (chk.ok ? "✓" : "✗ " + chk.problems.join("; ")) : "" }));
      });
      out.appendChild(el("div", { cls: "card scroll" }, el("strong", { text: "Claims and sources" }),
        el("table", {}, el("tr", {}, ["Claim", "Type", "Source", "Check"].map(h => el("th", { text: h }))), rows)));
    }

    if (r.calculations && r.calculations.length) {
      const rows = r.calculations.map((c, i) => {
        const chk = (v.calculations || [])[i] || {};
        return el("tr", {},
          el("td", { text: c.description }),
          el("td", { text: c.operands.map(o => `${o.label} = ${o.value} [${o.evidence_id}]`).join("; ") }),
          el("td", { text: c.result }),
          el("td", { text: chk.python_result ?? "—" }),
          el("td", { text: chk.ok ? "✓" : "✗ " + (chk.problems || []).join("; ") }));
      });
      out.appendChild(el("div", { cls: "card scroll" }, el("strong", { text: "Calculations (recomputed in Python)" }),
        el("table", {}, el("tr", {}, ["What", "Operands", "Model result", "Python result", "Check"]
          .map(h => el("th", { text: h }))), rows)));
    }

    if (r.missing_information && r.missing_information.length) {
      out.appendChild(el("div", { cls: "card" }, el("strong", { text: "Not supported / missing" }),
        el("ul", {}, r.missing_information.map(m => el("li", { text: m })))));
    }

    if (r.evidence && r.evidence.length) {
      const items = r.evidence.map(e => el("details", { cls: "evidence" },
        el("summary", { text: `${e.evidence_id} · ${sourceLabel(e)}${e.uncertain ? " · uncertain reading" : ""}` }),
        el("pre", { cls: "body-text", text: e.text })));
      out.appendChild(el("div", { cls: "card" }, el("strong", { text: `Retrieved evidence (${r.evidence.length})` }), items));
    }
  }

  // ---- live index status: poll while the worker is still indexing ----
  const idxBox = document.getElementById("index-status");
  function showIndex(s) {
    idxBox.className = `index-status ${s.state}`;
    idxBox.dataset.state = s.state;
    const badge = document.getElementById("index-badge");
    badge.className = `badge ${s.state}`;
    badge.textContent = { indexing: "Indexing", ready: "Ready", ready_with_gaps: "Ready with gaps" }[s.state] || s.state;
    document.getElementById("index-message").textContent = s.message;
  }
  async function poll() {
    if (idxBox.dataset.state !== "indexing") return;
    try {
      const resp = await fetch(idxBox.dataset.url);
      if (resp.ok) showIndex(await resp.json());
    } catch (e) { /* try again next tick */ }
    if (idxBox.dataset.state === "indexing") setTimeout(poll, 5000);
  }
  setTimeout(poll, 5000);

  async function ask(q, allowIncomplete = false) {
    btn.disabled = true;
    statusEl.textContent = "Searching and answering… this can take 10–30 s.";
    try {
      const resp = await fetch(form.dataset.url, {
        method: "POST",
        headers: { "Content-Type": "application/json",
                   "X-CSRFToken": form.querySelector("[name=csrfmiddlewaretoken]").value },
        body: JSON.stringify({ question: q, allow_incomplete: allowIncomplete }),
      });
      const data = await resp.json();
      if (data.index) showIndex(data.index);
      if (data.result) render(data.result);
      else if (data.can_ask_anyway) {
        const anyway = el("button", { cls: "btn", text: "Ask anyway (answer may be incomplete)" });
        anyway.type = "button";
        anyway.addEventListener("click", () => ask(q, true));
        out.replaceChildren(el("div", { cls: "notice" },
          el("p", { text: `Not answered yet. ${data.error}` }), anyway));
      }
      else out.replaceChildren(el("p", { cls: "error", text: data.error || "Request failed." }));
      statusEl.textContent = "";
    } catch (e) {
      statusEl.textContent = "";
      out.replaceChildren(el("p", { cls: "error", text: `Network error: ${e.message}` }));
    } finally {
      btn.disabled = false;
    }
  }

  form.addEventListener("submit", ev => {
    ev.preventDefault();
    const q = box.value.trim();
    if (q) ask(q);
  });
  document.querySelectorAll(".link-q").forEach(b => b.addEventListener("click", () => {
    box.value = b.dataset.q;
    ask(b.dataset.q);
  }));
})();
