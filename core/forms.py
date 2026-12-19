from django import forms
from django.conf import settings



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


class DocumentUploadForm(forms.Form):
    """One or more documents (no email files)."""
    documents = MultipleFileField(required=False)

    def clean_documents(self):
        docs = self.cleaned_data.get("documents") or []
        if len(docs) > settings.MAX_UPLOAD_DOCUMENTS:
            raise forms.ValidationError(f"Up to {settings.MAX_UPLOAD_DOCUMENTS} documents can be uploaded at once.")
        limit_mb = settings.MAX_ATTACHMENT_BYTES // (1024 * 1024)
        for d in docs:
            name = (d.name or "").lower()
            if name.endswith(".eml"):
                raise forms.ValidationError(f"'{d.name}' is an email file; upload the documents themselves.")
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
        if not self.errors and not data.get("documents"):
            raise forms.ValidationError("Choose one or more documents to upload.")
        return data
