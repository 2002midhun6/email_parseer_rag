from django.core.management.base import BaseCommand, CommandError

from core.models import EmailAttachment, PdfDocument
from core.services.page_accounting import account_pages


class Command(BaseCommand):
    help = "Count and render every physical page of approved PDF attachments (safe to re-run)."

    def add_arguments(self, parser):
        target = parser.add_mutually_exclusive_group(required=True)
        target.add_argument("--attachment", help="EmailAttachment id")
        target.add_argument("--email", help="EmailRecord id: all its PDF attachments")
        target.add_argument("--pending", action="store_true",
                            help="Every approved PDF whose pages are not yet complete")
        parser.add_argument("--dpi", type=int, help="Render resolution (default PDF_RENDER_DPI)")
        parser.add_argument("--force", action="store_true", help="Re-render pages that are already done")

    def handle(self, *args, **opts):
        pdfs = EmailAttachment.objects.filter(detected_mime="application/pdf")
        if opts["attachment"]:
            targets = EmailAttachment.objects.filter(id=opts["attachment"])
        elif opts["email"]:
            targets = pdfs.filter(email_id=opts["email"])
        else:
            targets = pdfs.filter(processing_status=EmailAttachment.ProcStatus.APPROVED).exclude(
                pdf_document__status=PdfDocument.Status.COMPLETE)
        targets = list(targets)
        if not targets:
            raise CommandError("No matching attachments")

        failures = 0
        for att in targets:
            self.stdout.write(f"\n{att.original_filename} [{att.id}] sha256={att.sha256}")

            def progress(n, total, status):
                if status != "kept" or n == total:
                    self.stdout.write(f"  page {n}/{total}: {status}", ending="\r" if status == "rendered" else "\n")

            doc = account_pages(att, dpi=opts["dpi"], force=opts["force"], progress=progress)
            self.stdout.write("")
            self.stdout.write(f"  pdfium pages : {doc.page_count_pdfium}")
            self.stdout.write(f"  pypdf pages  : {doc.page_count_pypdf}")
            self.stdout.write(f"  rendered     : {doc.pages_rendered}")
            if doc.missing_pages:
                self.stdout.write(f"  missing      : {doc.missing_pages}")
            style = self.style.SUCCESS if doc.status == PdfDocument.Status.COMPLETE else self.style.ERROR
            self.stdout.write(style(f"  status       : {doc.status} {doc.error_message}"))
            failures += doc.status != PdfDocument.Status.COMPLETE
        if failures:
            raise CommandError(f"{failures} attachment(s) not fully accounted for")
