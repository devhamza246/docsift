import types
import typing
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.schemas.types import AgreementData, DocType, InvoiceData, LineItem, ReceiptData

Kind = Literal["str", "amount", "date", "bool", "currency", "int", "list_str", "line_items", "amount_sum"]

SCHEMAS: dict[DocType, type[BaseModel]] = {
    "invoice": InvoiceData,
    "receipt": ReceiptData,
    "agreement": AgreementData,
}

REQUIRED: dict[DocType, frozenset[str]] = {
    "invoice": frozenset({"vendor", "invoice_number", "issue_date", "currency", "total"}),
    "receipt": frozenset({"merchant", "date", "currency", "total"}),
    "agreement": frozenset({"parties", "effective_date", "governing_law"}),
}


class ExtractedField(BaseModel):
    value: Any | None = None
    confidence: float = Field(ge=0, le=1)
    evidence: str | None = None


def _base(annotation: Any) -> Any:
    """Strip `X | None` down to X."""
    if typing.get_origin(annotation) in (typing.Union, types.UnionType):
        args = [a for a in typing.get_args(annotation) if a is not type(None)]
        return args[0]
    return annotation


def _kind(name: str, annotation: Any) -> Kind:
    base = _base(annotation)
    if name == "currency":
        return "currency"
    if typing.get_origin(base) is list:
        return "line_items" if typing.get_args(base)[0] is LineItem else "list_str"
    if name in ("discount", "fees"):
        return "amount_sum"  # may add up several printed amounts
    if base is Decimal:
        return "amount"
    if base is date:
        return "date"
    if base is bool:
        return "bool"
    if base is int:
        return "int"
    if base is str:
        return "str"
    raise TypeError(f"unsupported annotation for {name}: {annotation}")


FIELD_KINDS: dict[DocType, dict[str, Kind]] = {
    t: {n: _kind(n, f.annotation) for n, f in model.model_fields.items()} for t, model in SCHEMAS.items()
}

_LINE_KINDS: dict[str, Kind] = {n: _kind(n, f.annotation) for n, f in LineItem.model_fields.items()}
LINE_KINDS = _LINE_KINDS  # public alias: kind of each line-item column

_VALUE_SCHEMA: dict[Kind, dict[str, Any]] = {
    "str": {"type": ["string", "null"]},
    "amount": {"type": ["number", "null"], "description": "Plain decimal number, no currency symbol."},
    "amount_sum": {"type": ["number", "null"]},
    "date": {
        "type": ["string", "null"],
        "description": "ISO date YYYY-MM-DD, normalised by you. Quote the date exactly as printed in evidence.",
    },
    "bool": {"type": ["boolean", "null"]},
    "currency": {"type": ["string", "null"], "description": "ISO 4217 code, e.g. USD."},
    "int": {"type": ["integer", "null"]},
    "list_str": {"type": ["array", "null"], "items": {"type": "string"}},
}


def _wrapped(kind: Kind, description: str | None = None) -> dict[str, Any]:
    value = dict(_VALUE_SCHEMA[kind])
    if description:
        value["description"] = description  # field-specific definition replaces the generic kind hint
    return {
        "type": "object",
        "properties": {
            "value": value,
            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
            "evidence": {"type": ["string", "null"], "description": "Exact text from the document supporting the value."},
        },
        "required": ["value", "confidence", "evidence"],
    }


def _row_schema() -> dict[str, Any]:
    props = {n: _wrapped(k) for n, k in _LINE_KINDS.items()}
    return {"type": "object", "properties": props, "required": list(props)}


# Everything a document prints that no field above holds. The value is itself the quote, so entries stay short.
OTHER_DETAILS = "other_details"
DETAILS_LEFT_OUT = "details_left_out"  # the model says that the list is not everything
_DETAILS_SCHEMA: dict[str, Any] = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {
            "label": {"type": "string"},
            "value": {"type": "string"},
            "page": {"type": "integer"},
        },
        "required": ["label", "value", "page"],
    },
}


def tool_schema(doc_type: DocType) -> dict[str, Any]:
    props: dict[str, Any] = {}
    for name, kind in FIELD_KINDS[doc_type].items():
        props[name] = {"type": "array", "items": _row_schema()} if kind == "line_items" else _wrapped(kind, SCHEMAS[doc_type].model_fields[name].description)
    # Last: if the reply hits its length limit, only the details are cut (run.py keeps the rest).
    props[OTHER_DETAILS] = _DETAILS_SCHEMA
    props[DETAILS_LEFT_OUT] = {
        "type": "boolean",
        "description": "true if information that no field above holds was left out of other_details or shortened there; else false.",
    }
    return {"type": "object", "properties": props, "required": list(props)}


def positive(value: Any) -> Any:
    """A discount is printed as "-25.00" or "25.00"; the field says how much was taken off."""
    if isinstance(value, str):
        return value.strip().removeprefix("-").lstrip()
    return -value if isinstance(value, (int, float)) and value < 0 else value


def parse_fields(doc_type: DocType, raw: dict) -> dict[str, ExtractedField]:
    """Validate raw model output. Absent fields become null with confidence 0.

    For line_items, value is a list of rows (dict of column -> ExtractedField) and
    confidence is the minimum over the cells that have a value.
    """
    out: dict[str, ExtractedField] = {}
    for name, kind in FIELD_KINDS[doc_type].items():
        item = raw.get(name)
        if item is None:
            out[name] = ExtractedField(value=None, confidence=0, evidence=None)
        elif kind == "line_items":
            rows = [{c: ExtractedField.model_validate(v) for c, v in row.items()} for row in item]
            conf = min((f.confidence for r in rows for f in r.values() if f.value is not None), default=0)
            out[name] = ExtractedField(value=rows or None, confidence=conf, evidence=None)
        else:
            out[name] = ExtractedField.model_validate(item)
            if name == "discount":
                out[name].value = positive(out[name].value)
    return out
