"""Claude vision extraction for hard pages: tables, charts, rotated or low-quality scans.

The page image is sent upright (after Tesseract orientation) and sized so Claude does not
resize it, so returned pixel boxes map straight back to the page. Output is constrained to
a JSON schema. Every number Claude reports is checked against the Tesseract words of the
same page; numbers OCR cannot confirm are marked uncertain, never silently trusted.
"""
import base64
import io
import json
import math
import os
import re

from django.conf import settings

from . import units as U

MAX_EDGE, MAX_TOKENS = 2576, 4784          # high-resolution tier (Claude 4.7 and later)

_STR = {"type": "string"}
_TABLE = {
    "type": "object",
    "properties": {
        "title": _STR, "unit": _STR,
        "columns": {"type": "array", "items": _STR},
        "rows": {"type": "array", "items": {
            "type": "object",
            "properties": {"label": _STR, "cells": {"type": "array", "items": _STR},
                           "is_total": {"type": "boolean"}},
            "required": ["label", "cells", "is_total"], "additionalProperties": False}},
        "notes": _STR,
    },
    "required": ["title", "unit", "columns", "rows", "notes"], "additionalProperties": False,
}
_CHART = {
    "type": "object",
    "properties": {
        "title": _STR, "chart_type": _STR, "unit": _STR,
        "x_labels": {"type": "array", "items": _STR},
        "series": {"type": "array", "items": {
            "type": "object",
            "properties": {"name": _STR, "values": {"type": "array", "items": _STR}},
            "required": ["name", "values"], "additionalProperties": False}},
        "notes": _STR,
    },
    "required": ["title", "chart_type", "unit", "x_labels", "series", "notes"], "additionalProperties": False,
}
SCHEMA = {
    "type": "object",
    "properties": {
        "content_rotation": {"type": "integer", "enum": [0, 90, 180, 270]},
        "blocks": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": [
                    U.HEADING, U.PARAGRAPH, U.LIST_ITEM, U.TABLE, U.CHART, U.FIGURE, U.CAPTION,
                    U.FOOTNOTE, U.PAGE_HEADER, U.PAGE_FOOTER]},
                "heading_level": {"type": "integer"},
                "text": _STR,
                "bbox": {"type": "array", "items": {"type": "integer"}},
                "table": _TABLE,
                "chart": _CHART,
                "uncertain": {"type": "boolean"},
                "uncertainty_note": _STR,
            },
            "required": ["kind", "heading_level", "text", "bbox", "table", "chart", "uncertain",
                         "uncertainty_note"],
            "additionalProperties": False}},
    },
    "required": ["content_rotation", "blocks"], "additionalProperties": False,
}

SYSTEM = """You transcribe one page image of a business document into structured blocks for an \
audited extraction pipeline. Accuracy matters more than completeness of interpretation.

Rules:
- Transcribe, never summarise or paraphrase. Copy text, numbers, signs, brackets, footnote \
markers, units and years exactly as printed. Never calculate, round, or fill in values.
- Return every readable element in reading order: headings, paragraphs, list items, tables, \
charts, figures, captions, footnotes, running headers and footers.
- Tables: one block per table, kind "table". Put the full header path of each column in \
"columns" (join stacked or merged header levels with " > ", e.g. "2024-25 > Group"). One row \
per printed row: "label" is the row label, "cells" holds the cell text in column order, using \
"" for an empty cell. Keep "(1,234)" as printed. Put the table's stated unit (e.g. "£m", \
"£000") in "unit". Mark total rows with is_total. Put the table text in "text" too.
- Charts and infographics: kind "chart", with the title, chart type, unit, axis/category \
labels and series values. Use a printed data label when one exists. If a value can only be \
estimated from the graphic, prefix it with "~" and set uncertain.
- Figures without data (photos, logos, diagrams): kind "figure"; describe only what is \
visibly printed (labels, arrows between labelled items), no interpretation.
- bbox is [x0, y0, x1, y1] in absolute pixels of this image, origin top-left.
- If anything is illegible, write [illegible] in its place and set uncertain with a note.
- content_rotation: degrees the main content is rotated relative to normal reading (0 if upright).
- For blocks that are not tables or charts, give "table" and "chart" with empty strings and \
empty arrays, and heading_level 0 unless the block is a heading."""


def available():
    """True when Anthropic credentials are configured for this process."""
    if settings.EXTRACTION_ENGINE == "tesseract":
        return False
    return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")
                or os.environ.get("ANTHROPIC_PROFILE") or os.path.isdir(os.path.expanduser("~/.config/anthropic")))


