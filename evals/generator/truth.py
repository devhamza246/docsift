"""Ground-truth generation. Truth is produced first; rendering never alters it.

All names, companies and addresses are fictional. Amounts are decimal strings,
dates ISO strings, so the dict is directly JSON-serialisable.
"""

import random
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

CENT = Decimal("0.01")
CURRENCIES = ["USD", "EUR", "GBP", "CHF", "CAD"]

VENDORS = [
    "Quillfeather Logistics GmbH", "Marrowdale Fabrication Ltd", "Tessellate Cloud Services Inc.",
    "Ombrelune Studios", "Hollowpine Provisions", "Brindlewick Analytics LLC", "Copperfen Engineering AG",
    "Starling Harbor Freight Co.", "Velvetmoss Print Works", "Ashgrove Consulting Partners",
    "Nettlebrook Instruments SA", "Larkspur Data Systems Ltd", "Driftwood & Vane Design",
    "Pennywhistle Software Inc.", "Gorsemoor Renewables plc", "Thistledown Office Supply",
    "Wrenfield Medical Devices Ltd", "Saltmarsh Interiors", "Foxglove Telecom Services", "Kelpie Bay Marine Ltd",
]
CUSTOMERS = [
    "Dunmere Holdings Ltd", "Alderwick Community Trust", "Pikehaven Retail Group", "Orchard Lane Bakery",
    "Mistral Ridge Hotels", "Cobblestone Learning Ltd", "Harrowgate Civic Works", "Bluebell Dental Practice",
    "Tidewater Cycle Co.", "Ironbark Construction Pty", "Silverleaf Pharmacies", "Moonrake Games Studio",
    "Fernhollow Veterinary Clinic", "Westmarch Film Archive", "Ptarmigan Outfitters Inc.",
]
MERCHANTS = [
    "Corner Kettle Cafe", "Rookery Hardware", "Little Barnacle Books", "Juniper & Ash Market",
    "Maple Quarry Bistro", "Nimbus Stationery", "Goldfinch Pharmacy", "Bramblecote Garden Centre",
    "Tinderbox Electronics", "Peppercorn Deli", "Harbourlight Bakery", "Windlass Outdoor Supply",
    "Fiddlehead Florist",
]
SIGNATORIES = [
    "Isolde Marrowby", "Tobias Wrenfield", "Perpetua Quill", "Anselm Dovecote", "Marguerite Thorne-Vale",
    "Caspian Hollis Reed", "Odalys Fennimore", "Lucan Ashby-Crane",
]
STREETS = [
    "Fennel Row", "Cinder Lane", "Harebell Court", "Quarry Wharf", "Tansy Close", "Millrace Street",
    "Plover Terrace", "Gantry Road", "Sorrel Square", "Lantern Yard",
]
CITIES = ["Northvale", "Easterbrook", "Marlowe Cross", "Kingsbarrow", "Thornwick", "Aldermouth", "Lowenfield"]

SERVICE_ITEMS = [
    "Quarterly on-site calibration of laboratory scales (Building B)", "Consulting services, workflow audit",
    "Cloud hosting, production cluster", "Annual maintenance plan, premium tier", "Custom report design and layout",
    "Freight forwarding, pallet consolidation to regional depot", "Software licence, 25 seats",
    "Data migration and verification", "Staff training workshop", "Technical support retainer",
    "Packaging materials and labels", "Print run, product catalogue",
]
GOODS_ITEMS = [
    "Oat flat white", "Almond croissant", "Sourdough loaf, seeded", "Notebook, A5 dotted", "Gel pen set (6 pack)",
    "Cordless drill battery, 18V replacement pack with charger", "Wood screws, assorted tub", "Garden twine, 50m",
    "Potting compost, 40 litre bag", "Vitamin C tablets", "Phone charging cable, braided 2m", "Paperback novel",
    "Lentil soup with rye bread", "Sparkling water 750ml", "Tomato seedlings, tray of six",
    "Batteries AA, 12 pack",
]
PAYMENT_METHODS = ["Visa", "Mastercard", "Cash", "Debit card", "Contactless card"]
GOVERNING_LAWS = [
    "the State of Delaware", "England and Wales", "the Canton of Zurich, Switzerland", "the Province of Ontario",
    "the State of New York", "the Republic of Ireland", "the Federal Republic of Germany",
]
TERMS = ["12 months", "24 months", "36 months", "2 years", "18 months", "5 years"]
PAYMENT_TERMS = ["Net 30", "Net 45", "Net 60", "due within 15 days of invoice date", "50% on signing, balance on delivery"]
NOTICES = ["30 days", "60 days", "90 days", "14 days"]
TAX_RATES = [Decimal(x) for x in ("0", "5", "7.7", "8.25", "10", "19", "20")]


