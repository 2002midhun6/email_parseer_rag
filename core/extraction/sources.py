"""Readers for each file type. Each returns a list of PageResult, one per physical page,
sheet or slide, so every part of the source is accounted for (extracted, blank or failed)."""
import csv
import io
import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from django.conf import settings

from . import ocr, vision
from . import units as U

logger = logging.getLogger(__name__)
WORKERS = 4


class UnsupportedFile(Exception):
    pass


# ---------- scanned / image pages (PDF pages and image files share this) ----------

def extract_page_image(image, page, engine):
    """OCR one page; escalate to Claude vision when the page needs it and it is available."""
    result, upright, words = ocr.ocr_image(image, page, settings.OCR_LOW_CONFIDENCE)
    use_vision = vision.available() and (engine == "claude" or (engine == "auto" and result.escalation_reason))
    if engine == "claude" and not vision.available():
        result.escalation_reason = "claude engine requested but no Anthropic credentials; Tesseract used"
    if use_vision:
        try:
            units, usage = vision.extract_page(upright, page, words)
            result.units, result.method, result.usage = units, "claude_vision", usage
            result.status = "extracted" if units else "blank"
            return result
        except Exception as exc:                       # keep the OCR reading, say why
            logger.warning("Vision failed on page %s: %s", page, exc)
            result.escalation_reason = f"{result.escalation_reason}; vision failed: {exc}".strip("; ")
            for u in result.units:
                u.notes.append("vision extraction failed; Tesseract reading kept")
    if result.status == "extracted" and "table-like" in result.escalation_reason and not use_vision:
        result.units = ocr.table_from_rows(upright, page) or result.units
    return result


def _safe(fn, page):
    try:
        return fn()
    except Exception as exc:
        logger.exception("Page %s failed", page)
        return U.PageResult(page=page, status="failed", error=f"{type(exc).__name__}: {exc}"[:2000])


def _native_units(pdf_path, page_number):
    """Text-layer extraction for born-digital PDF pages: text runs grouped into paragraphs."""
    import pypdfium2 as pdfium
    pdf = pdfium.PdfDocument(pdf_path)
    try:
        page = pdf[page_number - 1]
        pw, ph = page.get_size()
        tp = page.get_textpage()
        runs = []
        for i in range(tp.count_rects()):
            left, bottom, right, top = tp.get_rect(i)
            text = tp.get_text_bounded(left, bottom, right, top).strip()
            if text:
                runs.append((ph - top, left, ph - bottom, right, text))
        tp.close()
        page.close()
    finally:
        pdf.close()
    runs.sort()
    paras, current, last_bottom = [], [], None
    for y0, x0, y1, x1, text in runs:
        if current and last_bottom is not None and y0 - last_bottom > 1.2 * (y1 - y0):
            paras.append(current)
            current = []
        current.append((y0, x0, y1, x1, text))
        last_bottom = y1
    if current:
        paras.append(current)
    return [U.Unit(kind=U.PARAGRAPH, text="\n".join(r[4] for r in p), page=page_number, method="native",
                   bbox=[round(min(r[1] for r in p) / pw, 4), round(min(r[0] for r in p) / ph, 4),
                         round(max(r[3] for r in p) / pw, 4), round(max(r[2] for r in p) / ph, 4)])
            for p in paras]


def extract_pdf(att, engine, pages=None):
    """Uses the page images made by page accounting (which must be complete)."""
    from ..models import PdfDocument
    doc = PdfDocument.objects.filter(attachment=att).first()
    if doc is None or doc.status != PdfDocument.Status.COMPLETE:
        raise UnsupportedFile("page accounting is not complete for this PDF")
    rows = list(doc.pages.order_by("page_number"))
    if pages:
        rows = [r for r in rows if r.page_number in pages]

    def work(row):
        def go():
            if row.native_char_count >= 50 and engine != "claude":
                units = _native_units(att.approved_path, row.page_number)
                image, _ = ocr.load_image(row.image_path)
                words = ocr.read_words(image)
                reason = ocr.escalation_reason(ocr.page_profile(image, words), settings.OCR_LOW_CONFIDENCE)
                if not (reason and vision.available() and engine == "auto"):
                    return U.PageResult(page=row.page_number, status="extracted" if units else "blank",
                                        method="native", units=units, escalation_reason=reason)
            image, _ = ocr.load_image(row.image_path)
            return extract_page_image(image, row.page_number, engine)
        return _safe(go, row.page_number)

    with ThreadPoolExecutor(WORKERS) as pool:
        return list(pool.map(work, rows))


