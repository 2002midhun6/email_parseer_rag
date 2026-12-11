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
