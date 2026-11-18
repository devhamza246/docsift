"""Template definitions and the locale formatting used when printing truth values."""

from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
          "October", "November", "December"]
SYMBOLS = {"USD": "$", "EUR": "€", "GBP": "£", "CHF": "CHF ", "CAD": "C$"}
_SEPS = {"us": (",", "."), "eu": (".", ","), "ch": ("'", "."), "space": (" ", ",")}


def fmt_number(value: str | Decimal, style: str) -> str:
    """Print a decimal string in one of the number formats (always two decimals)."""
    d = Decimal(value).quantize(Decimal("0.01"), ROUND_HALF_UP)
    whole, frac = format(abs(d), "f").split(".")
    group, dec = _SEPS[style]
    parts = []
    while len(whole) > 3:
        parts.insert(0, whole[-3:])
        whole = whole[:-3]
    parts.insert(0, whole)
    return ("-" if d < 0 else "") + group.join(parts) + dec + frac


def fmt_date(iso: str, style: str) -> str:
    d = date.fromisoformat(iso)
    return {
        "iso": d.isoformat(),
        "dmy_slash": f"{d.day:02d}/{d.month:02d}/{d.year}",  # day first, ambiguous on purpose
        "mdy_slash": f"{d.month:02d}/{d.day:02d}/{d.year}",  # month first, ambiguous on purpose
        "dotted": f"{d.day:02d}.{d.month:02d}.{d.year}",
        "long": f"{d.day} {MONTHS[d.month - 1]} {d.year}",
        "us_short": f"{MONTHS[d.month - 1][:3]} {d.day}, {d.year}",
    }[style]


def fmt_money(value: str, tpl: "Template") -> str:
    n = fmt_number(value, tpl.numfmt)
    if tpl.symbol == "symbol_prefix":
        return f"{SYMBOLS[tpl.currency]}{n}"
    if tpl.symbol == "code_suffix":
        return f"{n} {tpl.currency}"
    return f"{tpl.currency} {n}"


@dataclass(frozen=True)
class Template:
    name: str
    doc_type: str
    font: str  # Helvetica | Times | Courier
    currency: str
    symbol: str  # code_prefix | symbol_prefix | code_suffix
    numfmt: str  # us | eu | ch | space
    datefmt: str
    header: str  # left | right | center | band
    page: str  # A4 | LETTER | A5 | RECEIPT
    table: str = "grid"  # grid | zebra | lines | plain
    totals: str = "right"  # right | left_box | inline
    stamp: str | None = None
    footer: str = ""
    color: tuple = (0.12, 0.25, 0.45)
    labels: dict = field(default_factory=dict)
    numbering: str = "num"  # agreements: num | article | plain
    order: tuple = ()  # agreements: clause order
    voice: str = "formal"  # agreements: formal | plain
    details: bool = False  # extra rendering-only detail line under item descriptions


