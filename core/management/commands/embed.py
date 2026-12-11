from django.core.management.base import BaseCommand, CommandError

from core.models import EmailRecord
from core.services.embeddings import EmbeddingError, embed_email, search


class Command(BaseCommand):
    help = "Embed every eligible chunk of an email (thread + latest extraction) with Gemini, then verify."

    def add_arguments(self, parser):
        parser.add_argument("--email", required=True, help="EmailRecord id")
        parser.add_argument("--search", help="Optional: run a test question against the stored vectors")
        parser.add_argument("--top", type=int, default=5)

    def handle(self, *args, **opts):
        email = EmailRecord.objects.get(id=opts["email"])
        try:
            r = embed_email(email, progress=lambda n, t: self.stdout.write(f"  embedded {n}/{t}"))
        except EmbeddingError as exc:
            raise CommandError(str(exc))
        self.stdout.write(f"model            : {r['model']} ({r['dims']} dims)")
        self.stdout.write(f"eligible chunks  : {r['eligible_chunks']}")
        self.stdout.write(f"embedded (valid) : {r['embedded_chunks']}  (new {r['embedded_now']}, "
                          f"unchanged skipped {r['skipped_unchanged']})")
        self.stdout.write(f"missing          : {len(r['missing'])} {r['missing'][:10]}")
        self.stdout.write(f"invalid vectors  : {len(r['invalid_vectors'])}")
        self.stdout.write(f"stale (old runs) : {len(r['not_eligible_but_embedded'])}")
        self.stdout.write(f"receipt          : private_storage/receipts/embedding_{email.id}.json")
        if r["complete"]:
            self.stdout.write(self.style.SUCCESS("all eligible chunks embedded and verified"))
        else:
            raise CommandError("embedding incomplete; see receipt")

        if opts["search"]:
            self.stdout.write(f"\nQ: {opts['search']}")
            for score, chunk in search(email, opts["search"], top_k=opts["top"]):
                first = chunk.embedding_text.split("\n", 1)[0]
                self.stdout.write(f"  {score:.3f}  [{chunk.kind}] {first[:140]}")
