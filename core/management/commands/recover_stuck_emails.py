from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from core.models import EmailRecord
from core.services.email_processor import reprocess_email


class Command(BaseCommand):
    help = "Reprocess emails stuck in 'processing' (for example after a crash or restart)."

    def add_arguments(self, parser):
        parser.add_argument("--minutes", type=int, default=15,
                            help="Only touch emails untouched for this long (default 15).")

    def handle(self, *args, **opts):
        cutoff = timezone.now() - timedelta(minutes=opts["minutes"])
        stuck = EmailRecord.objects.filter(
            processing_status=EmailRecord.Status.PROCESSING, updated_at__lt=cutoff)
        self.stdout.write(f"{stuck.count()} stuck email(s) found")
        for record in stuck:
            result = reprocess_email(record)
            self.stdout.write(f"{record.id}: {result.processing_status}")
