"""Field-level scoring for the eval harness. Pure functions, no I/O, no LLM grading.

Every number the project reports comes from exact, deterministic comparisons against labelled truth.
"""

import re
import string
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from rapidfuzz import fuzz

from app.schemas.registry import FIELD_KINDS

AMOUNT_TOLERANCE = Decimal("0.005")
LINE_DESC_MIN_RATIO = 85  # rapidfuzz fuzz.ratio, 0-100
UNSCORED_STATUSES = frozenset({"unsupported", "failed"})

_PUNCT = string.punctuation + string.whitespace + " "


def is_null(v: Any) -> bool:
    """None, blank strings and empty lists all mean 'no value'."""
    return v is None or (isinstance(v, str) and not v.strip()) or (isinstance(v, (list, tuple)) and not v)


def norm_text(s: Any) -> str:
    """casefold, collapse whitespace, strip punctuation/whitespace at both edges."""
    return re.sub(r"\s+", " ", str(s).replace(" ", " ").casefold()).strip(_PUNCT)


_ARTICLE = re.compile(r"^(?:the|an|a) (?=\S)")


def norm_str(s: Any) -> str:
    """norm_text plus one leading English article removed, so "the State of X" equals "State of X"."""
    return _ARTICLE.sub("", norm_text(s), count=1)


def _dec(v: Any) -> Decimal | None:
    if isinstance(v, bool):
        return None
    try:
        d = Decimal(str(v).strip())
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() else None


def field_match(kind: str, expected: Any, actual: Any) -> bool:
    if kind == "line_items":
        raise ValueError("line_items are scored with line_item_f1, not field_match")
    if is_null(expected) and is_null(actual):
        return True
    if is_null(expected) or is_null(actual):
        return False
    if kind == "str":
        return norm_str(expected) == norm_str(actual)
    if kind in ("amount", "amount_sum"):
        a, b = _dec(expected), _dec(actual)
        return a is not None and b is not None and abs(a - b) <= AMOUNT_TOLERANCE
    if kind == "date":
        return str(expected).strip() == str(actual).strip() or (
            hasattr(actual, "isoformat") and str(expected).strip() == actual.isoformat()
        )
    if kind == "bool":
        return isinstance(actual, bool) and isinstance(expected, bool) and expected == actual
    if kind == "currency":
        return str(expected).strip().casefold() == str(actual).strip().casefold()
    if kind == "int":
        a, b = _dec(expected), _dec(actual)
        return a is not None and b is not None and a == a.to_integral_value() and a == b
    if kind == "list_str":
        if not isinstance(expected, (list, tuple)) or not isinstance(actual, (list, tuple)):
            return False
        return {norm_str(x) for x in expected} == {norm_str(x) for x in actual}
    raise ValueError(f"unknown field kind {kind!r}")


# --- line items ---------------------------------------------------------------


def plain_rows(value: Any) -> list[dict]:
    """Rows as plain {column: value} dicts, from either plain rows or stored {column: {value, ...}} rows."""
    if not isinstance(value, list):
        return []
    rows = []
    for row in value:
        if not isinstance(row, dict):
            continue
        rows.append({
            col: (cell.get("value") if isinstance(cell, dict) and "value" in cell else cell)
            for col, cell in row.items()
        })
    return rows


def line_item_prf(expected: list[dict], actual: list[dict]) -> tuple[float, float, float]:
    """(precision, recall, F1). A row matches when descriptions are >= 85 similar and amounts match;
    matching is greedy and one-to-one, best description similarity first."""
    exp, act = plain_rows(expected), plain_rows(actual)
    if not exp and not act:
        return 1.0, 1.0, 1.0
    if not exp or not act:
        return 0.0, 0.0, 0.0
    pairs = []
    for i, e in enumerate(exp):
        for j, a in enumerate(act):
            if not field_match("amount", e.get("amount"), a.get("amount")) or is_null(e.get("amount")):
                continue
            ratio = fuzz.ratio(norm_text(e.get("description") or ""), norm_text(a.get("description") or ""))
            if ratio >= LINE_DESC_MIN_RATIO:
                pairs.append((-ratio, i, j))
    used_e: set[int] = set()
    used_a: set[int] = set()
    for _, i, j in sorted(pairs):
        if i not in used_e and j not in used_a:
            used_e.add(i)
            used_a.add(j)
    tp = len(used_e)
    p, r = tp / len(act), tp / len(exp)
    return p, r, (2 * p * r / (p + r) if p + r else 0.0)


def line_item_f1(expected: list[dict], actual: list[dict]) -> float:
    return line_item_prf(expected, actual)[2]


# --- per-document scoring ------------------------------------------------------


