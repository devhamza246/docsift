"""Public-demo HTTP API. Never published directly: only the Streamlit UI calls it."""

import hashlib
import logging
import re
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from urllib.parse import quote

from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app import storage
from app.api import guards
from app.api.guards import RateLimiter
from app.api.review import Invalid, coerce
from app.config import get_settings
from app.db import SessionLocal
from app.llm.pricing import check_pricing
from app.models import Correction, Document, Extraction, ReviewItem, Usage
from app.schemas.registry import FIELD_KINDS
from app.tasks import process_document_task

log = logging.getLogger(__name__)

_CTRL = re.compile(r"[\x00-\x1f\x7f]")
_COST = Decimal("0.000001")
MAX_REVIEW_DOCS = 100


def get_session() -> Iterator[Session]:
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


def get_limiter(request: Request) -> RateLimiter:
    return request.app.state.limiter


def _hit(limiter: RateLimiter, request: Request, message: str) -> None:
    ip = guards.client_ip(request, get_settings().trust_proxy_headers)
    retry = limiter.hit(guards.ip_key(ip))
    if retry is not None:
        raise HTTPException(429, message, headers={"Retry-After": str(retry)})


def rate_limit(request: Request, limiter: RateLimiter = Depends(get_limiter)) -> None:
    _hit(limiter, request, "Too many requests.")


def safe_name(name: str | None) -> str:
    base = re.split(r"[\\/]", name or "")[-1]
    base = _CTRL.sub("", base).strip()
    base = base[:120].strip()
    return "upload" if base in ("", ".", "..") else base


def pending_count(session: Session) -> int:
    return session.scalar(
        select(func.count()).select_from(Document).where(Document.status.in_(("queued", "processing")))
    )


def content_key(data: bytes, visitor: str | None) -> str:
    """Duplicate-detection key. The visitor token is mixed in, so uploading a file never reveals that somebody else
    uploaded the same one; only the hash of the token is kept."""
    digest = hashlib.sha256(data).hexdigest()
    return hashlib.sha256(f"{visitor}:{digest}".encode()).hexdigest() if visitor else digest


def find_existing(session: Session, sha: str) -> Document | None:
    return session.scalars(
        select(Document).where(Document.sha256 == sha, Document.status != "failed").limit(1)
    ).first()


def _money(d: Any) -> str:
    return format(Decimal(d or 0).quantize(_COST), "f")


def _parse_uuid(raw: str) -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except ValueError:
        raise HTTPException(404, "Not found.") from None


class ReviewBody(BaseModel):
    value: Any = None


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    check_pricing(get_settings(), log)
    # A fresh MinIO has no bucket. Do not refuse to start if storage is briefly down:
    # uploads then fail with a clear 503 and the next start retries.
    try:
        await run_in_threadpool(storage.ensure_bucket)
    except Exception:
        log.exception("could not ensure the storage bucket")
    yield


