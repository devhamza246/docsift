"""reportlab rendering. Every printed value is derived from the truth dict."""

import io
import random

from reportlab.lib.pagesizes import A4, A5, letter
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen.canvas import Canvas

from evals.generator.templates import Template, fmt_date, fmt_money, fmt_number, get_template
from evals.generator.truth import CITIES, SIGNATORIES, STREETS

FONTS = {
    "Helvetica": ("Helvetica", "Helvetica-Bold", "Helvetica-Oblique"),
    "Times": ("Times-Roman", "Times-Bold", "Times-Italic"),
    "Courier": ("Courier", "Courier-Bold", "Courier-Oblique"),
}
PAGES = {"A4": A4, "A5": A5, "LETTER": letter, "RECEIPT": (226, 0)}
DETAILS = ["Includes setup and onboarding", "Billed per calendar month", "Ref: contract schedule 2",
           "Delivered to main office", "Reduced rate applied", "Part of framework order"]
ROMAN = ["I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X", "XI", "XII"]


def wrap(text: str, font: str, size: float, width: float) -> list[str]:
    lines, cur = [], ""
    for word in text.split():
        trial = f"{cur} {word}".strip()
        if cur and stringWidth(trial, font, size) > width:
            lines.append(cur)
            cur = word
        else:
            cur = trial
    return lines + [cur] if cur else lines


class Writer:
    def __init__(self, tpl: Template, size: tuple[float, float], margin: float = 42):
        self.tpl, self.m = tpl, margin
        self.W, self.H = size
        self.buf = io.BytesIO()
        self.c = Canvas(self.buf, pagesize=size, invariant=1)
        self.c.setTitle(tpl.name)
        self.reg, self.bold, self.ital = FONTS[tpl.font]
        self.page = 0
        self._start_page()

    @property
    def inner(self) -> float:
        return self.W - 2 * self.m

    def _start_page(self) -> None:
        self.page += 1
        if self.tpl.stamp:  # drawn first so it sits underneath the content
            c = self.c
            c.saveState()
            c.setFillColorRGB(0.86, 0.86, 0.86)
            c.setFont(self.bold, min(80, self.W / 4.2))
            c.translate(self.W / 2, self.H / 2)
            c.rotate(32)
            c.drawCentredString(0, 0, self.tpl.stamp)
            c.restoreState()
        self.y = self.H - self.m

    def _footer(self) -> None:
        self.c.setFillColorRGB(0.3, 0.3, 0.3)
        self.c.setFont(self.reg, 7)
        if self.tpl.footer:
            self.c.drawCentredString(self.W / 2, self.m * 0.75 + 9, self.tpl.footer[:140] if self.W > 300 else self.tpl.footer[:48])
        self.c.drawCentredString(self.W / 2, self.m * 0.75, f"Page {self.page}")
        self.c.setFillColorRGB(0, 0, 0)

    def need(self, h: float) -> None:
        if self.y - h < self.m + 14:
            self._footer()
            self.c.showPage()
            self._start_page()

    def put(self, s: str, x: float, size: float = 10, font: str | None = None, align: str = "l", color=(0, 0, 0)) -> None:
        c = self.c
        c.setFont(font or self.reg, size)
        c.setFillColorRGB(*color)
        {"l": c.drawString, "r": c.drawRightString, "c": c.drawCentredString}[align](x, self.y - size, s)
        c.setFillColorRGB(0, 0, 0)

    def line(self, s: str, x: float, size: float = 10, font: str | None = None, align: str = "l", color=(0, 0, 0)) -> None:
        self.need(size * 1.4)
        self.put(s, x, size, font, align, color)
        self.y -= size * 1.4

    def para(self, s: str, size: float = 10, font: str | None = None, x: float | None = None, width: float | None = None,
             gap: float = 4) -> None:
        f = font or self.reg
        for ln in wrap(s, f, size, width or self.inner):
            self.line(ln, self.m if x is None else x, size, f)
        self.y -= gap

    def rule(self, color=(0.6, 0.6, 0.6)) -> None:
        self.c.setStrokeColorRGB(*color)
        self.c.setLineWidth(0.6)
        self.c.line(self.m, self.y, self.W - self.m, self.y)
        self.y -= 6

    def finish(self) -> bytes:
        self._footer()
        self.c.showPage()
        self.c.save()
        return self.buf.getvalue()


def _address(rng: random.Random) -> list[str]:
    return [f"{rng.randint(1, 240)} {rng.choice(STREETS)}", f"{rng.choice(CITIES)} {rng.randint(1000, 9999)}"]


