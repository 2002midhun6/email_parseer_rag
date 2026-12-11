import logging
from .file_validator import validate_file
from .integrity_checker import verify_file
from .antivirus_scanner import scan_file
from .secure_storage import approve_attachment, StorageError

logger = logging.getLogger(__name__)


def process_attachments(attachments):
    """validate -> scan -> verify -> approve. Any failure leaves the file in quarantine."""
    for att in attachments:
        att.update(scan_status="not_scanned", detected_mime="", approved=False,
                   approved_path="", scan_detail="", scan_info=None)
        if att["status"] != "quarantined":
            att["scan_detail"] = att.get("note") or att["status"]
            continue

        v = validate_file(att["quarantine_path"], att["original_filename"])
        att["detected_mime"] = v["detected_mime"]
        if not v["ok"]:
            att.update(status="blocked", scan_detail=v["detail"])
            continue

        scan = scan_file(att["quarantine_path"])
        att["scan_info"] = scan
        att["scan_status"] = scan["status"]
        if scan["status"] != "clean":
            att["status"] = "blocked" if scan["status"] == "infected" else "error"
            att["scan_detail"] = f"Scan {scan['status']}: {scan['output'][:200]}"
            continue

        ok, detail = verify_file(att["quarantine_path"], att["sha256"], att["size"])
        if not ok:
            att.update(status="blocked", scan_status="hash_mismatch", scan_detail=detail)
            continue

        try:
            att["approved_path"] = approve_attachment(
                att["quarantine_path"], att["stored_name"], att["sha256"])
        except StorageError as exc:
            att.update(status="error", scan_detail=str(exc))
            continue
        att.update(status="approved", approved=True, scan_detail="Clean scan, integrity verified")
    return attachments