@dataclass
class FieldScore:
    name: str
    kind: str
    expected: Any
    actual: Any
    correct: bool
    accepted: bool  # stored with review == False and a non-null value: saved without a human
    confidence: float
    flags: list[str] = field(default_factory=list)
    review: bool = False

    @property
    def eligible(self) -> bool:
        """In the coverage/precision population: truth or prediction is non-null."""
        return not (is_null(self.expected) and is_null(self.actual))

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "FieldScore":
        return cls(**{k: d[k] for k in ("name", "kind", "expected", "actual", "correct", "accepted", "confidence", "flags", "review")})


@dataclass
class DocScore:
    doc_type: str
    status: str
    fields: list[FieldScore]
    line_item_f1: float | None  # None when the type has no line items


def score_document(
    doc_type: str, truth: dict, extraction_fields: dict | None, status: str, threshold: float
) -> DocScore:
    """Score every scalar field (all schema fields except line_items) of one document.

    Unsupported/failed documents, and documents without an extraction, score every field incorrect
    and not accepted: they are never skipped.
    """
    kinds = FIELD_KINDS[doc_type]
    unscored = status in UNSCORED_STATUSES or not extraction_fields
    out: list[FieldScore] = []
    for name, kind in kinds.items():
        if kind == "line_items":
            continue
        expected = truth.get(name)
        if unscored:
            out.append(FieldScore(name, kind, expected, None, False, False, 0.0, [], False))
            continue
        stored = extraction_fields.get(name)
        stored = stored if isinstance(stored, dict) else {}
        actual = stored.get("value")
        conf = stored.get("confidence")
        conf = float(conf) if isinstance(conf, (int, float)) and not isinstance(conf, bool) else 0.0
        review = stored.get("review")
        if not isinstance(review, bool):
            review = conf < threshold
        out.append(FieldScore(
            name, kind, expected, actual, field_match(kind, expected, actual),
            accepted=(not review) and not is_null(actual), confidence=conf,
            flags=list(stored.get("flags") or []), review=review,
        ))
    f1: float | None = None
    if "line_items" in kinds and "line_items" in truth:
        if unscored:
            f1 = 0.0 if plain_rows(truth["line_items"]) else None
        else:
            stored = extraction_fields.get("line_items")
            f1 = line_item_f1(truth["line_items"], (stored or {}).get("value") if isinstance(stored, dict) else None)
    return DocScore(doc_type, status, out, f1)


def details_summary(truth: dict, extraction_fields: dict | None) -> dict:
    """The open list of other details: how many were kept, how many look wrong, and how many labelled ones are there.

    Not part of the accuracy: only documents whose truth lists `other_details` say what should be found.
    """
    field = (extraction_fields or {}).get("other_details")
    kept = field.get("value") or [] if isinstance(field, dict) else []
    scalars = {norm_text(f["value"]) for n, f in (extraction_fields or {}).items()
               if isinstance(f, dict) and isinstance(f.get("value"), (str, int, float)) and not isinstance(f.get("value"), bool)}
    values = [norm_text(f"{d.get('label')} {d.get('value')}") for d in kept]
    expected = [norm_text(d["value"]) for d in truth.get("other_details") or []]
    return {
        "count": len(kept), "not_in_text": sum(d.get("found") is False for d in kept),
        "repeated": sum(norm_text(d.get("value")) in scalars for d in kept),  # already held by a fixed field
        "said_incomplete": isinstance(field, dict) and field.get("complete") is False,
        "expected": len(expected), "expected_found": sum(any(e in v for v in values) for e in expected),
    }


# --- aggregates ----------------------------------------------------------------


def _ratio(num: int, den: int) -> float | None:
    return num / den if den else None


def summarize(scores: Iterable[FieldScore]) -> dict:
    """Counts and ratios over a population of scalar-field scores.

    accuracy                 correct / total (null/null fields count as correct)
    auto_accepted_precision  correct accepted / accepted
    coverage                 accepted / fields whose truth or prediction is non-null
    review_adjusted_accuracy fields sent to review count as correct (a human fixes them): NOT the
                             accuracy of the product's raw output, reported separately and labelled
    A ratio is None when its denominator is zero.
    """
    scores = list(scores)
    eligible = [s for s in scores if s.eligible]
    accepted = [s for s in eligible if s.accepted]
    correct = sum(s.correct for s in scores)
    return {
        "total": len(scores),
        "correct": correct,
        "accuracy": _ratio(correct, len(scores)),
        "eligible": len(eligible),
        "accepted": len(accepted),
        "accepted_correct": sum(s.correct for s in accepted),
        "auto_accepted_precision": _ratio(sum(s.correct for s in accepted), len(accepted)),
        "coverage": _ratio(len(accepted), len(eligible)),
        "review_adjusted_correct": sum(s.correct or (s.review and s.eligible) for s in scores),
        "review_adjusted_accuracy": _ratio(sum(s.correct or (s.review and s.eligible) for s in scores), len(scores)),
    }