def create_app() -> FastAPI:
    app = FastAPI(title="Docsift", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.limiter = RateLimiter(get_settings().rate_limit_per_min)
    app.state.daily_limiter = RateLimiter(get_settings().max_uploads_per_day, window=86400)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        ct = response.headers.get("content-type", "")
        if ct.startswith("application/json") or request.url.path.endswith("/file"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError):
        return JSONResponse({"detail": "Invalid request."}, status_code=422)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):
        log.exception("unhandled error on %s", request.url.path)
        return JSONResponse(
            {"detail": "Internal error."}, status_code=500,
            headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"},
        )

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/status")
    def status(session: Session = Depends(get_session)):
        s = get_settings()
        spent = float(guards.spend_today(session))
        pending = pending_count(session)
        now = datetime.now(UTC)
        reset = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        return {
            "status": "ok" if spent < s.daily_spend_cap_usd else "demo_paused",
            "spend_today_usd": f"{spent:.6f}",
            "cap_usd": f"{s.daily_spend_cap_usd:.6f}",
            "resets_at": reset.isoformat(),
            "pending": pending,
        }

    @app.post("/documents", status_code=202, dependencies=[Depends(rate_limit)])
    def upload(
        request: Request, response: Response, file: UploadFile = File(...), session: Session = Depends(get_session),
    ):
        s = get_settings()
        if not guards.spend_ok(session):
            raise HTTPException(503, "demo_paused")
        data = file.file.read(s.max_upload_mb * 1024 * 1024 + 1)
        _, pages = guards.inspect_upload(data)
        sha = content_key(data, request.headers.get("x-visitor"))

        existing = find_existing(session, sha)
        if existing is not None:
            response.status_code = 200
            return {"id": str(existing.id), "duplicate": True}

        if pending_count(session) >= s.max_pending_runs:
            raise HTTPException(503, "queue_full")
        _hit(request.app.state.daily_limiter, request, "Daily upload limit reached for this demo.")

        doc_id = uuid.uuid4()
        name = safe_name(file.filename)
        doc = Document(
            id=doc_id, status="queued", sha256=sha, pages=pages,
            s3_key=f"uploads/{doc_id}/{name}", original_name=name,
        )
        try:
            session.add(doc)
            session.flush()
        except IntegrityError:
            session.rollback()
            existing = find_existing(session, sha)
            if existing is None:
                raise HTTPException(503, "Please try again.") from None
            response.status_code = 200
            return {"id": str(existing.id), "duplicate": True}
        try:
            storage.put(doc.s3_key, data)
            session.commit()
        except Exception:
            session.rollback()
            log.exception("storing upload failed")
            raise HTTPException(503, "Storage is unavailable; please try again.") from None
        try:
            process_document_task.delay(str(doc_id))
        except Exception:
            log.exception("enqueue failed")
            session.rollback()
            failed = session.get(Document, doc_id)
            failed.status = "failed"
            failed.status_reason = "Could not queue the document."
            session.commit()
            raise HTTPException(503, "Could not queue the document.") from None
        return {"id": str(doc_id)}

    def _get_doc(session: Session, raw: str) -> Document:
        doc = session.get(Document, _parse_uuid(raw))
        if doc is None:
            raise HTTPException(404, "Not found.")
        return doc

    @app.get("/documents/{doc_id}")
    def get_document(doc_id: str, session: Session = Depends(get_session)):
        doc = _get_doc(session, doc_id)
        extractions = session.scalars(
            select(Extraction).where(Extraction.document_id == doc.id).order_by(Extraction.position)
        ).all()
        usage = session.scalars(select(Usage).where(Usage.document_id == doc.id).order_by(Usage.id)).all()
        return {
            "id": str(doc.id), "status": doc.status, "status_reason": doc.status_reason, "type": doc.type,
            "pages": doc.pages, "is_scanned": doc.is_scanned, "original_name": doc.original_name,
            "created_at": doc.created_at.isoformat(),
            "page_report": doc.page_report,  # what happened to each page; null for a file with one page
            "extractions": [  # one per document found in the file, in page order
                {
                    "type": ex.type, "pages": ex.pages, "fields": ex.fields, "issues": ex.issues,
                    "model": ex.model, "escalated": ex.escalated,
                }
                for ex in extractions
            ],
            "usage": [
                {
                    "stage": u.stage, "model": u.model, "input_tokens": u.input_tokens,
                    "output_tokens": u.output_tokens, "cost_usd": _money(u.cost_usd), "latency_ms": u.latency_ms,
                }
                for u in usage
            ],
            "total_cost_usd": _money(sum((u.cost_usd for u in usage), Decimal(0))),
            "total_latency_ms": sum(u.latency_ms for u in usage),
        }

    @app.get("/documents/{doc_id}/file")
    def get_file(doc_id: str, session: Session = Depends(get_session)):
        doc = _get_doc(session, doc_id)
        try:
            data = storage.get(doc.s3_key)
        except Exception:
            raise HTTPException(404, "Not found.") from None
        mime = guards.detect_mime(data) or "application/octet-stream"
        disp = "inline; filename*=UTF-8''" + quote(doc.original_name, safe="")
        return Response(data, media_type=mime, headers={"Content-Disposition": disp})

    @app.get("/review")
    def list_review(
        document_id: list[str] = Query(default=[], max_length=MAX_REVIEW_DOCS), session: Session = Depends(get_session),
    ):
        """Open items of the given documents. There is no "all": a random document id is what grants access."""
        ids = [_parse_uuid(d) for d in document_id]
        rows = session.execute(
            select(ReviewItem, Document, Extraction)
            .join(Document, Document.id == ReviewItem.document_id)
            .join(Extraction, Extraction.id == ReviewItem.extraction_id)
            .where(ReviewItem.status == "open", Document.id.in_(ids))
            .order_by(Document.created_at.desc(), Document.id, Extraction.position, ReviewItem.id)
        ).all()
        out = []
        for item, doc, ex in rows:
            o = item.original if isinstance(item.original, dict) else {}
            out.append({
                "id": str(item.id), "document_id": str(doc.id), "original_name": doc.original_name,
                "extraction_id": str(ex.id), "doc_type": ex.type, "pages": ex.pages, "field": item.field, "value": o.get("value"),
                "confidence": o.get("confidence"), "evidence": o.get("evidence"),
            })
        return out

    @app.post("/review/{item_id}", dependencies=[Depends(rate_limit)])
    def submit_review(item_id: str, body: ReviewBody, request: Request, session: Session = Depends(get_session)):
        iid = _parse_uuid(item_id)
        doc_id = session.scalar(select(ReviewItem.document_id).where(ReviewItem.id == iid))
        if doc_id is None:
            raise HTTPException(404, "Not found.")
        # Lock order: document first, then the item. Serialises reviewers of one document so
        # neither overwrites the other's extraction update or miscounts the open items.
        doc = session.scalars(
            select(Document).where(Document.id == doc_id).with_for_update().execution_options(populate_existing=True)
        ).first()
        item = session.scalars(
            select(ReviewItem).where(ReviewItem.id == iid).with_for_update().execution_options(populate_existing=True)
        ).first()
        if item is None or doc is None:
            raise HTTPException(404, "Not found.")
        if item.status != "open":
            raise HTTPException(409, "Already reviewed.")
        ex = session.scalars(
            select(Extraction).where(Extraction.id == item.extraction_id).execution_options(populate_existing=True)
        ).first()
        kind = FIELD_KINDS.get(ex.type or "", {}).get(item.field) if ex is not None else None
        if kind is None:
            raise HTTPException(409, "This item cannot be reviewed.")
        try:
            value = coerce(ex.type, item.field, kind, body.value)
        except Invalid as e:
            raise HTTPException(422, str(e)) from None
        fields = dict(ex.fields)
        prev = fields.get(item.field) if isinstance(fields.get(item.field), dict) else {}
        flags = list(prev.get("flags") or [])
        if "reviewed" not in flags:
            flags.append("reviewed")
        # the model's old quote would contradict the corrected value, so it is dropped
        fields[item.field] = {**prev, "value": value, "confidence": 1.0, "evidence": None, "flags": flags, "review": False}
        ex.fields = fields
        flag_modified(ex, "fields")
        reviewer = (request.headers.get("x-reviewer") or "").strip()[:128] or None
        session.add(Correction(
            document_id=doc.id, extraction_id=ex.id, field=item.field, original=item.original,
            corrected={"value": value}, reviewer=reviewer,
        ))
        item.status = "done"
        session.flush()
        open_left = session.scalar(
            select(func.count()).select_from(ReviewItem)
            .where(ReviewItem.document_id == doc.id, ReviewItem.status == "open")
        )
        if open_left == 0 and doc.status == "needs_review":
            doc.status = "reviewed"
            doc.status_changed_at = datetime.now(UTC)  # starts the retention clock
        session.commit()
        return {"id": str(item.id), "status": "done", "document_status": doc.status}

    return app


app = create_app()
