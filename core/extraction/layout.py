"""Layout analysis of OCR words: find tables inside ordinary pages and rebuild them row by row.

Tesseract's paragraph grouping reads a financial table as one run-on sentence ("Opening balance
466 435 Retrocession fee ...") and cell splitting on gaps alone puts a value under the wrong
column whenever a row has an empty cell (e.g. no Note number). Here instead:

1. Words are grouped into visual lines by vertical position, across Tesseract blocks.
2. Each line is split into segments on wide horizontal gaps.
3. Runs of lines whose right-hand segments are numbers form a table region.
4. Numeric columns are found by clustering the right edges of the numbers (figures are
   right-aligned), so an empty cell stays empty instead of shifting the row.
5. Header lines above the first data row are assigned to the column(s) they sit over; a
   header spanning several columns ("31 March 2025") is given to each of them.

Every table word is removed from the paragraph text, so each word lands in exactly one unit.
"""
import re
import statistics

from . import units as U

_NUM = re.compile(r"^[(\[]?[-–—]?[£$€]?\d[\d,]*(?:\.\d+)?%?[)\]]?[,;]?$")
_NIL = {"-", "–", "—", "−", "nil", "n/a"}
_UNIT = re.compile(r"(?:in\s+)?(£\s?(?:m|bn|000|k)|\$\s?(?:m|bn)|€\s?(?:m|bn)|%)", re.I)
_PERIOD = re.compile(r"\b(?:19|20)\d{2}(?:[-–/]\d{2,4})?\b")


def is_number(text):
    t = text.strip().lower()
    return bool(_NUM.match(t)) or t in _NIL


def visual_lines(words):
    """Words grouped into lines by vertical overlap, left to right. Each line is a dict."""
    if not words:
        return []
    med_h = statistics.median(w["y1"] - w["y0"] for w in words)
    lines = []
    for w in sorted(words, key=lambda w: ((w["y0"] + w["y1"]) / 2, w["x0"])):
        yc = (w["y0"] + w["y1"]) / 2
        if lines and abs(yc - lines[-1]["yc"]) <= 0.5 * med_h:
            ln = lines[-1]
            ln["words"].append(w)
            ln["yc"] = statistics.fmean((x["y0"] + x["y1"]) / 2 for x in ln["words"])
        else:
            lines.append({"words": [w], "yc": yc})
    for ln in lines:
        ln["words"].sort(key=lambda w: w["x0"])
        ln["y0"] = min(w["y0"] for w in ln["words"])
        ln["y1"] = max(w["y1"] for w in ln["words"])
        ln["segments"] = _segments(ln["words"], med_h)
    return lines


def _segments(words, med_h):
    segs, cur = [], [words[0]]
    for prev, w in zip(words, words[1:]):
        if w["x0"] - prev["x1"] > 1.1 * med_h:          # wider than a normal word space
            segs.append(cur)
            cur = []
        cur.append(w)
    segs.append(cur)
    out = []
    for s in segs:
        text = " ".join(w["text"] for w in s)
        out.append({"words": s, "text": text, "x0": s[0]["x0"], "x1": s[-1]["x1"],
                    "numeric": all(is_number(w["text"]) for w in s)})
    return out


def _is_data_line(ln):
    """A label followed by one or more separated numbers, or two or more separated numbers."""
    segs = ln["segments"]
    nums = [s for s in segs if s["numeric"]]
    if not nums:
        return False
    if not segs[0]["numeric"]:
        rest = segs[1:]
        # mostly numbers to the right of the label (tolerates an OCR misread cell or two)
        return bool(rest) and sum(s["numeric"] for s in rest) >= max(1, 0.6 * len(rest)) \
            and (segs[-1]["numeric"] or len(rest) >= 3)
    return len(nums) >= 2


def _cluster(edges, tol):
    """Group x positions that lie within tol of each other; returns list of lists."""
    groups = []
    for x in sorted(edges):
        if groups and x - groups[-1][-1] <= tol:
            groups[-1].append(x)
        else:
            groups.append([x])
    return groups


