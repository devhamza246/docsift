"""Per-field confidence scoring and review routing. Pure, deterministic, never raises on odd input.

score(): model self-score -> clamp to [0, 1] -> vision multiplier (vision only) -> minimum of all caps.
Caps (0.5): ungrounded / no_evidence (text mode only), value_not_in_evidence (both modes),
malformed_row; any Issue naming the field 0.6, date_ambiguous 0.5.
route(): below threshold (strictly less) goes to review; required-field problems or blocking issues
make the document needs_review.
"""

import copy
import math
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from rapidfuzz import fuzz

from app.pipeline.validators import _DMY_TEXT, _MDY_TEXT, _MONTHS, DATE_PATTERNS, Issue, parse_amount, parse_date
from app.schemas.registry import LINE_KINDS, ExtractedField

GROUNDING_MIN_RATIO = 85  # rapidfuzz scores are 0-100; the brief's 0.85
VALUE_MIN_RATIO = 90  # str value vs its own quote
MIN_EVIDENCE_CHARS = 3
SHORT_STR_CHARS = 4  # str values shorter than this need an exact substring of the quote
AMOUNT_TOLERANCE = Decimal("0.005")
# Tunable: calibrate against the eval's auto-accepted precision. At 0.85 a scan needs a model
# self-score >= 0.95 (0.95 * 0.85 = 0.8075) to clear the default 0.8 threshold.
VISION_MULTIPLIER = 0.85
UNGROUNDED_CAP = 0.5
ISSUE_CAP = 0.6
ISSUE_CAPS = {"date_ambiguous": 0.5}
BLOCKING_CODES = frozenset({"total_mismatch", "missing_required", "line_items_mismatch"})
# Any of these on a REQUIRED field blocks the document regardless of the threshold.
REQUIRED_BLOCKING_FLAGS = BLOCKING_CODES | {"bad_amount", "bad_date", "bad_currency", "date_order", "date_ambiguous"}

CURRENCY_SYMBOLS: dict[str, frozenset[str]] = {
    "€": frozenset({"EUR"}),
    "£": frozenset({"GBP"}),
    "₹": frozenset({"INR"}),
    "¥": frozenset({"JPY", "CNY"}),
    "$": frozenset(
        {"USD", "CAD", "AUD", "NZD", "SGD", "HKD", "TWD", "MXN", "ARS", "CLP", "COP", "UYU", "BSD", "BBD", "BMD",
         "BND", "BZD", "FJD", "GYD", "JMD", "KYD", "LRD", "NAD", "SBD", "SRD", "TTD", "XCD", "BRL"}
    ),
}

_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_DIGIT_TOKEN = re.compile(r"(?<!\d)\d+(?!\d)")
# numbers with optional sign/parentheses; a "-" glued to a word ("INV-100") is not a sign
_AMOUNT_TOKEN = re.compile(
    r"\(?(?:(?<![\w])-)?(?:\d{1,3}(?:[   ]\d{3})+(?:[.,]\d+)?|\d[\d.,']*\d|\d)\)?"
)
_STRIP = ",:;.!?()[]{}\"'"
_SEP = ".,'\u00a0\u202f"  # thousands/decimal separators; a regular space is handled separately
_SPACES = " \u00a0\u202f"
_LEAD_GROUP = re.compile(r"(?:^|[^\d.,'])\d{1,3}$")  # a 1-3 digit group that could lead "1 234"
_TAIL_GROUP = re.compile(r"^\d{3}(?:[.,]\d|[^\d]|$)")  # a 3-digit group that could continue one


@dataclass
class ScoredField:
    value: Any
    confidence: float
    evidence: str | None
    flags: list[str] = field(default_factory=list)


@dataclass
class Routing:
    status: Literal["saved", "needs_review"]
    review_fields: list[str] = field(default_factory=list)


def _get(obj: Any, name: str) -> Any:
    if isinstance(obj, dict):
        return obj.get(name)
    return getattr(obj, name, None)


def _field_like(obj: Any) -> bool:
    return ("value" in obj) if isinstance(obj, dict) else hasattr(obj, "value")


def _clamp(c: Any) -> float:
    if isinstance(c, bool):
        return 0.0
    try:
        c = float(c)
    except (TypeError, ValueError):
        return 0.0
    if math.isnan(c):
        return 0.0
    return min(1.0, max(0.0, c))


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.casefold()).strip()


def _absent(v: Any) -> bool:
    return v is None or (isinstance(v, str) and not v.strip()) or (isinstance(v, list) and not v)


def _evidence(e: Any) -> str | None:
    return e if isinstance(e, str) else None


