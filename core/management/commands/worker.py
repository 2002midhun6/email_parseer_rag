from django.core.management.base import BaseCommand, CommandError

from core.services.worker import WorkerBusy, run_worker


class Command(BaseCommand):
    help = ("Run the background worker: automatically extract, clean and chunk every approved "
            "attachment (and embed it when AUTO_EMBED is on). Leave it running next to runserver.")

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true",
                            help="Process everything currently waiting, then exit")
        parser.add_argument("--poll", type=float, default=5.0,
                            help="Seconds between checks for new work (default 5)")

    def handle(self, *args, **opts):
        self.stdout.write("worker started; waiting for approved documents (Ctrl+C to stop)"
                          if not opts["once"] else "worker: processing pending documents")
        try:
            n = run_worker(poll_seconds=opts["poll"], once=opts["once"], log=self.stdout.write)
        except WorkerBusy as exc:
            raise CommandError(str(exc))
        except KeyboardInterrupt:
            self.stdout.write("\nworker stopped")
            return
        self.stdout.write(self.style.SUCCESS(f"done: {n} document(s) processed"))
