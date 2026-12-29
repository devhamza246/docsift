"""Cross-field validators and amount/date parsing. Pure, never raises on bad model output."""

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation

from app.schemas.registry import FIELD_KINDS, REQUIRED, ExtractedField

TOLERANCE = Decimal("0.01")
ROUNDING = Decimal("0.50")  # what a till can drop or add when it rounds a bill to whole units

ISO_4217 = frozenset(
    """AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB BRL BSD BTN BWP BYN BZD
CAD CDF CHF CLP CNY COP CRC CUP CVE CZK DJF DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP GMD GNF
GTQ GYD HKD HNL HRK HTG HUF IDR ILS INR IQD IRR ISK JMD JOD JPY KES KGS KHR KMF KPW KRW KWD KYD KZT LAK
LBP LKR LRD LSL LYD MAD MDL MGA MKD MMK MNT MOP MRU MUR MVR MWK MXN MYR MZN NAD NGN NIO NOK NPR NZD OMR
PAB PEN PGK PHP PKR PLN PYG QAR RON RSD RUB RWF SAR SBD SCR SDG SEK SGD SHP SLE SOS SRD SSP STN SVC SYP
SZL THB TJS TMT TND TOP TRY TTD TWD TZS UAH UGX USD UYU UZS VES VND VUV WST XAF XCD XOF XPF YER ZAR ZMW
ZWL""".split()
)


@dataclass
class Issue:
    code: str
    fields: list[str]
    message: str


def _finite(v: Decimal, x) -> Decimal:
    if not v.is_finite():
        raise ValueError(f"not an amount: {x!r}")
    return v


def parse_amount(x: "str | int | float | Decimal") -> Decimal:
    if isinstance(x, bool):
        raise ValueError(f"not an amount: {x!r}")
    if isinstance(x, Decimal):
        return _finite(x, x)
    if isinstance(x, int):
        return Decimal(x)
    if isinstance(x, float):
        try:
            return _finite(Decimal(str(x)), x)
        except InvalidOperation as e:
            raise ValueError(f"not an amount: {x!r}") from e
    if not isinstance(x, str):
        raise ValueError(f"not an amount: {x!r}")
    s = re.sub(r"[^\d.,\s\u00a0\u202f'()\-]", "", x).strip()
    neg = (s.startswith("(") and s.endswith(")")) or s.startswith("-") or s.endswith("-")
    s = s.strip("()-").strip()
    if "-" in s or "(" in s or ")" in s:
        raise ValueError(f"not an amount: {x!r}")
    s = re.sub(r"[\s\u00a0\u202f']", "", s)
    if not re.search(r"\d", s):
        raise ValueError(f"not an amount: {x!r}")
    dot, comma = s.rfind("."), s.rfind(",")
    if dot >= 0 and comma >= 0:
        dec, thou = (".", ",") if dot > comma else (",", ".")
        s = s.replace(thou, "").replace(dec, ".")
    elif dot >= 0 or comma >= 0:
        sep = "." if dot >= 0 else ","
        parts = s.split(sep)
        # A lone "1.234" / "1,234" is read as thousands (1234), not a 3-decimal number.
        if len(parts) > 2 or len(parts[-1]) == 3 and len(parts[0]) <= 3 and parts[0] != "0" and parts[0] != "":
            s = "".join(parts)
        else:
            s = ".".join(parts)
    try:
        v = Decimal(s)
    except InvalidOperation as e:
        raise ValueError(f"not an amount: {x!r}") from e
    return -v if neg else v


_NUM = re.compile(r"(?<!\d)(\d{1,2})[./-](\d{1,2})[./-](\d{2,4})(?!\d)")
_YMD = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})")
_YMD_ANY = re.compile(r"(?<!\d)(\d{4})([-/.])(\d{1,2})\2(\d{1,2})(?!\d)")
_ORD = r"(?:st|nd|rd|th)?"
# "3 March 2026", "3rd March 2026", "3-Mar-2026", "03-Mar-2026"
_DMY_TEXT = re.compile(r"(?<!\d)(\d{1,2})" + _ORD + r"[\s-]+([a-z]{3,9})\.?,?[\s-]+(\d{4})(?!\d)", re.I)
# "March 3, 2026", "Mar. 3, 2026", "Sept 3, 2026", "Sep 3 2026"
_MDY_TEXT = re.compile(r"(?<![a-z])([a-z]{3,9})\.?\s+(\d{1,2})" + _ORD + r",?\s+(\d{4})(?!\d)", re.I)
DATE_PATTERNS = (_YMD_ANY, _NUM, _DMY_TEXT, _MDY_TEXT)

