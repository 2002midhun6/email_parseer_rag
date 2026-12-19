import logging

from django.conf import settings
from functools import wraps

from django.db.models import Count
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from .forms import EmlUploadForm
from .models import EmailRecord
from .services.email_processor import process_document_upload, process_email_upload
from .services.html_sanitizer import build_srcdoc
from .services.secure_storage import StorageError, save_original_document, save_original_eml

logger = logging.getLogger(__name__)


def extra_page(view):
    """Pages other than Upload and Ask are hidden (404) unless EXTRA_PAGES is enabled."""
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not settings.EXTRA_PAGES_ENABLED:
            raise Http404("Page not available")
        return view(request, *args, **kwargs)
    return wrapper


@require_GET
def email_upload(request):
    recent = (EmailRecord.objects.filter(processing_status=EmailRecord.Status.COMPLETED)
              .annotate(attachment_count=Count("attachments")).order_by("-created_at")[:8])
    return render(request, "core/email_upload.html", {
        "form": EmlUploadForm(),
        "max_bytes": settings.MAX_EML_UPLOAD_BYTES,
        "max_mb": settings.MAX_EML_UPLOAD_BYTES // (1024 * 1024),
        "max_doc_bytes": settings.MAX_ATTACHMENT_BYTES,
        "max_doc_mb": settings.MAX_ATTACHMENT_BYTES // (1024 * 1024),
        "max_docs": settings.MAX_UPLOAD_DOCUMENTS,
        "recent": recent,
    })


def _upload_error(message, status):
    return JsonResponse({"ok": False, "errors": {"__all__": [{"message": message}]}}, status=status)


@require_POST
def email_upload_api(request):
    """POST eml_file (optional) and documents (optional, repeated); at least one file."""
    form = EmlUploadForm(request.POST, request.FILES)
    if not form.is_valid():
        return JsonResponse({"ok": False, "errors": form.errors.get_json_data()}, status=400)

    eml = form.cleaned_data.get("eml_file")
    uploaded = form.cleaned_data.get("documents") or []
    try:
        stored_eml = save_original_eml(eml) if eml else None
        documents = [{**save_original_document(d), "filename": d.name} for d in uploaded]
    except StorageError:
        logger.exception("Upload storage failed")
        return _upload_error("Storage error.", 500)

    if stored_eml:
        record = process_email_upload(stored_eml, eml.name, documents)
    else:
        record = process_document_upload(documents)
    if record.processing_status != EmailRecord.Status.COMPLETED:
        return _upload_error(f"Files stored, but processing failed: {record.error_message}", 422)

    attachments = list(record.attachments.all())
    direct = {d["sha256"] for d in record.uploaded_documents}
    return JsonResponse({
        "ok": True,
        "id": str(record.id),
        "source": record.source,
        "sha256": record.sha256,
        "subject": record.subject,
        "sender": record.sender,
        "malformed": record.is_malformed,
        "attachment_count": len(attachments),
        "attachments": [{
            "original_filename": a.original_filename, "status": a.processing_status,
            "scan_status": a.malware_scan_status, "scan_detail": a.status_detail,
            "uploaded_directly": a.sha256 in direct,
        } for a in attachments],
        "redirect_url": reverse("core:ask_page", args=[record.id]),
        "status": record.processing_status,
    })


@require_GET
@extra_page
def email_details(request, email_id):
    record = get_object_or_404(EmailRecord, pk=email_id)
    attachments = list(record.attachments.all())
    for a in attachments:                       # latest extraction run, shown as "Content" status
        a.latest_run = a.extraction_runs.order_by("-revision").first()
        a.chunk_count = a.latest_run.chunks.count() if a.latest_run else 0
    return render(request, "core/email_details.html", {
        "email": record,
        "attachments": attachments,
        "html_srcdoc": build_srcdoc(record.html_body),
    })


@require_GET
@extra_page
def security_report(request, email_id):
    record = get_object_or_404(EmailRecord, pk=email_id)
    attachments = list(record.attachments.prefetch_related("scan_logs"))
    return render(request, "core/security_report.html", {
        "email": record,
        "attachments": attachments,
        "approved_count": sum(a.processing_status == "approved" for a in attachments),
        "not_approved_count": sum(a.processing_status != "approved" for a in attachments),
    })


# ---------------- query phase ----------------

import json  # noqa: E402

from .querying.pipeline import answer_question, questions_in_email, serialize  # noqa: E402
from .services.index_status import index_status  # noqa: E402


@require_GET
def ask_page(request, email_id):
    record = get_object_or_404(EmailRecord, pk=email_id)
    return render(request, "core/ask.html", {
        "email": record,
        "email_questions": questions_in_email(record),
        "index": index_status(record),
        "history": record.queries.all()[:20],
    })


@require_GET
def index_status_api(request, email_id):
    record = get_object_or_404(EmailRecord, pk=email_id)
    return JsonResponse(index_status(record))


@require_POST
def ask_api(request, email_id):
    record = get_object_or_404(EmailRecord, pk=email_id)
    try:
        body = json.loads(request.body or b"{}")
    except json.JSONDecodeError:
        return JsonResponse({"ok": False, "error": "Body must be JSON: {\"question\": \"...\"}"}, status=400)
    question = (body.get("question") or "").strip()
    if not question or len(question) > 2000:
        return JsonResponse({"ok": False, "error": "Question must be 1-2000 characters."}, status=400)
    index = index_status(record)
    if index["state"] == "indexing" and not body.get("allow_incomplete"):
        # Retrieval would only see part of the email's content: say so instead of answering.
        return JsonResponse({"ok": False, "error": index["message"], "index": index,
                             "can_ask_anyway": True}, status=409)
    result = answer_question(record, question, index=index)
    return JsonResponse({"ok": result.status != "failed", "result": serialize(result)},
                        status=200 if result.status != "failed" else 502)
