import uuid
from decimal import Decimal
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app import storage
from app.api import main as api_main
from app.api.guards import RateLimiter
from app.config import get_settings
from app.models import Correction, Document, Extraction, ReviewItem, SpendDay, Usage


@pytest.fixture
def delay(monkeypatch):
    m = MagicMock()
    monkeypatch.setattr(api_main.process_document_task, "delay", m)
    return m


@pytest.fixture
def store(monkeypatch):
    objs: dict[str, bytes] = {}
    monkeypatch.setattr(storage, "put", lambda k, d: objs.__setitem__(k, d))
    monkeypatch.setattr(storage, "get", lambda k: objs[k])
    return objs


@pytest.fixture
def client(db_session, delay, store):
    app = api_main.create_app()
    app.dependency_overrides[api_main.get_session] = lambda: db_session
    app.state.limiter = RateLimiter(1000)
    return TestClient(app)


def _upload(client, data, name="a.pdf", ctype="application/pdf", **kw):
    return client.post("/documents", files={"file": (name, data, ctype)}, **kw)


def test_health(client):
    r = client.get("/health")
    assert r.json() == {"status": "ok"}
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["cache-control"] == "no-store"


def test_upload_returns_202_and_creates_queued_document(client, db_session, delay, store, text_pdf):
    r = _upload(client, text_pdf, "../..\\evil name.pdf")
    assert r.status_code == 202
    doc = db_session.get(Document, uuid.UUID(r.json()["id"]))
    assert doc.status == "queued" and doc.pages == 2 and doc.original_name == "evil name.pdf"
    assert doc.s3_key == f"uploads/{doc.id}/evil name.pdf"
    assert store[doc.s3_key] == text_pdf
    delay.assert_called_once_with(str(doc.id))


def test_safe_name():
    assert api_main.safe_name("a/b\\c\x00\x1f.pdf") == "c.pdf"
    assert api_main.safe_name("..") == "upload" and api_main.safe_name(None) == "upload"
    assert len(api_main.safe_name("x" * 500)) == 120


def test_upload_over_5mb_413(client, delay):
    r = _upload(client, b"%PDF-1.4" + b"0" * (5 * 1024 * 1024 + 10))
    assert r.status_code == 413
    delay.assert_not_called()


def test_upload_over_5_pages_422(client):
    import pymupdf
    d = pymupdf.open()
    for _ in range(6):
        d.new_page().insert_text((72, 72), "x" * 50)
    r = _upload(client, d.tobytes())
    assert r.status_code == 422 and r.json()["detail"] == "Too many pages."


def test_upload_unreadable_422(client, encrypted_pdf):
    r = _upload(client, encrypted_pdf)
    assert r.status_code == 422 and "password" in r.json()["detail"]


def test_upload_text_file_renamed_pdf_415(client, delay):
    r = _upload(client, b"just some text", "fake.pdf", "application/pdf")
    assert r.status_code == 415
    delay.assert_not_called()


def test_upload_png_with_wrong_client_type_ok(client, png_bytes):
    assert _upload(client, png_bytes, "x.txt", "text/plain").status_code == 202


def test_identical_upload_returns_existing_document_id(client, db_session, delay, text_pdf):
    a = _upload(client, text_pdf)
    b = _upload(client, text_pdf, "other.pdf")
    assert b.status_code == 200
    assert b.json() == {"id": a.json()["id"], "duplicate": True}
    assert delay.call_count == 1
    assert db_session.query(Document).count() == 1


def test_failed_document_can_be_reuploaded(client, db_session, text_pdf):
    a = _upload(client, text_pdf).json()["id"]
    db_session.get(Document, uuid.UUID(a)).status = "failed"
    db_session.commit()
    b = _upload(client, text_pdf)
    assert b.status_code == 202 and b.json()["id"] != a


