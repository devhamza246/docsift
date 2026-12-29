import json
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from dbutil import unavailable
from sqlalchemy import func, select, update

from app import cli, storage, tasks
from app.config import get_settings
from app.models import Correction, Document, Extraction, ReviewItem, SpendDay, Usage


@pytest.fixture
def prefix():
    try:
        storage.ensure_bucket()
    except Exception as exc:
        unavailable(f"minio unavailable: {exc}")
    p = f"test-{uuid.uuid4().hex}/uploads/"
    yield p
    storage.delete_prefix(p)


def make_doc(session, prefix, *, status="saved", name="inv.pdf", put=True, **kw):
    doc_id = uuid.uuid4()
    doc = Document(
        id=doc_id, status=status, sha256=uuid.uuid4().hex, original_name=name,
        s3_key=f"{prefix}{doc_id}/{name}", type=kw.pop("type", "invoice"), **kw,
    )
    session.add(doc)
    session.commit()
    if put:
        storage.put(doc.s3_key, b"%PDF-data-" + name.encode())
    return doc


def keys(prefix):
    return [k for k, _ in storage.list_objects(prefix)]


def count(session, model):
    return session.scalar(select(func.count()).select_from(model))


def test_reset_demo_clears_data_but_keeps_spend(db_session, prefix):
    doc = make_doc(db_session, prefix)
    db_session.add_all([
        Extraction(document_id=doc.id, model="m", fields={}),
        ReviewItem(document_id=doc.id, field="total", original=None),
        Correction(document_id=doc.id, field="total", original=None, corrected={"value": "1"}),
        Usage(document_id=doc.id, stage="extract"),
        SpendDay(day=date(2026, 1, 1), usd=Decimal("1.5")),
    ])
    db_session.commit()
    res = cli.reset_demo(db_session, prefix=prefix, orphan_grace_s=0)
    db_session.expire_all()
    assert res.documents == 1
    for model in (Document, Extraction, ReviewItem, Correction, Usage):
        assert count(db_session, model) == 0
    assert db_session.get(SpendDay, date(2026, 1, 1)).usd == Decimal("1.5")


def test_reset_removes_storage_objects(db_session, prefix):
    make_doc(db_session, prefix), make_doc(db_session, prefix, name="b.pdf")
    cli.reset_demo(db_session, prefix=prefix, orphan_grace_s=0)
    assert keys(prefix) == []
    assert count(db_session, Document) == 0


def test_reset_leaves_inflight_unless_force(db_session, prefix):
    make_doc(db_session, prefix)
    queued = make_doc(db_session, prefix, status="queued", name="q.pdf")
    proc = make_doc(db_session, prefix, status="processing", name="p.pdf")
    kept = sorted([queued.s3_key, proc.s3_key])
    res = cli.reset_demo(db_session, prefix=prefix, orphan_grace_s=0)
    assert res.documents == 1
    assert sorted(keys(prefix)) == kept
    db_session.expire_all()
    assert count(db_session, Document) == 2
    res = cli.reset_demo(db_session, prefix=prefix, force=True)
    assert res.documents == 2
    assert keys(prefix) == [] and count(db_session, Document) == 0


def test_orphan_objects_removed(db_session, prefix):
    live = make_doc(db_session, prefix, status="queued")
    storage.put(f"{prefix}{uuid.uuid4()}/orphan.pdf", b"x")
    storage.put(f"{prefix}not-a-uuid/o.pdf", b"x")
    res = cli.reset_demo(db_session, prefix=prefix, orphan_grace_s=0)
    assert res.orphans == 2
    assert keys(prefix) == [live.s3_key]


def test_fresh_orphans_kept_within_grace(db_session, prefix):
    key = f"{prefix}{uuid.uuid4()}/o.pdf"
    storage.put(key, b"x")  # an upload whose row is not committed yet
    cli.reset_demo(db_session, prefix=prefix)  # default grace
    assert keys(prefix) == [key]


def test_reset_command_prints_counts_only(db_session, prefix, capsys, monkeypatch):
    make_doc(db_session, prefix, name="secret-name.pdf")
    monkeypatch.setattr(cli, "UPLOAD_PREFIX", prefix)
    assert cli.main(["reset-demo"]) == 0
    out = capsys.readouterr()
    assert "secret-name" not in out.out + out.err
    assert len(out.out.strip().splitlines()) == 1
    assert cli.main(["reset-demo", "--force"]) == 0
    assert "in flight" in capsys.readouterr().err


