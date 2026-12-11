from django.contrib import admin
from .models import EmailAttachment, EmailRecord, SecurityScanLog


class NoAddAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False
@admin.register(EmailRecord)
class EmailRecordAdmin(admin.ModelAdmin):
    list_display = ("subject", "sender", "processing_status", "created_at")
    list_filter = ("processing_status",)
    search_fields = ("subject", "sender", "message_id", "sha256")
    readonly_fields = [f.name for f in EmailRecord._meta.fields]


@admin.register(EmailAttachment)
class EmailAttachmentAdmin(admin.ModelAdmin):
    list_display = ("original_filename", "processing_status", "malware_scan_status", "file_size", "email")
    list_filter = ("processing_status", "malware_scan_status")
    search_fields = ("original_filename", "sha256")
    readonly_fields = [f.name for f in EmailAttachment._meta.fields]


@admin.register(SecurityScanLog)
class SecurityScanLogAdmin(admin.ModelAdmin):
    list_display = ("attachment", "scanner_name", "scanner_version", "status", "exit_code", "scanned_at")
    readonly_fields = [f.name for f in SecurityScanLog._meta.fields]


from .models import EmailThreadMessage, PdfDocument, PdfPage  # noqa: E402


@admin.register(EmailThreadMessage)
class EmailThreadMessageAdmin(admin.ModelAdmin):
    list_display = ("email", "chronological_index", "is_latest", "sender", "sent_at", "source")
    readonly_fields = [f.name for f in EmailThreadMessage._meta.fields]


@admin.register(PdfDocument)
class PdfDocumentAdmin(admin.ModelAdmin):
    list_display = ("attachment", "status", "page_count_pdfium", "page_count_pypdf", "pages_rendered", "finished_at")
    readonly_fields = [f.name for f in PdfDocument._meta.fields]


@admin.register(PdfPage)
class PdfPageAdmin(admin.ModelAdmin):
    list_display = ("document", "page_number", "status", "rotation", "native_char_count")
    list_filter = ("status",)
    readonly_fields = [f.name for f in PdfPage._meta.fields]


from .models import Chunk, ExtractedUnit, ExtractionRun, PageExtraction  # noqa: E402


@admin.register(ExtractionRun)
class ExtractionRunAdmin(admin.ModelAdmin):
    list_display = ("attachment", "revision", "engine", "status", "started_at", "finished_at")
    list_filter = ("status",)
    readonly_fields = [f.name for f in ExtractionRun._meta.fields]


@admin.register(PageExtraction)
class PageExtractionAdmin(admin.ModelAdmin):
    list_display = ("run", "page_number", "status", "method", "orientation_applied", "ocr_mean_confidence")
    list_filter = ("status", "method")
    readonly_fields = [f.name for f in PageExtraction._meta.fields]


@admin.register(ExtractedUnit)
class ExtractedUnitAdmin(admin.ModelAdmin):
    list_display = ("run", "page_number", "order", "kind", "method", "uncertain", "excluded_reason")
    list_filter = ("kind", "method", "uncertain")
    search_fields = ("text_clean",)
    readonly_fields = [f.name for f in ExtractedUnit._meta.fields]


@admin.register(Chunk)
class ChunkAdmin(admin.ModelAdmin):
    list_display = ("email", "run", "chunk_index", "kind", "page_numbers", "char_count", "has_uncertain_content")
    list_filter = ("kind", "has_uncertain_content")
    search_fields = ("embedding_text",)
    readonly_fields = [f.name for f in Chunk._meta.fields]


from .models import ChunkEmbedding  # noqa: E402


@admin.register(ChunkEmbedding)
class ChunkEmbeddingAdmin(admin.ModelAdmin):
    list_display = ("chunk", "model", "dims", "created_at")
    readonly_fields = [f.name for f in ChunkEmbedding._meta.fields]


from .models import QueryRecord  # noqa: E402


@admin.register(QueryRecord)
class QueryRecordAdmin(admin.ModelAdmin):
    list_display = ("question", "email", "status", "llm_model", "latency_ms", "created_at")
    list_filter = ("status",)
    search_fields = ("question", "answer_text")
    readonly_fields = [f.name for f in QueryRecord._meta.fields]
