"""Stage: account for every physical page of an approved PDF and render it to an image.

Gate: only an attachment that passed validation, malware scanning and integrity checks
is opened. The approved bytes are re-hashed before any PDF library touches them.

Two independent PDF libraries count the pages (pdfium and pypdf). If they disagree,
the document is FAILED and nothing is rendered. Each page is rendered to a PNG under
private storage; the result is read back from the database and the disk, not from
in-memory counters. Re-running is safe: pages that already have a verified image
are skipped, failed or missing ones are redone, and no duplicate rows are created.
"""
import io
import json
import logging
import os
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from ..models import EmailAttachment, PdfDocument, PdfPage
from .integrity_checker import sha256_file, verify_file

logger = logging.getLogger(__name__)


class PageAccountingError(Exception):
    pass


def _storage_dir(*parts):
    base = Path(settings.PRIVATE_STORAGE_ROOT).resolve()
    target = base.joinpath(*parts).resolve()
    if base not in target.parents:
        raise PageAccountingError("Path escapes private storage")
    target.mkdir(parents=True, exist_ok=True)
    return target


def check_gate(att):
    """Return None if the attachment may be parsed, else the reason it may not."""
    if att.processing_status != EmailAttachment.ProcStatus.APPROVED:
        return f"attachment status is '{att.processing_status}', not approved"
    if att.malware_scan_status != EmailAttachment.ScanStatus.CLEAN:
        return f"malware scan status is '{att.malware_scan_status}', not clean"
    if att.detected_mime != "application/pdf":
        return f"detected type is '{att.detected_mime}', not application/pdf"
    last_scan = att.scan_logs.order_by("-scanned_at").first()
    if last_scan is None or last_scan.status != "clean":
        return "no clean scan log recorded"
    if not att.approved_path:
        return "no approved file path"
    return None


def _fail(doc, message):
    doc.status = PdfDocument.Status.FAILED
    doc.error_message = message[:2000]
    doc.finished_at = timezone.now()
    doc.save()
    _write_receipt(doc, list(doc.pages.order_by("page_number")))
    return doc


def _count_pages(path):
    """Count with two independent libraries. Returns (pdfium_doc, n_pdfium, n_pypdf, meta)."""
    import pypdf
    import pypdfium2 as pdfium

    logging.getLogger("pypdf").setLevel(logging.ERROR)
    reader = pypdf.PdfReader(path, strict=False)
    if reader.is_encrypted:
        raise PageAccountingError("PDF is encrypted")
    n_pypdf = len(reader.pages)
    info = reader.metadata or {}
    meta = {k.lstrip("/"): str(v)[:300] for k, v in info.items()}
    meta["pdf_header_version"] = reader.pdf_header

    pdf = pdfium.PdfDocument(path)
    return pdf, len(pdf), n_pypdf, meta


def _page_is_current(page_row, root):
    """A page counts as done only if its image is on disk and still matches its hash."""
    if page_row is None or page_row.status != PdfPage.Status.RENDERED or not page_row.image_path:
        return False
    p = Path(page_row.image_path)
    if not p.is_file() or root not in p.resolve().parents:
        return False
    return sha256_file(p) == page_row.image_sha256


def _render_page(pdf, page_number, dpi, out_dir):
    page = pdf[page_number - 1]
    try:
        width, height = page.get_size()
        rotation = page.get_rotation()
        textpage = page.get_textpage()
        native_chars = textpage.count_chars()
        textpage.close()
        image = page.render(scale=dpi / 72).to_pil()
    finally:
        page.close()
    buf = io.BytesIO()
    image.save(buf, "PNG")
    data = buf.getvalue()

    dest = out_dir / f"page_{page_number:04d}.png"
    tmp = dest.with_suffix(".png.tmp")
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.chmod(tmp, 0o600)
    os.replace(tmp, dest)                     # atomic: never a half-written page image
    return {
        "width_pt": width, "height_pt": height, "rotation": rotation,
        "native_char_count": native_chars, "image_path": str(dest),
        "image_sha256": sha256_file(dest), "image_width": image.width,
        "image_height": image.height,
    }


