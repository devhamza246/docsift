"""Pipeline orchestration: classify -> extract (Haiku, or Sonnet vision for scans) -> validate -> score
-> escalate once to Sonnet when Haiku is unsure -> write the extraction and review queue in one transaction.
"""

import logging
import math
from datetime import date
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from sqlalchemy.orm import Session

from app import storage
from app.config import get_settings
from app.llm.client import Block, ImageBlock, LLMClient, LLMError, LLMResult, TextBlock, ToolSpec
from app.llm.pricing import record_usage
from app.models import Document, Extraction, ReviewItem
from app.pipeline.confidence import ScoredField, route, score
from app.pipeline.prompts import CLASSIFY_SYSTEM, ESCALATE_SYSTEM, EXTRACT_SYSTEM
from app.pipeline.text import PageText, UnreadableDocument, extract_pages, page_count, render_page_png
from app.pipeline.validators import Issue, run_validators
from app.schemas.registry import FIELD_KINDS, LINE_KINDS, REQUIRED, parse_fields, tool_schema
from app.schemas.types import DocType

log = logging.getLogger(__name__)

DOC_TYPES: tuple[DocType, ...] = ("invoice", "receipt", "agreement")
FINAL_STATUSES = frozenset({"saved", "needs_review", "reviewed", "unsupported"})
ESCALATE_CODES = frozenset({"missing_required", "total_mismatch", "line_items_mismatch"})
CLASSIFY_DPI = 80
CLASSIFY_TEXT_CHARS = 4000  # page 1 is enough to tell the type; keeps classification cheap
REASON_CHARS = 200

MSG_TOO_MANY_PAGES = "Too many pages."
MSG_MODEL = "The model could not process this document."
MSG_UNAVAILABLE = "The model is temporarily unavailable."
MSG_INTERNAL = "Processing failed unexpectedly."
MSG_NOT_SUPPORTED = "Not an invoice, receipt or agreement."

CLASSIFY_TOOL = ToolSpec(
    name="classify_document",
    schema={
        "type": "object",
        "properties": {
            "type": {"type": "string", "enum": [*DOC_TYPES, "other"]},
            "reason": {"type": "string"},
        },
        "required": ["type", "reason"],
    },
)


