"""Step 3 of the query phase: check the model's answer in Python, never trust it blindly.

- Citations: every evidence id must exist in what was retrieved; factual claims must cite one.
- Quoted values: every value a claim quotes must literally appear in the evidence it cites.
- Calculations: each operand must appear in its cited evidence; the result is recomputed
  with Decimal arithmetic and compared with the model's result.
- Grounding: each claim gets the document pages it rests on. A claim that cites only the
  email is matched against the retrieved document blocks: if every value it quotes is found
  in one, that block's page is recorded as corroboration; a reported fact with no document
  page at all is an issue.
- Status: an "answered" result with failed checks is downgraded, so a bad answer is never
  shown as verified.
"""
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from ..extraction.cleaner import normalise_chars, parse_number


def _norm(text):
    """Comparable form: unified minus/quotes, no thousands separators, single spaces."""
    t = normalise_chars(text or "").replace("–", "-").replace("—", "-")
    t = re.sub(r"(?<=\d),(?=\d{3})", "", t)
    return re.sub(r"\s+", " ", t).strip().lower()


def value_in_text(value, text):
    v, t = _norm(value), _norm(text)
    if not v:
        return True
    if v in t:
        return True
    parsed = parse_number(value)                       # "(1,234)" may be printed as "(1234)" etc.
    if parsed and "value" in parsed:
        digits = parsed["value"].lstrip("-")
        return re.search(rf"(?<![\d.]){re.escape(digits)}(?![\d])", t) is not None
    return False


def _number(value):
    p = parse_number(value)
    if p and "value" in p:
        return Decimal(p["value"])
    m = re.search(r"\(?-?\d[\d,]*(?:\.\d+)?\)?", value or "")      # e.g. "£1,234m restated"
    if m:
        p = parse_number(m.group(0))
        if p and "value" in p:
            return Decimal(p["value"])
    return None


def _compute(operation, nums):
    a = nums[0]
    if operation == "sum":
        return sum(nums, Decimal(0))
    if operation == "product":
        out = Decimal(1)
        for n in nums:
            out *= n
        return out
    if len(nums) != 2:
        raise ValueError(f"{operation} needs exactly 2 operands, got {len(nums)}")
    b = nums[1]
    if operation == "difference":
        return a - b
    if b == 0:
        raise ValueError("division by zero")
    if operation == "ratio":
        return a / b
    if operation == "percent_change":
        return (a - b) / abs(b) * 100
    raise ValueError(f"unknown operation {operation}")


def _matches(expected, stated):
    """Stated result agrees with the recomputed one at the precision the model wrote it."""
    if stated is None:
        return False
    exp = stated.as_tuple().exponent
    places = Decimal(1).scaleb(exp if isinstance(exp, int) else 0)
    return abs(expected.quantize(places, rounding=ROUND_HALF_UP) - stated) <= places


def _pages(chunk):
    return [p for p in (getattr(chunk, "page_numbers", None) or []) if p]


def _printed(chunk):
    return sorted({r["printed_page"] for r in (getattr(chunk, "regions", None) or [])
                   if isinstance(r, dict) and r.get("printed_page")})


def corroborating_documents(values, text_of, is_email):
    """Document evidence ids whose text contains every one of the quoted values."""
    values = [v for v in values if (v or "").strip()]
    if not values:
        return []
    return [eid for eid, text in text_of.items()
            if not is_email.get(eid) and all(value_in_text(v, text) for v in values)]


def verify(data, id_map):
    text_of = {eid: ev.chunk.embedding_text for eid, ev in id_map.items()}
    is_email = {eid: getattr(ev.chunk, "kind", "") == "email_message" for eid, ev in id_map.items()}
    issues, claims_out, calcs_out = [], [], []

    for i, claim in enumerate(data.get("claims", []), start=1):
        ids = claim.get("evidence_ids", [])
        known = [e for e in ids if e in text_of]
        unknown = [e for e in ids if e not in text_of]
        problems = [f"unknown evidence id(s) {unknown}"] if unknown else []
        if claim.get("kind") in ("reported", "email_instruction") and not known:
            problems.append("factual claim cites no evidence")
        cited = " ".join(text_of[e] for e in known)
        for val in claim.get("quoted_values", []):
            if not value_in_text(val, cited):
                problems.append(f"value '{val}' not found in cited evidence")

        doc_ids = [e for e in known if not is_email.get(e)]
        corroborated = []
        if known and not doc_ids:                       # email-only: look for the same values in the document
            corroborated = corroborating_documents(claim.get("quoted_values", []), text_of, is_email)
            if claim.get("kind") == "reported" and not corroborated:
                problems.append("reported fact cites only email messages, not a document page")
        grounding = doc_ids or corroborated
        pages = sorted({p for e in grounding for p in _pages(id_map[e].chunk)})
        printed = sorted({p for e in grounding for p in _printed(id_map[e].chunk)})
        claims_out.append({"claim": i, "ok": not problems, "problems": problems,
                           "document_pages": pages, "printed_pages": printed,
                           "grounding": "cited" if doc_ids else ("corroborated" if corroborated else
                                                                ("email" if known else "none")),
                           "corroborating_evidence": corroborated})
        issues += [f"claim {i}: {p}" for p in problems]

    for i, calc in enumerate(data.get("calculations", []), start=1):
        problems, nums = [], []
        for op in calc.get("operands", []):
            eid = op.get("evidence_id", "")
            if eid not in text_of:
                problems.append(f"operand '{op.get('label')}' cites unknown evidence {eid}")
            elif not value_in_text(op.get("value", ""), text_of[eid]):
                problems.append(f"operand value '{op.get('value')}' not found in {eid}")
            n = _number(op.get("value", ""))
            if n is None:
                problems.append(f"operand '{op.get('value')}' is not a number")
            nums.append(n)
        computed = None
        if not problems and nums:
            try:
                computed = _compute(calc.get("operation"), nums)
            except (ValueError, InvalidOperation) as exc:
                problems.append(str(exc))
        stated = _number(calc.get("result", ""))
        if computed is not None and not _matches(computed, stated):
            problems.append(f"model result '{calc.get('result')}' differs from Python result {computed:.6f}")
        calcs_out.append({
            "calculation": i, "ok": not problems, "problems": problems,
            "python_result": None if computed is None else format(computed.normalize(), "f"),
            "stated_result": calc.get("result"),
        })
        issues += [f"calculation {i}: {p}" for p in problems]

    return {"ok": not issues, "issues": issues, "claims": claims_out, "calculations": calcs_out}