def account_pages(att, dpi=None, force=False, progress=None):
    """Run page accounting for one attachment. Returns the PdfDocument (always saved)."""
    dpi = dpi or settings.PDF_RENDER_DPI
    doc, _ = PdfDocument.objects.get_or_create(attachment=att)
    doc.status = PdfDocument.Status.PENDING
    doc.error_message = ""
    doc.render_dpi = dpi
    doc.started_at = timezone.now()
    doc.finished_at = None
    doc.save()

    reason = check_gate(att)
    if reason:
        return _fail(doc, f"Refused before parsing: {reason}")

    ok, detail = verify_file(att.approved_path, att.sha256, att.file_size)
    if not ok:
        return _fail(doc, f"Integrity check failed before parsing: {detail}")
    doc.sha256_verified = att.sha256

    try:
        pdf, n_pdfium, n_pypdf, meta = _count_pages(att.approved_path)
    except Exception as exc:                   # corrupted, truncated or encrypted input
        logger.warning("PDF open failed for attachment %s: %s", att.id, exc)
        return _fail(doc, f"PDF could not be opened: {type(exc).__name__}: {exc}")

    doc.page_count_pdfium, doc.page_count_pypdf, doc.pdf_metadata = n_pdfium, n_pypdf, meta
    doc.save()
    try:
        if n_pdfium != n_pypdf:
            return _fail(doc, f"Page count disagreement: pdfium={n_pdfium}, pypdf={n_pypdf}")
        if n_pdfium == 0:
            return _fail(doc, "PDF has no pages")
        if doc.pages.filter(page_number__gt=n_pdfium).exists():
            return _fail(doc, "Stored pages exceed the PDF's page count; run with force")

        root = Path(settings.PRIVATE_STORAGE_ROOT).resolve()
        out_dir = _storage_dir("pages", str(att.id))
        existing = {p.page_number: p for p in doc.pages.all()}
        if force:
            existing = {}
        for number in range(1, n_pdfium + 1):
            if _page_is_current(existing.get(number), root):
                if progress:
                    progress(number, n_pdfium, "kept")
                continue
            try:
                fields = _render_page(pdf, number, dpi, out_dir)
                fields.update(status=PdfPage.Status.RENDERED, error_message="")
            except Exception as exc:
                logger.warning("Page %s render failed: %s", number, exc)
                fields = {"status": PdfPage.Status.FAILED,
                          "error_message": f"{type(exc).__name__}: {exc}"[:2000],
                          "image_path": "", "image_sha256": ""}
            PdfPage.objects.update_or_create(document=doc, page_number=number, defaults=fields)
            if progress:
                progress(number, n_pdfium, fields["status"])
    finally:
        pdf.close()

    return _reconcile(doc, n_pdfium, root)


def _reconcile(doc, expected, root):
    """Read back from the database and disk; set the final status from what is actually there."""
    rows = list(PdfPage.objects.filter(document=doc).order_by("page_number"))
    good = {r.page_number for r in rows if _page_is_current(r, root)}
    missing = sorted(set(range(1, expected + 1)) - good)
    with transaction.atomic():
        doc.pages_rendered = len(good)
        doc.pages_failed = len(missing)
        doc.missing_pages = missing
        doc.finished_at = timezone.now()
        if missing:
            doc.status = PdfDocument.Status.INCOMPLETE
            doc.error_message = f"{len(missing)} of {expected} pages not accounted for"
        else:
            doc.status = PdfDocument.Status.COMPLETE
            doc.error_message = ""
        doc.save()
    _write_receipt(doc, rows)
    return doc


def _write_receipt(doc, rows):
    att = doc.attachment
    receipt = {
        "stage": "page_accounting",
        "generated_at": timezone.now().isoformat(),
        "email_id": str(att.email_id),
        "attachment_id": str(att.id),
        "attachment_filename": att.original_filename,
        "attachment_sha256": doc.sha256_verified,
        "page_count_pdfium": doc.page_count_pdfium,
        "page_count_pypdf": doc.page_count_pypdf,
        "pages_rendered": doc.pages_rendered,
        "missing_pages": doc.missing_pages,
        "status": doc.status,
        "error": doc.error_message,
        "render_dpi": doc.render_dpi,
        "pdf_metadata": doc.pdf_metadata,
        "pages": [{
            "page": r.page_number, "status": r.status, "rotation": r.rotation,
            "width_pt": r.width_pt, "height_pt": r.height_pt,
            "native_chars": r.native_char_count, "image_sha256": r.image_sha256,
            "error": r.error_message,
        } for r in rows],
    }
    path = _storage_dir("receipts") / f"page_accounting_{att.id}.json"
    path.write_text(json.dumps(receipt, indent=2))
    return path