def find_tables(words, width, height, page, method="tesseract"):
    """Return (table_units, ids_of_words_used)."""
    lines = visual_lines(words)
    if not lines:
        return [], set()
    med_h = statistics.median(w["y1"] - w["y0"] for w in words)
    for ln in lines:
        ln["data"] = _is_data_line(ln)

    # ---- regions: runs of data lines, allowing short label-only lines between them ----
    regions, i = [], 0
    while i < len(lines):
        if not lines[i]["data"]:
            i += 1
            continue
        start = end = i
        j = i + 1
        while j < len(lines):
            gap = lines[j]["y0"] - lines[j - 1]["y1"]
            if gap > 3.0 * med_h:
                break
            ln = lines[j]
            if ln["data"]:
                end = j
            elif not (len(ln["segments"]) <= 2 and len(" ".join(s["text"] for s in ln["segments"])) <= 70):
                break                                       # a prose line ends the table
            j += 1
        data_lines = [lines[k] for k in range(start, end + 1) if lines[k]["data"]]
        if len(data_lines) >= 3:
            regions.append((start, end))
        i = end + 1

    tables, used = [], set()
    for start, end in regions:
        unit = _build_table(lines, start, end, med_h, width, height, page, method)
        if unit is None:
            continue
        unit_obj, used_lines = unit
        tables.append(unit_obj)
        for k in used_lines:
            used |= {id(w) for w in lines[k]["words"]}
    return tables, used


def _build_table(lines, start, end, med_h, width, height, page, method):
    body = lines[start:end + 1]
    nums = [s for ln in body if ln["data"] for s in _value_segments(ln)]
    if not nums:
        return None
    groups = _cluster([s["x1"] for s in nums], tol=1.5 * med_h)
    data_rows = sum(1 for ln in body if ln["data"])
    cols = [g for g in groups if len(g) >= max(2, int(0.25 * data_rows))]
    if not cols:
        return None
    col_x = [statistics.median(g) for g in cols]
    # left edge of each column = leftmost start of a value ending in that column
    col_left = []
    for cx in col_x:
        starts = [s["x0"] for s in nums if abs(s["x1"] - cx) <= 1.5 * med_h]
        col_left.append(min(starts) if starts else cx - 3 * med_h)
    label_limit = col_left[0] - 0.5 * med_h

    def col_of(seg):
        return min(range(len(col_x)), key=lambda c: abs(seg["x1"] - col_x[c]))

    # ---- header lines directly above the first data row ----
    def short_label_only(ln):
        return all(s["x1"] <= label_limit for s in ln["segments"]) and \
            sum(len(s["text"]) for s in ln["segments"]) <= 60

    k, section_rows = start - 1, []
    while k >= 0 and len(section_rows) < 2 and short_label_only(lines[k]) \
            and lines[k + 1]["y0"] - lines[k]["y1"] <= 2.5 * med_h:
        section_rows.insert(0, k)                       # e.g. "Non-current assets" under the header
        k -= 1
    header_idx = []
    while k >= 0 and len(header_idx) < 5:
        ln, below = lines[k], lines[k + 1]
        if below["y0"] - ln["y1"] > 2.5 * med_h or ln["data"]:
            break
        if not any(s["x1"] > label_limit for s in ln["segments"]):
            break                                       # nothing over the value columns
        if sum(len(s["text"]) for s in ln["segments"]) > 120:
            break                                       # prose
        if statistics.median(w["y1"] - w["y0"] for w in ln["words"]) > 1.35 * med_h:
            break                                       # a heading in larger type, not a column header
        header_idx.insert(0, k)
        k -= 1
    if not header_idx:
        section_rows = []
    else:
        start = section_rows[0] if section_rows else start
        body = lines[start:end + 1]
    columns = [[] for _ in col_x]
    stub = []
    spacing = min((b - a for a, b in zip(col_x, col_x[1:])), default=width)
    centre = [(col_left[c] + col_x[c]) / 2 for c in range(len(col_x))]
    for k in header_idx:
        line_cols = [[] for _ in col_x]
        pieces = _header_pieces(lines[k]["segments"], col_x, col_left, spacing)
        for s in pieces:
            covered = [c for c in range(len(col_x)) if s["x0"] - med_h <= col_x[c] and s["x1"] + med_h >= col_left[c]]
            if s["x1"] <= label_limit:
                stub.append(s["text"])
            elif s.get("split"):                        # one word: the column its centre is over
                mid = (s["x0"] + s["x1"]) / 2
                line_cols[min(range(len(col_x)), key=lambda c: abs(mid - centre[c]))].append(s["text"])
            elif covered:
                for c in covered:
                    line_cols[c].append(s["text"])
            else:                                       # between columns: nearest one
                line_cols[col_of(s)].append(s["text"])
        over = [s for s in pieces if s["x1"] > label_limit and _PERIOD.search(s["text"])]
        if over and len(over) < len(col_x):
            # A spanning period header ('2024-25' over two columns) also belongs to the empty
            # columns next to it, if it sits within one column spacing of them.
            for c in range(len(col_x)):
                if line_cols[c]:
                    continue
                near = min(over, key=lambda s: abs((s["x0"] + s["x1"]) / 2 - centre[c]))
                if abs((near["x0"] + near["x1"]) / 2 - centre[c]) <= spacing:
                    line_cols[c].append(near["text"])
        for c in range(len(col_x)):
            columns[c] += line_cols[c]
    columns = [" ".join(parts) for parts in columns]

    # ---- rows ----
    rows, pending_label = [], ""
    low = []
    for ln in body:
        values = _value_segments(ln)
        label_segs = [s for s in ln["segments"] if s not in values]
        label = " ".join(s["text"] for s in label_segs).strip()
        low += [w["text"] for w in ln["words"] if w["conf"] < 50]
        if not values:
            if not pending_label and rows and label[:1].islower() and len(label) <= 60:
                rows[-1]["label"] = f"{rows[-1]['label']} {label}"     # second line of a wrapped label
                continue
            if pending_label and label[:1].islower():
                pending_label = f"{pending_label} {label}"
            else:
                if pending_label:
                    rows.append({"label": pending_label, "cells": [""] * len(col_x)})
                pending_label = label
            continue
        if pending_label and (not label or label[:1].islower()):   # label wrapped around the figures
            label = f"{pending_label} {label}".strip()
        elif pending_label:
            rows.append({"label": pending_label, "cells": [""] * len(col_x)})
        pending_label = ""
        cells = [""] * len(col_x)
        for s in values:
            c = col_of(s)
            cells[c] = f"{cells[c]} {s['text']}".strip()
        row = {"label": label, "cells": cells}
        if re.match(r"(total|net|closing balance)\b", label, re.I):
            row["is_total"] = True
        rows.append(row)
    if pending_label:
        rows.append({"label": pending_label, "cells": [""] * len(col_x)})

    if not any(columns):
        data_rows = [r for r in rows if any(r["cells"])]
        if len(data_rows) < 4 or sum(1 for r in data_rows if r["label"]) < 0.7 * len(data_rows):
            return None                                 # no headers and too little structure: not a table
    all_words = [w for k in header_idx + list(range(start, end + 1)) for w in lines[k]["words"]]
    stub_text = " ".join(stub)
    unit_m = _UNIT.search(" ".join([stub_text] + columns))
    data = {"title": stub_text, "unit": unit_m.group(1).replace(" ", "") if unit_m else "",
            "columns": columns, "rows": rows,
            "notes": "" if any(columns) else "Column headers not identified by OCR layout."}
    bbox = [round(min(w["x0"] for w in all_words) / width, 4), round(min(w["y0"] for w in all_words) / height, 4),
            round(max(w["x1"] for w in all_words) / width, 4), round(max(w["y1"] for w in all_words) / height, 4)]
    notes = ["table rebuilt from OCR layout (columns by value alignment)"]
    if low:
        notes.append(f"low-confidence words: {' '.join(low[:15])}")
    unit = U.Unit(kind=U.TABLE, text=U.table_to_text(data), page=page, method=method, bbox=bbox,
                  confidence=round(statistics.fmean(w["conf"] for w in all_words), 1),
                  uncertain=bool(low) or not any(columns), data=data, notes=notes)
    return unit, header_idx + list(range(start, end + 1))


