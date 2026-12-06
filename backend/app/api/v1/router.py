"""API v1 router mounting health, query, metadata, and review-queue routes."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request

from backend.app.api.v1.metadata import router as metadata_router
from backend.app.api.v1.players import router as players_router
from backend.app.api.v1.query import router as query_router
from backend.app.api.v1.review import router as review_router
from backend.app.db.duckdb_client import (
    duckdb_session,
    get_table_counts,
    verify_referential_integrity,
)
from backend.app.db.metadata_db import get_metadata_summary

api_v1_router = APIRouter(prefix="/api/v1", tags=["v1"])
api_v1_router.include_router(query_router)
api_v1_router.include_router(players_router)
api_v1_router.include_router(metadata_router)
api_v1_router.include_router(review_router)


@api_v1_router.get("/health")
def health_check(request: Request) -> dict[str, Any]:
    """Report DuckDB analytical store & SQLite metadata store readiness and row counts."""
    settings = request.app.state.settings
    session_factory = request.app.state.metadata_session_factory

    duckdb_path = settings.duckdb_path
    duckdb_info: dict[str, Any] = {
        "ready": False,
        "path": str(duckdb_path),
        "table_counts": {},
        "integrity_violations": [],
    }

    if str(duckdb_path) == ":memory:" or Path(duckdb_path).exists():
        try:
            with duckdb_session(duckdb_path, read_only=True) as conn:
                counts = get_table_counts(conn)
                missing_tables = [t for t, c in counts.items() if c < 0]
                violations = [] if missing_tables else verify_referential_integrity(conn)
                duckdb_info = {
                    "ready": len(missing_tables) == 0,
                    "path": str(duckdb_path),
                    "table_counts": counts,
                    "integrity_violations": violations,
                }
        except Exception as exc:
            duckdb_info["error"] = str(exc)
    else:
        duckdb_info["error"] = "DuckDB database not initialized. Run `cricwar-etl init-db`."

    metadata_info: dict[str, Any] = {"ready": False}
    try:
        with session_factory() as session:
            summary = get_metadata_summary(session)
            metadata_info = {"ready": True, **summary}
    except Exception as exc:
        metadata_info["error"] = str(exc)

    overall_ok = (
        duckdb_info["ready"]
        and metadata_info["ready"]
        and len(duckdb_info.get("integrity_violations", [])) == 0
    )
    return {
        "status": "ok" if overall_ok else "degraded",
        "duckdb": duckdb_info,
        "metadata": metadata_info,
    }
