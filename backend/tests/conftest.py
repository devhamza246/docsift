import os

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from dbutil import alembic_upgrade, ensure_database

# Tests never touch the app database: point every Settings consumer at the
# dedicated test database before any app module reads settings.
TEST_DATABASE_URL = Settings().test_database_url
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
get_settings.cache_clear()


@pytest.fixture(scope="session")
def _migrated_engine():
    try:
        ensure_database(TEST_DATABASE_URL)
    except Exception as exc:  # DB unreachable
        pytest.skip(f"database unavailable: {exc}")
    alembic_upgrade(TEST_DATABASE_URL)
    from app.db import engine

    yield engine
    engine.dispose()


@pytest.fixture
def db_session(_migrated_engine):
    """Session on the migrated test database; ORM tables truncated before each test."""
    from app.db import Base

    tables = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
    with Session(_migrated_engine) as session:
        session.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
        session.commit()
        yield session
