from django.core.management.base import BaseCommand, CommandError

from core.extraction.pipeline import build_email_chunks, run_extraction
from core.models import EmailAttachment, EmailRecord, ExtractionRun


def _pages(spec):
    if not spec:
        return None
    out = set()
    for part in spec.split(","):
        a, _, b = part.partition("-")
        out.update(range(int(a), int(b or a) + 1))
    return out


class Command(BaseCommand):
    help = ("Extract, clean and chunk approved attachments (OCR, rotation, tables, charts) and build "
            "email-thread chunks. Writes receipts and a JSONL of embedding inputs.")

    def add_arguments(self, parser):
        target = parser.add_mutually_exclusive_group(required=True)
        target.add_argument("--attachment", help="EmailAttachment id")
        target.add_argument("--email", help="EmailRecord id: thread chunks + all approved attachments")
        parser.add_argument("--engine", choices=["auto", "tesseract", "claude"],
                            help="Default: EXTRACTION_ENGINE setting")
        parser.add_argument("--pages", help="Only these pages, e.g. 1-5,9 (a trial run; result is PARTIAL)")

    def handle(self, *args, **opts):
        if opts["email"]:
            record = EmailRecord.objects.get(id=opts["email"])
            rows = build_email_chunks(record)
            self.stdout.write(f"email thread: {len(rows)} chunk(s)")
            atts = list(record.attachments.filter(processing_status=EmailAttachment.ProcStatus.APPROVED))
        else:
            atts = list(EmailAttachment.objects.filter(id=opts["attachment"]))
        if not atts:
            raise CommandError("No approved attachments to extract")

        bad = 0
        for att in atts:
            self.stdout.write(f"\n{att.original_filename} [{att.id}]")
            run = run_extraction(att, engine=opts["engine"], pages=_pages(opts["pages"]),
                                 progress=lambda m: self.stdout.write(f"  {m}"))
            s = run.stats or {}
            if s:
                self.stdout.write(f"  pages      : {s['pages_extracted']}/{s['pages_total']} extracted, "
                                  f"blank {s['pages_blank']}, failed {s['pages_failed']}")
                self.stdout.write(f"  rotated    : {s['rotated_pages'] or 'none'}")
                self.stdout.write(f"  escalated  : {len(s['pages_escalated'])} page(s); vision used on "
                                  f"{s['usage']['vision_pages']}")
                self.stdout.write(f"  units      : {s['units_by_kind']} ({s['units_uncertain']} uncertain)")
                self.stdout.write(f"  chunks     : {s['chunks_by_kind']}")
                self.stdout.write(f"  coverage   : {s['coverage']['units_in_chunks']} in chunks, "
                                  f"{s['coverage']['units_excluded']} excluded with reason, "
                                  f"{len(s['coverage']['unmapped_units'])} unmapped")
                self.stdout.write(f"  tokens     : {s['usage']['input_tokens']} in / {s['usage']['output_tokens']} out")
                self.stdout.write(f"  elapsed    : {s['elapsed_seconds']} s")
            ok = run.status == ExtractionRun.Status.COMPLETE
            style = self.style.SUCCESS if ok else self.style.ERROR
            self.stdout.write(style(f"  revision {run.revision}: {run.status} {run.error_message}"))
            self.stdout.write(f"  receipts   : private_storage/receipts/extraction_{run.id}.json, chunks_{run.id}.jsonl")
            bad += not ok
        if bad:
            raise CommandError(f"{bad} attachment(s) not completely extracted")
