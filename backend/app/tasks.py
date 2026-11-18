"""Celery worker entry point: `celery -A app.tasks worker`."""

from uuid import UUID

from celery import Celery

from app.config import get_settings
from app.db import session_scope
from app.llm.client import AnthropicClient, LLMClient, LLMError
from app.pipeline.run import process_document

settings = get_settings()

celery_app = Celery("docsift", broker=settings.redis_url)
celery_app.conf.update(
    task_ignore_result=True,  # no result backend: status lives on the Document row
    result_backend=None,
    task_serializer="json",
    accept_content=["json"],
    task_acks_late=True,
    worker_prefetch_multiplier=1,  # LLM calls are slow; do not hoard queued documents
    broker_connection_retry_on_startup=True,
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
