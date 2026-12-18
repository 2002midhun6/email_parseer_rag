(() => {
  const form = document.getElementById("upload-form");
  const input = document.getElementById("file-input");
  const zone = document.getElementById("dropzone");
  const statusEl = document.getElementById("status");
  const bar = document.getElementById("bar");
  const progress = form.querySelector(".progress");
  const submit = document.getElementById("submit");
  const fileCard = document.getElementById("file-card");
  const steps = document.getElementById("steps");
  const pct = document.getElementById("upload-pct");
  const result = document.getElementById("result");
  const MAX = parseInt(form.dataset.maxBytes, 10);
  let file = null;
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

  function reset() {
    file = null;
    input.value = "";
    fileCard.hidden = true;
    zone.hidden = false;
    submit.disabled = true;
  }

  function pick(files) {
    if (busy || !files || !files.length) return;
    reset();
    result.hidden = true;
    const f = files[0];
    if (!f.name.toLowerCase().endsWith(".eml")) return say(`"${f.name}" is not an .eml file. Save the email as .eml (in Outlook: File › Save As) and try again.`, "error");
    if (f.size === 0) return say("That file is empty.", "error");
    if (f.size > MAX) return say(`That file is ${size(f.size)}; the limit is ${size(MAX)}.`, "error");
    file = f;
    document.getElementById("file-name").textContent = f.name;
    document.getElementById("file-size").textContent = size(f.size);
    fileCard.hidden = false;
    zone.hidden = true;
    submit.disabled = false;
    say(files.length > 1 ? `Only one file can be uploaded at a time; using "${f.name}".` : "Ready to upload.", "muted");
    submit.focus();
  }

  // ---- choosing a file: click, keyboard, drag and drop ----
  zone.addEventListener("click", () => input.click());
  zone.addEventListener("keydown", ev => {
    if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); input.click(); }
  });
  input.addEventListener("change", () => pick(input.files));
  document.getElementById("file-remove").addEventListener("click", () => { reset(); say(""); zone.focus(); });
  ["dragover", "dragenter"].forEach(e => zone.addEventListener(e, ev => { ev.preventDefault(); if (!busy) zone.classList.add("over"); }));
  ["dragleave", "drop"].forEach(e => zone.addEventListener(e, ev => { ev.preventDefault(); zone.classList.remove("over"); }));
  zone.addEventListener("drop", ev => pick(ev.dataTransfer.files));
  // A file dropped beside the zone must not make the browser open it and leave the page.
  ["dragover", "drop"].forEach(e => window.addEventListener(e, ev => { if (!zone.contains(ev.target)) ev.preventDefault(); }));

  // ---- progress ----
  function step(name, state) {
    const li = steps.querySelector(`[data-step="${name}"]`);
    li.classList.remove("active", "done", "failed");
    if (state) li.classList.add(state);
  }
  function setBusy(on) {
    busy = on;
    submit.disabled = on || !file;
    zone.classList.toggle("busy", on);
    document.getElementById("file-remove").disabled = on;
    submit.textContent = on ? "Working…" : "Upload and scan";
  }

  // ---- result ----
  function errorMessage(xhr, r) {
    const errs = r.errors || {};
    const first = (errs.eml_file || errs.__all__ || [])[0];
    if (first) return first.message || String(first);
    if (xhr.status === 413) return "The file is too large for the server.";
    if (xhr.status === 403) return "The session expired. Reload the page and try again.";
    if (xhr.status >= 500) return "The server hit an error while processing the file. Try again; if it keeps failing, check the server log.";
    return "Upload failed.";
  }

  function showResult(r) {
    const atts = r.attachments || [];
    const approved = atts.filter(a => a.status === "approved").length;
    const rows = atts.map(a => el("li", {},
      el("span", { cls: "att-name", text: a.original_filename || "(unnamed attachment)" }),
      el("span", { cls: `badge ${a.status}`, text: a.status === "approved" ? "approved" : a.status }),
      el("span", { cls: `badge ${a.scan_status}`, text: `scan: ${a.scan_status}` }),
      a.status !== "approved" && a.scan_detail ? el("span", { cls: "att-detail", text: a.scan_detail }) : null));

    const meta = el("dl", { cls: "meta" },
      el("dt", { text: "Subject" }), el("dd", { text: r.subject || "(no subject)" }),
      el("dt", { text: "From" }), el("dd", { text: r.sender || "unknown" }),
      el("dt", { text: "Attachments" }),
      el("dd", { text: atts.length ? `${atts.length} found, ${approved} approved for reading` : "none" }));

    const kids = [el("h3", { text: "Email received" }), meta];
    if (r.malformed) kids.push(el("p", { cls: "notice", text: "Some parts of this email are malformed; it was read as far as possible." }));
    if (atts.length) kids.push(el("ul", { cls: "att-list" }, rows));
    if (atts.length && approved < atts.length) {
      kids.push(el("p", { cls: "notice", text: "Attachments that were not approved are kept in quarantine and are never read or used in answers." }));
    }
    if (approved) kids.push(el("p", { cls: "muted small", text: "Approved documents are now being read and indexed in the background; the next page shows the progress." }));
    kids.push(el("div", { cls: "result-actions" },
      el("a", { cls: "btn primary", href: r.redirect_url, text: "Ask questions about this email →" }),
      (() => { const b = el("button", { cls: "btn", text: "Upload another" }); b.type = "button";
               b.addEventListener("click", () => { result.hidden = true; steps.hidden = true; progress.hidden = true; say(""); zone.focus(); }); return b; })()));
    result.replaceChildren(...kids);
    result.hidden = false;
    result.querySelector(".btn.primary").focus();
  }

  form.addEventListener("submit", ev => {
    ev.preventDefault();
    if (!file || busy) return;
    const xhr = new XMLHttpRequest();
    const data = new FormData();
    data.append("eml_file", file);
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
      say("Scanning can take a minute for large attachments. Please keep this page open.", "muted");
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
        reset();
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
