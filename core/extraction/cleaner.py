"""Cleaning: normalise text for search and embedding while the raw reading is kept unchanged.

Nothing here summarises or drops content. Superscripts and footnote markers are kept
(no NFKC), signs and units are kept, and numbers are parsed into a separate field.
"""
import re
import unicodedata
from collections import Counter
from decimal import Decimal, InvalidOperation

from . import units as U

_LIGATURES = {"ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl", "ﬃ": "ffi", "ﬄ": "ffl"}
_SPACES = re.compile(r"[  -   　]")
_INVISIBLE = re.compile(r"[​-‍⁠﻿­]")          # zero-width, soft hyphen
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_HYPHENS = re.compile(r"[‐‑]")
_MINUS = re.compile(r"[−﹣－]")
_QUOTES = {"‘": "'", "’": "'", "“": '"', "”": '"'}


def normalise_chars(text):
    text = unicodedata.normalize("NFC", text or "")
    for a, b in {**_LIGATURES, **_QUOTES}.items():
        text = text.replace(a, b)
    text = _INVISIBLE.sub("", text)
    text = _SPACES.sub(" ", text)
    text = _CONTROL.sub("", text)
    text = _HYPHENS.sub("-", text)
    return _MINUS.sub("-", text)


def clean_text(text, kind=U.PARAGRAPH):
    """Clean one unit's text. Line structure is kept for tables, charts and lists."""
    text = normalise_chars(text).replace("\r\n", "\n").replace("\r", "\n")
    if kind in (U.PARAGRAPH, U.HEADING, U.CAPTION, U.FOOTNOTE, U.NOTE, U.PAGE_HEADER, U.PAGE_FOOTER):
        text = re.sub(r"(?<=[a-z])-\n(?=[a-z])", "", text)        # expen-\nditure -> expenditure
        text = re.sub(r"[ \t]*\n[ \t]*(?!\n)", " ", text)         # join wrapped lines
        text = re.sub(r"\n{2,}", "\n", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    return "\n".join(line.strip() for line in text.split("\n")).strip()


_NUMBER = re.compile(
    r"^(?P<open>\()?\s*(?P<sign>[-+])?\s*(?P<cur>[£$€¥])?\s*(?P<num>\d{1,3}(?:,\d{3})+|\d+)(?P<dec>\.\d+)?"
    r"\s*(?P<pct>%)?\s*(?P<scale>bn|billion|m|million|k|thousand)?\s*(?P<close>\))?$", re.IGNORECASE)


def parse_number(raw):
    """Parse a reported figure. Returns None for anything that is not one clean number.

    '(1,234)' and '-1,234' are negative; '–' or '-' alone are nil, not zero; units and scale
    words are reported but the value is never rescaled.
    """
    s = normalise_chars(str(raw or "")).strip()
    if s in {"-", "–", "—", "nil", "Nil", "n/a", "N/A"}:
        return {"raw": raw, "nil": True}
    m = _NUMBER.match(s.replace("–", "-"))
    if not m or bool(m.group("open")) != bool(m.group("close")):
        return None
    try:
        value = Decimal(m.group("num").replace(",", "") + (m.group("dec") or ""))
    except InvalidOperation:
        return None
    if m.group("open") or m.group("sign") == "-":
        value = -value
    out = {"raw": raw, "value": str(value)}
    if m.group("pct"):
        out["percent"] = True
    if m.group("cur"):
        out["currency"] = m.group("cur")
    if m.group("scale"):
        out["scale"] = m.group("scale").lower()
    return out


def clean_table(data):
    """Clean every header and cell; add parsed numeric values alongside the raw cells."""
    data = dict(data)
    data["columns"] = [clean_text(h, U.TABLE) for h in data.get("columns", [])]
    rows = []
    for row in data.get("rows", []):
        cells = [clean_text(c, U.TABLE) for c in row.get("cells", [])]
        rows.append({**row, "label": clean_text(row.get("label", ""), U.TABLE), "cells": cells,
                     "values": [parse_number(c) for c in cells]})
    data["rows"] = rows
    return data


# ---------- repeated page headers / footers ----------

def _signature(text):
    return re.sub(r"\d+", "#", re.sub(r"\s+", " ", text.lower())).strip()


def mark_repeated_margins(units, page_count, top=0.08, bottom=0.92, min_share=0.3):
    """Mark text that repeats in the top or bottom margin of many pages (running heads, page
    numbers). Such units stay stored but are excluded from chunks, with the reason recorded.
    Margin text that appears on only a few pages is kept as content."""
    if page_count < 3:
        return units
    def in_margin(u):
        return u.bbox and (u.bbox[3] <= top or u.bbox[1] >= bottom) and u.kind not in (U.TABLE, U.CHART)
    counts = Counter()
    for u in units:
        if in_margin(u):
            counts[_signature(u.text)] += 1
    threshold = max(3, int(page_count * min_share))
    for u in units:
        if not in_margin(u):
            continue
        sig = _signature(u.text)
        if counts[sig] >= threshold or re.fullmatch(r"(page )?#( of #)?", sig):
            u.kind = U.PAGE_HEADER if u.bbox[3] <= top else U.PAGE_FOOTER
            u.excluded_reason = "repeated page header/footer or page number"
    return units
