"""Shared pytest fixtures for CricWAR backend and ETL tests."""

from __future__ import annotations

from collections.abc import Iterator

import duckdb
import pytest
from sqlalchemy.orm import Session

from backend.app.db.duckdb_client import apply_migrations, connect_duckdb
from backend.app.db.metadata_db import (
    create_metadata_engine,
    create_session_factory,
    init_metadata_db,
)
from etl.entity_resolution.register_loader import seed_standard_teams


@pytest.fixture()
def duckdb_conn() -> Iterator[duckdb.DuckDBPyConnection]:
    """Fresh in-memory DuckDB connection with core schema and standard teams seeded."""
    conn = connect_duckdb(":memory:")
    apply_migrations(conn)
    seed_standard_teams(conn)
    try:
        yield conn
    finally:
        conn.close()


@pytest.fixture()
def metadata_session() -> Iterator[Session]:
    """Fresh in-memory SQLite SQLAlchemy session with metadata tables initialized."""
    engine = create_metadata_engine("sqlite:///:memory:")
    init_metadata_db(engine)
    session_factory = create_session_factory(engine)
    session = session_factory()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()