def resized_size(width, height, max_edge=MAX_EDGE, max_tokens=MAX_TOKENS):
    """The largest size Claude accepts without resizing (from the API's own rule)."""
    def fits(w, h):
        return (math.ceil(w / 28) * 28 <= max_edge and math.ceil(h / 28) * 28 <= max_edge
                and math.ceil(w / 28) * math.ceil(h / 28) <= max_tokens)
    if fits(width, height):
        return width, height
    if height > width:
        h, w = resized_size(height, width, max_edge, max_tokens)
        return w, h
    aspect = width / height
    lo, hi = 1, width
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if fits(mid, max(round(mid / aspect), 1)):
            lo = mid
        else:
            hi = mid
    return lo, max(round(lo / aspect), 1)


def _numbers(text):
    return {n.replace(",", "").rstrip(".") for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text or "")}


def _block_text(block):
    if block["kind"] == U.TABLE:
        t = block["table"]
        return " ".join([t["title"], t["unit"], *t["columns"],
                         *(r["label"] + " " + " ".join(r["cells"]) for r in t["rows"])])
    if block["kind"] == U.CHART:
        c = block["chart"]
        return " ".join([c["title"], c["unit"], *c["x_labels"], *(v for s in c["series"] for v in s["values"])])
    return block["text"]


class VisionError(Exception):
    pass


def extract_page(image, page, ocr_words):
    """Send one upright page image to Claude. Returns (units, usage dict)."""
    import anthropic

    w, h = resized_size(*image.size)
    img = image if (w, h) == image.size else image.resize((w, h))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    b64 = base64.standard_b64encode(buf.getvalue()).decode()

    client = anthropic.Anthropic()
    try:
        with client.beta.messages.stream(
            model=settings.EXTRACTION_VISION_MODEL,
            max_tokens=64000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_config={"effort": "high", "format": {"type": "json_schema", "schema": SCHEMA}},
            system=SYSTEM,
            messages=[{"role": "user", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": b64}},
                {"type": "text", "text": f"Physical page {page}. Image size {w}x{h} pixels. Transcribe it."},
            ]}],
        ) as stream:
            msg = stream.get_final_message()
    except anthropic.APIStatusError as exc:
        raise VisionError(f"API error {exc.status_code}: {exc.message}") from exc
    except anthropic.APIConnectionError as exc:
        raise VisionError(f"API connection error: {exc}") from exc

    usage = {"model": msg.model, "input_tokens": msg.usage.input_tokens, "output_tokens": msg.usage.output_tokens}
    if msg.stop_reason == "refusal":
        raise VisionError("model declined the page")
    if msg.stop_reason == "max_tokens":
        raise VisionError("output truncated at max_tokens")
    text = next((b.text for b in msg.content if b.type == "text"), "")
    try:
        result = json.loads(text)
    except json.JSONDecodeError as exc:
        raise VisionError(f"invalid JSON from model: {exc}") from exc

    ocr_numbers = _numbers(" ".join(wd["text"] for wd in ocr_words))
    units = []
    for block in result["blocks"]:
        kind = block["kind"]
        notes = [block["uncertainty_note"]] if block["uncertainty_note"] else []
        uncertain = block["uncertain"]
        bbox = block["bbox"]
        if len(bbox) == 4:
            bbox = [round(min(max(v, 0), lim) / lim, 4) for v, lim in zip(bbox, (w, h, w, h))]
        else:
            bbox, uncertain = None, True
            notes.append("no valid bounding box returned")

        unconfirmed = sorted(_numbers(_block_text(block)) - ocr_numbers)
        if unconfirmed and ocr_words:
            uncertain = True
            notes.append("numbers not confirmed by OCR: " + ", ".join(unconfirmed[:20]))

        data = {}
        text_out = block["text"]
        if kind == U.TABLE:
            data = block["table"]
            text_out = U.table_to_text(data)
        elif kind == U.CHART:
            data = block["chart"]
            text_out = U.chart_to_text(data)
        elif kind == U.HEADING:
            data = {"level": max(1, block["heading_level"])}
        units.append(U.Unit(kind=kind, text=text_out, page=page, method="claude_vision", bbox=bbox,
                            uncertain=uncertain, notes=notes, data=data))
    if result["content_rotation"]:
        for u in units:
            u.notes.append(f"content printed rotated {result['content_rotation']}° on the page")
    return units, usage
