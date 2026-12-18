"""Semantic chunking: build embedding-ready chunks from cleaned units.

- Text is grouped by section (heading path), continuing across page breaks, and never
  split mid-paragraph unless one paragraph is itself too long (then split on sentences).
- Each table is its own chunk; a large table is split into row groups that repeat the title,
  unit and column headers. A table continued on the next page is joined first.
- Charts/figures are their own chunks, together with an adjacent caption.
- Every unit lands in exactly one chunk (table rows are partitioned, never repeated), so
  facts are not double-counted. Units left out are listed with a reason.
"""
import hashlib
import re

from django.conf import settings

from . import units as U


class ChunkDraft:
    def __init__(self, kind, section_path):
        self.kind = kind
        self.section_path = list(section_path)
        self.parts = []          # display text pieces
        self.units = []          # unit indexes
        self.pages = []
        self.regions = []
        self.uncertain = False
        self.extra = {}

    def add(self, idx, unit, text):
        self.parts.append(text)
        if idx not in self.units:
            self.units.append(idx)
        if unit.page and unit.page not in self.pages:
            self.pages.append(unit.page)
        if unit.page or unit.bbox:
            region = {"page": unit.page, "bbox": unit.bbox, "kind": unit.kind}
            printed = unit.data.get("printed_page") if isinstance(unit.data, dict) else None
            if printed:
                region["printed_page"] = printed
            if region not in self.regions:
                self.regions.append(region)
        self.uncertain |= unit.uncertain

    @property
    def size(self):
        return sum(len(p) for p in self.parts)


def _sentences(text, limit):
    pieces, current = [], ""
    for s in re.split(r"(?<=[.!?;])\s+", text):
        if current and len(current) + len(s) + 1 > limit:
            pieces.append(current)
            current = s
        else:
            current = f"{current} {s}".strip()
    if current:
        pieces.append(current)
    return pieces


def _continues(a, b):
    """b is the continuation of table a: marked 'continued', or the same column headers
    (and not a different title). Two tables that merely have the same number of columns
    (e.g. two financial statements on facing pages) are not joined."""
    if "continued" in (b.get("title") or "").lower():
        return True
    cols_a, cols_b = a.get("columns") or [], b.get("columns") or []
    if len(cols_a) != len(cols_b) or not any(cols_b):
        return False
    same_cols = [x.strip().lower() for x in cols_a] == [x.strip().lower() for x in cols_b]
    return same_cols and (not b.get("title") or b.get("title") == a.get("title"))


def join_continued_tables(units):
    """Join a table that continues onto the next page (same column count, no new title or a
    'continued' title, and nothing but margins between them)."""
    out = []
    for idx, u in enumerate(units):
        prev = next((p for p in reversed(out) if not p[1].excluded_reason), None)
        if (u.kind == U.TABLE and prev and prev[1].kind == U.TABLE and u.page and prev[1].page
                and u.page == max(prev[1].data.get("pages", [prev[1].page])) + 1
                and _continues(prev[1].data, u.data)):
            base = prev[1]
            base.data["rows"] = base.data.get("rows", []) + u.data.get("rows", [])
            base.data["pages"] = sorted(set(base.data.get("pages", [base.page]) + [u.page]))
            base.data.setdefault("continued_units", []).append(idx)
            base.data.setdefault("continued_bboxes", []).append({"page": u.page, "bbox": u.bbox})
            base.uncertain |= u.uncertain
            u.excluded_reason = f"joined into table starting on page {base.page} (cross-page continuation)"
        out.append((idx, u))
    return units