def test_dedupe_race_returns_existing(client, db_session, monkeypatch, text_pdf):
    a = _upload(client, text_pdf).json()["id"]
    real = api_main.find_existing
    calls = []

    def fake(session, sha):
        calls.append(1)
        return None if len(calls) == 1 else real(session, sha)

    monkeypatch.setattr(api_main, "find_existing", fake)
    r = _upload(client, text_pdf)
    assert r.status_code == 200 and r.json() == {"id": a, "duplicate": True}


def test_enqueue_failure_marks_failed_503(client, db_session, delay, text_pdf):
    delay.side_effect = RuntimeError("redis down: secret-host")
    r = _upload(client, text_pdf)
    assert r.status_code == 503 and "secret-host" not in r.text
    doc = db_session.scalars(select(Document)).one()
    assert doc.status == "failed" and doc.status_reason == "Could not queue the document."


def test_spend_cap_returns_503_demo_paused(client, db_session, delay, text_pdf):
    db_session.add(SpendDay(day=datetime.now(UTC).date(), usd=Decimal("99")))
    db_session.commit()
    r = _upload(client, text_pdf)
    assert r.status_code == 503 and r.json() == {"detail": "demo_paused"}
    delay.assert_not_called()
    s = client.get("/status").json()
    assert s["status"] == "demo_paused" and s["cap_usd"] == f"{get_settings().daily_spend_cap_usd:.6f}"


def test_status_ok_and_pending(client, db_session, text_pdf):
    _upload(client, text_pdf)
    s = client.get("/status").json()
    assert s["status"] == "ok" and s["pending"] == 1 and s["spend_today_usd"] == "0.000000"
    assert s["resets_at"].endswith("00:00:00+00:00")


def test_rate_limit_429_after_limit(client, text_pdf):
    client.app.state.limiter = RateLimiter(2)
    assert [_upload(client, b"x").status_code for _ in range(2)] == [415, 415]
    r = _upload(client, text_pdf)
    assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1


def test_forwarded_header_ignored_unless_trusted(client, monkeypatch):
    client.app.state.limiter = RateLimiter(1)
    monkeypatch.setattr(get_settings(), "trust_proxy_headers", False)
    assert _upload(client, b"x", headers={"X-Forwarded-For": "1.1.1.1"}).status_code == 415
    assert _upload(client, b"x", headers={"X-Forwarded-For": "2.2.2.2"}).status_code == 429


def test_cf_connecting_ip_used_when_trusted(client, monkeypatch):
    client.app.state.limiter = RateLimiter(1)
    monkeypatch.setattr(get_settings(), "trust_proxy_headers", True)
    assert _upload(client, b"x", headers={"CF-Connecting-IP": "1.1.1.1"}).status_code == 415
    assert _upload(client, b"x", headers={"CF-Connecting-IP": "2.2.2.2"}).status_code == 415
    assert _upload(client, b"x", headers={"CF-Connecting-IP": "1.1.1.1"}).status_code == 429


def test_x_forwarded_for_first_entry_when_trusted(client, monkeypatch):
    client.app.state.limiter = RateLimiter(1)
    monkeypatch.setattr(get_settings(), "trust_proxy_headers", True)
    assert _upload(client, b"x", headers={"X-Forwarded-For": "1.1.1.1, 8.8.8.8"}).status_code == 415
    assert _upload(client, b"x", headers={"X-Forwarded-For": "1.1.1.1, 7.7.7.7"}).status_code == 429


def test_rate_limit_keys_are_hashed(client):
    lim = RateLimiter(5)
    client.app.state.limiter = lim
    _upload(client, b"x")
    assert all("testclient" not in k for k in lim._hits)


# ---- documents -------------------------------------------------------------

def _doc(db, **kw):
    d = Document(s3_key="uploads/x/a.pdf", sha256=uuid.uuid4().hex * 2, original_name="a.pdf", **kw)
    db.add(d)
    db.flush()
    return d


