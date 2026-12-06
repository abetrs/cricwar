"""Re-export shared DuckDB and metadata fixtures for ETL test suite."""

from backend.tests.conftest import duckdb_conn, metadata_session

__all__ = ["duckdb_conn", "metadata_session"]