def _header_pieces(segments, col_x, col_left, spacing):
    """Header segments, split into single words when OCR merged the headers of neighbouring
    columns into one segment. A short segment over a gap ('31 March 2025') is kept whole: it
    is a spanning header for the columns under it."""
    out = []
    for s in segments:
        width = s["x1"] - s["x0"]
        n_cols = sum(1 for c in range(len(col_x)) if s["x0"] <= col_x[c] and s["x1"] >= col_left[c])
        if n_cols <= 1 or width <= 1.2 * spacing or len(s["words"]) == 1:
            out.append(s)
            continue
        for w in s["words"]:
            out.append({"words": [w], "text": w["text"], "x0": w["x0"], "x1": w["x1"], "numeric": False,
                        "split": True})
    return out


def _value_segments(ln):
    """Numeric segments of a data line that are values, not part of the row label."""
    segs = ln["segments"]
    if not ln.get("data"):
        return []
    if segs[0]["numeric"]:
        return [s for s in segs if s["numeric"]]
    return [s for s in segs[1:] if s["numeric"]]


# ---------- printed page numbers ----------

def printed_page_number(words, height, margin=0.1):
    """The page number printed in the top or bottom margin: a bare number (or 'Page n') standing
    as its own segment at either end of a margin line. Footer lines are tried first."""
    lines = visual_lines([w for w in words if w["y0"] >= (1 - margin) * height or w["y1"] <= margin * height])
    for ln in sorted(lines, key=lambda ln: -ln["y0"]):
        for s in (ln["segments"][-1], ln["segments"][0]):
            m = re.fullmatch(r"(?:page\s+)?(\d{1,4})", s["text"].strip(), re.I)
            if m and not _PERIOD.fullmatch(m.group(1)):
                return int(m.group(1))
    return None