def test_get_document_includes_cost_total(client, db_session):
    d = _doc(db_session, type="invoice", status="saved", pages=1)
    db_session.add_all([
        Usage(document_id=d.id, stage="classify", model="m", cost_usd=Decimal("0.001"), latency_ms=100),
        Usage(document_id=d.id, stage="extract", model="m", cost_usd=Decimal("0.0025"), latency_ms=250),
    ])
    db_session.add(Extraction(document_id=d.id, model="m", fields={"vendor": {"value": "A"}}, issues=[], type="invoice"))
    db_session.commit()
    j = client.get(f"/documents/{d.id}").json()
    assert j["total_cost_usd"] == "0.003500" and j["total_latency_ms"] == 350
    [ex] = j["extractions"]
    assert len(j["usage"]) == 2 and ex["fields"]["vendor"]["value"] == "A"
    assert ex["escalated"] is False and ex["type"] == j["type"] == "invoice"
    assert j["page_report"] is None


def test_documents_cannot_be_listed(client, db_session):
    _doc(db_session, status="saved")
    db_session.commit()
    assert client.get("/documents").status_code == 405  # only POST (upload) exists


def test_get_document_without_extraction(client, db_session):
    d = _doc(db_session)
    db_session.commit()
    j = client.get(f"/documents/{d.id}").json()
    assert j["extractions"] == [] and j["total_cost_usd"] == "0.000000" and j["usage"] == []


def test_invalid_or_unknown_uuid_404(client):
    for p in ("nope", str(uuid.uuid4())):
        assert client.get(f"/documents/{p}").status_code == 404
        assert client.get(f"/documents/{p}/file").status_code == 404


def test_file_endpoint_headers(client, text_pdf, png_bytes):
    i = _upload(client, text_pdf, 'we"ird\r\nname é.pdf').json()["id"]
    r = client.get(f"/documents/{i}/file")
    assert r.status_code == 200 and r.content == text_pdf
    assert r.headers["content-type"] == "application/pdf"
    assert r.headers["x-content-type-options"] == "nosniff"
    cd = r.headers["content-disposition"]
    assert cd.startswith("inline; filename*=UTF-8''") and '"' not in cd and "\n" not in cd
    j = _upload(client, png_bytes, "p.png").json()["id"]
    assert client.get(f"/documents/{j}/file").headers["content-type"] == "image/png"


# ---- review ----------------------------------------------------------------

def _review_setup(db, doc_type="invoice", fields=None, items=("total",)):
    d = _doc(db, type=doc_type, status="needs_review")
    fields = fields or {
        "total": {"value": "10", "confidence": 0.4, "evidence": "Total 10", "flags": [], "review": True},
        "vendor": {"value": "A", "confidence": 0.9, "evidence": "A", "flags": [], "review": False},
        "issue_date": {"value": "2026-01-01", "confidence": 0.3, "evidence": "e", "flags": [], "review": True},
        "currency": {"value": "USD", "confidence": 0.3, "evidence": "e", "flags": [], "review": True},
        "line_items": {"value": [], "confidence": 0.3, "evidence": None, "flags": [], "review": True},
    }
    ex = Extraction(document_id=d.id, type=doc_type, model="m", fields=fields, issues=[])
    db.add(ex)
    db.flush()
    its = []
    for f in items:
        it = ReviewItem(document_id=d.id, extraction_id=ex.id, field=f, original=fields[f])
        db.add(it)
        its.append(it)
    db.commit()
    return d, its


def test_review_lists_open_items(client, db_session):
    d, (it,) = _review_setup(db_session)
    j = client.get("/review", params={"document_id": str(d.id)}).json()
    assert len(j) == 1
    assert j[0]["id"] == str(it.id) and j[0]["document_id"] == str(d.id)
    assert j[0]["field"] == "total" and j[0]["doc_type"] == "invoice"
    assert j[0]["original_name"] == "a.pdf" and j[0]["value"] == "10"
    assert j[0]["confidence"] == 0.4 and j[0]["evidence"] == "Total 10"