def _header(w: Writer, name: str, address: list[str], title: str, meta: list[tuple[str, str]]) -> None:
    t, big = w.tpl, 18 if w.W > 300 else 12
    w.y = w.H - w.m
    side = w.W - w.m
    if t.header == "center":
        w.line(name, w.W / 2, big, w.bold, "c")
        for a in address:
            w.line(a, w.W / 2, 9, align="c")
        w.y -= 4
        w.line(title, w.W / 2, big - 4, w.bold, "c", t.color)
        for k, v in meta:
            w.line(f"{k}: {v}", w.W / 2, 9, align="c")
    elif t.header == "band":
        h = 54 if w.W > 300 else 40
        w.c.setFillColorRGB(*t.color)
        w.c.rect(0, w.H - h - 10, w.W, h, stroke=0, fill=1)
        w.y = w.H - 10 - (h - big) / 2 + big * 0.1
        w.put(name, w.m, big - (2 if w.W < 300 else 0), w.bold, color=(1, 1, 1))
        w.put(title, side, big - 2, w.bold, "r", (1, 1, 1))
        w.y = w.H - h - 22
        for a in address:
            w.line(a, w.m, 9)
        for k, v in meta:
            w.line(f"{k}: {v}", w.m, 9)
    else:
        left = t.header == "left"
        x_name, x_other = (w.m, side) if left else (side, w.m)
        al_name, al_other = ("l", "r") if left else ("r", "l")
        w.put(name, x_name, big - (2 if w.W < 300 else 0), w.bold, al_name)
        w.put(title, x_other, big + 2, w.bold, al_other, t.color)
        w.y -= big * 1.5
        top = w.y
        for a in address:
            w.line(a, x_name, 9, align=al_name)
        bottom = w.y
        w.y = top
        for k, v in meta:
            w.line(f"{k}: {v}", x_other, 9, align=al_other)
        w.y = min(bottom, w.y)
    w.y -= 10


def _items_table(w: Writer, items: list[dict], rng: random.Random, doc_type: str) -> None:
    t = w.tpl
    narrow = w.W < 300
    size = 8 if narrow else 9
    avail = w.inner
    if narrow:
        fr = [0.58, 0.12, 0.30]
    else:
        fr = [0.46, 0.10, 0.20, 0.24]
    xs = [w.m]
    for f in fr:
        xs.append(xs[-1] + f * avail)
    heads = ["Description", "Qty"] + ([] if narrow else ["Unit price"]) + [f"Amount ({t.currency})"]
    if narrow:
        heads[-1] = f"Amt {t.currency}"
    pad = 4

    def cell(i: int, s: str, y_top: float, font: str, color=(0, 0, 0)) -> None:
        w.c.setFillColorRGB(*color)
        w.c.setFont(font, size)
        if i == 0:
            w.c.drawString(xs[i] + pad, y_top - size - 3, s)
        else:
            w.c.drawRightString(xs[i + 1] - pad, y_top - size - 3, s)
        w.c.setFillColorRGB(0, 0, 0)

    def header_row() -> None:
        h = size + 9
        w.need(h + 30)
        top = w.y
        if t.table in ("grid", "zebra"):
            w.c.setFillColorRGB(*t.color)
            w.c.rect(w.m, top - h, avail, h, stroke=0, fill=1)
            col = (1, 1, 1)
        else:
            col = (0, 0, 0)
        for i, hd in enumerate(heads):
            cell(i, hd, top, w.bold, col)
        w.y -= h
        if t.table in ("lines", "plain"):
            w.c.setStrokeColorRGB(0, 0, 0)
            w.c.setDash(2, 2) if t.table == "plain" else w.c.setDash()
            w.c.line(w.m, w.y, w.m + avail, w.y)
            w.c.setDash()

    header_row()
    for n, it in enumerate(items):
        lines = wrap(it["description"], w.reg, size, xs[1] - xs[0] - 2 * pad)
        detail = rng.choice(DETAILS) if t.details else None
        if detail:
            lines.append(detail)
        rh = len(lines) * (size + 2) + 6
        if w.y - rh < w.m + 14 + 60:
            w.need(10_000)  # force a new page, then repeat the header
            header_row()
        top = w.y
        if t.table == "zebra" and n % 2 == 0:
            w.c.setFillColorRGB(0.93, 0.95, 0.97)
            w.c.rect(w.m, top - rh, avail, rh, stroke=0, fill=1)
        for k, ln in enumerate(lines):
            is_detail = detail is not None and k == len(lines) - 1
            w.c.setFillColorRGB(0.35, 0.35, 0.35) if is_detail else w.c.setFillColorRGB(0, 0, 0)
            w.c.setFont(w.ital if is_detail else w.reg, size - (1 if is_detail else 0))
            w.c.drawString(xs[0] + pad, top - size - 3 - k * (size + 2), ln)
        w.c.setFillColorRGB(0, 0, 0)
        vals = [str(it["quantity"])] + ([] if narrow else [fmt_number(it["unit_price"], t.numfmt)]) + [fmt_number(it["amount"], t.numfmt)]
        for i, v in enumerate(vals, start=1):
            cell(i, v, top, w.reg)
        w.y -= rh
        if t.table == "grid":
            w.c.setStrokeColorRGB(0.4, 0.4, 0.4)
            w.c.setLineWidth(0.5)
            w.c.rect(w.m, w.y, avail, rh, stroke=1, fill=0)
            for x in xs[1:-1]:
                w.c.line(x, w.y, x, w.y + rh)
        elif t.table == "lines":
            w.c.setStrokeColorRGB(0.8, 0.8, 0.8)
            w.c.line(w.m, w.y, w.m + avail, w.y)
    w.y -= 10


