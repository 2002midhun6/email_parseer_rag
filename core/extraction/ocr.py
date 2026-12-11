"""Local OCR with Tesseract: page orientation, words with boxes and confidence, paragraphs,
headings by size, and a row/column fallback for table-like pages. Also scores how hard a
page is (tables, graphics, low confidence) so the pipeline can escalate it to vision."""
import re
import statistics

import pytesseract
from PIL import Image, ImageDraw

from . import units as U

_NUMERIC = re.compile(r"^[(\-–£$€]?\d[\d,.]*%?\)?$")
MIN_ORIENTATION_CONF = 2.0


def version():
    return str(pytesseract.get_tesseract_version())


def make_upright(image):
    """Detect 0/90/180/270 rotation and return (upright_image, degrees_applied, confidence)."""
    def detect(img):
        try:
            osd = pytesseract.image_to_osd(img, output_type=pytesseract.Output.DICT)
            return int(osd.get("rotate", 0)), float(osd.get("orientation_conf", 0))
        except pytesseract.TesseractError:
            return 0, None               # too little text to tell

    rotate, conf = detect(image)
    if (conf is None or conf < MIN_ORIENTATION_CONF) and max(image.size) < 2400:
        # Low-resolution scans give weak orientation evidence: retry on a 2x enlargement.
        rotate2, conf2 = detect(image.resize((image.width * 2, image.height * 2)))
        if conf2 is not None and (conf is None or conf2 > conf):
            rotate, conf = rotate2, conf2
    if conf is None:
        return image, 0, None
    if rotate and conf >= MIN_ORIENTATION_CONF:
        return image.rotate(-rotate, expand=True), rotate, conf
    return image, 0, conf


def read_words(image, psm=3):
    data = pytesseract.image_to_data(image, config=f"--psm {psm}", output_type=pytesseract.Output.DICT)
    words = []
    for i, text in enumerate(data["text"]):
        text = (text or "").strip()
        conf = float(data["conf"][i])
        if not text or conf < 0:
            continue
        words.append({
            "text": text, "conf": conf,
            "block": data["block_num"][i], "par": data["par_num"][i], "line": data["line_num"][i],
            "x0": data["left"][i], "y0": data["top"][i],
            "x1": data["left"][i] + data["width"][i], "y1": data["top"][i] + data["height"][i],
        })
    return words


def _bbox(words, w, h):
    return [round(min(x["x0"] for x in words) / w, 4), round(min(x["y0"] for x in words) / h, 4),
            round(max(x["x1"] for x in words) / w, 4), round(max(x["y1"] for x in words) / h, 4)]


def _lines(words):
    lines = {}
    for wd in words:
        lines.setdefault((wd["block"], wd["par"], wd["line"]), []).append(wd)
    return [sorted(ws, key=lambda x: x["x0"]) for _, ws in sorted(lines.items())]


def page_profile(image, words):
    """Signals used to decide escalation: numeric density, non-text graphics, confidence."""
    n = len(words)
    numeric = sum(1 for wd in words if _NUMERIC.match(wd["text"]))
    mean_conf = statistics.fmean(wd["conf"] for wd in words) if words else None

    small = image.convert("L").resize((200, max(1, int(200 * image.height / image.width))))
    sx, sy = small.width / image.width, small.height / image.height
    masked = small.copy()
    draw = ImageDraw.Draw(masked)
    for wd in words:                                    # blank out text, see what ink remains
        draw.rectangle([wd["x0"] * sx - 1, wd["y0"] * sy - 1, wd["x1"] * sx + 1, wd["y1"] * sy + 1], fill=255)
    hist = masked.histogram()
    ink = sum(hist[:200]) / (small.width * small.height)
    return {"words": n, "numeric_words": numeric, "numeric_share": numeric / n if n else 0,
            "mean_conf": mean_conf, "non_text_ink": round(ink, 4)}


