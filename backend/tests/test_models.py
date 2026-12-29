from decimal import Decimal

import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError

from app.models import Document, Usage
from conftest import TEST_DATABASE_URL
from dbutil import alembic_upgrade, drop_database, ensure_database, unavailable

TABLES = {"documents", "extractions", "review_items", "corrections", "usage", "spend_days"}


def test_migration_creates_all_tables():
    url = make_url(TEST_DATABASE_URL).set(database="docsift_migtest").render_as_string(False)
    try:
        ensure_database(url)
    except Exception as exc:
        unavailable(f"database unavailable: {exc}")
    try:
        alembic_upgrade(url)
        eng = create_engine(url)
        names = set(inspect(eng).get_table_names())
        eng.dispose()
    finally:
        drop_database(url)
    assert TABLES <= names
    assert "alembic_version" in names
    assert len(TABLES) == 6  # plus alembic_version = the seven tables


def test_document_default_status_is_queued(db_session):
    doc = Document(s3_key="k", sha256="x" * 64, original_name="a.pdf")
    db_session.add(doc)
    db_session.commit()
    db_session.refresh(doc)
    assert doc.status == "queued"
    assert doc.id is not None
    assert doc.type is None
    assert doc.is_scanned is False
    assert doc.created_at is not None


def test_document_rejects_bad_status_and_type(db_session):
    db_session.add(Document(s3_key="k", sha256="x", original_name="a", status="bogus"))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()
    db_session.add(Document(s3_key="k", sha256="x", original_name="a", type="memo"))
    with pytest.raises(IntegrityError):
        db_session.commit()


def test_usage_cost_roundtrips_as_decimal(db_session):
    doc = Document(s3_key="k", sha256="x", original_name="a.pdf")
    db_session.add(doc)
    db_session.flush()
    db_session.add(
        Usage(
            document_id=doc.id, stage="extract", model="m", input_tokens=10,
            output_tokens=5, cost_usd=Decimal("0.012345"), latency_ms=120,
        )
    )
    db_session.commit()
    db_session.expire_all()
    row = db_session.query(Usage).one()
    assert isinstance(row.cost_usd, Decimal)
    assert row.cost_usd == Decimal("0.012345")


def test_session_scope_commits():
    from app.db import session_scope

    with session_scope() as s:
        assert s.bind.url.database == make_url(TEST_DATABASE_URL).database


def test_migration_0002_downgrade_upgrade_round_trip():
    from alembic import command
    from alembic.config import Config
    from dbutil import BACKEND_DIR

    url = make_url(TEST_DATABASE_URL).set(database="docsift_migtest2").render_as_string(False)
    try:
        ensure_database(url)
    except Exception as exc:
        unavailable(f"database unavailable: {exc}")
    try:
        alembic_upgrade(url)
        cfg = Config(str(BACKEND_DIR / "alembic.ini"))
        cfg.set_main_option("script_location", str(BACKEND_DIR / "app" / "migrations"))
        cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))

        def state():
            eng = create_engine(url)
            insp = inspect(eng)
            out = (
                "reviewer" in {c["name"] for c in insp.get_columns("corrections")},
                "uq_documents_sha256_active" in {i["name"] for i in insp.get_indexes("documents")},
            )
            eng.dispose()
            return out

        assert state() == (True, True)
        command.downgrade(cfg, "0001")
        assert state() == (False, False)
        command.upgrade(cfg, "head")
        assert state() == (True, True)
    finally:
        drop_database(url)


def test_models_match_migrations_no_drift():
    """alembic autogenerate against a freshly migrated database must find nothing to change."""
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    from app.db import Base

    url = make_url(TEST_DATABASE_URL).set(database="docsift_migtest3").render_as_string(False)
    try:
        ensure_database(url)
    except Exception as exc:
        unavailable(f"database unavailable: {exc}")
    try:
        alembic_upgrade(url)
        eng = create_engine(url)
        try:
            with eng.connect() as conn:
                diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
        finally:
            eng.dispose()
        assert diff == []
    finally:
        drop_database(url)


def test_migration_0004_fills_in_existing_documents_and_can_be_undone():
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import text
    from dbutil import BACKEND_DIR

    url = make_url(TEST_DATABASE_URL).set(database="docsift_migtest4").render_as_string(False)
    try:
        ensure_database(url)
    except Exception as exc:
        unavailable(f"database unavailable: {exc}")
    try:
        cfg = Config(str(BACKEND_DIR / "alembic.ini"))
        cfg.set_main_option("script_location", str(BACKEND_DIR / "app" / "migrations"))
        cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
        command.upgrade(cfg, "0003")
        eng = create_engine(url)
        doc, ext, item, fix = (f"00000000-0000-0000-0000-00000000000{i}" for i in range(1, 5))
        with eng.begin() as c:
            c.execute(text(
                "INSERT INTO documents (id, type, status, s3_key, sha256, original_name)"
                f" VALUES ('{doc}', 'invoice', 'needs_review', 'k', 'x', 'a.pdf')"))
            c.execute(text(
                "INSERT INTO extractions (id, document_id, model, fields, issues)"
                f" VALUES ('{ext}', '{doc}', 'm', '{{}}', '[]')"))
            c.execute(text(f"INSERT INTO review_items (id, document_id, field) VALUES ('{item}', '{doc}', 'total')"))
            c.execute(text(f"INSERT INTO corrections (id, document_id, field) VALUES ('{fix}', '{doc}', 'total')"))
        command.upgrade(cfg, "head")
        with eng.connect() as c:
            assert c.execute(text("SELECT type, pages, position FROM extractions")).one() == ("invoice", None, 0)
            assert str(c.scalar(text("SELECT extraction_id FROM review_items"))) == ext
            assert str(c.scalar(text("SELECT extraction_id FROM corrections"))) == ext
            assert c.scalar(text("SELECT page_report FROM documents")) is None
        command.downgrade(cfg, "0003")
        assert "page_report" not in {c["name"] for c in inspect(eng).get_columns("documents")}
        with eng.connect() as c:
            assert c.scalar(text("SELECT count(*) FROM review_items")) == 1
        eng.dispose()
    finally:
        drop_database(url)
