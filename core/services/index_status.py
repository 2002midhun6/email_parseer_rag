"""How complete is an email's search index right now?

Questions can be asked at any time, but retrieval only sees what is already stored: the email
thread from upload onwards, document chunks once extracted, vector matches once embedded.
This module reports that state so an answer is never presented as final while the index is
still being built, and permanent gaps (blocked or failed documents) are stated, not hidden.

state:
  indexing         the worker still has work for this email (extraction or embedding)
  ready            every document is extracted and every chunk has a vector
  ready_with_gaps  nothing more will happen automatically, but something is missing
"""
from django.conf import settings

from ..models import EmailAttachment, ExtractionRun
from .embeddings import eligible_chunks
from .worker import _missing_embedding, pending_attachments

INDEXING, READY, READY_WITH_GAPS = "indexing", "ready", "ready_with_gaps"


def _document(att, pending_ids):
    run = att.extraction_runs.order_by("-revision").first()
    doc = {"id": str(att.id), "filename": att.original_filename}
    if (att.processing_status != EmailAttachment.ProcStatus.APPROVED
            or att.malware_scan_status != EmailAttachment.ScanStatus.CLEAN):
        return {**doc, "state": "not_indexed",
                "detail": f"{att.get_processing_status_display()}: {att.status_detail}"[:300]}
    if run and run.status == ExtractionRun.Status.RUNNING:
        return {**doc, "state": "extracting", "detail": f"revision {run.revision} running"}
    if att.id in pending_ids:
        return {**doc, "state": "waiting", "detail": "waiting for the worker"}
    if run and run.status == ExtractionRun.Status.COMPLETE:
        return {**doc, "state": "extracted", "detail": ""}
    if run and run.status == ExtractionRun.Status.PARTIAL:
        return {**doc, "state": "partial", "detail": run.error_message[:300]}
    return {**doc, "state": "failed",
            "detail": (run.error_message if run else "never extracted")[:300]}


def index_status(email):
    pending_ids = set(pending_attachments().filter(email=email).values_list("id", flat=True))
    docs = [_document(a, pending_ids) for a in email.attachments.all()]
    chunks = eligible_chunks(email)
    total = chunks.count()
    missing = _missing_embedding(chunks).count()

    busy = [d for d in docs if d["state"] in ("waiting", "extracting")]
    embedding_pending = missing > 0 and settings.AUTO_EMBED
    gaps = [f"{d['filename']}: {d['state'].replace('_', ' ')} ({d['detail']})"
            for d in docs if d["state"] in ("not_indexed", "failed", "partial")]
    if missing and not settings.AUTO_EMBED:
        gaps.append(f"{missing} chunk(s) have no vector (AUTO_EMBED is off; run the embed command)")

    if busy or embedding_pending:
        state = INDEXING
        parts = [f"{len(busy)} document(s) still being extracted"] if busy else []
        if missing:
            parts.append(f"{total - missing}/{total} chunks have vectors")
        message = "Indexing in progress: " + "; ".join(parts) + ". Answers now may miss document content."
    elif gaps:
        state = READY_WITH_GAPS
        message = "Indexed, with gaps: " + "; ".join(gaps)
    else:
        state = READY
        message = f"Fully indexed: {len(docs)} document(s), {total} chunks, all with vectors."
    return {"state": state, "message": message, "documents": docs, "chunks": total,
            "chunks_with_vectors": total - missing, "gaps": gaps}
