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

  // "p. 12", "pp. 228–229" (consecutive) or "pp. 98, 100, 101"
  function pagesLabel(pages) {
    const ps = [...new Set((pages || []).map(Number))].sort((a, b) => a - b);
    if (!ps.length) return "";
    if (ps.length === 1) return `p. ${ps[0]}`;
    const consecutive = ps.every((n, i) => i === 0 || n === ps[i - 1] + 1);
    return consecutive ? `pp. ${ps[0]}–${ps[ps.length - 1]}` : `pp. ${ps.join(", ")}`;
  }

  // Short text for an inline chip: where the statement comes from.
  // "p. 144 (printed 143)" when the number printed on the page differs from the PDF page
  function pageRef(ev) {
    const where = pagesLabel(ev.pages);
    const printed = [...new Set((ev.printed_pages || []).map(Number))].sort((a, b) => a - b);
    if (!where || !printed.length || printed.join() === (ev.pages || []).map(Number).sort((a, b) => a - b).join()) return where;
    const p = printed.length === 1 ? printed[0] : `${printed[0]}–${printed[printed.length - 1]}`;
    return `${where} (printed ${p})`;
  }

  function shortLabel(ev) {
    if (ev.email_message) {
      const m = ev.email_message;
      return `Email ${m.chronological_index + 1}${m.is_latest ? " · latest" : ""}`;
    }
    const where = pageRef(ev) || "document";
    return ev.kind === "table" ? `${where} · table` : where;
  }

  function sourceLabel(ev) {
    if (ev.email_message) {
      const m = ev.email_message;
      return `Email message ${m.chronological_index + 1}${m.is_latest ? " (latest)" : ""} · ${m.sender} · ${m.sent}`;
    }
    const section = ev.section_path && ev.section_path.length ? ev.section_path.join(" › ") : "";
    return ["Financial document", ev.kind, pageRef(ev), section].filter(Boolean).join(" · ");
  }

  const CITE_RE = /\[(E\d+(?:\s*,\s*E\d+)*)\]/g;          // [E3] or [E3, E8]
  const citedIn = text => [...(text || "").matchAll(CITE_RE)].flatMap(m => m[1].split(/\s*,\s*/));

  function openEvidence(id) {
    const d = document.getElementById(`ev-${id}`);
    if (!d) return;
    d.open = true;
    d.scrollIntoView({ behavior: "smooth", block: "center" });
    d.classList.remove("flash");
    void d.offsetWidth;                                    // restart the highlight animation
    d.classList.add("flash");
  }

  function chip(id, evById) {
    const ev = evById[id];
    const b = el("button", { cls: `cite-chip${ev ? (ev.email_message ? " email" : " doc") : " unknown"}${ev && ev.uncertain ? " uncertain" : ""}`,
                             text: ev ? shortLabel(ev) : `unknown source ${id}` });
    b.type = "button";
    b.title = ev ? `${id} · ${sourceLabel(ev)}${ev.uncertain ? " · contains uncertain OCR readings" : ""}\nClick to see the exact text`
                 : `${id} was not among the retrieved evidence`;
    if (ev) b.addEventListener("click", () => openEvidence(id));
    return b;
  }

  // Answer text with each [E#] replaced by a readable, clickable source chip.
  function answerWithChips(text, evById) {
    const p = el("p", { cls: "answer" });
    let last = 0;
    for (const m of (text || "").matchAll(CITE_RE)) {
      if (m.index > last) p.appendChild(document.createTextNode(text.slice(last, m.index)));
      m[1].split(/\s*,\s*/).forEach(id => p.appendChild(chip(id, evById)));
      last = m.index + m[0].length;
    }
    if (last < (text || "").length) p.appendChild(document.createTextNode(text.slice(last)));
    return p;
  }

  function groundingText(chk) {
    if (!chk.document_pages || !chk.document_pages.length) return chk.grounding === "email" ? "email only" : "—";
    const ev = { pages: chk.document_pages, printed_pages: chk.printed_pages };
    return pageRef(ev) + (chk.grounding === "corroborated" ? " (found by check)" : "");
  }

  function render(r) {
    out.replaceChildren();
    const evById = Object.fromEntries((r.evidence || []).map(e => [e.evidence_id, e]));
    const v = r.verification || {};

    const question = el("div", { cls: "question-display" },
      el("span", { cls: "q-caption", text: "Question" }), document.createTextNode(r.question));
    const head = el("div", { cls: "card" },
      el("p", { cls: "result-meta" }, el("span", { cls: `badge ${r.status}`, text: STATUS[r.status] || r.status }),
        el("span", { cls: "muted", text: `${r.llm_model} · ${(r.latency_ms / 1000).toFixed(1)} s` })),
      question,
      r.answer ? answerWithChips(r.answer, evById) : el("p", { cls: "answer", text: r.error || "(no answer)" }));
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

    // Every source the answer relies on, in order of first use: the grounding of the answer.
    const used = [...new Set([
      ...citedIn(r.answer),
      ...(r.claims || []).flatMap(c => c.evidence_ids || []),
      ...(r.calculations || []).flatMap(c => (c.operands || []).map(o => o.evidence_id)),
    ])].filter(id => evById[id]);
    if (used.length) {
      const rows = used.map(id => {
        const ev = evById[id];
        const detail = ev.email_message
          ? `${ev.email_message.sender} · ${ev.email_message.sent}`
          : (ev.section_path && ev.section_path.length ? ev.section_path.join(" › ") : "Financial document");
        return el("li", { cls: "source-row" }, chip(id, evById),
          el("span", { cls: "source-detail", text: detail }),
          ev.uncertain ? el("span", { cls: "badge partial", text: "uncertain OCR" }) : null);
      });
      out.appendChild(el("div", { cls: "card sources-used" },
        el("strong", { text: `Sources used (${used.length})` }),
        el("p", { cls: "muted small", text: "Where each part of the answer comes from. Click a source to read the exact text." }),
        el("ul", { cls: "sources-list" }, rows)));
    }

    if (r.claims && r.claims.length) {
      const rows = r.claims.map((c, i) => {
        const chk = (v.claims || [])[i];
        return el("tr", {},
          el("td", { text: c.text }),
          el("td", { text: c.kind }),
          el("td", { cls: "chips" }, ...(c.evidence_ids || []).map(id => chip(id, evById)),
            ...(chk && chk.grounding === "corroborated"
              ? [el("span", { cls: "muted small", text: " also in document: " }),
                 ...chk.corroborating_evidence.map(id => chip(id, evById))] : [])),
          el("td", { text: chk ? groundingText(chk) : "" }),
          el("td", { text: chk ? (chk.ok ? "✓" : "✗ " + chk.problems.join("; ")) : "" }));
      });
      out.appendChild(el("div", { cls: "card scroll" }, el("strong", { text: "Claims and sources" }),
        el("table", {}, el("tr", {}, ["Claim", "Type", "Source", "Document page", "Check"].map(h => el("th", { text: h }))), rows)));
    }

    if (r.calculations && r.calculations.length) {
      const rows = r.calculations.map((c, i) => {
        const chk = (v.calculations || [])[i] || {};
        return el("tr", {},
          el("td", { text: c.description }),
          el("td", {}, ...c.operands.map(o => el("div", { cls: "operand" },
            document.createTextNode(`${o.label} = ${o.value} `), chip(o.evidence_id, evById)))),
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
      const usedSet = new Set(used);
      const items = r.evidence.map(e => {
        const d = el("details", { cls: `evidence${usedSet.has(e.evidence_id) ? " cited" : ""}` },
          el("summary", { text: `${shortLabel(e)} — ${sourceLabel(e)}${e.uncertain ? " · uncertain reading" : ""}`
                                + (usedSet.has(e.evidence_id) ? "  ✓ cited" : "") }),
          el("pre", { cls: "body-text", text: e.text }));
        d.id = `ev-${e.evidence_id}`;
        return d;
      });
      out.appendChild(el("div", { cls: "card" }, el("strong", { text: `Retrieved evidence (${r.evidence.length})` }),
        el("p", { cls: "muted small", text: `${used.length} cited in the answer; the rest were searched but not used.` }),
        items));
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

  // ---- question box: grow with the text (up to the CSS max-height) and show the length ----
  const counter = document.getElementById("char-count");
  const maxLen = Number(box.getAttribute("maxlength")) || 2000;
  function fitBox() {
    box.style.height = "auto";
    box.style.height = `${box.scrollHeight + 2}px`;
    if (counter) {
      counter.textContent = `${box.value.length} / ${maxLen}`;
      counter.classList.toggle("near-limit", box.value.length > maxLen * 0.9);
    }
  }
  box.addEventListener("input", fitBox);
  fitBox();

  form.addEventListener("submit", ev => {
    ev.preventDefault();
    const q = box.value.trim();
    if (q) ask(q);
  });
  document.querySelectorAll(".link-q").forEach(b => b.addEventListener("click", () => {
    box.value = b.dataset.q;
    fitBox();
    form.scrollIntoView({ behavior: "smooth", block: "start" });
    ask(b.dataset.q);
  }));
})();