def escalation_reason(profile, low_conf):
    reasons = []
    if profile["numeric_words"] >= 25 and profile["numeric_share"] >= 0.2:
        reasons.append("table-like (many numeric cells)")
    if profile["non_text_ink"] >= 0.04:
        reasons.append("graphics/charts present")
    if profile["mean_conf"] is not None and profile["mean_conf"] < low_conf:
        reasons.append(f"low OCR confidence ({profile['mean_conf']:.0f})")
    return "; ".join(reasons)


def paragraphs(words, w, h, page, method="tesseract"):
    """Group words into paragraph units; mark large-type short blocks as headings."""
    if not words:
        return []
    median_h = statistics.median(wd["y1"] - wd["y0"] for wd in words)
    groups = {}
    for wd in words:
        groups.setdefault((wd["block"], wd["par"]), []).append(wd)
    units = []
    for _, ws in sorted(groups.items(), key=lambda kv: (min(x["y0"] for x in kv[1]), min(x["x0"] for x in kv[1]))):
        text = "\n".join(" ".join(x["text"] for x in line) for line in _lines(ws))
        conf = statistics.fmean(x["conf"] for x in ws)
        low = [x["text"] for x in ws if x["conf"] < 50]
        height = statistics.median(x["y1"] - x["y0"] for x in ws)
        kind = U.PARAGRAPH
        data = {}
        if height >= 1.4 * median_h and len(ws) <= 20:
            kind = U.HEADING
            data["level"] = 1 if height >= 2.2 * median_h else 2
        units.append(U.Unit(
            kind=kind, text=text, page=page, method=method, bbox=_bbox(ws, w, h),
            confidence=round(conf, 1), uncertain=bool(low), data=data,
            notes=[f"low-confidence words: {' '.join(low[:15])}"] if low else []))
    return units


def table_from_rows(image, page, method="tesseract"):
    """Fallback for table-like pages without vision: read as uniform rows (psm 6) and split
    cells on wide horizontal gaps. Column headers are not inferred, so it is marked uncertain."""
    w, h = image.size
    words = read_words(image, psm=6)
    if not words:
        return []
    char_w = statistics.median((x["x1"] - x["x0"]) / max(1, len(x["text"])) for x in words)
    rows = []
    for line in _lines(words):
        cells, current = [], [line[0]]
        for prev, cur in zip(line, line[1:]):
            if cur["x0"] - prev["x1"] > 2.5 * char_w:
                cells.append(current)
                current = []
            current.append(cur)
        cells.append(current)
        texts = [" ".join(x["text"] for x in c) for c in cells]
        rows.append({"label": texts[0], "cells": texts[1:]})
    data = {"title": "", "unit": "", "columns": [], "rows": rows,
            "notes": "Rows and cells inferred from OCR layout; column headers not identified."}
    return [U.Unit(kind=U.TABLE, text=U.table_to_text(data), page=page, method=method,
                   bbox=_bbox(words, w, h), confidence=round(statistics.fmean(x["conf"] for x in words), 1),
                   uncertain=True, data=data, notes=["table structure inferred by OCR heuristics"])]


def ocr_image(image, page, low_conf):
    """Full Tesseract pass for one page image. Returns (PageResult, upright_image, words)."""
    upright, rotated, rot_conf = make_upright(image.convert("RGB"))
    words = read_words(upright)
    profile = page_profile(upright, words)
    result = U.PageResult(page=page, status="extracted", method="tesseract",
                          orientation_applied=rotated, orientation_confidence=rot_conf,
                          ocr_mean_confidence=profile["mean_conf"],
                          escalation_reason=escalation_reason(profile, low_conf))
    if not words:
        result.status = "blank"
        return result, upright, words
    result.units = paragraphs(words, *upright.size, page)
    return result, upright, words


def ocr_plain_text(image):
    """Text of an embedded picture (docx/pptx images), upright first."""
    upright, _, _ = make_upright(image.convert("RGB"))
    return pytesseract.image_to_string(upright).strip()


def load_image(path):
    Image.MAX_IMAGE_PIXELS = 120_000_000              # refuse decompression bombs
    img = Image.open(path)
    frames = getattr(img, "n_frames", 1)
    img.seek(0)
    return img.convert("RGB"), frames
