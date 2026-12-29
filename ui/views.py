"""Pure helpers: turn API payloads into display rows. No Streamlit calls except page rendering."""

import html
import json
import math
import string
from pathlib import Path
from typing import Any

GREEN, AMBER, RED = "#1a7f37", "#b7791f", "#cf222e"
TERMINAL = {"saved", "needs_review", "reviewed", "unsupported", "failed"}
STATUS_LABEL = {
    "queued": "Queued", "processing": "Processing", "saved": "Saved", "needs_review": "Needs review",
    "reviewed": "Reviewed", "unsupported": "Unsupported", "failed": "Failed",
}
STATUS_COLOR = {
    "saved": "green", "reviewed": "green", "needs_review": "orange", "queued": "gray",
    "processing": "blue", "unsupported": "red", "failed": "red",
}
MAX_PAGES = 5
STAGGER_MAX = 8  # row-entrance delay stops growing after this many rows
PAGE_CACHE_DOCS = 5
POLL_EVERY, POLL_MAX = 2, 120
DPI = 60
MAX_RENDER_PIXELS = 25_000_000  # same cap as the backend; the UI image is separate, so the logic is duplicated
MIN_DPI = 36


def clamp_dpi(area_pt: float, dpi: int) -> int | None:
    """dpi lowered so a page of `area_pt` square points never renders above MAX_RENDER_PIXELS.

    None when the page cannot be rendered within the cap even at MIN_DPI (or has no area).
    """
    if not area_pt or area_pt <= 0:
        return None
    if area_pt * (dpi / 72) ** 2 <= MAX_RENDER_PIXELS:
        return dpi
    dpi = math.floor(72 * math.sqrt(MAX_RENDER_PIXELS / area_pt))
    return dpi if dpi >= MIN_DPI else None


def confidence_color(conf: Any) -> str:
    if not isinstance(conf, (int, float)) or isinstance(conf, bool):
        return "gray"
    if conf >= 0.8:
        return GREEN
    if conf >= 0.5:
        return AMBER
    return RED


def fmt_value(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (list, dict)):
        return json.dumps(plain(v), ensure_ascii=False)
    return str(v)


def fmt_conf(c: Any) -> str:
    return f"{c:.2f}" if isinstance(c, (int, float)) and not isinstance(c, bool) else ""


def plain(v: Any) -> Any:
    """Collapse per-cell dicts ({value, confidence, ...}) to bare values for editing/display."""
    if isinstance(v, list):
        return [plain(x) for x in v]
    if isinstance(v, dict):
        if "value" in v and ("confidence" in v or "evidence" in v):
            return plain(v["value"])
        return {k: plain(x) for k, x in v.items()}
    return v


def line_items_of(fields: dict) -> list[dict]:
    li = (fields or {}).get("line_items")
    if isinstance(li, dict):
        li = li.get("value")
    return [r for r in li if isinstance(r, dict)] if isinstance(li, list) else []


def field_rows(fields: dict) -> list[dict]:
    rows = []
    for name, f in (fields or {}).items():
        if name in ("line_items", "other_details"):  # shown in tables of their own
            continue
        f = f if isinstance(f, dict) else {"value": f}
        rows.append({
            "Field": name,
            "Value": fmt_value(f.get("value")),
            "Confidence": fmt_conf(f.get("confidence")),
            "Evidence": fmt_value(f.get("evidence")),
            "Flags": ", ".join(str(x) for x in (f.get("flags") or [])),
            "Review": "needs review" if f.get("review") else "",
            "_conf": f.get("confidence"),
        })
    return rows


def line_item_rows(fields: dict) -> list[dict]:
    return [{col: fmt_value(plain(cell)) for col, cell in row.items()} for row in line_items_of(fields)]


# The database does not keep the order of a row's columns, so it is fixed here: what it is comes first.
_ITEM_COLUMNS = (("description", "Item"), ("quantity", "Quantity"), ("unit_price", "Unit price"), ("amount", "Amount"))


def items_html(kind: str | None, fields: dict) -> str:
    """What a bill is for, as one escaped table. Only bills have items; one without any says so."""
    if kind not in ("invoice", "receipt"):
        return ""
    title = '<h4 class="ds-items-title">What the payment is for</h4>'
    rows = [r for r in line_item_rows(fields) if any(r.get(key) for key, _ in _ITEM_COLUMNS)]
    if not rows:
        return title + '<p class="ds-items-none">Docsift did not find what the payment is for.</p>'
    columns = [(k, label) for k, label in _ITEM_COLUMNS if k == "description" or any(r.get(k) for r in rows)]
    field = fields.get("line_items")
    review = isinstance(field, dict) and field.get("review")
    head = "".join(f"<th>{label}</th>" for _, label in columns)
    body = "".join(
        f'<tr style="--i:{min(n, STAGGER_MAX)}">'
        + "".join(
            f'<th scope="row" data-label="{label}">{html.escape(r.get(k) or "not found")}</th>' if k == "description"
            else f'<td data-label="{label}" class="ds-val">{html.escape(r.get(k) or "")}</td>'
            for k, label in columns
        )
        + "</tr>"
        for n, r in enumerate(rows)
    )
    return (
        title + ('<p class="ds-flag">needs review</p>' if review else "")
        + '<div class="ds-sheet" role="region" aria-label="What the payment is for" tabindex="0">'
        f'<table class="ds-fields ds-items"><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'
    )


