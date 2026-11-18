import pytest


@pytest.fixture
def db_session():
    """DB session; truncates all ORM tables before each test.

    Skips cleanly until the ORM models and tables exist (task 3).
    """
    try:
        from sqlalchemy import inspect, text

        from app.db import Base, engine
    except ImportError:
        pytest.skip("app.db not implemented yet")
    from sqlalchemy.orm import Session

    try:
        existing = set(inspect(engine).get_table_names())
    except Exception as exc:  # DB unreachable
        pytest.skip(f"database unavailable: {exc}")
    tables = [t.name for t in Base.metadata.sorted_tables]
    if not tables or not set(tables) <= existing:
        pytest.skip("database tables do not exist yet")
    with Session(engine) as session:
        names = ", ".join(f'"{t}"' for t in tables)
        session.execute(text(f"TRUNCATE {names} RESTART IDENTITY CASCADE"))
        session.commit()
        yield session
