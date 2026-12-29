"""Coercion of reviewer-supplied values into the stored extraction shape."""

import re
from typing import Any

from app.pipeline.validators import ISO_4217, parse_amount, parse_date
from app.schemas.registry import LINE_KINDS, REQUIRED, positive


MAX_STR = 500
MAX_AMOUNT_STR = 32
MAX_ROWS = 200
# NUL and lone surrogates cannot be stored; other control characters are never part of a value.
_UNSUPPORTED = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]")
_NUMBER = re.compile(r"\d[\d.,'\s]*")


class Invalid(ValueError):
    pass


def _blank(v: Any) -> bool:
    return v is None or (isinstance(v, str) and not v.strip()) or (isinstance(v, list) and not v)


def _text(v: str) -> str:
    if _UNSUPPORTED.search(v):
        raise Invalid("Value contains unsupported characters.")
    return v.strip()


def coerce_scalar(kind: str, v: Any) -> Any:
    if kind == "amount_sum":
        kind = "amount"
    if isinstance(v, str) and len(v) > (MAX_AMOUNT_STR if kind == "amount" else MAX_STR):
        raise Invalid("Value is too long.")
    if kind == "amount":
        if isinstance(v, str) and not v.strip():
            raise Invalid("Enter an amount.")
        if isinstance(v, str) and len(_NUMBER.findall(v)) != 1:  # "10 or 20", "1e5": a person has to decide
            raise Invalid("Not a valid amount.")
        try:
            d = parse_amount(v)
        except (ValueError, ArithmeticError):
            raise Invalid("Not a valid amount.") from None
        return str(d)
    if kind == "date":
        if not isinstance(v, str):
            raise Invalid("Enter a date.")
        try:
            d, ambiguous = parse_date(v)
        except (ValueError, OverflowError):
            raise Invalid("Not a valid date.") from None
        if ambiguous:
            raise Invalid("Ambiguous date; use YYYY-MM-DD.")
        if not 1990 <= d.year <= 2100:
            raise Invalid("Not a valid date.")
        return d.isoformat()
    if kind == "bool":
        if isinstance(v, bool):
            return v
        if isinstance(v, str) and v.strip().lower() in ("true", "false"):
            return v.strip().lower() == "true"
        raise Invalid("Must be true or false.")
    if kind == "currency":
        s = v.strip() if isinstance(v, str) else ""
        if len(s) != 3 or not (s.isascii() and s.isalpha()):
            raise Invalid("Currency must be a 3-letter code.")
        if s.upper() not in ISO_4217:
            raise Invalid("Not a known currency code.")
        return s.upper()
    if kind == "int":
        if isinstance(v, bool) or not isinstance(v, (int, str)):
            raise Invalid("Must be a whole number.")
        try:
            return int(str(v).strip())
        except ValueError:
            raise Invalid("Must be a whole number.") from None
    if kind == "list_str":
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            raise Invalid("Must be a list of strings.")
        if len(v) > MAX_ROWS or any(len(x) > MAX_STR for x in v):
            raise Invalid("Value is too long.")
        items = [t for t in map(_text, v) if t]
        return items
    if kind == "str":
        if not isinstance(v, str):
            raise Invalid("Must be text.")
        return _text(v)
    raise Invalid("Unsupported field.")


def _cell(value: Any) -> dict:
    return {"value": value, "confidence": 1.0, "evidence": None, "flags": ["reviewed"], "review": False}


def _line_items(v: Any) -> list[dict]:
    if not isinstance(v, list):
        raise Invalid("Line items must be a list of rows.")
    if len(v) > MAX_ROWS:
        raise Invalid(f"At most {MAX_ROWS} line items.")
    required = {"description", "amount"}
    rows = []
    for row in v:
        if not isinstance(row, dict):
            raise Invalid("Each line item must be an object.")
        unknown = set(row) - set(LINE_KINDS)
        if unknown:
            raise Invalid(f"Unknown line item column: {sorted(unknown)[0][:40]}.")
        out = {}
        for col, kind in LINE_KINDS.items():
            raw = row.get(col)
            if _blank(raw):
                if col in required:
                    raise Invalid(f"Line item column '{col}' is required.")
                out[col] = _cell(None)
            else:
                out[col] = _cell(coerce_scalar(kind, raw))
        rows.append(out)
    return rows


def coerce(doc_type: str, field: str, kind: str, v: Any) -> Any:
    """Return the value to store. Raises Invalid with a user-safe message."""
    if kind == "line_items":
        if _blank(v) and field in REQUIRED.get(doc_type, ()):
            raise Invalid("This field is required.")
        return [] if _blank(v) else _line_items(v)
    if _blank(v):
        if field in REQUIRED.get(doc_type, ()):
            raise Invalid("This field is required.")
        return None
    value = coerce_scalar(kind, v)
    return positive(value) if field == "discount" else value
