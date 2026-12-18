"""The common shape every extractor produces, whatever the file type or engine."""
from dataclasses import dataclass, field

# Kinds of content a unit can hold.
HEADING = "heading"
PARAGRAPH = "paragraph"
LIST_ITEM = "list_item"
TABLE = "table"
CHART = "chart"
FIGURE = "figure"
CAPTION = "caption"
FOOTNOTE = "footnote"
PAGE_HEADER = "page_header"
PAGE_FOOTER = "page_footer"
NOTE = "note"                       # speaker notes, comments

TEXT_KINDS = {PARAGRAPH, LIST_ITEM, NOTE, PAGE_HEADER, PAGE_FOOTER}
VISUAL_KINDS = {CHART, FIGURE}


@dataclass
class Unit:
    kind: str
    text: str                       # raw text exactly as read
    page: int | None                # physical page / sheet / slide number, 1-based
    method: str                     # native | tesseract | claude_vision | docx | xlsx | pptx | text
    bbox: list | None = None        # [x0, y0, x1, y1] as 0-1 fractions of the upright page
    confidence: float | None = None # 0-100 where the engine reports one
    uncertain: bool = False
    notes: list = field(default_factory=list)
    data: dict = field(default_factory=dict)   # table rows, chart series, heading level...
    excluded_reason: str = ""
    raw: str = ""                   # set by the pipeline: text before cleaning
    clean: str = ""                 # set by the pipeline: text after cleaning


@dataclass
class PageResult:
    page: int
    status: str                     # extracted | blank | failed
    method: str = ""
    units: list = field(default_factory=list)
    orientation_applied: int = 0
    orientation_confidence: float | None = None
    ocr_mean_confidence: float | None = None
    escalation_reason: str = ""
    error: str = ""
    usage: dict = field(default_factory=dict)  # API token usage when a model was called
    printed_page: int | None = None # page number printed on the page itself, when read


def table_to_text(data):
    """Render table data so each value keeps its row label and column header together."""
    lines = []
    if data.get("title"):
        lines.append(f"Table: {data['title']}")
    if data.get("unit"):
        lines.append(f"Unit: {data['unit']}")
    headers = data.get("columns") or []
    if headers:
        lines.append("Columns: " + " | ".join(h or "(blank)" for h in headers))
    for row in data.get("rows", []):
        lines.append(row_to_text(row, headers))
    if data.get("notes"):
        lines.append(f"Notes: {data['notes']}")
    return "\n".join(lines)


def row_to_text(row, headers):
    label = row.get("label", "")
    parts = []
    for i, cell in enumerate(row.get("cells", [])):
        if cell in ("", None):
            continue
        col = headers[i] if i < len(headers) and headers[i] else f"column {i + 1}"
        parts.append(f"{col}: {cell}")
    prefix = f"{label} — " if label else ""
    total = " [total]" if row.get("is_total") else ""
    return f"{prefix}{'; '.join(parts)}{total}".strip()


def chart_to_text(data):
    lines = [f"{data.get('chart_type') or 'Chart'}: {data.get('title') or '(untitled)'}"]
    if data.get("unit"):
        lines.append(f"Unit: {data['unit']}")
    labels = data.get("x_labels") or []
    for s in data.get("series", []):
        vals = s.get("values", [])
        pairs = [f"{labels[i] if i < len(labels) else i + 1}: {v}" for i, v in enumerate(vals)]
        lines.append(f"{s.get('name') or 'Series'} — " + "; ".join(pairs))
    if data.get("notes"):
        lines.append(f"Notes: {data['notes']}")
    return "\n".join(lines)
