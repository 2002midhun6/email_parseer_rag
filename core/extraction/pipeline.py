"""Orchestrates extraction for one approved attachment:

gate (approved + clean scan + hash re-verified) -> read every page/sheet/slide -> clean ->
mark repeated margins -> section paths -> chunk -> store in one transaction -> read back
counts from the database -> write receipts (JSON + JSONL of embedding inputs).

Each run is a new revision. A run only supersedes the previous one when it completes.
"""
import hashlib
import json
import logging
import time
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from ..models import Chunk, EmailAttachment, ExtractedUnit, ExtractionRun, PageExtraction, PdfDocument
from ..services.integrity_checker import verify_file
from ..services.page_accounting import account_pages
from . import chunker, cleaner, ocr, sources, vision
from . import units as U

logger = logging.getLogger(__name__)


def check_gate(att):
    if att.processing_status != EmailAttachment.ProcStatus.APPROVED:
        return f"attachment status is '{att.processing_status}', not approved"
    if att.malware_scan_status != EmailAttachment.ScanStatus.CLEAN:
        return f"malware scan status is '{att.malware_scan_status}', not clean"
    last = att.scan_logs.order_by("-scanned_at").first()
    if last is None or last.status != "clean":
        return "no clean scan log recorded"
    if not att.approved_path:
        return "no approved file path"
    return None


def _engine_versions(engine):
    versions = {"engine": engine, "tesseract": ocr.version()}
    if vision.available():
        import anthropic
        versions.update(anthropic_sdk=anthropic.__version__, vision_model=settings.EXTRACTION_VISION_MODEL)
    else:
        versions["vision"] = "not available (no Anthropic credentials)" if engine != "tesseract" else "disabled"
    return versions


def _new_run(att, engine):
    with transaction.atomic():
        EmailAttachment.objects.select_for_update().get(pk=att.pk)     # serialise revisions
        last = att.extraction_runs.aggregate(m=Max("revision"))["m"] or 0
        return ExtractionRun.objects.create(attachment=att, revision=last + 1, engine=engine)


def _finish(run, status, message="", stats=None):
    run.status = status
    run.error_message = message[:4000]
    if stats is not None:
        run.stats = stats
    run.finished_at = timezone.now()
    run.save()
    return run


