"""Celery worker entry point: `celery -A app.tasks worker`."""

import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID

from celery import Celery
from celery.schedules import crontab

from app.config import get_settings
from app.cli import reset_demo
from app.db import session_scope
from app.llm.client import AnthropicClient, LLMClient, LLMError
from app.llm.pricing import check_pricing
from app.models import Document
from app.pipeline.run import process_document
from sqlalchemy import func, update
from sqlalchemy.orm import Session

log = logging.getLogger(__name__)

SWEEP_EVERY_S = 300
# Worst case for one document: 3 attempts x (classify 45 s + extract 45 s + escalate 90 s) plus two retry
# backoffs of at most 60 s. STALE_AFTER_MIN (default 30) must stay above this, plus time spent queued.
WORST_CASE_PROCESSING_S = 3 * (45 + 45 + 90) + 2 * 60
MSG_TIMED_OUT = "Processing timed out."

settings = get_settings()


def reset_schedule(interval_h: int):
    """Wall-clock schedule (minute 0, every N hours) so a worker restart never postpones the reset.

    Falls back to a plain interval when N does not divide 24 (a clock-aligned step would drift at midnight).
    """
    if 1 <= interval_h <= 24 and 24 % interval_h == 0:
        return crontab(minute=0, hour=f"*/{interval_h}")
    return float(max(1, interval_h) * 3600)


check_pricing(settings, log)  # logged at worker start; process_document refuses unpriced models

celery_app = Celery("docsift", broker=settings.redis_url)
celery_app.conf.update(
    task_ignore_result=True,  # no result backend: status lives on the Document row
    result_backend=None,
    task_serializer="json",
    accept_content=["json"],
    task_acks_late=True,
    worker_prefetch_multiplier=1,  # LLM calls are slow; do not hoard queued documents
    broker_connection_retry_on_startup=True,
    # Beat runs embedded in the single worker (`celery -A app.tasks worker -B`).
    beat_schedule={
        "reset-demo": {
            "task": "docsift.reset_demo",
            "schedule": reset_schedule(settings.demo_reset_interval_h),
        },
        "sweep-stuck": {"task": "docsift.sweep_stuck", "schedule": float(SWEEP_EVERY_S)},
    },
)


def _build_llm() -> LLMClient:
    """The real client. Tests monkeypatch this with a FakeClient."""
    return AnthropicClient(api_key=get_settings().anthropic_api_key)


@celery_app.task(
    bind=True,
    name="docsift.process_document",
    acks_late=True,
    # process_document only re-raises an LLMError when it is retryable and not the final attempt;
    # every other failure is recorded on the document as `failed` and swallowed.
    autoretry_for=(LLMError,),
    max_retries=2,
    retry_backoff=5,
    retry_backoff_max=60,
    retry_jitter=True,
)
def process_document_task(self, doc_id: str) -> None:
    final_attempt = self.request.retries >= self.max_retries
    with session_scope() as session:
        process_document(UUID(doc_id), llm=_build_llm(), session=session, final_attempt=final_attempt)


def sweep_stuck(session: Session, *, now: datetime | None = None) -> int:
    """Fail documents left queued/processing for more than STALE_AFTER_MIN; return how many.

    Idempotent: failed documents are no longer matched. Age is measured from the last status change
    (a retry's re-queue and a worker pick-up both record one); created_at is used only for documents
    that were never picked up and so never recorded a change.
    """
    now = now or datetime.now(UTC)
    stuck_after = timedelta(minutes=get_settings().stale_after_min)
    since = func.coalesce(Document.status_changed_at, Document.created_at)
    result = session.execute(
        update(Document)
        .where(Document.status.in_(("queued", "processing")), since < now - stuck_after)
        .values(status="failed", status_reason=MSG_TIMED_OUT, status_changed_at=now)
    )
    session.commit()
    return result.rowcount


@celery_app.task(name="docsift.sweep_stuck", ignore_result=True)
def sweep_stuck_task() -> None:
    with session_scope() as session:
        n = sweep_stuck(session)
    if n:
        log.warning("sweeper failed %d stuck documents", n)


@celery_app.task(name="docsift.reset_demo", ignore_result=True)
def reset_demo_task() -> None:
    """Non-force reset: in-flight documents are left for the next cycle."""
    with session_scope() as session:
        res = reset_demo(session)
    log.info("demo reset: %s", res.summary())
