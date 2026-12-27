"""Pipeline orchestration: classify -> extract (Haiku, or Sonnet vision for scans) -> validate -> score
-> escalate once to Sonnet when Haiku is unsure -> write the extraction and review queue in one transaction.
"""

import logging
import math
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import storage
from app.config import get_settings
from app.llm.client import Block, ImageBlock, LLMClient, LLMError, LLMResult, TextBlock, ToolSpec
from app.llm.pricing import MSG_PRICING, record_usage, unpriced_models
from app.models import Document, Extraction, ReviewItem, SpendDay
from app.pipeline.confidence import REQUIRED_BLOCKING_FLAGS, Routing, ScoredField, route, score
from app.pipeline.prompts import CLASSIFY_SYSTEM, ESCALATE_SYSTEM, EXTRACT_SYSTEM
from app.pipeline.isolated import extract_pages, page_count, render_page
from app.pipeline.text import PageText, UnreadableDocument
from app.pipeline.validators import Issue, run_validators
from app.schemas.registry import FIELD_KINDS, LINE_KINDS, REQUIRED, parse_fields, tool_schema
from app.schemas.types import DocType

log = logging.getLogger(__name__)

DOC_TYPES: tuple[DocType, ...] = ("invoice", "receipt", "agreement")
TERMINAL_STATUSES = frozenset({"saved", "needs_review", "reviewed", "unsupported", "failed"})
ESCALATE_CODES = frozenset({"missing_required", "total_mismatch", "line_items_mismatch"})
CLASSIFY_DPI = 80
CLASSIFY_TEXT_CHARS = 4000  # page 1 is enough to tell the type; keeps classification cheap

MSG_TOO_MANY_PAGES = "Too many pages."
MSG_TOO_MUCH_TEXT = "The document has too much text."
MSG_TIMED_OUT = "Processing timed out."
MSG_MODEL = "The model could not process this document."
MSG_UNAVAILABLE = "The model is temporarily unavailable."
MSG_INTERNAL = "Processing failed unexpectedly."
MSG_NOT_SUPPORTED = "This document type is not supported."
ESCALATION_FAILED_MESSAGE = "The second, stronger extraction pass failed; showing the first pass for review."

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


class Superseded(Exception):
    """The document is no longer `processing` (the sweeper failed it): write nothing."""


class BadModelOutput(Exception):
    """The model returned something that does not fit the tool schema."""


def _call_llm(
    llm: LLMClient, session: Session, doc_id: UUID, *, model: str, system: str, content: list[Block],
    tool: ToolSpec, stage: str,
) -> LLMResult:
    """One LLM call, then its Usage + SpendDay row committed at once in a short transaction of its own.

    The spend row lock is held only for that write, never across a call, and a paid call stays
    counted even if the worker dies or the document later fails. Each call is recorded exactly once,
    so a Celery retry that repeats a call records it again only because it was paid for again.
    """
    try:
        result = llm.complete(model=model, system=system, content=content, tool=tool, stage=stage)
    except LLMError as exc:
        if exc.usage is not None:  # answered and billed, but the reply was unusable
            _record(session, doc_id, stage, model, LLMResult(
                data={}, input_tokens=exc.usage[0], output_tokens=exc.usage[1], latency_ms=0))
        elif exc.usage_estimate is not None:
            # Sent but unanswered (timeout): the provider may still bill it, so count a conservative estimate.
            est = LLMResult(data={}, input_tokens=exc.usage_estimate[0], output_tokens=exc.usage_estimate[1], latency_ms=0)
            _record(session, doc_id, f"{stage}:timeout", model, est)
        raise
    _record(session, doc_id, stage, model, result)
    if result.truncated:
        raise BadModelOutput("response truncated at max_tokens")
    return result


def _record(session: Session, doc_id: UUID, stage: str, model: str, result: LLMResult) -> None:
    with Session(session.get_bind()) as usage_session:
        record_usage(usage_session, doc_id, stage, model, result)
        usage_session.commit()


def _still_processing(session: Session, doc_id: UUID) -> bool:
    """Lock the document row and report whether it is still `processing` in the database.

    The lock is held until the commit, so the sweeper cannot fail the document between this
    check and the final write.
    """
    status = session.scalar(
        select(Document.status).where(Document.id == doc_id).with_for_update().execution_options(populate_existing=True)
    )
    return status == "processing"


# --- stages ------------------------------------------------------------------