def test_review_correction_flow(client, db_session):
    d, (it,) = _review_setup(db_session)
    r = client.post(f"/review/{it.id}", json={"value": "1,234.50"}, headers={"X-Reviewer": "ann"})
    assert r.status_code == 200
    db_session.expire_all()
    c = db_session.scalars(select(Correction)).one()
    assert c.field == "total" and c.corrected == {"value": "1234.50"} and c.reviewer == "ann"
    assert c.original["value"] == "10"
    ex = db_session.scalars(select(Extraction)).one()
    t = ex.fields["total"]
    assert t["value"] == "1234.50" and t["confidence"] == 1.0 and "reviewed" in t["flags"] and t["review"] is False
    assert db_session.get(ReviewItem, it.id).status == "done"
    assert db_session.get(Document, d.id).status == "reviewed"
    assert client.get("/review", params={"document_id": str(d.id)}).json() == []


def test_review_document_stays_until_last_item(client, db_session):
    d, (a, b) = _review_setup(db_session, items=("total", "currency"))
    client.post(f"/review/{a.id}", json={"value": "5"})
    db_session.expire_all()
    assert db_session.get(Document, d.id).status == "needs_review"
    client.post(f"/review/{b.id}", json={"value": " eur "})
    db_session.expire_all()
    assert db_session.get(Document, d.id).status == "reviewed"
    assert db_session.scalars(select(Extraction)).one().fields["currency"]["value"] == "EUR"
    assert db_session.scalars(select(Correction)).first().reviewer is None


def test_review_reviewer_truncated(client, db_session):
    _, (it,) = _review_setup(db_session)
    client.post(f"/review/{it.id}", json={"value": "5"}, headers={"X-Reviewer": "r" * 300})
    assert len(db_session.scalars(select(Correction)).one().reviewer) == 128


def test_review_twice_409(client, db_session):
    _, (it,) = _review_setup(db_session)
    assert client.post(f"/review/{it.id}", json={"value": "5"}).status_code == 200
    assert client.post(f"/review/{it.id}", json={"value": "6"}).status_code == 409


def test_review_unknown_404(client):
    assert client.post(f"/review/{uuid.uuid4()}", json={"value": "5"}).status_code == 404
    assert client.post("/review/nope", json={"value": "5"}).status_code == 404


@pytest.mark.parametrize("field,value,stored", [
    ("total", 12.5, "12.5"),
    ("issue_date", "March 3, 2026", "2026-03-03"),
    ("currency", "usd", "USD"),
    ("line_items", [{"description": "Widget", "quantity": "2", "unit_price": "1.5", "amount": "3"}], None),
])
def test_review_coercion_ok(client, db_session, field, value, stored):
    _, (it,) = _review_setup(db_session, items=(field,))
    r = client.post(f"/review/{it.id}", json={"value": value})
    assert r.status_code == 200, r.text
    db_session.expire_all()
    got = db_session.scalars(select(Extraction)).one().fields[field]
    if field == "line_items":
        row = got["value"][0]
        assert row["amount"] == {"value": "3", "confidence": 1.0, "evidence": None, "flags": ["reviewed"], "review": False}
        assert row["description"]["value"] == "Widget" and row["quantity"]["value"] == "2"
    else:
        assert got["value"] == stored


@pytest.mark.parametrize("field,value", [
    ("total", "10 or 20"), ("total", "1e5"), ("currency", "ZZZ"), ("line_items", [{"description": "a\x00b", "amount": "1"}]),
    ("total", "abc"), ("total", ""), ("total", True), ("issue_date", "garbage"), ("issue_date", 5),
    ("currency", "US"), ("currency", "12$"), ("line_items", "x"), ("line_items", [{"bogus": 1}]),
    ("line_items", [{"description": "x"}]), ("line_items", [1]),
])
def test_review_coercion_invalid_422(client, db_session, field, value):
    d, (it,) = _review_setup(db_session, items=(field,))
    r = client.post(f"/review/{it.id}", json={"value": value})
    assert r.status_code == 422 and isinstance(r.json()["detail"], str)
    assert db_session.get(ReviewItem, it.id).status == "open"
    assert db_session.query(Correction).count() == 0


