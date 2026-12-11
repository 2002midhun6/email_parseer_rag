import os
from django.conf import settings

SIGNATURES = [
    (b"%PDF-", "application/pdf", {".pdf"}),
    (b"\x89PNG\r\n\x1a\n", "image/png", {".png"}),
    (b"\xff\xd8\xff", "image/jpeg", {".jpg", ".jpeg"}),
    (b"GIF87a", "image/gif", {".gif"}),
    (b"GIF89a", "image/gif", {".gif"}),
    (b"PK\x03\x04", "application/zip", {".docx", ".xlsx", ".pptx"}),
    (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "application/x-ole-storage", {".doc", ".xls", ".ppt"}),
]
TEXT_EXTENSIONS = {".txt", ".csv"}


def _is_text(head: bytes) -> bool:
    if b"\x00" in head:
        return False
    try:
        head.decode("utf-8")
        return True
    except UnicodeDecodeError:
        try:
            head[:-4].decode("utf-8")
            return True
        except UnicodeDecodeError:
            return False


def validate_file(path, original_filename):
    """Magic-byte check only; the file is never parsed."""
    ext = os.path.splitext(original_filename or "")[1].lower()
    if ext not in settings.ALLOWED_ATTACHMENT_EXTENSIONS:
        return {"ok": False, "detected_mime": "unknown",
                "detail": f"Extension '{ext or '(none)'}' not allowed"}
    try:
        with open(path, "rb") as fh:
            head = fh.read(8192)
    except OSError as exc:
        return {"ok": False, "detected_mime": "unknown", "detail": f"Cannot read file: {exc}"}
    if not head:
        return {"ok": False, "detected_mime": "unknown", "detail": "Empty file"}
    for sig, mime, exts in SIGNATURES:
        if head.startswith(sig):
            if ext in exts:
                return {"ok": True, "detected_mime": mime, "detail": "Signature matches extension"}
            return {"ok": False, "detected_mime": mime,
                    "detail": f"Content is {mime} but extension is {ext}"}
    if ext in TEXT_EXTENSIONS and _is_text(head):
        return {"ok": True, "detected_mime": "text/plain", "detail": "Text content verified"}
    return {"ok": False, "detected_mime": "unknown", "detail": "Signature does not match extension"}
