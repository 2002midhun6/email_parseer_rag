"""Step 4 of the query phase: run retrieve -> answer -> verify, store the result, and return
what was read back from the database (so what the user sees is what was committed)."""
import logging
import re
import time

from django.conf import settings

from ..models import QueryRecord
from ..services.embeddings import EmbeddingError
from ..services.index_status import index_status
from . import answerer, retriever, verifier

logger = logging.getLogger(__name__)


def _evidence_payload(id_map):
    out = []
    for eid, ev in id_map.items():
        c = ev.chunk
        item = {
            "evidence_id": eid, "chunk_id": str(c.id), "kind": c.kind, "score": round(ev.score, 5),
            "ranks": ev.ranks, "always_included": ev.always_included, "pages": c.page_numbers,
            "printed_pages": sorted({r["printed_page"] for r in (c.regions or [])
                                     if isinstance(r, dict) and r.get("printed_page")}),
            "section_path": c.section_path, "regions": c.regions, "uncertain": c.has_uncertain_content,
            "header": c.embedding_text.split("\n", 1)[0], "text": c.display_text,
        }
        if c.thread_message_id:
            m = c.thread_message
            item["email_message"] = {"chronological_index": m.chronological_index, "is_latest": m.is_latest,
                                     "sender": m.sender, "sent": m.sent_at.isoformat() if m.sent_at else m.sent_raw}
        out.append(item)
    return out


def answer_question(email, question, index=None):
    """index: the email's index_status() at question time. Recorded with the answer; when the
    index was incomplete the answer can never be reported as fully answered."""
    question = (question or "").strip()
    if not question:
        raise ValueError("question is empty")
    started = time.monotonic()
    record = QueryRecord(email=email, question=question[:5000], llm_model=settings.QUERY_LLM_MODEL,
                         embedding_model=f"{settings.EMBEDDING_MODEL}/{settings.EMBEDDING_DIMS}")
    try:
        evidence, diagnostics = retriever.retrieve(email, question)
        _, id_map = answerer.format_evidence(evidence)
        record.evidence = _evidence_payload(id_map)
        record.usage = {"retrieval": diagnostics, "index": index or index_status(email)}

        if not evidence:
            record.status = QueryRecord.Status.UNSUPPORTED
            record.answer_text = "No indexed evidence is available for this email, so the question cannot be answered."
            record.response = {"missing_information": ["no indexed chunks for this email"]}
        else:
            data, usage = answerer.ask(question, evidence)
            record.usage["llm"] = usage
            check = verifier.verify(data, id_map)
            record.response = data
            record.verification = check
            record.answer_text = data.get("answer", "")
            status = data.get("status")
            if status == "answered" and not check["ok"]:
                status = "partially_answered"           # never present a failed check as verified
            if status == "answered" and record.usage["index"]["state"] == "indexing":
                status = "partially_answered"           # document content may not be searchable yet
                data.setdefault("missing_information", []).append(
                    "Asked while indexing was incomplete: " + record.usage["index"]["message"])
            record.status = status if status in QueryRecord.Status.values else QueryRecord.Status.FAILED
    except (answerer.AnswerError, EmbeddingError) as exc:
        record.status = QueryRecord.Status.FAILED
        record.error_message = str(exc)[:4000]
    except Exception as exc:
        logger.exception("Query failed")
        record.status = QueryRecord.Status.FAILED
        record.error_message = f"{type(exc).__name__}: {exc}"[:4000]

    record.latency_ms = int((time.monotonic() - started) * 1000)
    record.save()
    return QueryRecord.objects.get(pk=record.pk)          # read back what was committed


def questions_in_email(email):
    """Questions written as 'Q1. ...' in the latest thread message (none are hard-coded)."""
    latest = email.thread_messages.filter(is_latest=True).first()
    body = latest.body if latest else email.text_body
    found = re.findall(r"^\s*(Q\d+)[.:)]\s*(.+?)(?=^\s*Q\d+[.:)]|\n\s*\n|\Z)", body, re.M | re.S)
    return [(label, " ".join(text.split())) for label, text in found]


def serialize(record):
    return {
        "id": str(record.id), "question": record.question, "status": record.status,
        "answer": record.answer_text, "claims": record.response.get("claims", []),
        "calculations": record.response.get("calculations", []),
        "missing_information": record.response.get("missing_information", []),
        "verification": record.verification, "evidence": record.evidence,
        "llm_model": record.llm_model, "embedding_model": record.embedding_model,
        "usage": record.usage, "latency_ms": record.latency_ms, "error": record.error_message,
        "created_at": record.created_at.isoformat(),
    }