def test_review_agreement_kinds(client, db_session):
    fields = {
        "parties": {"value": ["A"], "confidence": 0.2, "evidence": None, "flags": [], "review": True},
        "auto_renew": {"value": None, "confidence": 0.2, "evidence": None, "flags": [], "review": True},
        "term": {"value": None, "confidence": 0.2, "evidence": None, "flags": [], "review": True},
    }
    d, items = _review_setup(db_session, "agreement", fields, ("parties", "auto_renew", "term"))
    a, b, c = items
    assert client.post(f"/review/{a.id}", json={"value": "A"}).status_code == 422
    assert client.post(f"/review/{a.id}", json={"value": []}).status_code == 422  # required
    assert client.post(f"/review/{a.id}", json={"value": ["A", "B"]}).status_code == 200
    assert client.post(f"/review/{b.id}", json={"value": "yes"}).status_code == 422
    assert client.post(f"/review/{b.id}", json={"value": False}).status_code == 200
    assert client.post(f"/review/{c.id}", json={"value": "  12 months "}).status_code == 200
    db_session.expire_all()
    f = db_session.scalars(select(Extraction)).one().fields
    assert f["parties"]["value"] == ["A", "B"] and f["auto_renew"]["value"] is False and f["term"]["value"] == "12 months"


def test_review_rate_limited(client, db_session):
    _, (it,) = _review_setup(db_session)
    client.app.state.limiter = RateLimiter(1)
    assert client.post(f"/review/{it.id}", json={"value": "abc"}).status_code == 422
    assert client.post(f"/review/{it.id}", json={"value": "5"}).status_code == 429


def test_validation_error_does_not_echo(client):
    r = client.post("/documents")
    assert r.status_code == 422 and isinstance(r.json()["detail"], str)


def test_queue_full_503_but_duplicates_free(client, db_session, delay, text_pdf, png_bytes, monkeypatch):
    monkeypatch.setattr(get_settings(), "max_pending_runs", 1)
    first = _upload(client, text_pdf)
    assert first.status_code == 202
    dup = _upload(client, text_pdf)
    assert dup.status_code == 200 and dup.json()["duplicate"] is True
    r = _upload(client, png_bytes)
    assert r.status_code == 503 and r.json() == {"detail": "queue_full"}
    assert delay.call_count == 1


def test_review_409_without_extraction(client, db_session):
    d = _doc(db_session, type="invoice", status="needs_review")
    it = ReviewItem(document_id=d.id, field="total", original={"value": "1"})
    db_session.add(it)
    db_session.commit()
    assert client.post(f"/review/{it.id}", json={"value": "5"}).status_code == 409


@pytest.mark.parametrize("field,value", [
    ("total", "1" * 33), ("currency", "x" * 501),
    ("line_items", [{"description": "d", "amount": "1"}] * 201),
    ("line_items", [{"description": "d" * 501, "amount": "1"}]),
])
def test_review_input_bounds_422(client, db_session, field, value):
    _, (it,) = _review_setup(db_session, items=(field,))
    assert client.post(f"/review/{it.id}", json={"value": value}).status_code == 422


def test_review_str_bound(client, db_session):
    fields = {"term": {"value": None, "confidence": 0.2, "evidence": None, "flags": [], "review": True}}
    _, (it,) = _review_setup(db_session, "agreement", fields, ("term",))
    assert client.post(f"/review/{it.id}", json={"value": "x" * 501}).status_code == 422
    assert client.post(f"/review/{it.id}", json={"value": "x" * 500}).status_code == 200