def details_html(fields: dict | None) -> str:
    """Everything else the document prints, as one escaped table, and a warning when something may be missing."""
    field = (fields or {}).get("other_details")
    rows = field.get("value") if isinstance(field, dict) else None
    rows = [r for r in rows or [] if isinstance(r, dict) and r.get("value")]
    missing = isinstance(field, dict) and field.get("complete") is False
    if not rows and not missing:
        return ""
    intro = '<h4 class="ds-items-title">Other details</h4>'
    if missing:
        intro += ('<p class="ds-items-none ds-missing">There may be more details on the page than Docsift shows here. '
                  "Please look at the document too.</p>")
    if not rows:
        return intro
    several = len({r.get("page") for r in rows}) > 1
    body = "".join(
        f'<tr style="--i:{min(n, STAGGER_MAX)}">'
        f'<th scope="row" data-label="Detail">{html.escape(str(r.get("label") or "Detail"))}</th>'
        f'<td data-label="Value" class="ds-val">{html.escape(str(r["value"]))}'
        + ('<br><span class="ds-flag">check this</span>' if r.get("found") is False else "")
        + "</td>"
        + (f'<td data-label="Page">{html.escape(str(r.get("page") or ""))}</td>' if several else "")
        + "</tr>"
        for n, r in enumerate(rows)
    )
    return (
        intro + '<p class="ds-items-none">Copied from the document as printed. Docsift does not check these.</p>'
        '<div class="ds-sheet" role="region" aria-label="Other details" tabindex="0">'
        '<table class="ds-fields ds-details"><thead><tr><th>Detail</th><th>Value</th>'
        + ("<th>Page</th>" if several else "") + f"</tr></thead><tbody>{body}</tbody></table></div>"
    )


TYPE_LABEL = {"invoice": "Invoice", "receipt": "Receipt", "agreement": "Service agreement"}
_TYPE_ARTICLE = {"invoice": "an invoice", "receipt": "a receipt", "agreement": "a service agreement"}


def page_lines(report: list[dict] | None) -> list[tuple[str, str, str, str]]:
    """(page, outcome, what it is or why it was not read, tone) for each page of a file with several."""
    lines = []
    for p in report or []:
        outcome, kind = p.get("outcome"), p.get("type")
        if outcome == "read":
            line = ("Read", TYPE_LABEL.get(kind, "Document"), "ok")
        elif outcome == "failed":
            line = ("Not read", f"It looks like {_TYPE_ARTICLE.get(kind, 'a document')}, but reading it failed. "
                    "Try uploading this page alone.", "bad")
        elif outcome == "blank":
            line = ("Skipped", "It is blank.", "no")
        else:
            line = ("Skipped", "It is not an invoice, a receipt or a service agreement.", "no")
        lines.append((f"Page {p.get('page')}", *line))
    return lines


def page_summary(doc: dict) -> str:
    report, found = doc.get("page_report") or [], len(doc.get("extractions") or [])
    read = sum(p.get("outcome") == "read" for p in report)
    if not read:
        return f"Docsift checked all {len(report)} pages. None of them could be read."
    return (f"Docsift checked all {len(report)} pages. It read {read} of them and found "
            f"{found} document{'' if found == 1 else 's'}.")


def part_title(kind: str | None, pages: list[int] | None) -> str:
    """Heading of one document inside a file, e.g. "Receipt (page 3)"."""
    label = TYPE_LABEL.get(kind or "", "Document")
    if not pages:
        return label
    if len(pages) == 1:
        return f"{label} (page {pages[0]})"
    if len(pages) > 2 and pages == list(range(pages[0], pages[-1] + 1)):
        return f"{label} (pages {pages[0]} to {pages[-1]})"
    return f"{label} (pages {', '.join(map(str, pages[:-1]))} and {pages[-1]})"


def page_list_html(doc: dict) -> str:
    """What happened to each page, as an escaped list. All text is ours; only the page numbers come from the API."""
    rows = "".join(
        f'<li class="ds-p-{tone}"><b>{html.escape(page)}</b><span class="ds-p-what">{html.escape(what)}</span>'
        f"<span>{html.escape(why)}</span></li>"
        for page, what, why, tone in page_lines(doc.get("page_report"))
    )
    return f'<p class="ds-pages-sum">{html.escape(page_summary(doc))}</p><ul class="ds-pages">{rows}</ul>'