TEMPLATES: dict[str, list[Template]] = {
    "invoice": [
        Template("inv-classic-us", "invoice", "Helvetica", "USD", "symbol_prefix", "us", "us_short", "left", "LETTER",
                 table="grid", totals="right", footer="Payment is due by the date shown above. Thank you for your business.",
                 labels={"num": "Invoice #", "issue": "Date", "due": "Due Date", "sub": "Subtotal", "tax": "Sales Tax",
                         "total": "Total", "to": "Bill To"}, details=True),
        Template("inv-euro-band", "invoice", "Helvetica", "EUR", "code_suffix", "eu", "dotted", "band", "A4",
                 table="zebra", totals="inline", stamp="PAID", color=(0.1, 0.4, 0.35),
                 footer="Bitte geben Sie die Rechnungsnummer bei Zahlung an. Late payment may incur interest.",
                 labels={"num": "Invoice No.", "issue": "Invoice date", "due": "Payment due", "sub": "Net amount",
                         "tax": "VAT", "total": "Total due", "to": "Customer"}),
        Template("inv-swiss-times", "invoice", "Times", "CHF", "code_prefix", "ch", "long", "center", "A4",
                 table="lines", totals="left_box", color=(0.45, 0.1, 0.1),
                 footer="Terms: payment within the period stated. Goods remain our property until paid in full.",
                 labels={"num": "Invoice number", "issue": "Issued", "due": "Due", "sub": "Subtotal", "tax": "VAT",
                         "total": "Grand total", "to": "Invoiced to"}, details=True),
        Template("inv-mono-draft", "invoice", "Courier", "CAD", "code_suffix", "space", "dmy_slash", "right", "LETTER",
                 table="plain", totals="right", stamp="DRAFT COPY", color=(0.2, 0.2, 0.2),
                 footer="DRAFT - not valid for payment until countersigned.",
                 labels={"num": "Inv. no", "issue": "Date", "due": "Pay by", "sub": "Sub-total", "tax": "GST/HST",
                         "total": "Amount due", "to": "Sold to"}),
        Template("inv-gb-lines", "invoice", "Helvetica", "GBP", "symbol_prefix", "us", "mdy_slash", "left", "A4",
                 table="lines", totals="left_box", color=(0.3, 0.2, 0.5),
                 footer="Registered office as above. Please remit within terms. Thank you.",
                 labels={"num": "Reference", "issue": "Tax point", "due": "Settlement date", "sub": "Net",
                         "tax": "VAT", "total": "Balance due", "to": "Account"}, details=True),
    ],
    "receipt": [
        Template("rcpt-thermal-mono", "receipt", "Courier", "USD", "symbol_prefix", "us", "mdy_slash", "center", "RECEIPT",
                 table="plain", totals="right", footer="THANK YOU - PLEASE KEEP THIS RECEIPT",
                 labels={"date": "Date", "sub": "SUBTOTAL", "tax": "TAX", "total": "TOTAL", "pay": "Paid by"}),
        Template("rcpt-eu-grid", "receipt", "Helvetica", "EUR", "code_suffix", "eu", "dotted", "left", "A5",
                 table="grid", totals="inline", stamp="PAID", footer="Vielen Dank fuer Ihren Einkauf.",
                 labels={"date": "Datum", "sub": "Zwischensumme", "tax": "MwSt", "total": "Gesamt", "pay": "Payment"}),
        Template("rcpt-ch-times", "receipt", "Times", "CHF", "code_prefix", "ch", "long", "right", "A5",
                 table="lines", totals="left_box", footer="Exchange within 14 days with this receipt.",
                 labels={"date": "Purchased", "sub": "Subtotal", "tax": "VAT incl.", "total": "Total", "pay": "Method"},
                 details=True),
        Template("rcpt-ca-band", "receipt", "Helvetica", "CAD", "symbol_prefix", "space", "iso", "band", "A5",
                 table="zebra", totals="right", stamp="DUPLICATE", color=(0.55, 0.25, 0.05),
                 footer="Customer copy. Visit us again soon!",
                 labels={"date": "Date", "sub": "Sub-total", "tax": "GST", "total": "Amount", "pay": "Tender"}),
    ],
    "agreement": [
        Template("agr-formal-times", "agreement", "Times", "USD", "symbol_prefix", "us", "long", "center", "LETTER",
                 numbering="num", voice="formal", footer="Confidential - for the parties named herein.",
                 order=("parties", "effective", "term", "renew", "fees", "payment", "termination", "confidential", "law",
                        "entire")),
        Template("agr-modern-helv", "agreement", "Helvetica", "EUR", "code_suffix", "eu", "dotted", "band", "A4",
                 numbering="plain", voice="plain", color=(0.1, 0.4, 0.35),
                 order=("parties", "law", "effective", "payment", "fees", "term", "renew", "termination", "entire",
                        "confidential")),
        Template("agr-article-courier", "agreement", "Courier", "GBP", "symbol_prefix", "us", "dmy_slash", "left", "A4",
                 numbering="article", voice="formal", stamp="DRAFT COPY", color=(0.2, 0.2, 0.2),
                 order=("parties", "term", "renew", "effective", "termination", "payment", "fees", "confidential",
                        "entire", "law")),
        Template("agr-swiss-compact", "agreement", "Helvetica", "CHF", "code_prefix", "ch", "us_short", "right", "A4",
                 numbering="num", voice="plain", color=(0.45, 0.1, 0.1),
                 footer="Agreement ref. on file. Page numbers shown in the footer.",
                 order=("parties", "fees", "payment", "effective", "term", "renew", "law", "termination", "confidential",
                        "entire")),
    ],
}


def get_template(doc_type: str, name: str) -> Template:
    for t in TEMPLATES[doc_type]:
        if t.name == name:
            return t
    raise KeyError(name)
