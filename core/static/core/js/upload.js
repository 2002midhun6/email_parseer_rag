(() => {
  const form = document.getElementById("upload-form");
  const input = document.getElementById("file-input");
  const zone = document.getElementById("dropzone");
  const statusEl = document.getElementById("status");
  const bar = document.getElementById("bar");
  const progress = document.querySelector(".progress");
  const submit = document.getElementById("submit");
  const MAX = parseInt(form.dataset.maxBytes, 10);
  let file = null;

  const say = (msg, cls) => { statusEl.textContent = msg; statusEl.className = cls || ""; };

  function pick(f) {
    file = null; submit.disabled = true;
    if (!f) return;
    if (!f.name.toLowerCase().endsWith(".eml")) return say("Only .eml files are allowed.", "error");
    if (f.size === 0) return say("File is empty.", "error");
    if (f.size > MAX) return say(`File exceeds ${Math.round(MAX / 1048576)} MB.`, "error");
    file = f;
    document.getElementById("file-name").textContent = f.name;
    say("Ready to upload.", ""); submit.disabled = false;
  }

  document.getElementById("browse").onclick = () => input.click();
  input.onchange = () => pick(input.files[0]);
  ["dragover", "dragenter"].forEach(e => zone.addEventListener(e, ev => { ev.preventDefault(); zone.classList.add("over"); }));
  ["dragleave", "drop"].forEach(e => zone.addEventListener(e, ev => { ev.preventDefault(); zone.classList.remove("over"); }));
  zone.addEventListener("drop", ev => pick(ev.dataTransfer.files[0]));

  form.addEventListener("submit", ev => {
    ev.preventDefault();
    if (!file) return;
    const xhr = new XMLHttpRequest();
    const data = new FormData();
    data.append("eml_file", file);
    xhr.open("POST", form.dataset.url);
    xhr.setRequestHeader("X-CSRFToken", form.querySelector("[name=csrfmiddlewaretoken]").value);
    progress.hidden = false; submit.disabled = true; say("Uploading and scanning… large files can take a while.");
    xhr.upload.onprogress = e => { if (e.lengthComputable) bar.style.width = (e.loaded / e.total * 100) + "%"; };
    xhr.onload = () => {
      let r = {}; try { r = JSON.parse(xhr.responseText); } catch (_) {}
      if (xhr.status === 200 && r.ok) {
        const approved = r.attachments.filter(a => a.status === "approved").length;
        const held = r.attachment_count - approved;
        const detail = r.attachments.map(a => `${a.original_filename}: ${a.status}${a.scan_detail ? " (" + a.scan_detail + ")" : ""}`).join(" | ");
        say(`Subject: "${r.subject || "(none)"}". ${r.attachment_count} attachment(s): ${approved} approved, ${held} blocked or held. ${detail}`, held ? "error" : "success");
      } else {
        const m = r.errors && r.errors.eml_file ? r.errors.eml_file[0].message : "Upload failed.";
        say(m, "error"); submit.disabled = false;
      }
    };
    xhr.onerror = () => { say("Network error.", "error"); submit.disabled = false; };
    xhr.send(data);
  });
})();