def review_prefill(value: Any) -> tuple[str, bool]:
    """(text for the input, is_json)."""
    if isinstance(value, (list, dict)):
        return json.dumps(plain(value), ensure_ascii=False, indent=2), True
    return fmt_value(value), False


def group_review(items: list[dict]) -> list[tuple[str, str, list[dict]]]:
    groups: dict[str, tuple[str, list[dict]]] = {}
    for it in items:
        groups.setdefault(it["document_id"], (it.get("original_name") or "", []))[1].append(it)
    return [(doc_id, name, its) for doc_id, (name, its) in groups.items()]


def render_pages(data: bytes) -> list[bytes]:
    """PNG bytes per page: images pass through, PDFs are rendered at low dpi (max 5 pages)."""
    if data[:4] != b"%PDF":
        return [data]
    import pymupdf

    out = []
    with pymupdf.open(stream=data, filetype="pdf") as pdf:
        for i in range(min(len(pdf), MAX_PAGES)):
            page = pdf[i]
            dpi = clamp_dpi(page.rect.width * page.rect.height, DPI)
            if dpi is not None:  # a page too large to render safely is skipped, never allocated
                out.append(page.get_pixmap(dpi=dpi).tobytes("png"))
    return out


def safe_md(text: str) -> str:
    """Backslash-escape every ASCII punctuation char so Streamlit markdown renders it literally."""
    return "".join("\\" + c if c in string.punctuation else c for c in text)


SAMPLES_DIR = Path(__file__).parent / "samples"
# key -> (file name, short label, one-line description)
SAMPLES = {
    "invoice": ("sample-invoice.pdf", "Invoice (text PDF)", "A typed invoice: vendor, dates, line items and totals."),
    "receipt": ("sample-scanned-receipt.pdf", "Scanned receipt", "A scanned receipt: goes through the vision model."),
    "agreement": ("sample-service-agreement.pdf", "Service agreement", "A short agreement: parties, dates and term."),
}


def load_sample(key: str) -> tuple[str, bytes]:
    """(file name, bytes) of a bundled sample. Raises OSError if the file is missing."""
    name = SAMPLES[key][0]
    return name, (SAMPLES_DIR / name).read_bytes()


def _evidence_html(value: str, evidence: str) -> str:
    """Evidence quote with the extracted value picked out inside it, all text escaped."""
    if not evidence:
        return ""
    i = evidence.find(value) if value else -1
    if i < 0:
        return html.escape(evidence)
    return (html.escape(evidence[:i]) + "<mark>" + html.escape(value) + "</mark>"
            + html.escape(evidence[i + len(value):]))


def fields_table_html(rows: list[dict]) -> str:
    """The extracted fields as one escaped HTML table: value, confidence bar and the quote it came from."""
    out = [
        '<div class="ds-sheet" role="region" aria-label="Extracted fields" tabindex="0"><table class="ds-fields">',
        "<thead><tr><th>Field</th><th>Value</th><th>Confidence</th><th>Evidence</th></tr></thead><tbody>",
    ]
    for n, r in enumerate(rows):
        conf = r.get("_conf")
        ok = isinstance(conf, (int, float)) and not isinstance(conf, bool)
        pct = round(max(0.0, min(float(conf), 1.0)) * 100) if ok else 0
        tone = {GREEN: "hi", AMBER: "mid", RED: "lo"}.get(confidence_color(conf), "na")
        flags = html.escape(r["Flags"]) if r.get("Flags") else ""
        review = '<span class="ds-flag">needs review</span>' if r.get("Review") else ""
        meter = (
            f'<span class="ds-meter ds-{tone}" aria-hidden="true"><i style="width:{pct}%"></i></span>'
            f'<span class="ds-num">{html.escape(r["Confidence"]) or "n/a"}</span>'
        )
        out.append(
            f'<tr class="{"ds-review" if r.get("Review") else ""}" style="--i:{min(n, STAGGER_MAX)}">'
            f'<th scope="row" data-label="Field">{html.escape(r["Field"])}</th>'
            f'<td data-label="Value" class="ds-val">{html.escape(r["Value"])}</td>'
            f'<td data-label="Confidence"><span class="ds-conf">{meter}</span>{review}</td>'
            f'<td data-label="Evidence" class="ds-ev">{_evidence_html(r["Value"], r["Evidence"])}'
            + (f'<span class="ds-flags">{flags}</span>' if flags else "")
            + "</td></tr>"
        )
    out.append("</tbody></table></div>")
    return "".join(out)
