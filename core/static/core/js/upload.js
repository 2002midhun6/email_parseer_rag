(() => {
  const form = document.getElementById("upload-form");
  const input = document.getElementById("file-input");
  const zone = document.getElementById("dropzone");
  const statusEl = document.getElementById("status");
  const bar = document.getElementById("bar");
  const progress = form.querySelector(".progress");
  const submit = document.getElementById("submit");
  const list = document.getElementById("file-list");
  const addMore = document.getElementById("add-more");
  const steps = document.getElementById("steps");
  const pct = document.getElementById("upload-pct");
  const result = document.getElementById("result");
  const MAX = parseInt(form.dataset.maxBytes, 10);
  const MAX_DOC = parseInt(form.dataset.maxDocBytes, 10);
  const MAX_DOCS = parseInt(form.dataset.maxDocs, 10);
  const DOC_EXT = [".pdf", ".docx", ".xlsx", ".pptx", ".png", ".jpg", ".jpeg", ".gif", ".txt", ".csv"];
  const LEGACY_EXT = [".doc", ".xls", ".ppt"];
  let eml = null;          // at most one email
  let docs = [];           // documents, uploaded directly
  let busy = false;

  // DOM built with textContent only: names and subjects from the email are never parsed as HTML.
  const el = (tag, opts = {}, ...kids) => {
    const n = document.createElement(tag);
    if (opts.cls) n.className = opts.cls;
    if (opts.text !== undefined) n.textContent = opts.text;
    if (opts.href) n.href = opts.href;
    kids.flat().forEach(k => k && n.appendChild(k));
    return n;
  };
  const say = (msg, cls) => { statusEl.textContent = msg; statusEl.className = cls || ""; };
  const size = b => b < 1024 ? `${b} B` : b < 1048576 ? `${(b / 1024).toFixed(1)} KB` : `${(b / 1048576).toFixed(1)} MB`;
  const ext = name => { const i = name.lastIndexOf("."); return i < 0 ? "" : name.slice(i).toLowerCase(); };
  const sameFile = (a, b) => a.name === b.name && a.size === b.size && a.lastModified === b.lastModified;
  const hasFiles = () => Boolean(eml || docs.length);

  function render() {
    list.replaceChildren();
    const entries = [...(eml ? [[eml, "email"]] : []), ...docs.map(d => [d, "document"])];
    for (const [f, kind] of entries) {
      const remove = el("button", { cls: "btn small-btn", text: "Remove" });
      remove.type = "button";
      remove.disabled = busy;
      remove.setAttribute("aria-label", `Remove ${f.name}`);
      remove.addEventListener("click", () => {
        if (kind === "email") eml = null; else docs = docs.filter(d => d !== f);
        render();
        say("");
        (hasFiles() ? addMore : zone).focus();
      });
      list.appendChild(el("li", { cls: "file-card" },
        el("div", { cls: "file-info" },
          el("div", { cls: "file-name" }, el("span", { cls: `file-kind ${kind}`, text: kind === "email" ? "Email" : "Document" }),
             document.createTextNode(f.name)),
          el("div", { cls: "muted small", text: size(f.size) })),
        remove));
    }
    list.hidden = !hasFiles();
    zone.hidden = hasFiles();
    addMore.hidden = !hasFiles();
    addMore.disabled = busy;
    submit.disabled = busy || !hasFiles();
    submit.textContent = busy ? "Working…" : !hasFiles() ? "Upload and scan"
      : eml && docs.length ? `Upload email and ${docs.length} document${docs.length > 1 ? "s" : ""}`
      : eml ? "Upload email" : `Upload ${docs.length} document${docs.length > 1 ? "s" : ""}`;
  }

  function clearFiles() { eml = null; docs = []; input.value = ""; render(); }

  // Add files to the selection; anything that cannot be uploaded is named with the reason.
  function pick(files) {
    if (busy || !files || !files.length) return;
    result.hidden = true;
    const problems = [];
    for (const f of files) {
      const e = ext(f.name);
      if (f.size === 0) { problems.push(`"${f.name}" is empty.`); continue; }
      if (e === ".eml") {
        if (f.size > MAX) { problems.push(`"${f.name}" is ${size(f.size)}; the email limit is ${size(MAX)}.`); continue; }
        if (eml && !sameFile(eml, f)) problems.push(`Only one email per upload: "${f.name}" replaces "${eml.name}".`);
        eml = f;
      } else if (DOC_EXT.includes(e)) {
        if (f.size > MAX_DOC) { problems.push(`"${f.name}" is ${size(f.size)}; the limit is ${size(MAX_DOC)} per document.`); continue; }
        if (docs.some(d => sameFile(d, f))) continue;
        if (docs.length >= MAX_DOCS) { problems.push(`Up to ${MAX_DOCS} documents per upload: "${f.name}" was not added.`); continue; }
        docs.push(f);
      } else if (LEGACY_EXT.includes(e)) {
        problems.push(`"${f.name}" is a legacy Office file; save it as .docx, .xlsx or .pptx first.`);
      } else {
        problems.push(`"${f.name}" is not supported. Use an .eml email or a PDF, Word, Excel, PowerPoint, image, .txt or .csv document.`);
      }
    }
    input.value = "";
    render();
    if (problems.length) say(problems.join(" "), "error");
    else say(hasFiles() ? (eml && docs.length ? "The documents will be added to the email as attachments." : "Ready to upload.") : "", "muted");
    if (hasFiles()) submit.focus();
  }

  // ---- choosing files: click, keyboard, drag and drop ----
  zone.addEventListener("click", () => input.click());
  zone.addEventListener("keydown", ev => {
    if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); input.click(); }
  });
  addMore.addEventListener("click", () => input.click());
  input.addEventListener("change", () => pick([...input.files]));
  ["dragover", "dragenter"].forEach(e => form.addEventListener(e, ev => { ev.preventDefault(); if (!busy) zone.classList.add("over"); }));
  ["dragleave", "drop"].forEach(e => form.addEventListener(e, ev => { ev.preventDefault(); zone.classList.remove("over"); }));
  form.addEventListener("drop", ev => pick([...ev.dataTransfer.files]));     // whole card is a drop target
  // A file dropped elsewhere must not make the browser open it and leave the page.
  ["dragover", "drop"].forEach(e => window.addEventListener(e, ev => { if (!form.contains(ev.target)) ev.preventDefault(); }));

  // ---- progress ----
  function step(name, state) {
    const li = steps.querySelector(`[data-step="${name}"]`);
    li.classList.remove("active", "done", "failed");
    if (state) li.classList.add(state);
  }
  function setBusy(on) {
    busy = on;
    zone.classList.toggle("busy", on);
    render();
  }

  // ---- result ----
  function errorMessage(xhr, r) {
    const errs = r.errors || {};
    const first = (errs.eml_file || errs.documents || errs.__all__ || [])[0];
    if (first) return first.message || String(first);
    if (xhr.status === 413) return "The file is too large for the server.";
    if (xhr.status === 403) return "The session expired. Reload the page and try again.";
    if (xhr.status >= 500) return "The server hit an error while processing the file. Try again; if it keeps failing, check the server log.";
    return "Upload failed.";
  }

  function showResult(r) {
    const atts = r.attachments || [];
    const approved = atts.filter(a => a.status === "approved").length;
    const docsOnly = r.source === "documents";
    const rows = atts.map(a => el("li", {},
      el("span", { cls: "att-name", text: a.original_filename || "(unnamed attachment)" }),
      !docsOnly && a.uploaded_directly ? el("span", { cls: "badge", text: "uploaded with the email" }) : null,
      el("span", { cls: `badge ${a.status}`, text: a.status === "approved" ? "approved" : a.status }),
      el("span", { cls: `badge ${a.scan_status}`, text: `scan: ${a.scan_status}` }),
      a.status !== "approved" && a.scan_detail ? el("span", { cls: "att-detail", text: a.scan_detail }) : null));

    const meta = docsOnly
      ? el("dl", { cls: "meta" },
          el("dt", { text: "Documents" }),
          el("dd", { text: `${atts.length} uploaded, ${approved} approved for reading` }))
      : el("dl", { cls: "meta" },
          el("dt", { text: "Subject" }), el("dd", { text: r.subject || "(no subject)" }),
          el("dt", { text: "From" }), el("dd", { text: r.sender || "unknown" }),
          el("dt", { text: "Attachments" }),
          el("dd", { text: atts.length ? `${atts.length} found, ${approved} approved for reading` : "none" }));

    const kids = [el("h3", { text: docsOnly ? "Documents received" : "Email received" }), meta];
    if (r.malformed) kids.push(el("p", { cls: "notice", text: "Some parts of this email are malformed; it was read as far as possible." }));
    if (atts.length) kids.push(el("ul", { cls: "att-list" }, rows));
    if (atts.length && approved < atts.length) {
      kids.push(el("p", { cls: "notice", text: "Files that were not approved are kept in quarantine and are never read or used in answers." }));
    }
    if (docsOnly && !approved) kids.push(el("p", { cls: "notice", text: "No document was approved, so there is nothing to ask questions about." }));
    if (approved) kids.push(el("p", { cls: "muted small", text: "Approved documents are now being read and indexed in the background; the next page shows the progress." }));
    kids.push(el("div", { cls: "result-actions" },
      el("a", { cls: "btn primary", href: r.redirect_url, text: docsOnly ? "Ask questions about these documents →" : "Ask questions about this email →" }),
      (() => { const b = el("button", { cls: "btn", text: "Upload another" }); b.type = "button";
               b.addEventListener("click", () => { result.hidden = true; steps.hidden = true; progress.hidden = true; say(""); zone.focus(); }); return b; })()));
    result.replaceChildren(...kids);
    result.hidden = false;
    result.querySelector(".btn.primary").focus();
  }

  form.addEventListener("submit", ev => {
    ev.preventDefault();
    if (!hasFiles() || busy) return;
    const xhr = new XMLHttpRequest();
    const data = new FormData();
    if (eml) data.append("eml_file", eml);
    docs.forEach(d => data.append("documents", d));
    xhr.open("POST", form.dataset.url);
    xhr.setRequestHeader("X-CSRFToken", form.querySelector("[name=csrfmiddlewaretoken]").value);

    setBusy(true);
    result.hidden = true;
    steps.hidden = false; progress.hidden = false;
    ["upload", "scan", "done"].forEach(s => step(s, null));
    step("upload", "active");
    bar.style.width = "0";
    progress.classList.remove("indeterminate");
    say("");

    xhr.upload.onprogress = e => {
      if (!e.lengthComputable) return;
      const p = Math.round(e.loaded / e.total * 100);
      bar.style.width = p + "%";
      pct.textContent = `${p}%`;
    };
    xhr.upload.onload = () => {                 // file sent; the server now parses and scans it
      step("upload", "done"); step("scan", "active");
      pct.textContent = "";
      progress.classList.add("indeterminate");
      say("Scanning can take a minute for large documents. Please keep this page open.", "muted");
    };
    xhr.onload = () => {
      let r = {};
      try { r = JSON.parse(xhr.responseText); } catch (_) { /* not JSON: handled below */ }
      progress.classList.remove("indeterminate");
      setBusy(false);
      if (xhr.status === 200 && r.ok) {
        ["upload", "scan", "done"].forEach(s => step(s, "done"));
        bar.style.width = "100%";
        say("");
        clearFiles();
        showResult(r);
      } else {
        const active = steps.querySelector("li.active");
        if (active) { active.classList.remove("active"); active.classList.add("failed"); }
        progress.hidden = true;
        say(errorMessage(xhr, r), "error");
      }
    };
    xhr.onerror = () => {
      progress.classList.remove("indeterminate");
      setBusy(false);
      progress.hidden = true;
      steps.querySelectorAll("li.active").forEach(li => { li.classList.remove("active"); li.classList.add("failed"); });
      say("Network error: the upload did not reach the server. Check the connection and try again.", "error");
    };
    xhr.send(data);
  });
})();