_MONTHS = {
    name: i
    for i, names in enumerate(
        [
            ("january", "jan"), ("february", "feb"), ("march", "mar"), ("april", "apr"), ("may",),
            ("june", "jun"), ("july", "jul"), ("august", "aug"), ("september", "sep", "sept"),
            ("october", "oct"), ("november", "nov"), ("december", "dec"),
        ],
        start=1,
    )
    for name in names
}


def _mk(y: int, m: int, d: int) -> date:
    if y < 100:
        y += 2000
    return date(y, m, d)  # ValueError if invalid


def parse_date(text: str, *, day_first: bool | None = None) -> tuple[date, bool]:
    """Return (date, ambiguous). Numeric d/m/y is ambiguous when both parts <= 12 and differ."""
    s = str(text).strip()
    m = _YMD_ANY.search(s)
    if m:
        return _mk(int(m[1]), int(m[3]), int(m[4])), False
    m = _NUM.search(s)
    if m:
        a, b, y = int(m[1]), int(m[2]), int(m[3])
        if a > 12:
            return _mk(y, b, a), False
        if b > 12:
            return _mk(y, a, b), False
        ambiguous = a != b and day_first is None
        if day_first is False:
            return _mk(y, a, b), False
        return _mk(y, b, a), ambiguous
    for m in _DMY_TEXT.finditer(s):
        month = _MONTHS.get(m[2].casefold())
        if month:
            return _mk(int(m[3]), month, int(m[1])), False
    for m in _MDY_TEXT.finditer(s):
        month = _MONTHS.get(m[1].casefold())
        if month:
            return _mk(int(m[3]), month, int(m[2])), False
    raise ValueError(f"no date found in {text!r}")


def _empty(v) -> bool:
    return v is None or (isinstance(v, str) and not v.strip()) or (isinstance(v, list) and not v)


def _amount(fields, name, issues):
    fld = fields.get(name)
    if fld is None or _empty(fld.value):
        return None
    try:
        return parse_amount(fld.value)
    except (ValueError, TypeError):
        issues.append(Issue("bad_amount", [name], f"Cannot read {name} as an amount: {fld.value!r}"))
        return None


def _iso(value) -> date | None:
    try:
        if not isinstance(value, str) or not _YMD.fullmatch(value.strip()):
            return None
        d, _ = parse_date(value)
    except ValueError:
        return None
    return d if 1990 <= d.year <= 2100 else None