class DocumentFailed(Exception):
    """Stop processing; `reason` is safe to show to a user."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class BadModelOutput(Exception):
    """The model returned something that does not fit the tool schema."""


class _Meter:
    """Wraps an LLMClient and remembers every completed call, so usage is written in the final
    transaction (success or failure) instead of holding the spend row lock across LLM calls."""

    def __init__(self, llm: LLMClient):
        self._llm = llm
        self.calls: list[tuple[str, str, LLMResult]] = []

    def complete(self, *, model: str, system: str, content: list[Block], tool: ToolSpec, stage: str) -> LLMResult:
        result = self._llm.complete(model=model, system=system, content=content, tool=tool, stage=stage)
        self.calls.append((stage, model, result))
        return result


# --- stages ------------------------------------------------------------------


def classify(
    llm: LLMClient, session: Session, doc_id: UUID, pages: list[PageText], *, data: bytes | None = None
) -> DocType | Literal["other"]:
    """Classify on page 1 with Haiku: its text, or its image at 80 dpi when page 1 is scanned.

    For `other`, the model's reason is stored on the document as its status_reason. Usage is not
    written here: process_document records every call in its final transaction.
    """
    first = pages[0]
    if first.is_scanned:
        if data is None:
            raise ValueError("data is required to classify a scanned first page")
        content: list[Block] = [ImageBlock(render_page_png(data, first.index, dpi=CLASSIFY_DPI))]
    else:
        content = [TextBlock(first.text[:CLASSIFY_TEXT_CHARS])]
    result = llm.complete(
        model=get_settings().haiku_model, system=CLASSIFY_SYSTEM, content=content,
        tool=CLASSIFY_TOOL, stage="classify",
    )
    data_out = result.data if isinstance(result.data, dict) else {}
    doc_type = data_out.get("type")
    if doc_type not in (*DOC_TYPES, "other"):
        raise BadModelOutput("classification type outside the enum")
    if doc_type == "other":
        reason = data_out.get("reason")
        reason = reason.strip() if isinstance(reason, str) else ""
        session.get(Document, doc_id).status_reason = (reason or MSG_NOT_SUPPORTED)[:REASON_CHARS]
    return doc_type


def _extract_content(data: bytes, pages: list[PageText]) -> list[Block]:
    """Text for text pages, an image for ONLY the scanned pages, each behind a 'Page N:' marker."""
    content: list[Block] = []
    for p in pages:
        if p.is_scanned:
            content.append(TextBlock(f"Page {p.index + 1}: (scanned image)"))
            content.append(ImageBlock(render_page_png(data, p.index)))
        else:
            content.append(TextBlock(f"Page {p.index + 1}:\n{p.text}"))
    return content


def _evaluate(doc_type: DocType, raw: Any, source_text: str, is_vision: bool):
    try:
        if not isinstance(raw, dict):
            raise TypeError("tool output is not an object")
        fields = parse_fields(doc_type, raw)
    except (ValueError, TypeError, AttributeError) as exc:  # pydantic ValidationError is a ValueError
        raise BadModelOutput(type(exc).__name__) from None
    issues = run_validators(doc_type, fields)
    scored = score(fields, issues, source_text, is_vision, kinds=FIELD_KINDS[doc_type])
    routing = route(scored, REQUIRED[doc_type], get_settings().review_threshold, issues)
    return scored, issues, routing


def _should_escalate(routing, issues: list[Issue]) -> bool:
    return routing.status == "needs_review" or any(i.code in ESCALATE_CODES for i in issues)


# --- JSON shaping ------------------------------------------------------------


def _json_value(v: Any) -> Any:
    if isinstance(v, Decimal):
        return str(v) if v.is_finite() else None
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, float) and not math.isfinite(v):
        return None  # Postgres JSONB rejects NaN/Infinity
    if isinstance(v, dict):
        return {str(k): _json_value(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_json_value(x) for x in v]
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    return str(v)


def _present(v: Any) -> bool:
    return not (v is None or (isinstance(v, str) and not v.strip()) or (isinstance(v, list) and not v))


def _cell_json(sf: ScoredField, review: bool) -> dict:
    return {
        "value": _json_value(sf.value),
        "confidence": float(sf.confidence),
        "evidence": sf.evidence if isinstance(sf.evidence, str) else None,
        "flags": list(sf.flags),
        "review": review,
    }


def _fields_json(
    doc_type: DocType, scored: dict[str, ScoredField], review: set[str], source_text: str, is_vision: bool
) -> dict:
    threshold = get_settings().review_threshold
    out = {}
    for name, sf in scored.items():
        entry = _cell_json(sf, name in review)
        if FIELD_KINDS[doc_type].get(name) == "line_items" and isinstance(sf.value, list):
            rows = []
            for row in sf.value:
                if not isinstance(row, dict):
                    continue
                cells = score(row, [], source_text, is_vision, kinds=LINE_KINDS)
                rows.append({
                    col: _cell_json(c, _present(c.value) and c.confidence < threshold) for col, c in cells.items()
                })
            entry["value"] = rows
        out[name] = entry
    return out


def _issues_json(issues: list[Issue]) -> list[dict]:
    return [{"code": i.code, "fields": list(i.fields), "message": str(i.message)} for i in issues]


# --- orchestration -----------------------------------------------------------


def _work(doc: Document, llm: _Meter, session: Session, store, info: dict) -> None:
    settings = get_settings()
    data = store.get(doc.s3_key)
    n = page_count(data)
    info["pages"] = n
    if n > settings.max_pages:
        raise DocumentFailed(MSG_TOO_MANY_PAGES)
    pages = extract_pages(data)
    is_vision = any(p.is_scanned for p in pages)
    info["is_scanned"] = is_vision
    doc.pages, doc.is_scanned = n, is_vision

    doc_type = classify(llm, session, doc.id, pages, data=data)
    if doc_type == "other":
        doc.status = "unsupported"
        return
    doc.type = doc_type

    content = _extract_content(data, pages)
    source_text = "\n".join(p.text for p in pages if not p.is_scanned)
    tool = ToolSpec(name=f"extract_{doc_type}", schema=tool_schema(doc_type))
    system = EXTRACT_SYSTEM.format(doc_type=doc_type)

    def extract(model: str, stage: str, prompt: str):
        result = llm.complete(model=model, system=prompt, content=content, tool=tool, stage=stage)
        return _evaluate(doc_type, result.data, source_text, is_vision)

    escalated = False
    if is_vision:  # any scanned page: Sonnet vision from the start, no second pass
        model = settings.sonnet_model
        scored, issues, routing = extract(model, "extract", system)
    else:
        model = settings.haiku_model
        scored, issues, routing = extract(model, "extract", system)
        if _should_escalate(routing, issues):
            model, escalated = settings.sonnet_model, True
            scored, issues, routing = extract(
                model, "escalate", ESCALATE_SYSTEM.format(doc_type=doc_type)
            )

    review = set(routing.review_fields)
    fields = _fields_json(doc_type, scored, review, source_text, is_vision)
    session.add(Extraction(
        document_id=doc.id, model=model, escalated=escalated, fields=fields, issues=_issues_json(issues),
    ))
    for name in routing.review_fields:
        session.add(ReviewItem(document_id=doc.id, field=name, original=fields.get(name), status="open"))
    doc.status = routing.status


def _record_usage(session: Session, doc_id: UUID, meter: _Meter) -> None:
    for stage, model, result in meter.calls:
        record_usage(session, doc_id, stage, model, result)


def _user_reason(exc: Exception) -> str:
    if isinstance(exc, (DocumentFailed, UnreadableDocument)):
        return exc.reason
    if isinstance(exc, LLMError):
        return MSG_UNAVAILABLE if exc.retryable else MSG_MODEL
    if isinstance(exc, BadModelOutput):
        return MSG_MODEL
    return MSG_INTERNAL


def _finish_unsuccessfully(
    session: Session, doc_id: UUID, meter: _Meter, info: dict, status: str, reason: str | None
) -> None:
    """Discard all pending work, then record only the status (and the usage already paid for)."""
    session.rollback()
    doc = session.get(Document, doc_id)
    doc.status, doc.status_reason = status, reason
    if "pages" in info:
        doc.pages = info["pages"]
    if "is_scanned" in info:
        doc.is_scanned = info["is_scanned"]
    _record_usage(session, doc_id, meter)
    session.commit()


def process_document(
    doc_id: UUID, *, llm: LLMClient, session: Session, store=storage, final_attempt: bool = False
) -> None:
    doc = session.get(Document, doc_id)
    if doc is None:
        log.warning("document %s not found", doc_id)
        return
    if doc.status in FINAL_STATUSES:  # redelivered after it already finished (acks_late)
        log.info("document %s already %s; skipping", doc_id, doc.status)
        return
    doc.status, doc.status_reason = "processing", None
    session.commit()  # visible to the API before any slow work starts

    meter, info = _Meter(llm), {}
    try:
        _work(doc, meter, session, store, info)
        _record_usage(session, doc.id, meter)
        session.commit()
    except Exception as exc:
        if isinstance(exc, LLMError) and exc.retryable and not final_attempt:
            log.warning("document %s: retryable LLM error, requeueing: %s", doc_id, exc)
            _finish_unsuccessfully(session, doc_id, meter, info, "queued", None)
            raise
        reason = _user_reason(exc)
        if reason == MSG_INTERNAL:
            log.exception("document %s failed", doc_id)
        else:
            log.warning("document %s failed: %s (%s)", doc_id, reason, type(exc).__name__)
        _finish_unsuccessfully(session, doc_id, meter, info, "failed", reason)