def _totals(w: Writer, truth: dict, adjustments: list[tuple[str, str, str]]) -> None:
    t, lb = w.tpl, w.tpl.labels
    extra = [(label, f"-{amount}" if field == "discount" else amount, False) for field, label, amount in adjustments]
    rows = [(lb["sub"], truth["subtotal"], False), *extra, (lb["tax"], truth["tax"], False), (lb["total"], truth["total"], True)]
    size = 10 if w.W > 300 else 8.5
    box_w = min(210, w.inner)
    w.need(len(rows) * size * 1.7 + 30)
    if t.totals == "left_box":
        x0 = w.m
        w.c.setStrokeColorRGB(0.4, 0.4, 0.4)
        w.c.rect(x0, w.y - len(rows) * size * 1.7 - 6, box_w, len(rows) * size * 1.7 + 6, stroke=1, fill=0)
        w.y -= 4
    else:
        x0 = w.W - w.m - box_w
    for label, val, strong in rows:
        f = w.bold if strong else w.reg
        if t.totals == "inline" and strong:
            w.c.setStrokeColorRGB(0, 0, 0)
            w.c.line(x0, w.y + 2, w.W - w.m, w.y + 2)
        w.put(label, x0 + 6, size, f)
        w.put(fmt_money(val, t), x0 + box_w - 6, size, f, "r")
        w.y -= size * 1.7
    w.y -= 8


def _details(w: Writer, truth: dict) -> None:
    for d in truth.get("other_details") or []:
        w.line(f"{d['label']}: {d['value']}", w.m, 9)


def _invoice(w: Writer, truth: dict, rng: random.Random, adjustments: list[tuple[str, str, str]]) -> None:
    t, lb = w.tpl, w.tpl.labels
    meta = [(lb["num"], truth["invoice_number"]), (lb["issue"], fmt_date(truth["issue_date"], t.datefmt))]
    if truth["due_date"]:
        meta.append((lb["due"], fmt_date(truth["due_date"], t.datefmt)))
    _header(w, truth["vendor"], _address(rng), "INVOICE", meta)
    w.line(lb["to"], w.m, 9, w.bold, color=t.color)
    w.line(truth["customer"], w.m, 11, w.bold)
    for a in _address(rng):
        w.line(a, w.m, 9)
    w.y -= 10
    _items_table(w, truth["line_items"], rng, "invoice")
    _totals(w, truth, adjustments)
    _details(w, truth)
    w.para("Please quote the invoice number with your payment.", 8, w.ital)


def _receipt(w: Writer, truth: dict, rng: random.Random, adjustments: list[tuple[str, str, str]]) -> None:
    t, lb = w.tpl, w.tpl.labels
    meta = [(lb["date"], fmt_date(truth["date"], t.datefmt)), ("Time", f"{rng.randint(8, 21):02d}:{rng.randint(0, 59):02d}")]
    _header(w, truth["merchant"], _address(rng), "RECEIPT", meta)
    _items_table(w, truth["line_items"], rng, "receipt")
    _totals(w, truth, adjustments)
    _details(w, truth)
    if truth["payment_method"]:
        w.line(f"{lb['pay']}: {truth['payment_method']}", w.m, 9)
    w.line(f"Receipt no. {rng.randint(100000, 999999)}", w.m, 8, w.ital)


