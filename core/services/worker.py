"""Background worker: turns approved attachments into stored chunks without manual commands.

The upload request stops after the malware scan (fast). This worker picks up every attachment that
is approved and clean but has no finished extraction, and runs the normal pipeline on it:
page accounting (PDF) -> extraction/OCR -> cleaning -> chunking -> storage. Once every document
of an email is finished, it embeds the email's chunks with Gemini (AUTO_EMBED, on by default).
Emails without attachments are embedded too (their thread chunks).

The job list is the database itself, so nothing is lost if the worker stops: on restart it finds
the same pending attachments again. A PostgreSQL advisory lock allows only one worker at a time.
"""
import logging
import time

from django.conf import settings
from django.db import connection
from django.db.models import Count, Exists, OuterRef, Q
from django.utils import timezone

from ..models import Chunk, ChunkEmbedding, EmailAttachment, EmailRecord, ExtractionRun

logger = logging.getLogger(__name__)

LOCK_KEY = 7_340_215_118          # any fixed number; identifies "the extraction worker" lock
INTERRUPTED = "Interrupted: the worker stopped before this run finished"

# A run in one of these states means "already handled": do not start another automatically.
_SETTLED = [ExtractionRun.Status.RUNNING, ExtractionRun.Status.COMPLETE,
            ExtractionRun.Status.PARTIAL, ExtractionRun.Status.SUPERSEDED]


class WorkerBusy(Exception):
    pass


def pending_attachments():
    """Approved + clean attachments with no settled run and fewer than the allowed failed attempts."""
    return (EmailAttachment.objects
            .filter(processing_status=EmailAttachment.ProcStatus.APPROVED,
                    malware_scan_status=EmailAttachment.ScanStatus.CLEAN)
            .annotate(settled=Count("extraction_runs", filter=Q(extraction_runs__status__in=_SETTLED)),
                      attempts=Count("extraction_runs"))
            .filter(settled=0, attempts__lt=settings.EXTRACTION_MAX_ATTEMPTS)
            .order_by("created_at", "position"))


def recover_interrupted():
    """Runs still 'running' when a worker starts were cut off by a crash or Ctrl+C: mark them failed
    so the attachment becomes eligible for another attempt. Only safe while holding the lock."""
    return ExtractionRun.objects.filter(status=ExtractionRun.Status.RUNNING).update(
        status=ExtractionRun.Status.FAILED, error_message=INTERRUPTED, finished_at=timezone.now())


# Embedding attempts in this worker process: email_id -> time of last attempt. An email is tried
# at most once per EMBED_RETRY_SECONDS, so a Gemini outage or missing key cannot cause a tight loop.
_embed_tried = {}


def _missing_embedding(chunks):
    has_vec = ChunkEmbedding.objects.filter(chunk=OuterRef("pk"), model=settings.EMBEDDING_MODEL,
                                            dims=settings.EMBEDDING_DIMS)
    return chunks.filter(~Exists(has_vec))


def emails_needing_embedding():
    """Emails whose eligible chunks lack vectors and whose documents are all finished."""
    from .embeddings import eligible_chunks
    candidates = _missing_embedding(Chunk.objects.all()).values_list("email_id", flat=True).distinct()
    busy = set(pending_attachments().values_list("email_id", flat=True))
    busy |= set(ExtractionRun.objects.filter(status=ExtractionRun.Status.RUNNING)
                .values_list("attachment__email_id", flat=True))
    now = time.monotonic()
    for email in EmailRecord.objects.filter(id__in=candidates).exclude(id__in=busy).order_by("created_at"):
        last = _embed_tried.get(email.id)
        if last is not None and now - last < settings.EMBED_RETRY_SECONDS:
            continue
        if _missing_embedding(eligible_chunks(email)).exists():
            yield email


def embed_next(log=lambda m: None):
    """Embed one waiting email. Returns the email, or None if nothing is waiting."""
    if not settings.AUTO_EMBED:
        return None
    email = next(emails_needing_embedding(), None)
    if email is None:
        return None
    from .embeddings import embed_email
    _embed_tried[email.id] = time.monotonic()
    log(f"embedding email {email.id} ({email.subject[:60]})")
    try:
        r = embed_email(email, progress=lambda done, total: log(f"  vectors {done}/{total}"))
        state = "complete" if r["complete"] else "INCOMPLETE"
        log(f"  {state}: {r['embedded_chunks']}/{r['eligible_chunks']} chunks have vectors "
            f"({r['embedded_now']} new, {r['skipped_unchanged']} unchanged)")
    except Exception as exc:                     # embedding failure must not stop the worker
        logger.exception("Auto-embed failed for email %s", email.id)
        log(f"  embedding failed: {exc} (retry in {settings.EMBED_RETRY_SECONDS}s)")
    return email


def process_next(log=lambda m: None):
    """Process one pending attachment. Returns its ExtractionRun, or None if nothing is waiting."""
    from ..extraction.pipeline import run_extraction
    att = pending_attachments().select_related("email").first()
    if att is None:
        return None
    log(f"extracting {att.original_filename} [{att.id}] from email {att.email_id}")
    try:
        run = run_extraction(att, progress=lambda m: log(f"  {m}"))
    except Exception as exc:                     # run_extraction records most failures itself
        logger.exception("Worker: extraction crashed for attachment %s", att.id)
        run = (att.extraction_runs.order_by("-revision").first())
        if run and run.status == ExtractionRun.Status.RUNNING:
            run.status = ExtractionRun.Status.FAILED
            run.error_message = f"{type(exc).__name__}: {exc}"[:4000]
            run.finished_at = timezone.now()
            run.save()
        log(f"  crashed: {exc}")
        return run
    chunks = (run.stats or {}).get("chunks_by_kind", {})
    log(f"  revision {run.revision}: {run.status} {run.error_message} chunks={chunks}")
    return run


def _try_lock():
    with connection.cursor() as cur:
        cur.execute("SELECT pg_try_advisory_lock(%s)", [LOCK_KEY])
        return cur.fetchone()[0]


def _unlock():
    with connection.cursor() as cur:
        cur.execute("SELECT pg_advisory_unlock(%s)", [LOCK_KEY])


def run_worker(poll_seconds=5, once=False, log=print):
    """Main loop. once=True processes everything currently pending, then returns."""
    if not _try_lock():
        raise WorkerBusy("Another worker is already running")
    _embed_tried.clear()
    try:
        n = recover_interrupted()
        if n:
            log(f"marked {n} interrupted run(s) as failed; they will be retried")
        processed = 0
        while True:
            if process_next(log) is not None:    # 1st priority: extract waiting documents
                processed += 1
                continue                         # more work may be waiting: no sleep
            if embed_next(log) is not None:      # 2nd: embed emails whose documents are done
                continue
            if once:
                return processed
            time.sleep(poll_seconds)
    finally:
        _unlock()