# ---- sweeper ----------------------------------------------------------------


def test_sweeper_marks_only_stale_inflight_failed_and_is_idempotent(db_session, prefix):
    now = datetime.now(UTC)
    old, fresh = now - timedelta(minutes=31), now - timedelta(minutes=5)
    q_old = make_doc(db_session, prefix, status="queued", put=False, created_at=old)
    p_old = make_doc(db_session, prefix, status="processing", put=False, created_at=old, status_changed_at=old)
    # long-queued doc that only just started processing is not stale
    p_new = make_doc(db_session, prefix, status="processing", put=False, created_at=old, status_changed_at=fresh)
    q_new = make_doc(db_session, prefix, status="queued", put=False, created_at=fresh)
    others = [make_doc(db_session, prefix, status=s, put=False, created_at=old)
              for s in ("saved", "needs_review", "reviewed", "unsupported", "failed")]
    assert tasks.sweep_stuck(db_session, now=now) == 2
    assert tasks.sweep_stuck(db_session, now=now) == 0
    db_session.expire_all()
    for d in (q_old, p_old):
        got = db_session.get(Document, d.id)
        assert (got.status, got.status_reason) == ("failed", "Processing timed out.")
    assert db_session.get(Document, p_new.id).status == "processing"
    assert db_session.get(Document, q_new.id).status == "queued"
    assert [db_session.get(Document, d.id).status for d in others] == [
        "saved", "needs_review", "reviewed", "unsupported", "failed"]
    assert db_session.get(Document, others[0].id).status_reason is None


def test_beat_schedule_has_both_tasks():
    sched = tasks.celery_app.conf.beat_schedule
    by_task = {v["task"]: v["schedule"] for v in sched.values()}
    assert by_task["docsift.reset_demo"] == tasks.reset_schedule(get_settings().demo_reset_interval_h)
    assert by_task["docsift.sweep_stuck"] == 300


def test_reset_schedule_is_clock_aligned_when_it_divides_the_day():
    from celery.schedules import crontab

    sched = tasks.reset_schedule(6)
    assert isinstance(sched, crontab)
    assert sched.minute == {0} and sched.hour == {0, 6, 12, 18}
    assert tasks.reset_schedule(24).hour == {0}
    assert tasks.reset_schedule(5) == 5 * 3600.0  # does not divide 24: plain interval
    assert tasks.reset_schedule(0) == 3600.0


def test_beat_reset_is_a_crontab_by_default():
    from celery.schedules import crontab

    reset = tasks.celery_app.conf.beat_schedule["reset-demo"]["schedule"]
    assert isinstance(reset, crontab)
    assert isinstance(tasks.celery_app.conf.beat_schedule["sweep-stuck"]["schedule"], float)


def test_sweeper_cutoff_is_configurable_and_covers_worst_case(db_session, prefix, monkeypatch):
    assert get_settings().stale_after_min * 60 > tasks.WORST_CASE_PROCESSING_S
    now = datetime.now(UTC)
    doc = make_doc(db_session, prefix, status="processing", put=False, created_at=now, status_changed_at=now - timedelta(minutes=40))
    monkeypatch.setattr(get_settings(), "stale_after_min", 60)
    assert tasks.sweep_stuck(db_session, now=now) == 0
    monkeypatch.setattr(get_settings(), "stale_after_min", 30)
    assert tasks.sweep_stuck(db_session, now=now) == 1


def test_sweeper_measures_requeued_documents_from_the_requeue(db_session, prefix):
    now = datetime.now(UTC)
    old = now - timedelta(hours=2)
    requeued = make_doc(db_session, prefix, status="queued", put=False, created_at=old, status_changed_at=now - timedelta(minutes=2))
    never_picked_up = make_doc(db_session, prefix, status="queued", put=False, created_at=old)
    assert tasks.sweep_stuck(db_session, now=now) == 1
    db_session.expire_all()
    assert db_session.get(Document, requeued.id).status == "queued"
    assert db_session.get(Document, never_picked_up.id).status == "failed"


def test_processing_sets_status_changed_at(db_session, prefix):
    from app.pipeline.run import _set_status

    doc = make_doc(db_session, prefix, status="processing", put=False)
    _set_status(db_session, doc.id, {}, "queued", None)
    db_session.refresh(doc)
    assert doc.status_changed_at is not None


# ---- export -----------------------------------------------------------------