def classify(
    llm: LLMClient, session: Session, doc_id: UUID, pages: list[PageText], *, data: bytes | None = None
) -> DocType | Literal["other"]:
    """Classify on page 1 with Haiku: its text, or its image at 80 dpi when page 1 is scanned.

    The call's usage is committed immediately (see _call_llm). The model's reason is not stored:
    it is model-written text derived from an untrusted document.
    """
    first = pages[0]
    if first.is_scanned:
        if data is None:
            raise ValueError("data is required to classify a scanned first page")
        content: list[Block] = [ImageBlock(render_page(data, first.index, dpi=CLASSIFY_DPI))]
    else:
        content = [TextBlock(first.text[:CLASSIFY_TEXT_CHARS])]
    result = _call_llm(
        llm, session, doc_id, model=get_settings().haiku_model, system=CLASSIFY_SYSTEM,
        content=content, tool=CLASSIFY_TOOL, stage="classify",
    )
    data_out = result.data if isinstance(result.data, dict) else {}
    doc_type = data_out.get("type")
    if doc_type not in (*DOC_TYPES, "other"):
        raise BadModelOutput("classification type outside the enum")
    return doc_type


def _extract_content(data: bytes, pages: list[PageText]) -> list[Block]:
    """Text for text pages, an image for ONLY the scanned pages, each behind a 'Page N:' marker."""
    content: list[Block] = []
    for p in pages:
        if p.is_scanned:
            content.append(TextBlock(f"Page {p.index + 1}: (scanned image)"))
            content.append(ImageBlock(render_page(data, p.index)))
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


def _should_escalate(doc_type: DocType, scored: dict[str, ScoredField], routing: Routing, issues: list[Issue]) -> bool:
    if any(i.code in ESCALATE_CODES for i in issues):
        return True
    if routing.status != "needs_review":
        return False
    # An ambiguous date (03/04/2026) goes to a person whatever a second model says, so on its own it is
    # not worth a second pass. Any other doubt about a required field is.
    doubtful = [
        name for name in REQUIRED[doc_type]
        if name in routing.review_fields or REQUIRED_BLOCKING_FLAGS.intersection(scored[name].flags)
    ]
    return any(scored[name].flags != ["date_ambiguous"] for name in doubtful)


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


def _work(doc: Document, llm: LLMClient, session: Session, store, info: dict) -> None:
    settings = get_settings()
    data = store.get(doc.s3_key)
    n = page_count(data)
    info["pages"] = n
    if n > settings.max_pages:
        raise DocumentFailed(MSG_TOO_MANY_PAGES)
    pages = extract_pages(data)
    if sum(len(p.text) for p in pages) > settings.max_text_chars:  # before any call: prompt size is cost
        raise DocumentFailed(MSG_TOO_MUCH_TEXT)
    is_vision = any(p.is_scanned for p in pages)
    info["is_scanned"] = is_vision
    doc.pages, doc.is_scanned = n, is_vision

    doc_type = classify(llm, session, doc.id, pages, data=data)
    if doc_type == "other":
        if not _still_processing(session, doc.id):
            raise Superseded
        doc.status, doc.status_reason = "unsupported", MSG_NOT_SUPPORTED
        return
    doc.type = doc_type

    content = _extract_content(data, pages)
    source_text = "\n".join(p.text for p in pages if not p.is_scanned)
    tool = ToolSpec(name=f"extract_{doc_type}", schema=tool_schema(doc_type))
    system = EXTRACT_SYSTEM.format(doc_type=doc_type)

    def extract(model: str, stage: str, prompt: str):
        result = _call_llm(
            llm, session, doc.id, model=model, system=prompt, content=content, tool=tool, stage=stage
        )
        return _evaluate(doc_type, result.data, source_text, is_vision)

    escalated = False
    if is_vision:  # any scanned page: Sonnet vision from the start, no second pass
        model = settings.sonnet_model
        scored, issues, routing = extract(model, "extract", system)
    else:
        model = settings.haiku_model
        first_invalid = False
        try:
            scored, issues, routing = extract(model, "extract", system)
        except BadModelOutput:
            # schema-invalid first pass: the single Sonnet pass gets a chance; no first result to fall back on
            log.warning("document %s: first pass invalid; escalating", doc.id)
            first_invalid = True
        if first_invalid:
            scored, issues, routing = extract(
                settings.sonnet_model, "escalate", ESCALATE_SYSTEM.format(doc_type=doc_type)
            )
            model, escalated = settings.sonnet_model, True
        elif _should_escalate(doc_type, scored, routing, issues):
            try:
                scored, issues, routing = extract(
                    settings.sonnet_model, "escalate", ESCALATE_SYSTEM.format(doc_type=doc_type)
                )
                model, escalated = settings.sonnet_model, True
            except (BadModelOutput, LLMError) as exc:
                if isinstance(exc, LLMError) and exc.retryable:
                    raise  # retry rules apply as for any other call
                # keep the usable Haiku result, but never auto-save it
                log.warning("document %s: escalation failed (%s); keeping first pass", doc.id, type(exc).__name__)
                issues = [*issues, Issue("escalation_failed", [], ESCALATION_FAILED_MESSAGE)]
                routing.status = "needs_review"

    if not _still_processing(session, doc.id):
        raise Superseded
    review = set(routing.review_fields)
    fields = _fields_json(doc_type, scored, review, source_text, is_vision)
    session.add(Extraction(
        document_id=doc.id, model=model, escalated=escalated, fields=fields, issues=_issues_json(issues),
    ))
    for name in routing.review_fields:
        session.add(ReviewItem(document_id=doc.id, field=name, original=fields.get(name), status="open"))
    doc.status, doc.status_reason = routing.status, None