def run_extraction(att, engine=None, pages=None, progress=None):
    engine = engine or settings.EXTRACTION_ENGINE
    started = time.monotonic()
    run = _new_run(att, engine)
    run.engine_versions = _engine_versions(engine)
    run.save(update_fields=["engine_versions"])

    reason = check_gate(att)
    if reason:
        return _finish(run, ExtractionRun.Status.FAILED, f"Refused before parsing: {reason}")
    ok, detail = verify_file(att.approved_path, att.sha256, att.file_size)
    if not ok:
        return _finish(run, ExtractionRun.Status.FAILED, f"Integrity check failed: {detail}")

    reader = sources.reader_for(att)
    if reader is None:
        return _finish(run, ExtractionRun.Status.FAILED,
                       f"Unsupported file type for extraction: {att.detected_mime} ({att.original_filename}). "
                       "Legacy .doc/.xls/.ppt must be converted to .docx/.xlsx/.pptx.")
    if reader is sources.extract_pdf:
        doc = PdfDocument.objects.filter(attachment=att).first()
        if doc is None or doc.status != PdfDocument.Status.COMPLETE:
            doc = account_pages(att)
            if doc.status != PdfDocument.Status.COMPLETE:
                return _finish(run, ExtractionRun.Status.FAILED, f"Page accounting not complete: {doc.error_message}")

    try:
        page_results = reader(att, engine, pages)
    except Exception as exc:
        logger.exception("Extraction failed for attachment %s", att.id)
        return _finish(run, ExtractionRun.Status.FAILED, f"{type(exc).__name__}: {exc}")
    if progress:
        progress(f"read {len(page_results)} page(s)")

    # ---- printed page numbers (only those consistent with the document's numbering) ----
    printed = consistent_printed_pages(page_results)
    for r in page_results:
        for u in r.units:
            if r.page in printed:
                u.data = {**(u.data or {}), "printed_page": printed[r.page]}

    # ---- clean ----
    all_units = [u for r in sorted(page_results, key=lambda r: r.page) for u in r.units]
    for u in all_units:
        u.text = u.text or ""
        u.raw = u.text
        if u.kind == U.TABLE:
            u.data = cleaner.clean_table(u.data)
            u.clean = U.table_to_text(u.data)
        elif u.kind == U.CHART:
            u.clean = cleaner.clean_text(U.chart_to_text(u.data), U.CHART)
        else:
            u.clean = cleaner.clean_text(u.text, u.kind)
        if not u.clean.strip() and not u.excluded_reason:
            u.excluded_reason = "no text after cleaning"
    page_count = len(page_results)
    cleaner.mark_repeated_margins(all_units, page_count)

    # ---- chunk (on cleaned text, keeping raw for storage) ----
    for u in all_units:
        u.text = u.clean
    section, paths = [], []
    for u in all_units:
        if u.kind == U.HEADING and not u.excluded_reason:
            level = max(1, int(u.data.get("level", 1)))
            section = section[:level - 1] + [u.clean]
        paths.append(list(section))
    email = att.email
    if email.source == email.Source.DOCUMENTS:
        source_label = f"{att.original_filename} (uploaded document)"
    else:
        source_label = f"{att.original_filename} (attachment to email '{email.subject[:120]}')"
    drafts, coverage = chunker.build_chunks(all_units, source_label)

    # ---- store, then read back ----
    failed_pages = [r.page for r in page_results if r.status == "failed"]
    usage = {"input_tokens": sum(r.usage.get("input_tokens", 0) for r in page_results),
             "output_tokens": sum(r.usage.get("output_tokens", 0) for r in page_results),
             "vision_pages": sum(1 for r in page_results if r.method == "claude_vision")}
    try:
        with transaction.atomic():
            PageExtraction.objects.bulk_create([PageExtraction(
                run=run, page_number=r.page, status=r.status, method=r.method,
                orientation_applied=r.orientation_applied, orientation_confidence=r.orientation_confidence,
                ocr_mean_confidence=r.ocr_mean_confidence, escalation_reason=r.escalation_reason[:300],
                unit_count=len(r.units), error_message=r.error) for r in page_results])
            unit_rows = ExtractedUnit.objects.bulk_create([ExtractedUnit(
                run=run, page_number=u.page, order=i, kind=u.kind, text_raw=u.raw, text_clean=u.clean,
                data=u.data, bbox=u.bbox, section_path=paths[i], method=u.method, confidence=u.confidence,
                uncertain=u.uncertain, notes="; ".join(u.notes)[:4000], excluded_reason=u.excluded_reason)
                for i, u in enumerate(all_units)])
            chunk_rows = []
            for c_i, d in enumerate(drafts):
                display, embedding, digest = chunker.finalize(d)
                chunk_rows.append(Chunk(
                    run=run, email=email, chunk_index=c_i, kind=d.kind, section_path=d.section_path,
                    page_numbers=sorted(p for p in d.pages if p), embedding_text=embedding,
                    display_text=display, unit_ids=[str(unit_rows[i].id) for i in d.units],
                    regions=d.regions, content_sha256=digest, char_count=len(embedding),
                    has_uncertain_content=d.uncertain))
            Chunk.objects.bulk_create(chunk_rows)

            stored = {
                "pages": PageExtraction.objects.filter(run=run).count(),
                "units": ExtractedUnit.objects.filter(run=run).count(),
                "chunks": Chunk.objects.filter(run=run).count(),
            }
            expected = {"pages": len(page_results), "units": len(all_units), "chunks": len(drafts)}
            if stored != expected:
                raise RuntimeError(f"read-back mismatch: stored {stored}, expected {expected}")
    except Exception as exc:
        logger.exception("Storing extraction failed for run %s", run.id)
        return _finish(run, ExtractionRun.Status.FAILED, f"Storage failed, nothing kept: {exc}")

    stats = {
        "pages_total": page_count,
        "pages_extracted": sum(1 for r in page_results if r.status == "extracted"),
        "pages_blank": [r.page for r in page_results if r.status == "blank"],
        "pages_failed": failed_pages,
        "pages_with_warnings": {r.page: r.error for r in page_results if r.error and r.status != "failed"},
        "pages_escalated": {r.page: r.escalation_reason for r in page_results if r.escalation_reason},
        "rotated_pages": {r.page: r.orientation_applied for r in page_results if r.orientation_applied},
        "printed_pages": printed,
        "units_by_kind": _count(u.kind for u in all_units),
        "units_uncertain": sum(1 for u in all_units if u.uncertain),
        "chunks_by_kind": _count(d.kind for d in drafts),
        "coverage": coverage,
        "usage": usage,
        "elapsed_seconds": round(time.monotonic() - started, 1),
    }
    problems = []
    if failed_pages:
        problems.append(f"{len(failed_pages)} page(s) failed: {failed_pages[:30]}")
    if coverage["unmapped_units"]:
        problems.append(f"{len(coverage['unmapped_units'])} unit(s) not in any chunk")
    status = ExtractionRun.Status.PARTIAL if problems else ExtractionRun.Status.COMPLETE
    _finish(run, status, "; ".join(problems), stats)
    if status == ExtractionRun.Status.COMPLETE:
        att.extraction_runs.filter(status=ExtractionRun.Status.COMPLETE).exclude(pk=run.pk).update(
            status=ExtractionRun.Status.SUPERSEDED)
    write_receipts(run)
    return run


