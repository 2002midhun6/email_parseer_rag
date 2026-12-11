import logging

from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET, require_POST

from .forms import EmlUploadForm
from .services.secure_storage import save_original_eml, StorageError
from .services.email_parser import load_message, extract_metadata, EmailParseError
from .services.attachment_extractor import extract_attachments
from .services.email_processor import process_attachments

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

    try:
        stored = save_original_eml(form.cleaned_data["eml_file"])
    except StorageError:
        logger.exception("EML storage failed")
        return JsonResponse(
            {"ok": False, "errors": {"eml_file": [{"message": "Storage error."}]}}, status=500)

    try:
        msg = load_message(stored["path"])
        meta = extract_metadata(msg)
        attachments = extract_attachments(msg)
    except EmailParseError:
        return JsonResponse({"ok": False, "errors": {"eml_file": [
            {"message": "File stored, but the email could not be parsed."}]}}, status=422)

    attachments = process_attachments(attachments)

    logger.info("EML %s processed: %d attachments", stored["id"], len(attachments))
    return JsonResponse({
        "ok": True,
        "id": str(stored["id"]),
        "sha256": stored["sha256"],
        "subject": meta["subject"],
        "sender": meta["sender"],
        "malformed": meta["is_malformed"],
        "attachment_count": len(attachments),
        "attachments": [
            {k: a.get(k) for k in ("original_filename", "declared_mime", "detected_mime", "size",
                                   "sha256", "status", "scan_status", "scan_detail", "duplicate_of")}
            for a in attachments
        ],
        "status": "processed",
    })