def _user_reason(exc: Exception) -> str:
    if isinstance(exc, (DocumentFailed, UnreadableDocument)):
        return exc.reason
    if isinstance(exc, SoftTimeLimitExceeded):
        return MSG_TIMED_OUT
    if isinstance(exc, LLMError):
        return MSG_UNAVAILABLE if exc.retryable else MSG_MODEL
    if isinstance(exc, BadModelOutput):
        return MSG_MODEL
    return MSG_INTERNAL


def _set_status(session: Session, doc_id: UUID, info: dict, status: str, reason: str | None) -> None:
    doc = session.scalars(
        select(Document).where(Document.id == doc_id).with_for_update().execution_options(populate_existing=True)
    ).first()
    if doc is None or doc.status != "processing":
        # Failed by the sweeper (or otherwise finished) meanwhile: never overwrite that outcome.
        session.rollback()
        return
    doc.status, doc.status_reason = status, reason
    doc.status_changed_at = datetime.now(UTC)
    if "pages" in info:
        doc.pages = info["pages"]
    if "is_scanned" in info:
        doc.is_scanned = info["is_scanned"]
    session.commit()


def _finish_unsuccessfully(session: Session, doc_id: UUID, info: dict, status: str, reason: str | None) -> None:
    """Discard all pending work and commit a status-only update. Usage was already committed per call.

    If even that fails on the working session, retry once on a fresh session so the document never
    stays `processing`; only a database that refuses every write can leave it there.
    """
    try:
        session.rollback()
        _set_status(session, doc_id, info, status, reason)
        return
    except Exception as exc:
        log.error("document %s: status write failed (%s); retrying on a new session", doc_id, type(exc).__name__)
        session.rollback()
    with Session(session.get_bind()) as fresh:
        _set_status(fresh, doc_id, {}, status, reason)
    session.expire_all()


def process_document(
    doc_id: UUID, *, llm: LLMClient, session: Session, store=storage, final_attempt: bool = False
) -> None:
    doc = session.get(Document, doc_id)
    if doc is None:
        log.warning("document %s not found", doc_id)
        return
    if doc.status in TERMINAL_STATUSES:
        # Redelivered after it already finished (acks_late): never re-run and re-pay. A failed
        # document is terminal too; the way to try again is to upload it again (a new document).
        log.info("document %s already %s; skipping", doc_id, doc.status)
        return
    spent = session.get(SpendDay, datetime.now(UTC).date())
    if spent is not None and float(spent.usd) >= get_settings().daily_spend_cap_usd:
        # The cap may have been reached while this document waited in the queue: no LLM call.
        doc.status, doc.status_reason = "failed", "The demo is paused for today (spend cap reached)."
        session.commit()
        return
    if unpriced_models(get_settings()):
        # A paid call we cannot cost would escape the spend cap: refuse before any LLM call.
        doc.status, doc.status_reason = "failed", MSG_PRICING
        doc.status_changed_at = datetime.now(UTC)
        session.commit()
        return
    doc.status, doc.status_reason = "processing", None
    doc.status_changed_at = datetime.now(UTC)
    session.commit()  # visible to the API before any slow work starts

    info: dict = {}
    try:
        _work(doc, llm, session, store, info)
        session.commit()  # Extraction + ReviewItems + final status, all or nothing
    except Superseded:
        session.rollback()
        log.warning("document %s: no longer processing (timed out); discarding result", doc_id)
    except Exception as exc:
        if isinstance(exc, LLMError) and exc.retryable and not final_attempt:
            log.warning("document %s: retryable %s, requeueing", doc_id, type(exc).__name__)
            _finish_unsuccessfully(session, doc_id, info, "queued", None)
            raise
        reason = _user_reason(exc)
        # class name only: exception text may carry document content, prompts or paths
        log.error("document %s failed: %s (%s)", doc_id, reason, type(exc).__name__)
        _finish_unsuccessfully(session, doc_id, info, "failed", reason)