def test_file_and_500_headers(client, text_pdf):
    i = _upload(client, text_pdf).json()["id"]
    assert client.get(f"/documents/{i}/file").headers["cache-control"] == "no-store"

    def boom():
        raise RuntimeError("secret")

    client.app.dependency_overrides[api_main.get_session] = boom
    r = TestClient(client.app, raise_server_exceptions=False).get("/status")
    assert r.status_code == 500 and "secret" not in r.text
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["cache-control"] == "no-store"


def test_concurrent_reviews_on_one_document(db_session, _migrated_engine, delay, store, monkeypatch):
    import threading
    from sqlalchemy.orm import Session as S

    d, (a, b) = _review_setup(db_session, items=("total", "currency"))
    doc_id, jobs = str(d.id), [(str(a.id), "5"), (str(b.id), "eur")]  # plain values only
    app = api_main.create_app()
    app.state.limiter = RateLimiter(1000)

    def sess():
        with S(_migrated_engine) as s:
            yield s

    app.dependency_overrides[api_main.get_session] = sess

    # Both requests are held right after reading the extraction fields. Without the document
    # row lock both arrive here and the second write loses the first; with it the second request
    # is blocked on the lock, so the first times out the barrier and carries on.
    gate = threading.Barrier(2, timeout=1.5)
    real_flag = api_main.flag_modified

    def gated(obj, key):
        try:
            gate.wait()
        except threading.BrokenBarrierError:
            pass
        real_flag(obj, key)

    monkeypatch.setattr(api_main, "flag_modified", gated)
    results = []

    def go(item_id, value):
        with TestClient(app) as c:
            results.append(c.post(f"/review/{item_id}", json={"value": value}).status_code)

    ts = [threading.Thread(target=go, args=j) for j in jobs]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert results == [200, 200]
    db_session.expire_all()
    assert db_session.query(Correction).count() == 2
    f = db_session.scalars(select(Extraction)).one().fields
    assert f["total"]["value"] == "5" and f["currency"]["value"] == "EUR"
    assert db_session.get(Document, uuid.UUID(doc_id)).status == "reviewed"


def test_lifespan_logs_error_for_unpriced_model(monkeypatch, caplog):
    import logging

    from fastapi.testclient import TestClient

    from app.api import main as api_main
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "haiku_model", "claude-unknown-9")
    with caplog.at_level(logging.ERROR):
        with TestClient(api_main.create_app()):
            pass
    assert "claude-unknown-9" in caplog.text


@pytest.mark.parametrize("value,status,stored", [
    ("03/04/2026", 422, None),
    ("2026-04-03", 200, "2026-04-03"),
    ("31.12.2026", 200, "2026-12-31"),
    ("2026-04-13", 200, "2026-04-13"),
    ("1850-01-01", 422, None),
    ("2300-01-01", 422, None),
])
def test_review_date_ambiguity_and_plausibility(client, db_session, value, status, stored):
    _, (it,) = _review_setup(db_session, items=("issue_date",))
    r = client.post(f"/review/{it.id}", json={"value": value})
    assert r.status_code == status, r.text
    if status == 422:
        assert r.json()["detail"] in ("Ambiguous date; use YYYY-MM-DD.", "Not a valid date.")
        assert db_session.query(Correction).count() == 0
        assert db_session.get(ReviewItem, it.id).status == "open"
    else:
        db_session.expire_all()
        assert db_session.scalars(select(Extraction)).one().fields["issue_date"]["value"] == stored


def test_ambiguous_review_date_message(client, db_session):
    _, (it,) = _review_setup(db_session, items=("issue_date",))
    r = client.post(f"/review/{it.id}", json={"value": "03/04/2026"})
    assert r.json()["detail"] == "Ambiguous date; use YYYY-MM-DD."


