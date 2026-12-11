import hashlib
import logging
import os
import re
from django.conf import settings
from .secure_storage import save_quarantine_attachment, StorageError

logger = logging.getLogger(__name__)
_CTRL = re.compile(r"[\x00-\x1f\x7f]")


def _safe_display_name(raw, index):
    """Display-only name. The real storage name is always a server UUID."""
    if not raw:
        return f"unnamed_attachment_{index}"
    name = _CTRL.sub("", str(raw)).replace("\\", "/")
    name = os.path.basename(name).strip().strip(".")
    return name[:255] or f"unnamed_attachment_{index}"


def _is_attachment(part):
    disp = part.get_content_disposition()
    if disp == "attachment" or part.get_filename():
        return True
    if part.get_content_type() in ("text/plain", "text/html") and disp in (None, "inline"):
        return False                        # message body
    return True                             # inline images, message/rfc822, etc.


def _payload_bytes(part):
    if part.get_content_maintype() == "message":
        inner = part.get_payload()
        return inner[0].as_bytes() if inner else None
    return part.get_payload(decode=True)


def extract_attachments(msg):
    results, seen_hashes, index = [], {}, 0
    for part in msg.walk():
        if part.is_multipart() or not _is_attachment(part):
            continue
        index += 1
        entry = {
            "index": index,
            "original_filename": _safe_display_name(part.get_filename(), index),
            "declared_mime": part.get_content_type(),
            "disposition": part.get_content_disposition() or "none",
            "is_inline": part.get_content_disposition() == "inline",
            "size": 0, "sha256": "", "stored_name": "", "quarantine_path": "",
            "status": "quarantined", "note": "", "duplicate_of": None,
        }
        results.append(entry)

        if index > settings.MAX_ATTACHMENT_COUNT:
            entry.update(status="rejected", note="Attachment count limit exceeded")
            continue
        try:
            data = _payload_bytes(part)
        except Exception as exc:
            logger.warning("Attachment %s decode failed: %s", index, exc)
            entry.update(status="rejected", note="Could not decode attachment")
            continue
        if data is None:
            entry.update(status="rejected", note="Empty or undecodable payload")
            continue
        entry["size"] = len(data)
        if len(data) > settings.MAX_ATTACHMENT_BYTES:
            entry.update(status="rejected", note="Attachment exceeds size limit")
            continue

        digest = hashlib.sha256(data).hexdigest()
        entry["sha256"] = digest
        if digest in seen_hashes:
            entry["duplicate_of"] = seen_hashes[digest]
        else:
            seen_hashes[digest] = index
        try:
            saved = save_quarantine_attachment(data)
        except StorageError:
            entry.update(status="error", note="Storage failure")
            continue
        entry.update(stored_name=saved["stored_name"], quarantine_path=saved["path"], id=str(saved["id"]))
    return results