def money_str(d: Decimal) -> str:
    return format(d.quantize(CENT, ROUND_HALF_UP), "f")


def _date(rng: random.Random) -> date:
    return date(2025, 1, 1) + timedelta(days=rng.randrange(730))


def _line_items(rng: random.Random, pool: list[str], n: int, max_cents: int, max_qty: int, hours: bool) -> list[dict]:
    items = []
    for desc in rng.sample(pool, n):
        if hours and rng.random() < 0.4:
            qty = Decimal(rng.randint(1, 2 * max_qty)) / 2  # half-hour steps
        else:
            qty = Decimal(rng.randint(1, max_qty))
        unit = Decimal(rng.randint(max_cents // 10, max_cents)) / 100
        amount = (qty * unit).quantize(CENT, ROUND_HALF_UP)
        items.append({
            "description": desc,
            "quantity": int(qty) if qty == qty.to_integral_value() else format(qty, "f"),
            "unit_price": money_str(unit),
            "amount": money_str(amount),
        })
    return items


def _totals(rng: random.Random, items: list[dict]) -> dict:
    subtotal = sum((Decimal(i["amount"]) for i in items), Decimal("0"))
    rate = rng.choice(TAX_RATES)
    tax = (subtotal * rate / 100).quantize(CENT, ROUND_HALF_UP)
    return {"subtotal": money_str(subtotal), "discount": None, "fees": None, "tax": money_str(tax), "total": money_str(subtotal + tax)}


def _invoice(rng: random.Random, currency: str) -> dict:
    issue = _date(rng)
    due = issue + timedelta(days=rng.choice([14, 30, 45, 60])) if rng.random() > 0.15 else None
    number = rng.choice([
        f"INV-{issue.year}-{rng.randint(1, 9999):04d}", f"{issue.year}/{rng.randint(1, 999):03d}",
        f"A-{rng.randint(10000, 99999)}", f"RE{rng.randint(100000, 999999)}",
    ])
    items = _line_items(rng, SERVICE_ITEMS, rng.randint(2, 6), 250_000, 20, hours=True)
    return {
        "vendor": rng.choice(VENDORS),
        "customer": rng.choice(CUSTOMERS),
        "invoice_number": number,
        "issue_date": issue.isoformat(),
        "due_date": due.isoformat() if due else None,
        "currency": currency,
        "line_items": items,
        **_totals(rng, items),
    }


def _receipt(rng: random.Random, currency: str) -> dict:
    items = _line_items(rng, GOODS_ITEMS, rng.randint(2, 7), 12_000, 4, hours=False)
    return {
        "merchant": rng.choice(MERCHANTS),
        "date": _date(rng).isoformat(),
        "currency": currency,
        "line_items": items,
        **_totals(rng, items),
        "payment_method": rng.choice(PAYMENT_METHODS) if rng.random() > 0.15 else None,
    }


def _agreement(rng: random.Random, currency: str) -> dict:
    a, b = rng.sample(VENDORS, 1)[0], rng.choice(CUSTOMERS)
    return {
        "parties": [a, b],
        "effective_date": _date(rng).isoformat(),
        "term": rng.choice(TERMS),
        "auto_renew": rng.choice([True, False]),
        "payment_terms": rng.choice(PAYMENT_TERMS),
        "termination_notice": rng.choice(NOTICES) if rng.random() > 0.1 else None,
        "governing_law": rng.choice(GOVERNING_LAWS),
        "total_fees": money_str(Decimal(rng.randint(500_000, 90_000_000)) / 100) if rng.random() > 0.15 else None,
    }


def with_extras(truth: dict, adjustments: list[tuple[str, str, str]], details: list[tuple[str, str]]) -> dict:
    """The truth of a bill that also prints adjustments (field, label, amount) and details that no field holds."""
    out = dict(truth)
    out["other_details"] = [{"label": label, "value": value} for label, value in details]
    if "subtotal" not in truth:
        return out
    for name in ("discount", "fees"):
        amounts = [Decimal(a) for field, _, a in adjustments if field == name]
        out[name] = money_str(sum(amounts, Decimal(0))) if amounts else None
    out["total"] = money_str(
        Decimal(out["subtotal"]) + Decimal(out["tax"]) + Decimal(out["fees"] or 0) - Decimal(out["discount"] or 0)
    )
    return out


def random_truth(doc_type: str, rng: random.Random, currency: str | None = None) -> dict:
    """Valid ground truth for `doc_type`. `currency` is chosen by the caller's template when given."""
    cur = currency or rng.choice(CURRENCIES)
    return {"invoice": _invoice, "receipt": _receipt, "agreement": _agreement}[doc_type](rng, cur)