def test_review_clears_stale_evidence_and_keeps_reviewed_flag(client, db_session):
    _, (it,) = _review_setup(db_session)
    assert client.post(f"/review/{it.id}", json={"value": "99"}).status_code == 200
    db_session.expire_all()
    t = db_session.scalars(select(Extraction)).one().fields["total"]
    assert t["evidence"] is None and t["flags"] == ["reviewed"] and t["value"] == "99"


def test_submit_review_stamps_status_changed_at_when_last_item_closes(client, db_session):
    d = _doc(db_session, type="invoice", status="needs_review", pages=1)
    ex = Extraction(id=uuid.uuid4(), document_id=d.id, type="invoice", model="m", fields={"vendor": {"value": "A"}}, issues=[])
    item = ReviewItem(document_id=d.id, extraction_id=ex.id, field="vendor", original={"value": "A"})
    db_session.add(ex)
    db_session.add(item)
    db_session.commit()
    before = datetime.now(UTC)
    assert client.post(f"/review/{item.id}", json={"value": "B"}).json()["document_status"] == "reviewed"
    db_session.expire_all()
    assert db_session.get(Document, d.id).status_changed_at >= before


# ---- daily allowance per address ---------------------------------------------


def test_daily_upload_limit_counts_only_new_documents(client, text_pdf, png_bytes, jpeg_bytes):
    client.app.state.daily_limiter = RateLimiter(2, window=86400)
    assert _upload(client, b"junk").status_code == 415  # rejected files are free
    assert _upload(client, text_pdf).status_code == 202
    assert _upload(client, text_pdf).status_code == 200  # duplicates are free
    assert _upload(client, png_bytes).status_code == 202
    r = _upload(client, jpeg_bytes)
    assert r.status_code == 429 and r.json()["detail"] == "Daily upload limit reached for this demo."
    assert int(r.headers["retry-after"]) > 3600


# ---- each visitor sees only their own documents ------------------------------


def test_same_file_from_two_visitors_is_two_documents(client, db_session, text_pdf):
    a = _upload(client, text_pdf, "a-private-name.pdf", headers={"X-Visitor": "visitor-a"})
    b = _upload(client, text_pdf, "b.pdf", headers={"X-Visitor": "visitor-b"})
    again = _upload(client, text_pdf, headers={"X-Visitor": "visitor-a"})
    assert (a.status_code, b.status_code, again.status_code) == (202, 202, 200)
    assert a.json()["id"] != b.json()["id"] and again.json()["id"] == a.json()["id"]
    assert client.get(f"/documents/{b.json()['id']}").json()["original_name"] == "b.pdf"


def test_review_lists_only_the_documents_asked_for(client, db_session):
    mine = _doc(db_session, type="invoice", status="needs_review")
    other = _doc(db_session, type="invoice", status="needs_review")
    for d in (mine, other):
        ex = Extraction(id=uuid.uuid4(), document_id=d.id, type="invoice", model="m", fields={}, issues=[])
        db_session.add(ex)
        db_session.add(ReviewItem(document_id=d.id, extraction_id=ex.id, field="total", original={"value": "1"}, status="open"))
    db_session.commit()
    assert client.get("/review").json() == []
    got = client.get("/review", params={"document_id": [str(mine.id), str(uuid.uuid4())]}).json()
    assert [i["document_id"] for i in got] == [str(mine.id)]
    assert client.get("/review", params={"document_id": "nope"}).status_code == 404
    assert client.get("/review", params={"document_id": [str(uuid.uuid4())] * 101}).status_code == 422


@pytest.mark.parametrize("value", ["a\x00b", "a\ud800b", "a\x1bb"])
def test_review_text_that_cannot_be_stored_is_refused(client, db_session, value):
    import json

    fields = {"term": {"value": None, "confidence": 0.2, "evidence": None, "flags": [], "review": True}}
    _, (it,) = _review_setup(db_session, "agreement", fields, ("term",))
    r = client.post(f"/review/{it.id}", content=json.dumps({"value": value}), headers={"content-type": "application/json"})
    assert r.status_code == 422 and r.json()["detail"] == "Value contains unsupported characters."
    assert client.post(f"/review/{it.id}", json={"value": "two\nlines, ünïcode"}).status_code == 200


