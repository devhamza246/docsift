import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base

DOCUMENT_STATUSES = (
    "queued", "processing", "saved", "needs_review", "reviewed", "unsupported", "failed",
)
DOCUMENT_TYPES = ("invoice", "receipt", "agreement")
REVIEW_STATUSES = ("open", "done")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)


def _doc_fk() -> Mapped[uuid.UUID]:
    return mapped_column(
        UUID(as_uuid=True), ForeignKey("documents.id", ondelete="CASCADE"), index=True
    )


def _extraction_fk() -> Mapped[uuid.UUID | None]:
    return mapped_column(UUID(as_uuid=True), ForeignKey("extractions.id", ondelete="CASCADE"))


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (
        CheckConstraint(_in("status", DOCUMENT_STATUSES), name="ck_documents_status"),
        CheckConstraint(
            "type IS NULL OR " + _in("type", DOCUMENT_TYPES), name="ck_documents_type"
        ),
        # One live document per content hash; failed documents may be re-uploaded.
        Index(
            "uq_documents_sha256_active", "sha256", unique=True,
            postgresql_where=text("status <> 'failed'"),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    type: Mapped[str | None] = mapped_column(String(32))  # NULL also when a file holds several types
    status: Mapped[str] = mapped_column(
        String(32), default="queued", server_default="queued"
    )
    status_reason: Mapped[str | None] = mapped_column(Text)
    s3_key: Mapped[str] = mapped_column(String(512))
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    pages: Mapped[int | None] = mapped_column(Integer)
    is_scanned: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    original_name: Mapped[str] = mapped_column(String(512))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # When the document last entered queued/processing; NULL means "since created_at".
    status_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Files with several pages: [{"page": 1, "outcome": "read|failed|skipped|blank", "type": ...}, ...].
    page_report: Mapped[list | None] = mapped_column(JSONB(none_as_null=True))


class Extraction(Base):
    """One document read from a file; a file can hold several."""

    __tablename__ = "extractions"

    id: Mapped[uuid.UUID] = _uuid_pk()
    document_id: Mapped[uuid.UUID] = _doc_fk()
    type: Mapped[str | None] = mapped_column(String(32))
    pages: Mapped[list | None] = mapped_column(JSONB(none_as_null=True))  # page numbers; NULL means the whole file
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")  # order inside the file
    model: Mapped[str] = mapped_column(String(128))
    escalated: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    fields: Mapped[dict] = mapped_column(JSONB, default=dict)
    issues: Mapped[list] = mapped_column(JSONB, default=list)


class ReviewItem(Base):
    __tablename__ = "review_items"
    __table_args__ = (
        CheckConstraint(_in("status", REVIEW_STATUSES), name="ck_review_items_status"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    document_id: Mapped[uuid.UUID] = _doc_fk()
    extraction_id: Mapped[uuid.UUID | None] = _extraction_fk()
    field: Mapped[str] = mapped_column(String(128))
    original: Mapped[dict | list | str | int | float | bool | None] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(16), default="open", server_default="open")


class Correction(Base):
    __tablename__ = "corrections"

    id: Mapped[uuid.UUID] = _uuid_pk()
    document_id: Mapped[uuid.UUID] = _doc_fk()
    extraction_id: Mapped[uuid.UUID | None] = _extraction_fk()
    field: Mapped[str] = mapped_column(String(128))
    original: Mapped[dict | list | str | int | float | bool | None] = mapped_column(JSONB)
    corrected: Mapped[dict | list | str | int | float | bool | None] = mapped_column(JSONB)
    reviewer: Mapped[str | None] = mapped_column(String(128))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Usage(Base):
    __tablename__ = "usage"

    id: Mapped[uuid.UUID] = _uuid_pk()
    document_id: Mapped[uuid.UUID] = _doc_fk()
    stage: Mapped[str] = mapped_column(String(64))
    model: Mapped[str | None] = mapped_column(String(128))
    input_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    output_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    cost_usd: Mapped[Decimal] = mapped_column(
        Numeric(12, 6), default=Decimal(0), server_default="0"
    )
    latency_ms: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")


class SpendDay(Base):
    __tablename__ = "spend_days"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), default=Decimal(0), server_default="0")