def cell(v):
    return {"value": v, "confidence": 0.9, "evidence": None, "flags": [], "review": False}


def corrected_doc(session, prefix, name="a/b c.pdf"):
    doc = make_doc(session, prefix, name="b c.pdf")
    doc.original_name = name
    session.add(Extraction(document_id=doc.id, model="m", fields={
        "vendor": cell("Acme"),
        "total": cell("120.50"),
        "date": cell("2026-01-02"),
        "line_items": cell([{"description": cell("Widget"), "amount": cell("120.50")}]),
    }))
    session.add(Correction(
        document_id=doc.id, field="total", original=cell("12.50"), corrected={"value": "120.50"}))
    session.add(Correction(
        document_id=doc.id, field="total", original=cell("12.50"), corrected={"value": "120.50"}))
    session.commit()
    return doc


def test_export_corrections_writes_jsonl_with_corrected_values(db_session, prefix, tmp_path):
    doc = corrected_doc(db_session, prefix)
    make_doc(db_session, prefix, name="clean.pdf")  # no corrections: not exported
    out = tmp_path / "deep" / "c.jsonl"
    assert cli.export_corrections(db_session, out) == (1, 0)
    assert cli.export_corrections(db_session, out) == (1, 0)  # idempotent overwrite
    lines = out.read_text().splitlines()
    assert len(lines) == 2  # notice + one document
    assert "hand-verify" in json.loads(lines[0])["_notice"].lower()
    row = json.loads(lines[1])
    assert row["document_id"] == str(doc.id) and row["type"] == "invoice"
    assert row["original_name"] == "a/b c.pdf"
    assert row["corrected_fields"] == ["total"]
    # only the human-corrected field is truth; model output nobody checked is labelled unverified
    assert row["truth"] == {"total": "120.50"}
    assert row["unverified"] == {
        "vendor": "Acme", "date": "2026-01-02",
        "line_items": [{"description": "Widget", "amount": "120.50"}],
    }


def test_export_files_dir_copies_original(db_session, prefix, tmp_path):
    doc = corrected_doc(db_session, prefix)
    files = tmp_path / "files"
    cli.export_corrections(db_session, tmp_path / "o.jsonl", files_dir=files)
    copied = list((files / str(doc.id)).iterdir())
    assert [p.name for p in copied] == ["b c.pdf"]
    assert copied[0].read_bytes() == storage.get(doc.s3_key)


def test_export_command_default_out_and_args(db_session, prefix, tmp_path, capsys):
    corrected_doc(db_session, prefix)
    out = tmp_path / "x.jsonl"
    assert cli.main(["export-corrections", "--out", str(out), "--files-dir", str(tmp_path / "f")]) == 0
    assert out.exists()


def test_default_export_falls_back_to_cwd_when_evals_dir_not_writable(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli.os, "access", lambda *_: False)
    assert cli.default_export() == tmp_path / "corrections.jsonl"
    monkeypatch.undo()
    assert str(cli.default_export()).endswith("evals/corrections.jsonl")  # source checkout


def test_export_line_items_correction_is_plain_truth(db_session, prefix, tmp_path):
    doc = make_doc(db_session, prefix)
    db_session.add(Extraction(document_id=doc.id, model="m", fields={"total": cell("5")}))
    rows = [{"description": cell("Gadget"), "amount": cell("9")}]
    db_session.add(Correction(document_id=doc.id, field="line_items", original=None, corrected={"value": rows}))
    db_session.commit()
    out = tmp_path / "c.jsonl"
    cli.export_corrections(db_session, out)
    row = json.loads(out.read_text().splitlines()[1])
    assert row["truth"] == {"line_items": [{"description": "Gadget", "amount": "9"}]}
    assert row["unverified"] == {"total": "5"}


def test_export_writes_one_line_per_corrected_document_of_a_file(db_session, prefix, tmp_path):
    doc = make_doc(db_session, prefix, type=None)
    parts = [
        Extraction(document_id=doc.id, type=t, pages=[i + 1], position=i, model="m", fields={"total": cell(v), "tax": cell("1")})
        for i, (t, v) in enumerate((("invoice", "5"), ("receipt", "6"), ("receipt", "7")))
    ]
    db_session.add_all(parts)
    db_session.flush()
    for part, value in ((parts[2], "70"), (parts[1], "60")):
        db_session.add(Correction(document_id=doc.id, extraction_id=part.id, field="total", corrected={"value": value}))
    db_session.commit()
    out = tmp_path / "c.jsonl"
    assert cli.export_corrections(db_session, out) == (1, 0)
    rows = [json.loads(line) for line in out.read_text().splitlines()[1:]]
    assert [(r["type"], r["pages"], r["truth"], r["unverified"]) for r in rows] == [
        ("receipt", [2], {"total": "60"}, {"tax": "1"}), ("receipt", [3], {"total": "70"}, {"tax": "1"}),
    ]


