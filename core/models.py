import uuid
from django.db import models
from pgvector.django import VectorField


class EmailRecord(models.Model):
    """One upload: an .eml email (with any documents uploaded alongside it), or documents
    uploaded on their own (source=documents: no email, no thread)."""
    class Status(models.TextChoices):
        PROCESSING = "processing", "Processing"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"

    class Source(models.TextChoices):
        EMAIL = "email", "Email"
        DOCUMENTS = "documents", "Documents only"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    source = models.CharField(max_length=20, choices=Source.choices, default=Source.EMAIL)
    original_filename = models.CharField(max_length=255)
    original_path = models.CharField(max_length=500, blank=True)
    # Originals of documents uploaded directly (not inside the .eml):
    # [{"filename", "path", "sha256", "size"}], kept so the upload can be reprocessed.
    uploaded_documents = models.JSONField(default=list, blank=True)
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


class EmailThreadMessage(models.Model):
    """One message of the conversation: the MIME message itself or a quoted earlier one."""

    class Source(models.TextChoices):
        MIME_HEADERS = "mime_headers", "MIME headers (the delivered message)"
        QUOTED = "quoted", "Quoted history in the body"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    email = models.ForeignKey(EmailRecord, on_delete=models.CASCADE, related_name="thread_messages")
    body_position = models.PositiveIntegerField(help_text="0 = top of the body (normally the newest)")
    chronological_index = models.PositiveIntegerField(help_text="0 = oldest message")
    is_latest = models.BooleanField(default=False)
    source = models.CharField(max_length=20, choices=Source.choices)
    sender = models.TextField(blank=True)
    recipients = models.JSONField(default=list, blank=True)
    cc_recipients = models.JSONField(default=list, blank=True)
    subject = models.TextField(blank=True)
    sent_raw = models.CharField(max_length=200, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    body = models.TextField(blank=True)
    char_start = models.PositiveIntegerField(help_text="Offset of this message in EmailRecord.text_body")
    char_end = models.PositiveIntegerField()
    parse_notes = models.TextField(blank=True)

    class Meta:
        ordering = ["email", "chronological_index"]
        constraints = [
            models.UniqueConstraint(fields=["email", "body_position"], name="uniq_thread_body_position"),
            models.UniqueConstraint(fields=["email", "chronological_index"], name="uniq_thread_chrono_index"),
        ]

    def __str__(self):
        return f"#{self.chronological_index} {self.sender[:40]} {self.sent_raw}"


class PdfDocument(models.Model):
    """Page accounting for one approved PDF attachment."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        COMPLETE = "complete", "All pages accounted for"
        INCOMPLETE = "incomplete", "Some pages failed"
        FAILED = "failed", "Failed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    attachment = models.OneToOneField(EmailAttachment, on_delete=models.CASCADE, related_name="pdf_document")
    sha256_verified = models.CharField(max_length=64, blank=True)
    page_count_pdfium = models.IntegerField(null=True, blank=True)
    page_count_pypdf = models.IntegerField(null=True, blank=True)
    pages_rendered = models.IntegerField(default=0)
    pages_failed = models.IntegerField(default=0)
    missing_pages = models.JSONField(default=list, blank=True)
    render_dpi = models.PositiveIntegerField(default=200)
    pdf_metadata = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    error_message = models.TextField(blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"{self.attachment.original_filename}: {self.status}"


class PdfPage(models.Model):
    class Status(models.TextChoices):
        RENDERED = "rendered", "Rendered"
        FAILED = "failed", "Failed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    document = models.ForeignKey(PdfDocument, on_delete=models.CASCADE, related_name="pages")
    page_number = models.PositiveIntegerField(help_text="Physical page, 1-based")
    width_pt = models.FloatField(null=True, blank=True)
    height_pt = models.FloatField(null=True, blank=True)
    rotation = models.IntegerField(default=0, help_text="/Rotate value from the PDF, degrees")
    native_char_count = models.IntegerField(default=0, help_text="Characters in the PDF text layer")
    image_path = models.CharField(max_length=500, blank=True)
    image_sha256 = models.CharField(max_length=64, blank=True)
    image_width = models.IntegerField(null=True, blank=True)
    image_height = models.IntegerField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices)
    error_message = models.TextField(blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["document", "page_number"]
        constraints = [
            models.UniqueConstraint(fields=["document", "page_number"], name="uniq_pdf_page_number"),
        ]

    def __str__(self):
        return f"page {self.page_number} ({self.status})"


class ExtractionRun(models.Model):
    """One extraction + cleaning + chunking pass over an approved attachment (a revision)."""

    class Status(models.TextChoices):
        RUNNING = "running", "Running"
        COMPLETE = "complete", "Complete"
        PARTIAL = "partial", "Partial: some pages or parts failed"
        FAILED = "failed", "Failed"
        SUPERSEDED = "superseded", "Superseded by a newer revision"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    attachment = models.ForeignKey(EmailAttachment, on_delete=models.CASCADE, related_name="extraction_runs")
    revision = models.PositiveIntegerField()
    engine = models.CharField(max_length=50, help_text="auto | tesseract | claude")
    engine_versions = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.RUNNING)
    stats = models.JSONField(default=dict, blank=True)
    error_message = models.TextField(blank=True)
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["attachment", "-revision"]
        constraints = [
            models.UniqueConstraint(fields=["attachment", "revision"], name="uniq_extraction_revision"),
        ]

    def __str__(self):
        return f"{self.attachment.original_filename} r{self.revision} ({self.status})"


class PageExtraction(models.Model):
    """What happened to one physical page (or sheet/slide) in a run. Nothing is silently skipped."""

    class Status(models.TextChoices):
        EXTRACTED = "extracted", "Extracted"
        BLANK = "blank", "No readable content"
        FAILED = "failed", "Failed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    run = models.ForeignKey(ExtractionRun, on_delete=models.CASCADE, related_name="page_results")
    page_number = models.PositiveIntegerField()
    status = models.CharField(max_length=20, choices=Status.choices)
    method = models.CharField(max_length=50, blank=True)
    orientation_applied = models.IntegerField(default=0, help_text="Degrees the page image was rotated to be upright")
    orientation_confidence = models.FloatField(null=True, blank=True)
    ocr_mean_confidence = models.FloatField(null=True, blank=True)
    escalation_reason = models.CharField(max_length=300, blank=True)
    unit_count = models.IntegerField(default=0)
    error_message = models.TextField(blank=True)

    class Meta:
        ordering = ["run", "page_number"]
        constraints = [
            models.UniqueConstraint(fields=["run", "page_number"], name="uniq_page_extraction"),
        ]


class ExtractedUnit(models.Model):
    """One piece of source content in reading order: a heading, paragraph, table, chart, footnote..."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    run = models.ForeignKey(ExtractionRun, on_delete=models.CASCADE, related_name="units")
    page_number = models.PositiveIntegerField(null=True, blank=True)
    order = models.PositiveIntegerField(help_text="Reading order within the run")
    kind = models.CharField(max_length=30)
    text_raw = models.TextField(blank=True, help_text="Exactly as read")
    text_clean = models.TextField(blank=True, help_text="Normalised for search and embedding")
    data = models.JSONField(default=dict, blank=True, help_text="Table cells, chart series, etc.")
    bbox = models.JSONField(null=True, blank=True, help_text="[x0,y0,x1,y1] as 0-1 fractions of the upright page")
    section_path = models.JSONField(default=list, blank=True)
    method = models.CharField(max_length=50)
    confidence = models.FloatField(null=True, blank=True)
    uncertain = models.BooleanField(default=False)
    notes = models.TextField(blank=True)
    excluded_reason = models.CharField(max_length=200, blank=True,
                                       help_text="Why this unit is not in any chunk (e.g. repeated page footer)")

    class Meta:
        ordering = ["run", "order"]
        constraints = [
            models.UniqueConstraint(fields=["run", "order"], name="uniq_unit_order"),
        ]


class Chunk(models.Model):
    """Embedding-ready text with full provenance back to units, pages and regions."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    run = models.ForeignKey(ExtractionRun, on_delete=models.CASCADE, null=True, blank=True, related_name="chunks")
    email = models.ForeignKey(EmailRecord, on_delete=models.CASCADE, related_name="chunks")
    thread_message = models.ForeignKey(EmailThreadMessage, on_delete=models.CASCADE, null=True, blank=True,
                                       related_name="chunks")
    chunk_index = models.PositiveIntegerField()
    kind = models.CharField(max_length=30, help_text="email_message | text | table | figure | footnote")
    section_path = models.JSONField(default=list, blank=True)
    page_numbers = models.JSONField(default=list, blank=True)
    embedding_text = models.TextField(help_text="Exactly what is sent to the embedding model")
    display_text = models.TextField(help_text="The content without the context header")
    unit_ids = models.JSONField(default=list, blank=True)
    regions = models.JSONField(default=list, blank=True, help_text="[{page, bbox}] for citations")
    content_sha256 = models.CharField(max_length=64, db_index=True)
    char_count = models.IntegerField(default=0)
    has_uncertain_content = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["email", "run", "chunk_index"]
        constraints = [
            models.UniqueConstraint(fields=["run", "chunk_index"], name="uniq_chunk_index_per_run"),
        ]


class ChunkEmbedding(models.Model):
    """One vector for one chunk under one embedding model + dimensionality.

    Stored in a pgvector `vector` column (float32, exact). Search is exact kNN: there is
    deliberately no ANN index (HNSW/IVFFlat), so every vector is compared and recall is 100%.
    vector_sha256 is the SHA-256 of the float32 bytes, re-checked on read-back.
    Re-embedding the same chunk text with the same model is skipped, so retries never create
    duplicate logical records."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    chunk = models.ForeignKey(Chunk, on_delete=models.CASCADE, related_name="embeddings")
    model = models.CharField(max_length=100)
    dims = models.PositiveIntegerField()
    input_format = models.CharField(max_length=50, help_text="How the text was wrapped before embedding")
    input_sha256 = models.CharField(max_length=64, help_text="SHA-256 of the exact text sent")
    embedding = VectorField(help_text="pgvector column; length = dims (model setting)")
    vector_sha256 = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["chunk", "model", "dims"], name="uniq_chunk_embedding"),
        ]
        indexes = [models.Index(fields=["model", "dims"])]

    def __str__(self):
        return f"{self.model}/{self.dims} for chunk {self.chunk_id}"


class QueryRecord(models.Model):
    """One question asked against an email's indexed corpus: evidence, answer, verification."""

    class Status(models.TextChoices):
        ANSWERED = "answered", "Answered"
        PARTIAL = "partially_answered", "Partially answered"
        UNSUPPORTED = "unsupported", "Not supported by the sources"
        FAILED = "failed", "Failed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    email = models.ForeignKey(EmailRecord, on_delete=models.CASCADE, related_name="queries")
    question = models.TextField()
    status = models.CharField(max_length=30, choices=Status.choices)
    answer_text = models.TextField(blank=True)
    response = models.JSONField(default=dict, blank=True, help_text="Claims, calculations, missing information")
    verification = models.JSONField(default=dict, blank=True, help_text="Python checks of citations and maths")
    evidence = models.JSONField(default=list, blank=True, help_text="Retrieved chunks shown to the model")
    llm_model = models.CharField(max_length=100, blank=True)
    embedding_model = models.CharField(max_length=100, blank=True)
    usage = models.JSONField(default=dict, blank=True)
    latency_ms = models.IntegerField(default=0)
    error_message = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.question[:60]} ({self.status})"