def _infer_kind(value: Any) -> str:
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, (float, Decimal)):
        return "amount"
    if isinstance(value, date):
        return "date"
    if isinstance(value, str):
        return "date" if _ISO_DATE.fullmatch(value.strip()) else "str"
    if isinstance(value, list):
        return "line_items" if any(isinstance(r, dict) for r in value) else "list_str"
    return "other"


# --- number boundaries --------------------------------------------------------


def _whole_number_at(text: str, start: int, end: int) -> bool:
    """True when text[start:end] is not a fragment of a larger number.

    "234.50" inside "1,234.50", "1'234.50", "1 234,50" or "1,234" inside "1,234.50" are fragments.
    A regular space only separates thousands when both sides look like digit groups ("1 234,50");
    otherwise it is a column gap ("Widget 2 10.00").
    """
    before, after = text[:start], text[end:]
    tok = text[start:end]
    if len(before) >= 2 and before[-1] in _SEP and before[-2].isdigit():
        return False
    if len(after) >= 2 and after[0] in _SEP and after[1].isdigit():
        return False
    if before[-1:] and before[-1] in _SPACES and _LEAD_GROUP.search(before[:-1]) and _TAIL_GROUP.match(tok):
        return False
    if after[:1] and after[0] in _SPACES and re.fullmatch(r"\d{1,3}", tok) and _TAIL_GROUP.match(after[1:]):
        return False
    return True


def _number_in(tok: str, text: str) -> bool:
    """tok occurs in text with digit boundaries that are aware of thousands/decimal separators."""
    for m in re.finditer(r"(?<!\d)" + re.escape(tok) + r"(?!\d)", text):
        if _whole_number_at(text, m.start(), m.end()):
            return True
    return False


def _whole_digit_runs(text: str) -> list[str]:
    return [m[0] for m in _DIGIT_TOKEN.finditer(text) if _whole_number_at(text, m.start(), m.end())]


# --- grounding (evidence vs source) -----------------------------------------


def _digit_tokens_in_source(ev: str, source_norm: str) -> bool:
    tokens: list[str] = []
    for raw in ev.split(" "):
        tok = raw.strip(_STRIP)
        # re-join space-grouped thousands inside the quote itself ("1 234,50")
        if tokens and _LEAD_GROUP.search(tokens[-1]) and _TAIL_GROUP.match(tok) and raw == tok:
            tokens[-1] += " " + tok
        else:
            tokens.append(tok)
    return all(_number_in(t, source_norm) for t in tokens if any(ch.isdigit() for ch in t))


def _grounding_flag(evidence: str | None, source_norm: str) -> str | None:
    """None when grounded, else the flag to raise. Text mode only."""
    ev = _norm(evidence) if evidence else ""
    if len(ev) < MIN_EVIDENCE_CHARS:
        return "no_evidence"
    if not source_norm:
        return "ungrounded"
    # partial_ratio aligns the shorter string inside the longer one; a quote longer than the
    # source would be "found" by aligning the source inside the quote, so compare whole strings.
    ratio = fuzz.partial_ratio(ev, source_norm) if len(ev) <= len(source_norm) else fuzz.ratio(ev, source_norm)
    if ratio < GROUNDING_MIN_RATIO:
        return "ungrounded"
    # words may be fuzzy (OCR, hyphenation) but numbers must be quoted exactly
    return None if _digit_tokens_in_source(ev, source_norm) else "ungrounded"


# --- value vs its own quote --------------------------------------------------


def _amount_ok(value: Any, evidence: str) -> bool:
    if isinstance(value, bool):
        return False
    try:
        want = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return False
    if not want.is_finite():
        return False
    for tok in _AMOUNT_TOKEN.findall(evidence):
        try:
            if abs(parse_amount(tok) - want) <= AMOUNT_TOLERANCE:
                return True
        except (ValueError, TypeError, InvalidOperation):
            continue
    return False


def _int_ok(value: Any, evidence: str) -> bool:
    if isinstance(value, bool):
        return False
    try:
        want = int(value)
        if isinstance(value, float) and value != want:
            return False
    except (TypeError, ValueError, OverflowError):
        return False
    if any(int(t) == want for t in _whole_digit_runs(_norm(evidence))):
        return True
    return _amount_ok(want, evidence)  # "1,000" for 1000


def _date_ok(value: Any, evidence: str) -> bool:
    if isinstance(value, date):
        want = value
    else:
        try:
            want = date.fromisoformat(str(value).strip())
        except ValueError:
            return False
    for rx in DATE_PATTERNS:
        for m in rx.finditer(evidence):
            tok = m[0]
            for day_first in (None, True, False):
                try:
                    if parse_date(tok, day_first=day_first)[0] == want:
                        return True
                except (ValueError, TypeError, OverflowError):
                    continue
    return False


