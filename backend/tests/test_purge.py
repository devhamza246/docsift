import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from datetime import date

import pytest
from sqlalchemy import func, select

from app import storage, tasks
from app.config import get_settings
from app.models import Correction, Document, Extraction, ReviewItem, SpendDay, Usage

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


@pytest.fixture
def deleted(monkeypatch):
    gone: list[str] = []
    monkeypatch.setattr(storage, "delete_keys", lambda keys: gone.extend(keys) or len(keys))
    return gone


def doc(session, status, age_min, **kw):
    i = uuid.uuid4()
    d = Document(id=i, status=status, sha256=uuid.uuid4().hex, original_name="a.pdf", type="invoice",
                 s3_key=f"uploads/{i}/a.pdf", created_at=NOW - timedelta(minutes=age_min),
                 status_changed_at=NOW - timedelta(minutes=age_min), **kw)
    session.add(d)
    session.commit()
    return d


def n(session, model):
    return session.scalar(select(func.count()).select_from(model))


def test_purges_only_finished_documents_older_than_retention(db_session, deleted):
    old = [doc(db_session, s, 31).s3_key for s in ("saved", "reviewed", "unsupported", "failed")]
    fresh = doc(db_session, "saved", 5)
    keep = [doc(db_session, s, 600).id for s in ("needs_review", "queued", "processing")]
    fresh_id = fresh.id
    assert tasks.purge_finished(db_session, now=NOW, retention_min=30) == 4
    db_session.expire_all()
    left = {d.id for d in db_session.scalars(select(Document))}
    assert left == {fresh_id, *keep}
    assert sorted(deleted) == sorted(old)
    assert tasks.purge_finished(db_session, now=NOW, retention_min=30) == 0  # idempotent


def test_cascades_rows_and_keeps_spend(db_session, deleted):
    d = doc(db_session, "saved", 60)
    db_session.add_all([
        Extraction(document_id=d.id, model="m", fields={}), Usage(document_id=d.id, stage="x"),
        ReviewItem(document_id=d.id, field="f", original=None, status="done"),
        Correction(document_id=d.id, field="f", original=None, corrected={"value": "1"}),
        SpendDay(day=date(2026, 1, 1), usd=Decimal("1.5")),
    ])
    db_session.commit()
    tasks.purge_finished(db_session, now=NOW, retention_min=30)
    db_session.expire_all()
    for m in (Document, Extraction, Usage, ReviewItem, Correction):
        assert n(db_session, m) == 0
    assert n(db_session, SpendDay) == 1


def test_zero_retention_disables_purge(db_session, deleted):
    doc(db_session, "saved", 9999)
    assert tasks.purge_finished(db_session, now=NOW, retention_min=0) == 0
    assert n(db_session, Document) == 1 and deleted == []


def test_storage_failure_keeps_rows_so_the_next_run_retries(db_session, monkeypatch):
    doc(db_session, "saved", 60)

    def boom(keys):
        raise RuntimeError("minio down")

    monkeypatch.setattr(storage, "delete_keys", boom)
    with pytest.raises(RuntimeError):
        tasks.purge_finished(db_session, now=NOW, retention_min=30)
    db_session.rollback()
    assert n(db_session, Document) == 1


def test_corrections_are_archived_before_delete(db_session, deleted, tmp_path):
    d = doc(db_session, "reviewed", 60)
    db_session.add(Extraction(document_id=d.id, model="m", fields={"vendor": {"value": "A"}}, issues=[]))
    db_session.add(Correction(document_id=d.id, field="vendor", original={"value": "x"}, corrected={"value": "A"}))
    db_session.commit()
    out = tmp_path / "arch.jsonl"
    tasks.purge_finished(db_session, now=NOW, retention_min=30, archive_path=out)
    assert out.exists() and out.read_text().count("\n") >= 2  # header + one record


def test_default_retention_and_beat_entry():
    assert get_settings().retention_minutes == 30
    by_task = {v["task"]: v["schedule"] for v in tasks.celery_app.conf.beat_schedule.values()}
    assert by_task["docsift.purge_finished"] == 300
