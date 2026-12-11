import logging
import os
from datetime import timezone as dt_timezone
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from ..models import EmailAttachment, EmailRecord, EmailThreadMessage, SecurityScanLog
from .antivirus_scanner import scan_file
from .attachment_extractor import extract_attachments
from .email_parser import EmailParseError, extract_metadata, load_message
from .file_validator import validate_file
from .integrity_checker import verify_file
from .secure_storage import StorageError, approve_attachment
from .thread_parser import split_thread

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


# ---------- persistence ----------

def _clean(value, limit=None):
    value = (value or "").replace("\x00", "")      # PostgreSQL text cannot hold NUL
    return value[:limit] if limit else value


def _aware(dt):
    if dt is None:
        return None
    return timezone.make_aware(dt, dt_timezone.utc) if timezone.is_naive(dt) else dt


def _persist_attachment(record, a):
    att = EmailAttachment.objects.create(
        email=record,
        position=a["index"],
        original_filename=_clean(a["original_filename"], 255),
        stored_filename=a.get("stored_name", ""),
        declared_mime=_clean(a.get("declared_mime", ""), 255),
        detected_mime=_clean(a.get("detected_mime", ""), 255),
        file_size=a.get("size", 0),
        sha256=a.get("sha256", ""),
        quarantine_path=a.get("quarantine_path", ""),
        approved_path=a.get("approved_path", ""),
        malware_scan_status=a.get("scan_status", "not_scanned"),
        processing_status=a["status"],
        status_detail=_clean(a.get("scan_detail", ""), 2000),
        duplicate_of_position=a.get("duplicate_of"),
    )
    scan = a.get("scan_info")
    if scan:
        SecurityScanLog.objects.create(
            attachment=att, scanner_name=scan["scanner"],
            scanner_version=_clean(scan["version"], 200), scanned_at=scan["scanned_at"],
            exit_code=scan["exit_code"], status=scan["status"], output=_clean(scan["output"]),
        )


def save_thread(record, meta):
    """Replace the record's thread messages with a fresh split. Call inside a transaction."""
    record.thread_messages.all().delete()
    for m in split_thread(record.text_body, meta):
        EmailThreadMessage.objects.create(
            email=record,
            body_position=m["body_position"],
            chronological_index=m["chronological_index"],
            is_latest=m["is_latest"],
            source=m["source"],
            sender=_clean(m["sender"]),
            recipients=[_clean(r, 500) for r in m["recipients"]][:200],
            cc_recipients=[_clean(r, 500) for r in m["cc_recipients"]][:200],
            subject=_clean(m["subject"]),
            sent_raw=_clean(m["sent_raw"], 200),
            sent_at=_aware(m["sent_at"]),
            body=_clean(m["body"]),
            char_start=m["char_start"],
            char_end=m["char_end"],
            parse_notes=_clean(m["parse_notes"], 2000),
        )


def _fail(record, message):
    record.processing_status = EmailRecord.Status.FAILED
    record.error_message = _clean(message, 1000)
    record.save()


def _run_pipeline(record):
    try:
        if not os.path.exists(record.original_path):
            raise EmailParseError("Original EML file is missing")
        msg = load_message(record.original_path)
        meta = extract_metadata(msg)
        attachments = process_attachments(extract_attachments(msg))
        with transaction.atomic():
            record.message_id = _clean(meta["message_id"], 998)
            record.subject = _clean(meta["subject"])
            record.sender = _clean(meta["sender"])
            record.recipients = [_clean(r, 500) for r in meta["recipients"]][:200]
            record.cc_recipients = [_clean(r, 500) for r in meta["cc"]][:200]
            record.sent_date = _aware(meta["sent_date"])
            record.text_body = _clean(meta["text_body"])
            record.html_body = _clean(meta["html_body"])
            record.is_malformed = meta["is_malformed"]
            record.processing_status = EmailRecord.Status.COMPLETED
            record.error_message = ""
            record.save()
            save_thread(record, meta)
            for a in attachments:
                _persist_attachment(record, a)
            from ..extraction.pipeline import build_email_chunks
            build_email_chunks(record)
    except EmailParseError as exc:
        _fail(record, f"Parse error: {exc}")
    except Exception:
        logger.exception("Unexpected failure processing email %s", record.id)
        _fail(record, "Unexpected processing error")
    return record


def process_email_upload(stored, original_filename):
    """Create the record first (status=processing) so a crash is recoverable."""
    record = EmailRecord.objects.create(
        id=stored["id"],
        original_filename=_clean(os.path.basename(original_filename or ""), 255),
        original_path=stored["path"],
        sha256=stored["sha256"],
    )
    return _run_pipeline(record)


# ---------- recovery ----------

def _safe_unlink(path, root):
    if not path:
        return
    try:
        p = Path(path).resolve()
        if root in p.parents:
            p.unlink(missing_ok=True)
    except OSError:
        logger.warning("Could not remove %s", path)


def reprocess_email(record):
    """Redo everything from the preserved original. Old files are removed and fully re-scanned."""
    root = Path(settings.PRIVATE_STORAGE_ROOT).resolve()
    for att in record.attachments.all():
        _safe_unlink(att.quarantine_path, root)
        _safe_unlink(att.approved_path, root)
    record.attachments.all().delete()
    record.thread_messages.all().delete()
    record.processing_status = EmailRecord.Status.PROCESSING
    record.error_message = ""
    record.save()
    return _run_pipeline(record)