def _ambiguous_without_month_name(value: Any, evidence: str) -> bool:
    """Vision only: the stored day and month are both <= 12 and differ, and the quote has no month name.

    The printed form cannot be checked in vision mode, and a model may quote its own ISO
    normalisation of "03/04/2026", so an ISO quote is no proof. Fail closed unless a month is spelled out.
    """
    try:
        d = value if isinstance(value, date) else date.fromisoformat(str(value).strip())
    except ValueError:
        return False
    if d.day > 12 or d.day == d.month:
        return False
    return not any(any(_month_named(rx, evidence)) for rx in (_DMY_TEXT, _MDY_TEXT))


def _month_named(rx: re.Pattern, evidence: str):
    group = 2 if rx is _DMY_TEXT else 1
    for m in rx.finditer(evidence):
        yield m[group].casefold() in _MONTHS  # "3 abc 2026" matches the pattern but names no month


def _str_ok(value: Any, evidence: str) -> bool:
    if not isinstance(value, str):
        value = str(value)
    v, ev = _norm(value), _norm(evidence)
    if not v:
        return True
    if len(v) < SHORT_STR_CHARS:
        return v in ev
    # numbers inside a string value (invoice numbers, IDs) must appear exactly in the quote
    for tok in _DIGIT_TOKEN.findall(v):
        if not _number_in(tok, ev):
            return False
    ratio = fuzz.partial_ratio(v, ev) if len(v) <= len(ev) else fuzz.ratio(v, ev)
    return ratio >= VALUE_MIN_RATIO


def _currency_ok(value: Any, evidence: str) -> bool:
    if not isinstance(value, str):
        return False
    code = value.strip().upper()
    if re.fullmatch(r"[A-Z]{3}", code) and re.search(r"(?<![a-z])" + code.casefold() + r"(?![a-z])", evidence.casefold()):
        return True
    return any(sym in evidence and code in codes for sym, codes in CURRENCY_SYMBOLS.items())


SUM_SEPARATOR = "|"  # between the quoted lines of an amount_sum (asked for in schemas/types.py)
_NOT_AMOUNT_BEFORE = re.compile(r"\w$")
_PERCENT_AFTER = re.compile(r"^\s*%")


def _printed_amounts(text: str) -> list[Decimal]:
    """Amounts of one quoted line without their sign; not percentages ("10%") or parts of a code ("SAVE20")."""
    out = []
    for m in _AMOUNT_TOKEN.finditer(text):
        if _NOT_AMOUNT_BEFORE.search(text[:m.start()]) or _PERCENT_AFTER.match(text[m.end():]):
            continue
        try:
            out.append(abs(parse_amount(m[0])))
        except (ValueError, TypeError, InvalidOperation):
            continue
    return out


def _sum_ok(value: Any, evidence: str) -> bool:
    """The value is the amounts of the quoted lines added up, or one amount of a single line (signs ignored)."""
    if isinstance(value, bool):
        return False
    try:
        want = abs(Decimal(str(value)))
    except (InvalidOperation, ValueError, TypeError):
        return False
    if not want.is_finite():
        return False
    parts = [found for part in evidence.split(SUM_SEPARATOR) if (found := _printed_amounts(part))]
    amounts = [a for part in parts for a in part]
    sums = [sum((part[-1] for part in parts), Decimal(0)), sum(amounts, Decimal(0))]
    return bool(amounts) and any(abs(a - want) <= AMOUNT_TOLERANCE for a in (sums if len(parts) > 1 else [*amounts, *sums]))


def _value_in_evidence(kind: str, value: Any, evidence: str) -> bool:
    if kind == "amount_sum":
        return _sum_ok(value, evidence)
    if kind == "amount":
        return _amount_ok(value, evidence)
    if kind == "int":
        return _int_ok(value, evidence)
    if kind == "date":
        return _date_ok(value, evidence)
    if kind == "str":
        return _str_ok(value, evidence)
    if kind == "currency":
        return _currency_ok(value, evidence)
    if kind == "list_str" and isinstance(value, list):
        return all(_str_ok(i, evidence) for i in value if isinstance(i, str) and i.strip())
    return True  # bool and unknown kinds: nothing to compare


# --- scoring -----------------------------------------------------------------


