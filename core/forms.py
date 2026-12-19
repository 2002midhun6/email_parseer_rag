from django import forms
from django.conf import settings
from email.parser import BytesHeaderParser

ALLOWED_EXTENSIONS = {".eml"}
HEADER_HINTS = ("from", "to", "subject", "date", "message-id", "mime-version")


# Documents that can be uploaded directly. Legacy .doc/.xls/.ppt are accepted inside emails
# (and fail extraction visibly) but refused here, where the user can convert them first.
DOCUMENT_EXTENSIONS = (".pdf", ".docx", ".xlsx", ".pptx", ".png", ".jpg", ".jpeg", ".gif", ".txt", ".csv")
LEGACY_EXTENSIONS = (".doc", ".xls", ".ppt")


class MultipleFileInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class MultipleFileField(forms.FileField):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault("widget", MultipleFileInput())
        super().__init__(*args, **kwargs)

    def clean(self, data, initial=None):
        if isinstance(data, (list, tuple)):
            return [super(MultipleFileField, self).clean(d, initial) for d in data]
        return [super().clean(data, initial)] if data else []


class EmlUploadForm(forms.Form):
    """An .eml email, documents, or both. Documents sent with an email are added to it as
    extra attachments; documents on their own become a documents-only upload."""
    eml_file = forms.FileField(required=False)
    documents = MultipleFileField(required=False)

    def clean_eml_file(self):
        f = self.cleaned_data.get("eml_file")
        if not f:
            return None
        name = (f.name or "").lower()
        if not any(name.endswith(e) for e in ALLOWED_EXTENSIONS):
            raise forms.ValidationError("Only .eml files are allowed.")
        if f.size == 0:
            raise forms.ValidationError("The file is empty.")
        if f.size > settings.MAX_EML_UPLOAD_BYTES:
            raise forms.ValidationError(
                f"File exceeds {settings.MAX_EML_UPLOAD_BYTES // (1024*1024)} MB limit.")
        head = f.read(65536)
        f.seek(0)
        if b"\x00" in head:
            raise forms.ValidationError("File does not look like a text-based EML.")
        msg = BytesHeaderParser().parsebytes(head)
        if not any(msg.get(h) for h in HEADER_HINTS):
            raise forms.ValidationError("No valid email headers found.")
        return f
    def clean_documents(self):
        docs = self.cleaned_data.get("documents") or []
        if len(docs) > settings.MAX_UPLOAD_DOCUMENTS:
            raise forms.ValidationError(f"Up to {settings.MAX_UPLOAD_DOCUMENTS} documents can be uploaded at once.")
        limit_mb = settings.MAX_ATTACHMENT_BYTES // (1024 * 1024)
        for d in docs:
            name = (d.name or "").lower()
            if name.endswith(".eml"):
                raise forms.ValidationError(f"'{d.name}' is an email: upload it as the email file.")
            if name.endswith(LEGACY_EXTENSIONS):
                raise forms.ValidationError(
                    f"'{d.name}' is a legacy Office file; save it as .docx, .xlsx or .pptx first.")
            if not name.endswith(DOCUMENT_EXTENSIONS):
                raise forms.ValidationError(
                    f"'{d.name}' is not a supported document (PDF, Word, Excel, PowerPoint, image, text or CSV).")
            if d.size == 0:
                raise forms.ValidationError(f"'{d.name}' is empty.")
            if d.size > settings.MAX_ATTACHMENT_BYTES:
                raise forms.ValidationError(f"'{d.name}' exceeds the {limit_mb} MB limit per document.")
        return docs

    def clean(self):
        data = super().clean()
        if not self.errors and not data.get("eml_file") and not data.get("documents"):
            raise forms.ValidationError("Choose an .eml email, one or more documents, or both.")
        return data
