import logging

from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from .forms import EmlUploadForm
from .models import EmailRecord
from .services.email_processor import process_email_upload
from .services.html_sanitizer import build_srcdoc
from .services.secure_storage import StorageError, save_original_eml

logger = logging.getLogger(__name__)


@require_GET
def email_upload(request):
    return render(request, "core/email_upload.html", {
        "form": EmlUploadForm(),
        "max_bytes": settings.MAX_EML_UPLOAD_BYTES,
    })


@require_POST
def email_upload_api(request):
    form = EmlUploadForm(request.POST, request.FILES)
    if not form.is_valid():
        return JsonResponse({"ok": False, "errors": form.errors.get_json_data()}, status=400)

    upload = form.cleaned_data["eml_file"]
    try:
        stored = save_original_eml(upload)
    except StorageError:
        logger.exception("EML storage failed")
        return JsonResponse(
            {"ok": False, "errors": {"eml_file": [{"message": "Storage error."}]}}, status=500)

    record = process_email_upload(stored, upload.name)
    if record.processing_status != EmailRecord.Status.COMPLETED:
        return JsonResponse({"ok": False, "errors": {"eml_file": [
            {"message": f"File stored, but processing failed: {record.error_message}"}]}}, status=422)

    attachments = list(record.attachments.all())
    return JsonResponse({
        "ok": True,
        "id": str(record.id),
        "sha256": record.sha256,
        "subject": record.subject,
        "sender": record.sender,
        "malformed": record.is_malformed,
        "attachment_count": len(attachments),
        "attachments": [{
            "original_filename": a.original_filename, "status": a.processing_status,
            "scan_status": a.malware_scan_status, "scan_detail": a.status_detail,
        } for a in attachments],
        "redirect_url": reverse("core:email_details", args=[record.id]),
        "status": record.processing_status,
    })


@require_GET
def email_details(request, email_id):
    record = get_object_or_404(EmailRecord, pk=email_id)
    return render(request, "core/email_details.html", {
        "email": record,
        "attachments": record.attachments.all(),
        "html_srcdoc": build_srcdoc(record.html_body),
    })


@require_GET
def security_report(request, email_id):
    record = get_object_or_404(EmailRecord, pk=email_id)
    attachments = list(record.attachments.prefetch_related("scan_logs"))
    return render(request, "core/security_report.html", {
        "email": record,
        "attachments": attachments,
        "approved_count": sum(a.processing_status == "approved" for a in attachments),
        "not_approved_count": sum(a.processing_status != "approved" for a in attachments),
    })
