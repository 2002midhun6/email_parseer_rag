import uuid
from django.db import models


class EmailRecord(models.Model):
    class Status(models.TextChoices):
        PROCESSING = "processing", "Processing"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    original_filename = models.CharField(max_length=255)
    original_path = models.CharField(max_length=500)
    sha256 = models.CharField(max_length=64, db_index=True)
    message_id = models.CharField(max_length=998, blank=True)
    subject = models.TextField(blank=True)
    sender = models.TextField(blank=True)
    recipients = models.JSONField(default=list, blank=True)
    cc_recipients = models.JSONField(default=list, blank=True)
    sent_date = models.DateTimeField(null=True, blank=True)
    text_body = models.TextField(blank=True)
    html_body = models.TextField(blank=True)
    is_malformed = models.BooleanField(default=False)
    processing_status = models.CharField(max_length=20, choices=Status.choices, default=Status.PROCESSING)
    error_message = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.subject[:60] or '(no subject)'} [{self.id}]"


class EmailAttachment(models.Model):
    class ScanStatus(models.TextChoices):
        NOT_SCANNED = "not_scanned", "Not scanned"
        CLEAN = "clean", "Clean"
        INFECTED = "infected", "Infected"
        ERROR = "error", "Scan error"
        TIMEOUT = "timeout", "Scan timed out"
        UNAVAILABLE = "unavailable", "Scanner unavailable"
        HASH_MISMATCH = "hash_mismatch", "Integrity failure"

    class ProcStatus(models.TextChoices):
        QUARANTINED = "quarantined", "Quarantined"
        APPROVED = "approved", "Approved"
        BLOCKED = "blocked", "Blocked"
        ERROR = "error", "Error"
        REJECTED = "rejected", "Rejected"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    email = models.ForeignKey(EmailRecord, on_delete=models.CASCADE, related_name="attachments")
    position = models.PositiveIntegerField(default=0)
    original_filename = models.CharField(max_length=255)
    stored_filename = models.CharField(max_length=100, blank=True)
    declared_mime = models.CharField(max_length=255, blank=True)
    detected_mime = models.CharField(max_length=255, blank=True)
    file_size = models.BigIntegerField(default=0)
    sha256 = models.CharField(max_length=64, blank=True, db_index=True)
    quarantine_path = models.CharField(max_length=500, blank=True)
    approved_path = models.CharField(max_length=500, blank=True)
    malware_scan_status = models.CharField(max_length=20, choices=ScanStatus.choices, default=ScanStatus.NOT_SCANNED)
    processing_status = models.CharField(max_length=20, choices=ProcStatus.choices, default=ProcStatus.QUARANTINED)
    status_detail = models.TextField(blank=True)
    duplicate_of_position = models.PositiveIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["position"]

    def __str__(self):
        return f"{self.original_filename} ({self.processing_status})"


class SecurityScanLog(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    attachment = models.ForeignKey(EmailAttachment, on_delete=models.CASCADE, related_name="scan_logs")
    scanner_name = models.CharField(max_length=100)
    scanner_version = models.CharField(max_length=200, blank=True)
    scanned_at = models.DateTimeField()
    exit_code = models.IntegerField(null=True, blank=True)
    status = models.CharField(max_length=20)
    output = models.TextField(blank=True)

    class Meta:
        ordering = ["-scanned_at"]
