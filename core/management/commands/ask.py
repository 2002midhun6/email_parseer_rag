import json

from django.core.management.base import BaseCommand, CommandError

from core.models import EmailRecord
from core.querying.pipeline import answer_question, questions_in_email, serialize


class Command(BaseCommand):
    help = "Answer a question (or every Q1..Qn in the latest email) from the email's indexed chunks."

    def add_arguments(self, parser):
        parser.add_argument("--email", required=True)
        parser.add_argument("question", nargs="?", help="Question text")
        parser.add_argument("--from-email", action="store_true", help="Ask every 'Qn.' question in the latest message")
        parser.add_argument("--json", action="store_true", help="Print the full stored result as JSON")

    def handle(self, *args, **opts):
        email = EmailRecord.objects.get(id=opts["email"])
        if opts["from_email"]:
            questions = questions_in_email(email)
            if not questions:
                raise CommandError("No 'Qn.' questions found in the latest email message")
        elif opts["question"]:
            questions = [("Q", opts["question"])]
        else:
            raise CommandError("Give a question or --from-email")

        for label, q in questions:
            r = answer_question(email, q)
            if opts["json"]:
                self.stdout.write(json.dumps(serialize(r), indent=2, default=str))
                continue
            self.stdout.write(self.style.MIGRATE_HEADING(f"\n{label}. {q}"))
            self.stdout.write(f"status : {r.status}   ({r.latency_ms} ms, record {r.id})")
            self.stdout.write(f"answer : {r.answer_text or r.error_message}")
            for c in r.verification.get("claims", []):
                pages = ",".join(map(str, c.get("document_pages", []))) or "-"
                printed = ",".join(map(str, c.get("printed_pages", [])))
                self.stdout.write(f"  claim {c['claim']}: document page(s) {pages}"
                                  f"{f' (printed {printed})' if printed else ''} [{c.get('grounding', '')}]")
            for issue in r.verification.get("issues", []):
                self.stdout.write(self.style.WARNING(f"  check: {issue}"))
            for c in r.verification.get("calculations", []):
                self.stdout.write(f"  calc {c['calculation']}: model {c['stated_result']} | python {c['python_result']} | "
                                  f"{'ok' if c['ok'] else 'MISMATCH'}")
            for m in r.response.get("missing_information", []):
                self.stdout.write(f"  missing: {m}")
            ev = ", ".join(f"{e['evidence_id']}={e['kind']}{'@p' + ','.join(map(str, e['pages'])) if e['pages'] else ''}"
                           for e in r.evidence)
            self.stdout.write(f"  evidence: {ev}")
