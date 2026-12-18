"""Step 2 of the query phase: ask Gemini to answer from the retrieved evidence only.

The model sees numbered evidence blocks [E1], [E2]... with their source, page, section and
email chronology, and must return JSON in a fixed schema: an answer, each claim with the
evidence it rests on and the exact values it quotes, and any calculation as operands +
operation (Python recomputes it in the verifier). It must say what is not supported.
"""
import json
import logging
import os
import time

from django.conf import settings

logger = logging.getLogger(__name__)


class AnswerError(Exception):
    pass


SYSTEM = """You answer questions about one business email thread and its attachments, using \
ONLY the numbered evidence blocks provided. You are part of an audited pipeline: an unsupported \
or invented statement is worse than saying the information is not available.

Rules:
1. Use only the evidence. No outside knowledge, no assumptions about what a document "usually" says.
2. Email chronology: messages are labelled "Message i of N" with dates; the one marked (latest) is \
the current instruction. A later message overrides an earlier one. When an instruction was \
withdrawn or changed, say so and cite both messages.
3. Every factual statement must cite the evidence ids it comes from, e.g. [E3]. Put the same ids \
in that claim's evidence_ids.
4. Copy reported values exactly as printed: digits, signs, brackets for negatives, units \
(e.g. £m, £bn, %), and the period or date they belong to. List those exact strings in \
quoted_values. Never round, rescale or convert units unless the question asks; if you do, say so.
5. Calculations: do not just state a result. Add an entry in calculations with the operation, \
each operand copied exactly from the evidence with its evidence id, and your result. \
percent_change is (operand 1 - operand 2) / |operand 2| x 100 (operand 2 = prior/base year). \
difference is operand 1 - operand 2. A calculated value is never a reported value; label it.
6. Keep entity, scope and period straight (e.g. Group vs Core Department; 2024-25 vs restated \
2023-24; estimate vs outturn). If the evidence does not show which column/scope a value \
belongs to, do not use it as if it did; state the gap.
7. Evidence marked "Contains uncertain readings" may hold OCR errors: if you rely on it, say the \
value is from an uncertain reading.
8. If the evidence does not answer the question, or only part of it, set status to \
"unsupported" or "partially_answered" and list exactly what is missing in missing_information. \
Never claim something is approved, complete or final unless the evidence says so.
9. Be concise and specific. Answer the question asked; no general summary.
10. The "answer" field is plain prose that starts directly with the answer: no headings, labels, \
prefixes or notes before it.
11. Sources: blocks whose Source is the attachment (e.g. "Financial.pdf ... | Page 12") are the \
document; blocks whose Source is the email thread are the email. Facts about the document's content \
(reporting period, figures, comparatives, restatements, scope definitions, audit opinion) must cite \
the document block(s) that show them, so the page is known; cite the email as well if it also states \
them. Use kind "reported" only for facts shown in a document block. Instructions, requests, \
deadlines and approvals come from the email: kind "email_instruction". If a fact appears only in the \
email and no document block confirms it, say "stated in the email; not confirmed in the document \
evidence" and add it to missing_information.
12. Grounding: when the question asks to confirm or report something about the document (period, scope, basis of comparatives, a figure, a statement, an opinion), cite at least one document block (the page) that shows it, even if the email also says it; an answer that cites only the email for such a fact is incomplete. Document headers give "Page N (printed page M)": N is the PDF page, M the number printed on the page.
13. Tables are given row by row as "row label — column header: value; ...". Read a value together with its column header (period, scope such as Core Department & Agencies vs Departmental Group, restated or not); never take a value from a different column."""

SCHEMA = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["answered", "partially_answered", "unsupported"]},
        "answer": {"type": "string", "description": "Concise answer with [E#] citations inline"},
        "claims": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "kind": {"type": "string", "enum": ["reported", "email_instruction", "calculated", "inference"]},
                "evidence_ids": {"type": "array", "items": {"type": "string"}},
                "quoted_values": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["text", "kind", "evidence_ids", "quoted_values"]}},
        "calculations": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "description": {"type": "string"},
                "operation": {"type": "string", "enum": ["difference", "percent_change", "sum", "ratio", "product"]},
                "operands": {"type": "array", "items": {
                    "type": "object",
                    "properties": {"label": {"type": "string"}, "value": {"type": "string"},
                                   "evidence_id": {"type": "string"}},
                    "required": ["label", "value", "evidence_id"]}},
                "result": {"type": "string"},
            },
            "required": ["description", "operation", "operands", "result"]}},
        "missing_information": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["status", "answer", "claims", "calculations", "missing_information"],
}


def format_evidence(evidence):
    """Numbered blocks: [E1] header line (source/section/pages/chronology) + content."""
    blocks, ids = [], {}
    for n, ev in enumerate(evidence, start=1):
        eid = f"E{n}"
        ids[eid] = ev
        c = ev.chunk
        blocks.append(f"[{eid}] {c.embedding_text}")
    return "\n\n".join(blocks), ids


def ask(question, evidence, model=None, attempts=4):
    """Returns (parsed JSON dict, usage dict). Raises AnswerError on failure."""
    from google import genai
    from google.genai import errors, types

    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise AnswerError("GEMINI_API_KEY is not set in .env")
    model = model or settings.QUERY_LLM_MODEL
    context, _ = format_evidence(evidence)
    prompt = f"EVIDENCE\n\n{context}\n\nQUESTION\n{question}"
    client = genai.Client(api_key=key)
    config = types.GenerateContentConfig(
        system_instruction=SYSTEM, temperature=0, seed=7,
        response_mime_type="application/json", response_json_schema=SCHEMA)

    delay = 5
    for attempt in range(1, attempts + 1):
        try:
            resp = client.models.generate_content(model=model, contents=prompt, config=config)
            break
        except errors.APIError as exc:
            if not (exc.code == 429 or exc.code >= 500) or attempt == attempts:
                raise AnswerError(f"Gemini API error {exc.code}: {exc.message}") from exc
            logger.warning("Gemini %s, retry %s in %ss", exc.code, attempt, delay)
            time.sleep(delay)
            delay = min(delay * 2, 60)

    candidate = (resp.candidates or [None])[0]
    finish = str(getattr(candidate, "finish_reason", "") or "")
    if candidate is None or (finish and "STOP" not in finish):
        raise AnswerError(f"model did not finish normally (finish_reason={finish or 'none'})")
    try:
        data = json.loads(resp.text)
    except (TypeError, json.JSONDecodeError) as exc:
        raise AnswerError(f"model returned invalid JSON: {exc}") from exc
    for key_ in SCHEMA["required"]:
        if key_ not in data:
            raise AnswerError(f"model JSON is missing '{key_}'")
    u = resp.usage_metadata
    usage = {"model": model,
             "prompt_tokens": getattr(u, "prompt_token_count", None),
             "output_tokens": getattr(u, "candidates_token_count", None),
             "thinking_tokens": getattr(u, "thoughts_token_count", None)}
    return data, usage