def run_validators(doc_type: str, fields: dict[str, ExtractedField]) -> list[Issue]:
    issues: list[Issue] = []
    for name in sorted(REQUIRED.get(doc_type, ())):
        fld = fields.get(name)
        if fld is None or _empty(fld.value):
            issues.append(Issue("missing_required", [name], f"Required field {name} is missing"))

    kinds = FIELD_KINDS.get(doc_type, {})
    dates: dict[str, date] = {}
    for name, kind in kinds.items():
        fld = fields.get(name)
        if fld is None or _empty(fld.value):
            continue
        if kind == "date":
            d = _iso(fld.value)
            if d is None:
                issues.append(Issue("bad_date", [name], f"{name} is not a plausible date: {fld.value!r}"))
                continue
            dates[name] = d
            if fld.evidence:
                m = _NUM.search(fld.evidence)
                if m:
                    try:
                        if parse_date(m[0])[1]:
                            issues.append(
                                Issue("date_ambiguous", [name], f"{name} {m[0]!r} could be day/month or month/day")
                            )
                    except ValueError:
                        pass
        elif kind == "currency":
            if not isinstance(fld.value, str) or fld.value.strip().upper() not in ISO_4217:
                issues.append(Issue("bad_currency", [name], f"{fld.value!r} is not an ISO 4217 currency code"))

    if doc_type == "invoice" and "issue_date" in dates and "due_date" in dates:
        if dates["due_date"] < dates["issue_date"]:
            issues.append(Issue("date_order", ["issue_date", "due_date"], "Due date is before issue date"))

    amounts = {n: _amount(fields, n, issues) for n, k in kinds.items() if k in ("amount", "amount_sum")}
    sub, tax, total = (amounts.get(n) for n in ("subtotal", "tax", "total"))
    discount, fees = (amounts.get(n) or Decimal(0) for n in ("discount", "fees"))
    li = fields.get("line_items")
    line_issues: list[Issue] = []
    lines = _line_sum(li, line_issues) if sub is not None else None
    lines_agree = lines is not None and _lines_agree(doc_type, lines, sub, tax, total, discount, fees)

    adjusted = [n for n in ("discount", "fees") if amounts.get(n)]
    if sub is not None and total is not None and (tax is not None or adjusted):
        net = sub + (tax or 0)
        # The printed subtotal may already include the discount or the fees, so each may also be left out,
        # unless the lines add up to the subtotal: then it includes neither.
        plain = lines is not None and _lines_agree(doc_type, lines, sub, tax, total, Decimal(0), Decimal(0))
        discounts, extras = ([discount], [fees]) if plain else ([discount, Decimal(0)], [fees, Decimal(0)])
        if not any(abs(net - d + f - total) <= TOLERANCE for d in discounts for f in extras):
            names = ["subtotal", *(["tax"] if tax is not None else []), *adjusted, "total"]
            printed = " + ".join(f"{n} {amounts[n]}" for n in names if n not in ("discount", "total"))
            less = f" - discount {discount}" if discount else ""
            issues.append(Issue("total_mismatch", names, f"{printed}{less} != total {total}"))

    issues.extend(line_issues)
    if lines is not None and not lines_agree:
        issues.append(
            Issue("line_items_mismatch", ["line_items", "subtotal"], f"line items sum {lines} != subtotal {sub}")
        )
    math_issue = _line_item_math(li)
    if math_issue:
        issues.append(math_issue)
    return issues


def _line_sum(li, issues: list[Issue]) -> Decimal | None:
    """Sum of the line amounts; None when there are no lines or one has no readable amount."""
    if li is None or not isinstance(li.value, list) or not li.value:
        return None
    vals = []
    for row in li.value:
        cell = row.get("amount") if isinstance(row, dict) else None
        raw = getattr(cell, "value", cell)
        if _empty(raw):
            return None
        try:
            vals.append(parse_amount(raw))
        except (ValueError, TypeError):
            issues.append(Issue("bad_amount", ["line_items"], f"Cannot read line amount {raw!r}"))
            return None
    return sum(vals, Decimal(0))


def _lines_agree(
    doc_type: str, lines: Decimal, sub: Decimal, tax: Decimal | None, total: Decimal | None, discount: Decimal,
    fees: Decimal,
) -> bool:
    """Line prices may be before tax (sum = subtotal) or include it, and the subtotal may already have the discount or fees.

    A till often rounds the whole bill, so a receipt whose totals are all whole numbers may differ a little.
    """
    targets = [sub + t + d - f for t in (tax or Decimal(0), Decimal(0)) for d in (discount, Decimal(0))
               for f in (fees, Decimal(0))]
    whole = all(v == v.to_integral_value() for v in (sub, tax, total, discount, fees) if v is not None)
    tolerance = ROUNDING if doc_type == "receipt" and whole else TOLERANCE
    return any(abs(lines - target) <= tolerance for target in targets)


def _line_item_math(li) -> Issue | None:
    """quantity x unit_price should equal amount (within rounding) on rows where all three parse."""
    if li is None or not isinstance(li.value, list):
        return None
    bad = []
    for n, row in enumerate(li.value, start=1):
        if not isinstance(row, dict):
            continue
        try:
            q, u, a = (parse_amount(getattr(row.get(k), "value", row.get(k))) for k in ("quantity", "unit_price", "amount"))
        except (ValueError, TypeError):
            continue
        if abs(q * u - a) > max(Decimal("0.02"), Decimal("0.005") * abs(a)):
            bad.append(n)
    if not bad:
        return None
    return Issue("line_item_math", ["line_items"], f"quantity x unit price != amount on line item(s) {', '.join(map(str, bad))}")