def consistent_printed_pages(page_results, min_support=3):
    """{physical page: printed page number}. A number read from a margin is kept only when its
    offset from the physical page agrees with the offset most pages show, so a stray figure in
    a footer (a year, a note number) is never reported as the page number."""
    offsets = {r.page: r.page - r.printed_page for r in page_results if r.printed_page}
    if not offsets:
        return {}
    counts = _count(offsets.values())
    best, support = max(counts.items(), key=lambda kv: kv[1])
    if support < min(min_support, len(page_results)):
        return {}
    return {page: page - best for page, off in offsets.items() if off == best}


def _count(items):
    out = {}
    for k in items:
        out[k] = out.get(k, 0) + 1
    return out


def _receipt_dir():
    d = Path(settings.PRIVATE_STORAGE_ROOT).resolve() / "receipts"
    d.mkdir(parents=True, exist_ok=True)
    return d


def write_receipts(run):
    """extraction_<run>.json (stage receipt) and chunks_<run>.jsonl (embedding inputs)."""
    att = run.attachment
    receipt = {
        "stage": "extraction_and_chunking", "run_id": str(run.id), "revision": run.revision,
        "attachment_id": str(att.id), "attachment_sha256": att.sha256, "filename": att.original_filename,
        "status": run.status, "error": run.error_message, "engine_versions": run.engine_versions,
        "stats": run.stats, "started_at": run.started_at.isoformat(),
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        "pages": list(run.page_results.values(
            "page_number", "status", "method", "orientation_applied", "ocr_mean_confidence",
            "escalation_reason", "unit_count", "error_message")),
    }
    d = _receipt_dir()
    (d / f"extraction_{run.id}.json").write_text(json.dumps(receipt, indent=2, default=str))
    with open(d / f"chunks_{run.id}.jsonl", "w") as fh:
        for c in run.chunks.order_by("chunk_index"):
            fh.write(json.dumps({
                "chunk_id": str(c.id), "text": c.embedding_text, "kind": c.kind,
                "pages": c.page_numbers, "section_path": c.section_path, "regions": c.regions,
                "unit_ids": c.unit_ids, "uncertain": c.has_uncertain_content, "sha256": c.content_sha256,
            }) + "\n")
    return d


# ---------- email thread chunks ----------

def build_email_chunks(record):
    """One chunk per thread message (split on paragraphs if long). Replaces earlier ones."""
    msgs = list(record.thread_messages.order_by("chronological_index"))
    max_chars = settings.CHUNK_MAX_CHARS
    with transaction.atomic():
        Chunk.objects.filter(email=record, run__isnull=True).delete()
        rows, index = [], 0
        for m in msgs:
            header = chunker.email_message_text(m, len(msgs), record.subject)
            body = cleaner.normalise_chars(m.body).strip()
            pieces, current = [], ""
            for para in body.split("\n\n"):
                if current and len(current) + len(para) > max_chars:
                    pieces.append(current)
                    current = para
                else:
                    current = f"{current}\n\n{para}".strip()
            pieces.append(current)
            for p_i, piece in enumerate(pieces):
                part = f" | Part {p_i + 1} of {len(pieces)}" if len(pieces) > 1 else ""
                embedding = f"{header}{part}\n\n{piece}"
                rows.append(Chunk(
                    email=record, thread_message=m, chunk_index=index, kind="email_message",
                    embedding_text=embedding, display_text=piece,
                    regions=[{"email_message_id": str(m.id), "char_start": m.char_start, "char_end": m.char_end}],
                    content_sha256=hashlib.sha256(embedding.encode()).hexdigest(),
                    char_count=len(embedding)))
                index += 1
        Chunk.objects.bulk_create(rows)
        stored = Chunk.objects.filter(email=record, run__isnull=True).count()
        if stored != len(rows):
            raise RuntimeError(f"email chunk read-back mismatch: {stored} != {len(rows)}")
    return rows
