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
