"""Player Directory, Profile, Splits, and Appearances REST endpoints."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request

from backend.app.db.duckdb_client import request_duckdb_session
from backend.app.schemas.query import DrilldownResponse
from backend.app.services.player_service import (
    PlayerFilterParams,
    get_player_appearances,
    get_player_profile,
    get_player_splits,
    list_players_directory,
)

router = APIRouter(prefix="/players", tags=["players"])


def _ensure_db(request: Request) -> Path | str:
    duckdb_path = request.app.state.settings.duckdb_path
    if str(duckdb_path) != ":memory:" and not Path(duckdb_path).exists():
        raise HTTPException(
            status_code=503,
            detail="Analytical database is not initialized. Run `cricwar-etl init-db` first.",
        )
    return duckdb_path


@router.get("")
def list_players(
    request: Request,
    q: str = Query("", max_length=100, description="Name substring search"),
    format: str | None = Query(None, description="Optional format filter (TEST, ODI, T20I, FRANCHISE_T20)"),
    sort_by: Literal["matches", "runs", "wickets", "name"] = Query("matches"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    """Searchable, paginated directory of players across 1877–present."""
    _ensure_db(request)
    with request_duckdb_session(request) as conn:
        return list_players_directory(
            conn, q=q, format_filter=format, sort_by=sort_by, limit=limit, offset=offset
        )


@router.get("/{player_id}/profile")
def player_profile(
    player_id: str,
    request: Request,
    format: str | None = Query(None),
    year_min: int | None = Query(None),
    year_max: int | None = Query(None),
    opposition_id: str | None = Query(None),
    host_country: str | None = Query(None),
    home_away_neutral: str | None = Query(None),
    powerplay_filter: str | None = Query(None),
    over_min: int | None = Query(None, ge=1, le=200),
    over_max: int | None = Query(None, ge=1, le=200),
) -> dict[str, Any]:
    """Player biography, format career table, and dynamically filtered KPI cards."""
    _ensure_db(request)
    filters = PlayerFilterParams(
        format=format,
        year_min=year_min,
        year_max=year_max,
        opposition_id=opposition_id,
        host_country=host_country,
        home_away_neutral=home_away_neutral,
        powerplay_filter=powerplay_filter,
        over_min=over_min,
        over_max=over_max,
    )
    with request_duckdb_session(request) as conn:
        result = get_player_profile(conn, player_id, filters)
    if result is None:
        raise HTTPException(status_code=404, detail=f"Player {player_id!r} not found.")
    return result


@router.get("/{player_id}/splits")
def player_splits(
    player_id: str,
    request: Request,
    discipline: Literal["batting", "bowling"] = Query("batting"),
    format: str | None = Query(None),
    year_min: int | None = Query(None),
    year_max: int | None = Query(None),
    opposition_id: str | None = Query(None),
    host_country: str | None = Query(None),
    home_away_neutral: str | None = Query(None),
    powerplay_filter: str | None = Query(None),
    over_min: int | None = Query(None, ge=1, le=200),
    over_max: int | None = Query(None, ge=1, le=200),
) -> dict[str, Any]:
    """Multi-dimensional career splits (Year, Country, Opposition, Home/Away, Position/Role, Phase)."""
    _ensure_db(request)
    filters = PlayerFilterParams(
        format=format,
        year_min=year_min,
        year_max=year_max,
        opposition_id=opposition_id,
        host_country=host_country,
        home_away_neutral=home_away_neutral,
        powerplay_filter=powerplay_filter,
        over_min=over_min,
        over_max=over_max,
    )
    with request_duckdb_session(request) as conn:
        exists = conn.execute("SELECT 1 FROM players WHERE player_id = ?", [player_id]).fetchone()
        if exists is None:
            raise HTTPException(status_code=404, detail=f"Player {player_id!r} not found.")
        return get_player_splits(conn, player_id, discipline, filters)


@router.get("/{player_id}/appearances", response_model=DrilldownResponse)
def player_appearances(
    player_id: str,
    request: Request,
    discipline: Literal["batting", "bowling"] = Query("batting"),
    format: str | None = Query(None),
    year_min: int | None = Query(None),
    year_max: int | None = Query(None),
    opposition_id: str | None = Query(None),
    host_country: str | None = Query(None),
    home_away_neutral: str | None = Query(None),
    powerplay_filter: str | None = Query(None),
    over_min: int | None = Query(None, ge=1, le=200),
    over_max: int | None = Query(None, ge=1, le=200),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> DrilldownResponse:
    """Filterable, paginated appearance log with direct ESPNcricinfo match links."""
    _ensure_db(request)
    filters = PlayerFilterParams(
        format=format,
        year_min=year_min,
        year_max=year_max,
        opposition_id=opposition_id,
        host_country=host_country,
        home_away_neutral=home_away_neutral,
        powerplay_filter=powerplay_filter,
        over_min=over_min,
        over_max=over_max,
    )
    with request_duckdb_session(request) as conn:
        exists = conn.execute("SELECT 1 FROM players WHERE player_id = ?", [player_id]).fetchone()
        if exists is None:
            raise HTTPException(status_code=404, detail=f"Player {player_id!r} not found.")
        return get_player_appearances(
            conn, player_id, discipline, filters, limit=limit, offset=offset
        )