def extract_image(att, engine, pages=None):
    image, frames = ocr.load_image(att.approved_path)
    result = _safe(lambda: extract_page_image(image, 1, engine), 1)
    if frames > 1:
        result.error = f"image has {frames} frames; only the first was read"
    return [result]


# ---------- office and text formats ----------

def _docx_table(table):
    rows, seen = [], set()
    for r in table.rows:
        cells = []
        for c in r.cells:
            key = id(c._tc)
            cells.append("" if key in seen else c.text)   # merged cells repeat; keep text once
            seen.add(key)
        rows.append(cells)
    header = rows[0] if rows else []
    data = {"title": "", "unit": "", "columns": header[1:],
            "rows": [{"label": r[0] if r else "", "cells": r[1:]} for r in rows[1:]],
            "notes": "First row taken as the header row."}
    return data


def extract_docx(att, engine, pages=None):
    import docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    document = docx.Document(att.approved_path)
    units = []
    for child in document.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            p = Paragraph(child, document)
            text = p.text.strip()
            if not text:
                continue
            style = (p.style.name or "").lower() if p.style is not None else ""
            if style.startswith("heading") or style == "title":
                digits = "".join(ch for ch in style if ch.isdigit())
                units.append(U.Unit(U.HEADING, text, None, "docx", data={"level": int(digits or 1)}))
            elif "list" in style:
                units.append(U.Unit(U.LIST_ITEM, text, None, "docx"))
            elif "caption" in style:
                units.append(U.Unit(U.CAPTION, text, None, "docx"))
            else:
                units.append(U.Unit(U.PARAGRAPH, text, None, "docx"))
        elif tag == "tbl":
            data = _docx_table(Table(child, document))
            units.append(U.Unit(U.TABLE, U.table_to_text(data), None, "docx", data=data,
                                notes=["header row assumed to be the first row"]))
    for rel in document.part.rels.values():               # embedded pictures: OCR their text
        if "image" in rel.reltype:
            try:
                from PIL import Image
                text = ocr.ocr_plain_text(Image.open(io.BytesIO(rel.target_part.blob)))
                units.append(U.Unit(U.FIGURE, text or "(picture with no readable text)", None, "tesseract",
                                    uncertain=not text, notes=["embedded picture; position in text not known"]))
            except Exception as exc:
                units.append(U.Unit(U.FIGURE, "", None, "tesseract", uncertain=True,
                                    notes=[f"embedded picture could not be read: {exc}"]))
    warning = ""
    if any(r.reltype.endswith("/footnotes") for r in document.part.rels.values()):
        warning = "document has footnotes, which this reader does not extract"
    return [U.PageResult(page=1, status="extracted" if units else "blank", method="docx", units=units,
                         error=warning)]


def extract_xlsx(att, engine, pages=None):
    import openpyxl
    wb = openpyxl.load_workbook(att.approved_path, data_only=True, read_only=False)
    results = []
    for idx, ws in enumerate(wb.worksheets, start=1):
        grid = [[("" if v is None else str(v)) for v in row] for row in ws.iter_rows(values_only=True)]
        blocks, current = [], []
        for r, row in enumerate(grid, start=1):              # blank rows separate tables
            if any(c.strip() for c in row):
                current.append((r, row))
            elif current:
                blocks.append(current)
                current = []
        if current:
            blocks.append(current)
        units = []
        for block in blocks:
            first_row, header = block[0]
            data = {"title": f"Sheet '{ws.title}' rows {first_row}-{block[-1][0]}", "unit": "",
                    "columns": header[1:],
                    "rows": [{"label": row[0], "cells": row[1:], "sheet_row": r} for r, row in block[1:]],
                    "notes": "First row of the block taken as the header row; formula cells show cached values."}
            units.append(U.Unit(U.TABLE, U.table_to_text(data), idx, "xlsx", data=data))
        results.append(U.PageResult(page=idx, status="extracted" if units else "blank", method="xlsx", units=units))
    return results