def _clauses(truth: dict, t: Template) -> dict[str, tuple[str, str]]:
    a, b = truth["parties"]
    formal = t.voice == "formal"
    out = {
        "parties": ("Parties", f"This Agreement is made between {a} (the \"Provider\") and {b} (the \"Client\")."
                    if formal else f"This agreement is between {a} (\"Provider\") and {b} (\"Client\")."),
        "effective": ("Effective Date", f"This Agreement takes effect on {fmt_date(truth['effective_date'], t.datefmt)} "
                      "(the \"Effective Date\")." if formal else
                      f"It starts on {fmt_date(truth['effective_date'], t.datefmt)}."),
        "term": ("Term", f"The initial term of this Agreement is {truth['term']} from the Effective Date."
                 if formal else f"The agreement runs for {truth['term']} from the start date."),
        "payment": ("Payment", f"The Client shall pay all undisputed invoices on the following terms: {truth['payment_terms']}."
                    if formal else f"Payment terms: {truth['payment_terms']}."),
        "law": ("Governing Law", f"This Agreement shall be governed by and construed in accordance with the laws of "
                f"{truth['governing_law']}." if formal else f"The laws of {truth['governing_law']} apply."),
        "confidential": ("Confidentiality", "Each party shall keep the other party's confidential information secret "
                         "and use it only for the purposes of this Agreement. This obligation survives for five (5) "
                         "years after the Agreement ends."),
        "entire": ("Entire Agreement", "This Agreement is the entire understanding of the parties and may only be "
                   "amended in writing signed by both parties."),
    }
    if truth["auto_renew"] is True:
        out["renew"] = ("Renewal", "At the end of the initial term this Agreement renews automatically for successive "
                        "periods of equal length unless a party gives notice of non-renewal.")
    elif truth["auto_renew"] is False:
        out["renew"] = ("Renewal", "This Agreement does not renew automatically; any extension requires a written "
                        "amendment signed by both parties.")
    if truth["total_fees"]:
        out["fees"] = ("Fees", f"The total fees payable by the Client under this Agreement are {fmt_money(truth['total_fees'], t)}."
                       if formal else f"Total fees: {fmt_money(truth['total_fees'], t)} for the whole engagement.")
    if truth["termination_notice"]:
        out["termination"] = ("Termination", f"Either party may terminate this Agreement by giving the other party not "
                              f"less than {truth['termination_notice']} prior written notice.")
    return out


def _agreement(w: Writer, truth: dict, rng: random.Random, adjustments: list[tuple[str, str, str]]) -> None:
    t = w.tpl
    _header(w, truth["parties"][0], _address(rng), "SERVICES AGREEMENT", [])
    clauses = _clauses(truth, t)
    n = 0
    for key in t.order:
        if key not in clauses:
            continue
        n += 1
        head, body = clauses[key]
        if t.numbering == "num":
            title = f"{n}. {head}"
        elif t.numbering == "article":
            title = f"ARTICLE {ROMAN[n - 1]} - {head.upper()}"
        else:
            title = head
        w.need(50)
        w.line(title, w.m, 11, w.bold, color=t.color)
        w.para(body, 10)
        w.y -= 4
    _details(w, truth)
    w.need(110)
    w.y -= 14
    signers = rng.sample(SIGNATORIES, 2)
    for party, signer in zip(truth["parties"], signers):
        w.line(f"Signed for {party}", w.m, 9, w.bold)
        w.y -= 10
        w.line("By: ______________________", w.m, 9)
        w.line(f"Name: {signer}", w.m, 9)
        w.line("Title: Authorised Signatory", w.m, 9)
        w.y -= 8


def render_pdf(
    doc_type: str, truth: dict, template: str, rng: random.Random, adjustments: list[tuple[str, str, str]] | None = None
) -> bytes:
    tpl = get_template(doc_type, template)
    base = PAGES[tpl.page]
    height = base[1] or max(320, 200 + 44 * len(truth.get("line_items") or []))
    if base[1] == 0:
        height += 14 * (len(adjustments or []) + len(truth.get("other_details") or []))
    w = Writer(tpl, (base[0], height), margin=42 if tpl.page != "RECEIPT" else 16)
    {"invoice": _invoice, "receipt": _receipt, "agreement": _agreement}[doc_type](w, truth, rng, adjustments or [])
    return w.finish()