# ---- reset keeps corrections when an archive is configured -----------------------


def test_reset_archives_corrections_before_deleting(db_session, prefix, tmp_path):
    doc = corrected_doc(db_session, prefix)
    make_doc(db_session, prefix, name="clean.pdf")
    archive = tmp_path / "deep" / "archive.jsonl"
    cli.reset_demo(db_session, prefix=prefix, orphan_grace_s=0, archive_path=archive)
    assert count(db_session, Document) == 0 and count(db_session, Correction) == 0
    lines = [json.loads(line) for line in archive.read_text().splitlines()]
    assert "_notice" in lines[0] and [r["document_id"] for r in lines[1:]] == [str(doc.id)]
    assert lines[1]["truth"] == {"total": "120.50"}
    again = corrected_doc(db_session, prefix)  # a second reset appends, one notice only
    cli.reset_demo(db_session, prefix=prefix, orphan_grace_s=0, archive_path=archive)
    lines = [json.loads(line) for line in archive.read_text().splitlines()]
    assert sum("_notice" in r for r in lines) == 1 and lines[-1]["document_id"] == str(again.id)


def test_reset_uses_configured_archive_setting(db_session, prefix, tmp_path, monkeypatch):
    corrected_doc(db_session, prefix)
    archive = tmp_path / "a.jsonl"
    monkeypatch.setattr(get_settings(), "corrections_archive_path", str(archive))
    cli.reset_demo(db_session, prefix=prefix, orphan_grace_s=0)
    assert len(archive.read_text().splitlines()) == 2


def test_reset_aborts_without_deleting_when_archive_write_fails(db_session, prefix, tmp_path):
    corrected_doc(db_session, prefix)
    blocker = tmp_path / "file"
    blocker.write_text("x")
    with pytest.raises(OSError):
        cli.reset_demo(db_session, prefix=prefix, orphan_grace_s=0, archive_path=blocker / "sub" / "a.jsonl")
    db_session.rollback()
    assert count(db_session, Document) == 1 and count(db_session, Correction) == 2


def test_reset_without_archive_warns_about_lost_corrections(db_session, prefix, caplog):
    import logging

    corrected_doc(db_session, prefix)
    with caplog.at_level(logging.WARNING, logger="app.cli"):
        cli.reset_demo(db_session, prefix=prefix, orphan_grace_s=0)
    assert "reset deletes 2 corrections" in caplog.text


def test_export_skips_document_with_missing_object(db_session, prefix, tmp_path, capsys, monkeypatch):
    ok = corrected_doc(db_session, prefix)
    gone = corrected_doc(db_session, prefix)
    storage.delete_keys([gone.s3_key])
    out = tmp_path / "o.jsonl"
    assert cli.export_corrections(db_session, out, files_dir=tmp_path / "f") == (1, 1)
    assert [json.loads(line).get("document_id") for line in out.read_text().splitlines()[1:]] == [str(ok.id)]
    assert cli.main(["export-corrections", "--out", str(out), "--files-dir", str(tmp_path / "f")]) == 0
    assert "skipped 1 documents" in capsys.readouterr().err


def test_other_details_are_exported_but_not_archived(db_session, prefix, tmp_path):
    """The archive outlives the deletion of the documents; the details can be personal."""
    doc = corrected_doc(db_session, prefix)
    ex = db_session.scalars(select(Extraction).where(Extraction.document_id == doc.id)).one()
    details = [{"label": "Member number", "value": "M-123", "page": 1, "found": True}]
    ex.fields = {**ex.fields, "other_details": {"value": details}}
    db_session.commit()
    out, archive = tmp_path / "c.jsonl", tmp_path / "a.jsonl"
    cli.export_corrections(db_session, out)
    assert json.loads(out.read_text().splitlines()[1])["unverified"]["other_details"] == details
    cli.reset_demo(db_session, prefix=prefix, orphan_grace_s=0, archive_path=archive)
    assert "vendor" in archive.read_text() and "M-123" not in archive.read_text()