def extract_pptx(att, engine, pages=None):
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE
    from PIL import Image

    prs = Presentation(att.approved_path)
    sw, sh = prs.slide_width or 1, prs.slide_height or 1
    results = []
    for idx, slide in enumerate(prs.slides, start=1):
        units = []
        for shape in sorted(slide.shapes, key=lambda s: ((s.top or 0), (s.left or 0))):
            bbox = None
            if shape.width and shape.height:
                bbox = [round((shape.left or 0) / sw, 4), round((shape.top or 0) / sh, 4),
                        round(((shape.left or 0) + shape.width) / sw, 4), round(((shape.top or 0) + shape.height) / sh, 4)]
            if shape.has_text_frame and shape.text_frame.text.strip():
                is_title = shape.is_placeholder and "title" in str(shape.placeholder_format.type).lower()
                units.append(U.Unit(U.HEADING if is_title else U.PARAGRAPH, shape.text_frame.text, idx, "pptx",
                                    bbox=bbox, data={"level": 1} if is_title else {}))
            elif getattr(shape, "has_table", False) and shape.has_table:
                rows = [[c.text for c in r.cells] for r in shape.table.rows]
                data = {"title": "", "unit": "", "columns": rows[0][1:] if rows else [],
                        "rows": [{"label": r[0], "cells": r[1:]} for r in rows[1:]], "notes": ""}
                units.append(U.Unit(U.TABLE, U.table_to_text(data), idx, "pptx", bbox=bbox, data=data))
            elif getattr(shape, "has_chart", False) and shape.has_chart:
                chart = shape.chart
                plot = chart.plots[0] if len(chart.plots) else None
                data = {"title": chart.chart_title.text_frame.text if chart.has_title else "",
                        "chart_type": str(chart.chart_type), "unit": "",
                        "x_labels": [str(c) for c in plot.categories] if plot else [],
                        "series": [{"name": s.name, "values": [str(v) for v in s.values]} for s in (plot.series if plot else [])],
                        "notes": "values read from the chart's embedded data"}
                units.append(U.Unit(U.CHART, U.chart_to_text(data), idx, "pptx", bbox=bbox, data=data))
            elif shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
                text = ocr.ocr_plain_text(Image.open(io.BytesIO(shape.image.blob)))
                units.append(U.Unit(U.FIGURE, text or "(picture with no readable text)", idx, "tesseract",
                                    bbox=bbox, uncertain=not text))
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame.text.strip():
            units.append(U.Unit(U.NOTE, slide.notes_slide.notes_text_frame.text, idx, "pptx"))
        results.append(U.PageResult(page=idx, status="extracted" if units else "blank", method="pptx", units=units))
    return results


def _read_text(path):
    raw = Path(path).read_bytes()
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue


def extract_txt(att, engine, pages=None):
    text, enc = _read_text(att.approved_path)
    units = [U.Unit(U.PARAGRAPH, p, 1, "text") for p in text.replace("\r\n", "\n").split("\n\n") if p.strip()]
    return [U.PageResult(page=1, status="extracted" if units else "blank", method=f"text ({enc})", units=units)]


def extract_csv(att, engine, pages=None):
    text, enc = _read_text(att.approved_path)
    rows = [r for r in csv.reader(io.StringIO(text)) if any(c.strip() for c in r)]
    if not rows:
        return [U.PageResult(page=1, status="blank", method="csv")]
    data = {"title": att.original_filename, "unit": "", "columns": rows[0][1:],
            "rows": [{"label": r[0], "cells": r[1:], "sheet_row": i} for i, r in enumerate(rows[1:], start=2)],
            "notes": "First row taken as the header row."}
    return [U.PageResult(page=1, status="extracted", method=f"csv ({enc})",
                         units=[U.Unit(U.TABLE, U.table_to_text(data), 1, "csv", data=data)])]


def reader_for(att):
    ext = Path(att.original_filename).suffix.lower()
    mime = att.detected_mime
    if mime == "application/pdf":
        return extract_pdf
    if mime in ("image/png", "image/jpeg", "image/gif"):
        return extract_image
    if mime == "application/zip":
        return {".docx": extract_docx, ".xlsx": extract_xlsx, ".pptx": extract_pptx}.get(ext)
    if mime == "text/plain":
        return extract_csv if ext == ".csv" else extract_txt
    return None                      # legacy .doc/.xls/.ppt and anything else: explicit failure