def build_chunks(units, source_label):
    """Return (drafts, coverage) for a list of cleaned units in reading order."""
    target, max_chars = settings.CHUNK_TARGET_CHARS, settings.CHUNK_MAX_CHARS
    join_continued_tables(units)
    drafts, section, text_draft = [], [], None
    used_captions = set()

    def flush():
        nonlocal text_draft
        if text_draft and text_draft.parts:
            drafts.append(text_draft)
        text_draft = None

    for idx, u in enumerate(units):
        if u.excluded_reason:
            continue
        if u.kind == U.HEADING:
            flush()
            level = max(1, int(u.data.get("level", 1)))
            section = section[:level - 1] + [u.text]
            text_draft = ChunkDraft("text", section)
            text_draft.add(idx, u, u.text)                # heading words stay searchable
            continue

        if u.kind in (U.TABLE, *U.VISUAL_KINDS):
            flush()
            caption = None
            for j in (idx - 1, idx + 1):                   # caption right before/after, same page
                if 0 <= j < len(units) and units[j].kind == U.CAPTION and units[j].page == u.page \
                        and not units[j].excluded_reason and j not in used_captions:
                    caption = j
                    break
            if u.kind == U.TABLE:
                drafts.extend(_table_chunks(idx, u, section, caption, units, max_chars))
            else:
                d = ChunkDraft("figure", section)
                if caption is not None:
                    d.add(caption, units[caption], f"Caption: {units[caption].text}")
                d.add(idx, u, u.text)
                drafts.append(d)
            if caption is not None:
                used_captions.add(caption)
            text_draft = None
            continue

        if idx in used_captions:
            continue
        kind = "footnote" if u.kind == U.FOOTNOTE else "text"
        if text_draft is None or text_draft.kind != kind or text_draft.size + len(u.text) > target:
            flush()
            text_draft = ChunkDraft(kind, section)
        if len(u.text) > max_chars:
            for k, piece in enumerate(_sentences(u.text, target)):
                if text_draft.parts:
                    flush()
                    text_draft = ChunkDraft(kind, section)
                text_draft.add(idx, u, piece)
                text_draft.extra["split_part"] = k + 1
            flush()
            continue
        text_draft.add(idx, u, u.text)
    flush()

    # Captions that were attached late (caption after a figure) must not also sit in text chunks.
    for d in drafts:
        if d.kind == "text" and any(i in used_captions for i in d.units):
            d.parts = [p for i, p in zip(d.units, d.parts) if i not in used_captions] or d.parts
            d.units = [i for i in d.units if i not in used_captions]
    drafts = [d for d in drafts if d.units]

    covered = {i for d in drafts for i in d.units}
    for i, u in enumerate(units):                      # continuation pieces live in their base table
        if u.kind == U.TABLE and i in covered:
            covered |= set(u.data.get("continued_units", []))
    coverage = {
        "units_total": len(units),
        "units_excluded": sum(1 for u in units if u.excluded_reason),
        "units_in_chunks": len(covered),
        "unmapped_units": [i for i, u in enumerate(units) if not u.excluded_reason and i not in covered],
    }
    for d in drafts:
        d.header = _header(d, source_label)
    return drafts, coverage


def _table_chunks(idx, u, section, caption, units, max_chars):
    data = u.data
    head = {k: data.get(k) for k in ("title", "unit", "columns")}
    head_text = U.table_to_text({**head, "rows": []})
    rows = data.get("rows", [])
    headers = data.get("columns", [])
    groups, current, size = [], [], len(head_text)
    for r_i, row in enumerate(rows):
        line = U.row_to_text(row, headers)
        if current and size + len(line) > max_chars:
            groups.append(current)
            current, size = [], len(head_text)
        current.append((r_i, line))
        size += len(line) + 1
    groups.append(current)

    drafts = []
    for g_i, group in enumerate(groups):
        d = ChunkDraft("table", section)
        if caption is not None:
            d.add(caption, units[caption], f"Caption: {units[caption].text}")
        body = head_text + ("\n" if head_text else "") + "\n".join(line for _, line in group)
        if data.get("notes") and g_i == len(groups) - 1:
            body += f"\nNotes: {data['notes']}"
        d.add(idx, u, body)
        for extra in data.get("continued_bboxes", []):
            region = {"page": extra["page"], "bbox": extra["bbox"], "kind": U.TABLE}
            if region not in d.regions:
                d.regions.append(region)
                d.pages.append(extra["page"])
        d.extra = {"table_rows": [group[0][0], group[-1][0]] if group else [], "row_group": g_i + 1,
                   "row_groups": len(groups)}
        drafts.append(d)
    return drafts


def _header(d, source_label):
    parts = [f"Source: {source_label}"]
    if d.section_path:
        parts.append("Section: " + " > ".join(d.section_path))
    if d.pages:
        pages = sorted(p for p in d.pages if p)
        label = f"Page {pages[0]}" if len(pages) == 1 else f"Pages {pages[0]}-{pages[-1]}"
        printed = sorted({r["printed_page"] for r in d.regions if r.get("printed_page")})
        if printed:
            label += (f" (printed page {printed[0]})" if len(printed) == 1
                      else f" (printed pages {printed[0]}-{printed[-1]})")
        parts.append(label)
    if d.kind == "table" and d.extra.get("row_groups", 1) > 1:
        parts.append(f"Table part {d.extra['row_group']} of {d.extra['row_groups']}")
    if d.uncertain:
        parts.append("Contains uncertain readings")
    return " | ".join(parts)


def finalize(d):
    display = "\n\n".join(d.parts) if d.kind != "table" else "\n".join(d.parts)
    embedding = f"{d.header}\n\n{display}"
    return display, embedding, hashlib.sha256(embedding.encode()).hexdigest()


def email_message_text(msg, total, subject):
    order = f"Message {msg.chronological_index + 1} of {total}" + (" (latest)" if msg.is_latest else "")
    header = " | ".join(filter(None, [
        f"Source: email thread '{subject}'", order, f"From: {msg.sender}",
        f"Sent: {msg.sent_at.isoformat() if msg.sent_at else msg.sent_raw or 'unknown'}"]))
    return header
