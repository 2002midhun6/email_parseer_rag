from django import forms
from django.conf import settings
from email.parser import BytesHeaderParser

ALLOWED_EXTENSIONS = {".eml"}
HEADER_HINTS = ("from", "to", "subject", "date", "message-id", "mime-version")


class EmlUploadForm(forms.Form):
    eml_file = forms.FileField()

    def clean_eml_file(self):
        f = self.cleaned_data["eml_file"]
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