"""Per-field confidence scoring and review routing. Pure, deterministic, never raises on odd input.

score(): model self-score -> clamp to [0, 1] -> vision multiplier (vision only) -> minimum of all caps.
Caps: ungrounded / no_evidence 0.5 (text mode only), any Issue naming the field 0.6, date_ambiguous 0.5.
route(): below threshold (strictly less) goes to review; required-field problems or blocking issues
make the document needs_review.
"""

import copy
import math
import re
from dataclasses import dataclass, field
from typing import Any, Literal

from rapidfuzz import fuzz

from app.pipeline.validators import Issue
from app.schemas.registry import ExtractedField

GROUNDING_MIN_RATIO = 85  # rapidfuzz scores are 0-100; the brief's 0.85
MIN_EVIDENCE_CHARS = 3
VISION_MULTIPLIER = 0.9
UNGROUNDED_CAP = 0.5
ISSUE_CAP = 0.6
ISSUE_CAPS = {"date_ambiguous": 0.5}
BLOCKING_CODES = frozenset({"total_mismatch", "missing_required", "line_items_mismatch"})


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
    return None if ratio >= GROUNDING_MIN_RATIO else "ungrounded"


def _cell_score(cell: Any, source_norm: str | None, is_vision: bool) -> tuple[float | None, set[str]]:
    """Score one value; None confidence means the cell is absent and does not contribute."""
    if _absent(_get(cell, "value")):
        return None, set()
    c = _clamp(_get(cell, "confidence"))
    if is_vision:
        return c * VISION_MULTIPLIER, set()
    if source_norm is None:
        # text mode without text: nothing to check against, treat as ungrounded
        return min(c, UNGROUNDED_CAP), {"ungrounded"}
    flag = _grounding_flag(_evidence(_get(cell, "evidence")), source_norm)
    if flag:
        return min(c, UNGROUNDED_CAP), {flag}
    return c, set()


def _line_items_score(fld: Any, rows: list, source_norm: str | None, is_vision: bool) -> tuple[float, set[str]]:
    own = _clamp(_get(fld, "confidence"))
    scores = [own * VISION_MULTIPLIER if is_vision else own]
    flags: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            scores.append(UNGROUNDED_CAP)
            flags.add("malformed_row")
            continue
        for cell in row.values():
            c, fl = _cell_score(cell, source_norm, is_vision)
            if c is not None:
                scores.append(c)
                flags |= fl
    return min(scores), flags


def score(
    fields: dict[str, ExtractedField],
    issues: list[Issue],
    source_text: str | None,
    is_vision: bool,
) -> dict[str, ScoredField]:
    source_norm = _norm(source_text) if isinstance(source_text, str) else None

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
        flags: set[str] = set()
        if _absent(value):
            conf = _clamp(_get(fld, "confidence"))
        elif isinstance(value, list) and value and any(isinstance(r, dict) for r in value):
            conf, flags = _line_items_score(fld, value, source_norm, is_vision)
        else:
            conf, flags = _cell_score(fld, source_norm, is_vision)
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
        if BLOCKING_CODES.intersection(_get(sfld, "flags") or []):
            blocking = True
        if _absent(_get(sfld, "value")):
            if name in required:
                review.append(name)
        elif _clamp(_get(sfld, "confidence")) < threshold:
            review.append(name)
    review += sorted(required - set(scored or {}))
    needs = blocking or any(n in required for n in review)
    return Routing(status="needs_review" if needs else "saved", review_fields=review)