def _cell_score(
    cell: Any, kind: str | None, source_norm: str | None, is_vision: bool
) -> tuple[float | None, set[str]]:
    """Score one value; None confidence means the cell is absent and does not contribute."""
    value = _get(cell, "value")
    if _absent(value):
        return None, set()
    c = _clamp(_get(cell, "confidence"))
    evidence = _evidence(_get(cell, "evidence"))
    kind = kind or _infer_kind(value)
    if is_vision:
        c *= VISION_MULTIPLIER
        # no source to ground against, but a present value still needs a quote that supports it
        if len(_norm(evidence or "")) < MIN_EVIDENCE_CHARS:
            return min(c, UNGROUNDED_CAP), {"no_evidence"}
        if not _value_in_evidence(kind, value, evidence):
            return min(c, UNGROUNDED_CAP), {"value_not_in_evidence"}
        if kind == "date" and _ambiguous_without_month_name(value, evidence):
            return min(c, ISSUE_CAPS["date_ambiguous"]), {"date_ambiguous"}
        return c, set()
    if source_norm is None:
        # text mode without text: nothing to check against, treat as ungrounded
        return min(c, UNGROUNDED_CAP), {"ungrounded"}
    # the lines of a sum need not be next to each other in the document, so each is looked up on its own
    quotes = [evidence]
    if kind == "amount_sum" and evidence:
        quotes = [q for q in evidence.split(SUM_SEPARATOR) if q.strip()] or [evidence]
    flag = next(filter(None, (_grounding_flag(q, source_norm) for q in quotes)), None)
    if flag:
        return min(c, UNGROUNDED_CAP), {flag}
    if not _value_in_evidence(kind, value, evidence or ""):
        return min(c, UNGROUNDED_CAP), {"value_not_in_evidence"}
    return c, set()


def _line_items_score(fld: Any, rows: Any, source_norm: str | None, is_vision: bool) -> tuple[float, set[str]]:
    own = _clamp(_get(fld, "confidence"))
    scores = [own * VISION_MULTIPLIER if is_vision else own]
    if not isinstance(rows, list):
        return min(scores[0], UNGROUNDED_CAP), {"malformed_row"}
    flags: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            scores.append(UNGROUNDED_CAP)
            flags.add("malformed_row")
            continue
        for col, cell in row.items():
            if cell is None:
                continue
            if not _field_like(cell):
                scores.append(UNGROUNDED_CAP)
                flags.add("malformed_row")
                continue
            c, fl = _cell_score(cell, LINE_KINDS.get(col), source_norm, is_vision)
            if c is not None:
                scores.append(c)
                flags |= fl
    return min(scores), flags


def score(
    fields: dict[str, ExtractedField],
    issues: list[Issue],
    source_text: str | None,
    is_vision: bool,
    kinds: dict[str, str] | None = None,
) -> dict[str, ScoredField]:
    source_norm = _norm(source_text) if isinstance(source_text, str) else None
    kinds = kinds if isinstance(kinds, dict) else {}

    caps: dict[str, list[tuple[float, str]]] = {}
    for issue in issues or []:
        code = str(_get(issue, "code") or "issue")
        names = _get(issue, "fields") or []
        if isinstance(names, str):
            names = [names]
        for name in names:
            caps.setdefault(name, []).append((ISSUE_CAPS.get(code, ISSUE_CAP), code))

    out: dict[str, ScoredField] = {}
    for name, fld in (fields or {}).items():
        value = _get(fld, "value")
        kind = kinds.get(name)
        flags: set[str] = set()
        if _absent(value):
            conf = _clamp(_get(fld, "confidence"))
        elif kind == "line_items" or (kind is None and _infer_kind(value) == "line_items"):
            conf, flags = _line_items_score(fld, value, source_norm, is_vision)
        else:
            conf, flags = _cell_score(fld, kind, source_norm, is_vision)
        for cap, code in caps.get(name, []):
            conf = min(conf, cap)
            flags.add(code)
        out[name] = ScoredField(
            value=copy.deepcopy(value),
            confidence=conf,
            evidence=_evidence(_get(fld, "evidence")),
            flags=sorted(flags),
        )
    return out


def route(
    scored: dict[str, ScoredField],
    required: frozenset[str],
    threshold: float,
    issues: list[Issue] | None = None,
) -> Routing:
    required = frozenset(required or ())
    try:
        threshold = float(threshold)
    except (TypeError, ValueError):
        threshold = math.nan
    if math.isnan(threshold):
        threshold = math.inf  # fail closed: an unusable threshold sends every present field to review
    review: list[str] = []
    blocking = any(_get(i, "code") in BLOCKING_CODES for i in issues or [])
    for name, sfld in (scored or {}).items():
        flags = _get(sfld, "flags") or []
        if BLOCKING_CODES.intersection(flags):
            blocking = True
        if name in required and REQUIRED_BLOCKING_FLAGS.intersection(flags):
            blocking = True
        if _absent(_get(sfld, "value")):
            if name in required:
                review.append(name)
        elif _clamp(_get(sfld, "confidence")) < threshold:
            review.append(name)
    review += sorted(required - set(scored or {}))
    for issue in issues or []:
        if _get(issue, "code") in BLOCKING_CODES:
            for name in _get(issue, "fields") or []:
                if name not in review:  # a blocking document must never have zero review items
                    review.append(name)
    needs = blocking or any(n in required for n in review)
    return Routing(status="needs_review" if needs else "saved", review_fields=review)
