"""Analytical Query & SQL Preview REST endpoints."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

from backend.app.db.duckdb_client import request_duckdb_session
from backend.app.query_engine.ast_validator import QueryValidationError
from backend.app.query_engine.executor import (
    execute_drilldown,
    execute_query,
    preview_query_sql,
)
from backend.app.schemas.query import (
    DrilldownRequest,
    DrilldownResponse,
    QueryRequest,
    QueryResponse,
    SQLPreviewResponse,
)

router = APIRouter(prefix="/query", tags=["query"])


@router.post("", response_model=QueryResponse)
def run_analytical_query(payload: QueryRequest, request: Request) -> QueryResponse:
    """Execute a dynamic analytical query against DuckDB."""
    settings = request.app.state.settings
    duckdb_path = settings.duckdb_path
    if str(duckdb_path) != ":memory:" and not Path(duckdb_path).exists():
        raise HTTPException(
            status_code=503,
            detail="Analytical database is not initialized. Run `cricwar-etl init-db` first.",
        )

    try:
        with request_duckdb_session(request) as conn:
            return execute_query(conn, payload)
    except QueryValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/sql-preview", response_model=SQLPreviewResponse)
def get_sql_preview(payload: QueryRequest) -> SQLPreviewResponse:
    """Validate and compile a QueryRequest into parameterized DuckDB SQL without executing."""
    try:
        return preview_query_sql(payload)
    except QueryValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/drilldown", response_model=DrilldownResponse)
def run_drilldown(payload: DrilldownRequest, request: Request) -> DrilldownResponse:
    """Resolve any aggregated stat cell or chart mark to its contributing matches & innings."""
    settings = request.app.state.settings
    duckdb_path = settings.duckdb_path
    if str(duckdb_path) != ":memory:" and not Path(duckdb_path).exists():
        raise HTTPException(
            status_code=503,
            detail="Analytical database is not initialized. Run `cricwar-etl init-db` first.",
        )

    try:
        with request_duckdb_session(request) as conn:
            return execute_drilldown(conn, payload)
    except QueryValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