@pytest.mark.parametrize("value,stored", [("$1,234.50", "1234.50"), ("EUR 1.234,50", "1234.50"), ("-5", "-5"), ("40 USD", "40")])
def test_review_amount_formats_still_accepted(client, db_session, value, stored):
    _, (it,) = _review_setup(db_session)
    assert client.post(f"/review/{it.id}", json={"value": value}).status_code == 200
    db_session.expire_all()
    assert db_session.scalars(select(Extraction)).one().fields["total"]["value"] == stored


def test_database_errors_do_not_log_values():
    from app.db import engine

    assert engine.hide_parameters is True  # document text and corrections are parameters


# ---- several documents in one file -----------------------------------------


def _two_receipts(db):
    """A file with two receipts on pages 2 and 3; both totals wait for review."""
    d = _doc(db, type="receipt", status="needs_review", pages=3, page_report=[
        {"page": 1, "outcome": "skipped", "type": None},
        {"page": 2, "outcome": "read", "type": "receipt"}, {"page": 3, "outcome": "read", "type": "receipt"},
    ])
    items = []
    for position, total in ((1, "30"), (0, "12")):  # stored out of order on purpose
        fields = {"total": {"value": total, "confidence": 0.4, "evidence": None, "flags": [], "review": True}}
        ex = Extraction(document_id=d.id, type="receipt", pages=[position + 2], position=position, model="m", fields=fields, issues=[])
        db.add(ex)
        db.flush()
        items.insert(0, ReviewItem(document_id=d.id, extraction_id=ex.id, field="total", original=fields["total"]))
    db.add_all(items)
    db.commit()
    return d, items


def test_document_lists_each_document_of_the_file_in_page_order(client, db_session):
    d, _ = _two_receipts(db_session)
    j = client.get(f"/documents/{d.id}").json()
    assert [(e["type"], e["pages"], e["fields"]["total"]["value"]) for e in j["extractions"]] == [
        ("receipt", [2], "12"), ("receipt", [3], "30"),
    ]
    assert j["page_report"][0] == {"page": 1, "outcome": "skipped", "type": None}


def test_review_items_say_which_pages_they_belong_to(client, db_session):
    d, _ = _two_receipts(db_session)
    j = client.get("/review", params={"document_id": str(d.id)}).json()
    assert [(i["doc_type"], i["pages"], i["value"]) for i in j] == [("receipt", [2], "12"), ("receipt", [3], "30")]
    assert len({i["extraction_id"] for i in j}) == 2


def test_a_correction_changes_only_its_own_receipt(client, db_session):
    d, (first, second) = _two_receipts(db_session)
    r = client.post(f"/review/{second.id}", json={"value": "31"})
    assert r.status_code == 200 and r.json()["document_status"] == "needs_review"
    db_session.expire_all()
    totals = [e["fields"]["total"]["value"] for e in client.get(f"/documents/{d.id}").json()["extractions"]]
    assert totals == ["12", "31"]
    assert db_session.scalars(select(Correction)).one().extraction_id == second.extraction_id
    assert client.post(f"/review/{first.id}", json={"value": "12"}).json()["document_status"] == "reviewed"


def test_review_uses_the_type_of_the_document_not_of_the_file(client, db_session):
    d, (item, _) = _two_receipts(db_session)
    d.type = None  # an invoice and a receipt in one file
    db_session.commit()
    assert client.post(f"/review/{item.id}", json={"value": "abc"}).status_code == 422
    assert client.post(f"/review/{item.id}", json={"value": "12"}).status_code == 200
