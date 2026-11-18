import os

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from dbutil import alembic_upgrade, ensure_database, unavailable

# Tests never touch the app database: point every Settings consumer at the
# dedicated test database before any app module reads settings.
APP_DATABASE_URL = Settings().database_url  # captured before the override below
TEST_DATABASE_URL = Settings().test_database_url
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
get_settings.cache_clear()


def engine_db_name(engine) -> str:
    return engine.url.database


@pytest.fixture(scope="session")
def _migrated_engine():
    try:
        ensure_database(TEST_DATABASE_URL)
    except Exception as exc:  # DB unreachable
        unavailable(f"database unavailable: {exc}")
    alembic_upgrade(TEST_DATABASE_URL)
    from app.db import engine

    yield engine
    engine.dispose()


@pytest.fixture
def db_session(_migrated_engine):
    """Session on the migrated test database; ORM tables truncated before each test."""
    from app.db import Base

    name = engine_db_name(_migrated_engine)
    assert name.endswith("_test"), f"refusing to truncate non-test database {name!r}"
    assert name != make_url(APP_DATABASE_URL).database, "test database equals the app database"
    tables = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
    with Session(_migrated_engine) as session:
        session.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
        session.commit()
        yield session


# ---- in-memory document fixtures (built with PyMuPDF; no binaries committed) ----
import pymupdf  # noqa: E402

_LONG_TEXT = "Invoice number 12345 issued to Acme Corporation for services rendered."


def _png_bytes(size: int = 64) -> bytes:
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, size, size), False)
    pix.set_rect(pix.irect, (200, 30, 30))
    return pix.tobytes("png")


def _text_page(doc, text: str = _LONG_TEXT) -> None:
    doc.new_page().insert_text((72, 72), text)


def _image_page(doc) -> None:
    page = doc.new_page()
    page.insert_image(pymupdf.Rect(50, 50, 300, 300), stream=_png_bytes())


@pytest.fixture
def text_pdf() -> bytes:
    doc = pymupdf.open()
    _text_page(doc)
    _text_page(doc)
    return doc.tobytes()


@pytest.fixture
def image_pdf() -> bytes:
    doc = pymupdf.open()
    _image_page(doc)
    return doc.tobytes()


@pytest.fixture
def mixed_pdf() -> bytes:
    doc = pymupdf.open()
    _text_page(doc)
    _image_page(doc)
    return doc.tobytes()


@pytest.fixture
def blank_page_pdf() -> bytes:
    doc = pymupdf.open()
    doc.new_page()
    return doc.tobytes()


@pytest.fixture
def encrypted_pdf() -> bytes:
    doc = pymupdf.open()
    _text_page(doc)
    return doc.tobytes(
        encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="user"
    )


@pytest.fixture
def zero_page_pdf() -> bytes:
    # PyMuPDF refuses to save a zero-page document, so hand-write a minimal one.
    return (
        b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
        b"2 0 obj<</Type/Pages/Kids[]/Count 0>>endobj\n"
        b"trailer<</Root 1 0 R/Size 3>>\n%%EOF\n"
    )


@pytest.fixture
def png_bytes() -> bytes:
    return _png_bytes()


@pytest.fixture
def jpeg_bytes() -> bytes:
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 64, 64), False)
    pix.set_rect(pix.irect, (30, 30, 200))
    return pix.tobytes("jpeg")
