"""Split a plain-text email body into its messages (the delivered one plus quoted history).

The delivered message takes its metadata from the real MIME headers. Each quoted message
takes its metadata from the header block printed under its separator. Every message keeps
its character offsets in the original body so later answers can cite it exactly.
"""
import re
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

# A line that starts a quoted message.
_SEPARATOR = re.compile(
    r"^[ \t>]*(?:-{2,}\s*Original Message\s*-{2,}|_{5,})[ \t]*$", re.IGNORECASE | re.MULTILINE)
# Outlook style with no separator line: "From: ..." directly followed by "Sent:"/"Date:".
_OUTLOOK_BLOCK = re.compile(r"^[ \t>]*From:[^\n]*\n[ \t>]*(?:Sent|Date):", re.IGNORECASE | re.MULTILINE)
_HEADER_LINE = re.compile(r"^[ \t>]*(From|Sent|Date|To|Cc|Subject):[ \t]*(.*)$", re.IGNORECASE)

_TZ_ABBR = {
    "UTC": 0, "GMT": 0, "IST": 330, "BST": 60, "CET": 60, "CEST": 120,
    "EST": -300, "EDT": -240, "CST": -360, "CDT": -300, "PST": -480, "PDT": -420,
}
_DATE_FORMATS = [
    "%d %B %Y %H:%M", "%d %B %Y %H:%M:%S", "%d %b %Y %H:%M",
    "%B %d, %Y %I:%M %p", "%A, %B %d, %Y %I:%M %p", "%A, %d %B %Y %H:%M",
    "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S",
]


def parse_loose_date(raw):
    """Return (aware datetime or None, note). Never guesses a missing timezone silently."""
    raw = (raw or "").strip()
    if not raw:
        return None, "no date"
    try:
        dt = parsedate_to_datetime(raw)
        if dt.tzinfo is not None:
            return dt, ""
    except (TypeError, ValueError, IndexError):
        pass

    tz, text = None, raw
    m = re.search(r"\s+([A-Z]{2,5}|[+-]\d{2}:?\d{2})$", raw)
    if m:
        token = m.group(1)
        if token in _TZ_ABBR:
            tz = timezone(timedelta(minutes=_TZ_ABBR[token]))
        elif token[0] in "+-":
            sign = 1 if token[0] == "+" else -1
            digits = token[1:].replace(":", "")
            tz = timezone(sign * timedelta(hours=int(digits[:2]), minutes=int(digits[2:])))
        if tz is not None:
            text = raw[:m.start()]
    for fmt in _DATE_FORMATS:
        try:
            dt = datetime.strptime(text.strip(), fmt)
        except ValueError:
            continue
        if tz is None:
            return None, f"date '{raw}' has no recognised timezone"
        return dt.replace(tzinfo=tz), ""
    return None, f"unrecognised date format '{raw}'"


def _split_addresses(value):
    return [p.strip() for p in re.split(r"[;,](?![^<]*>)", value or "") if p.strip()]


def _segment_starts(body):
    """Offsets where each quoted message begins (the separator or header block line)."""
    separators = list(_SEPARATOR.finditer(body))
    starts = {m.start() for m in separators}
    for m in _OUTLOOK_BLOCK.finditer(body):
        # A header block directly under a separator belongs to that separator's message.
        if not any(s.end() <= m.start() and not body[s.end():m.start()].strip() for s in separators):
            starts.add(m.start())
    return sorted(starts)


def _parse_quoted(segment):
    """Read the header block at the top of a quoted segment; return (headers, body, notes)."""
    lines = segment.split("\n")
    i = 0
    if lines and _SEPARATOR.match(lines[0]):
        i = 1
    while i < len(lines) and not lines[i].strip():
        i += 1
    headers, last = {}, None
    while i < len(lines):
        m = _HEADER_LINE.match(lines[i])
        if m:
            last = m.group(1).lower()
            headers[last] = m.group(2).strip()
        elif lines[i].strip() and last and lines[i][:1] in " \t":
            headers[last] += " " + lines[i].strip()       # folded header line
        else:
            break
        i += 1
    body_lines = [re.sub(r"^> ?", "", ln) for ln in lines[i:]]
    notes = [] if "from" in headers else ["no From header in quoted block"]
    return headers, "\n".join(body_lines).strip(), notes


def split_thread(text_body, mime_meta):
    """Return a list of message dicts, newest-first in body order, with chronology assigned."""
    body = text_body or ""
    starts = _segment_starts(body)
    bounds = [0] + starts + [len(body)]
    messages = []
    for pos in range(len(bounds) - 1):
        start, end = bounds[pos], bounds[pos + 1]
        segment = body[start:end]
        if pos == 0:
            sent_at = mime_meta.get("sent_date")
            messages.append({
                "body_position": 0, "source": "mime_headers",
                "sender": mime_meta.get("sender", ""),
                "recipients": list(mime_meta.get("recipients", [])),
                "cc_recipients": list(mime_meta.get("cc", [])),
                "subject": mime_meta.get("subject", ""),
                "sent_raw": mime_meta.get("date_raw", ""),
                "sent_at": sent_at,
                "body": segment.strip(),
                "char_start": start, "char_end": end,
                "parse_notes": "" if sent_at else "delivered message has no usable Date header",
            })
            continue
        headers, quoted_body, notes = _parse_quoted(segment)
        raw_date = headers.get("sent") or headers.get("date", "")
        sent_at, date_note = parse_loose_date(raw_date)
        if date_note:
            notes.append(date_note)
        messages.append({
            "body_position": pos, "source": "quoted",
            "sender": headers.get("from", ""),
            "recipients": _split_addresses(headers.get("to")),
            "cc_recipients": _split_addresses(headers.get("cc")),
            "subject": headers.get("subject", ""),
            "sent_raw": raw_date[:200],
            "sent_at": sent_at,
            "body": quoted_body,
            "char_start": start, "char_end": end,
            "parse_notes": "; ".join(notes),
        })
    _assign_chronology(messages)
    return messages


def _assign_chronology(messages):
    """Order by sent date when every message has one; otherwise by body order (newest on top)."""
    n = len(messages)
    if all(m["sent_at"] for m in messages):
        ordered = sorted(messages, key=lambda m: (m["sent_at"], -m["body_position"]))
        body_order_ok = ordered == sorted(messages, key=lambda m: -m["body_position"])
        for idx, m in enumerate(ordered):
            m["chronological_index"] = idx
            if not body_order_ok:
                m["parse_notes"] = "; ".join(filter(None, [
                    m["parse_notes"], "dates disagree with body order; dates used"]))
    else:
        for m in messages:
            m["chronological_index"] = n - 1 - m["body_position"]
            m["parse_notes"] = "; ".join(filter(None, [
                m["parse_notes"], "chronology from body order (a date was missing)"]))
    for m in messages:
        m["is_latest"] = m["chronological_index"] == n - 1
    return messages
