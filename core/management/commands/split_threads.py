from django.core.management.base import BaseCommand
from django.db import transaction

from core.models import EmailRecord
from core.services.email_parser import extract_metadata, load_message
from core.services.email_processor import save_thread


class Command(BaseCommand):
    help = "Split stored emails into thread messages (for emails ingested before this step existed)."

    def add_arguments(self, parser):
        parser.add_argument("--email", help="EmailRecord id (default: every completed email)")

    def handle(self, *args, **opts):
        records = EmailRecord.objects.filter(processing_status=EmailRecord.Status.COMPLETED,
                                             source=EmailRecord.Source.EMAIL)     # documents have no thread
        if opts["email"]:
            records = records.filter(id=opts["email"])
        for record in records:
            meta = extract_metadata(load_message(record.original_path))
            with transaction.atomic():
                save_thread(record, meta)
            self.stdout.write(f"{record.id}: {record.thread_messages.count()} message(s)")
            for m in record.thread_messages.all():
                flag = " LATEST" if m.is_latest else ""
                self.stdout.write(f"  #{m.chronological_index} {m.sent_at} {m.sender}{flag}"
                                  + (f"  [{m.parse_notes}]" if m.parse_notes else ""))
