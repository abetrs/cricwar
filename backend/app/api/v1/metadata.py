"""Metadata catalog and entity autocomplete search endpoints."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request

from backend.app.db.duckdb_client import request_duckdb_session
from backend.app.query_engine.glossary import METRICS_GLOSSARY
from backend.app.query_engine.registry import (
    BASE_METRICS,
    CANONICAL_COMPETITION_SQL,
    COMPETITION_SEARCH_ALIASES,
    DEFAULT_METRICS_BY_DOMAIN,
    FILTER_FIELDS,
    GROUP_BY_DIMENSIONS,
)

router = APIRouter(prefix="/metadata", tags=["metadata"])

EntitySearchType = Literal[
    "player", "team", "venue", "series", "competition", "host_country", "season"
]


@router.get("/dimensions")
def list_dimensions() -> dict[str, Any]:
    """Return the complete allowlisted catalog of filters, group-by dimensions, and base metrics."""
    return {
        "filters": [
            {
                "key": spec.key,
                "label": spec.label,
                "category": spec.category,
                "value_type": spec.value_type,
                "description": spec.description,
                "allowed_values": list(spec.allowed_values),
                "ball_by_ball_only_for_batting": spec.requires_ball_by_ball("batting"),
                "ball_by_ball_only_for_bowling": spec.requires_ball_by_ball("bowling"),
            }
            for spec in FILTER_FIELDS.values()
        ],
        "group_by": [
            {
                "key": spec.key,
                "label": spec.label,
                "category": spec.category,
                "output_columns": [col[0] for col in spec.columns],
                "ball_by_ball_only_for_batting": spec.requires_ball_by_ball("batting"),
            }
            for spec in GROUP_BY_DIMENSIONS.values()
        ],
        "metrics": {
            domain: [
                {
                    "key": m.key,
                    "label": m.label,
                    "domain": m.domain,
                    "format": m.format,
                    "higher_is_better": m.higher_is_better,
                    "granularity": m.granularity,
                    "category": m.category,
                    "scorecard_only": m.delivery_sql is None,
                }
                for m in specs.values()
            ]
            for domain, specs in BASE_METRICS.items()
        },
        "default_metrics": DEFAULT_METRICS_BY_DOMAIN,
    }


@router.get("/metrics-glossary")
def get_metrics_glossary() -> dict[str, Any]:
    """Return the complete searchable Metrics & Formulas documentation catalog."""
    return {"items": METRICS_GLOSSARY}


@router.get("/entities/search")
def search_entities(
    request: Request,
    type: EntitySearchType = Query(..., description="Entity type to search"),
    q: str = Query("", max_length=100, description="Case-insensitive search substring"),
    limit: int = Query(20, ge=1, le=100),
) -> dict[str, Any]:
    """Parameterized typeahead search for players, teams, venues, series, countries, seasons."""
    duckdb_path = request.app.state.settings.duckdb_path
    if str(duckdb_path) != ":memory:" and not Path(duckdb_path).exists():
        raise HTTPException(status_code=503, detail="Analytical database is not initialized.")

    pattern = f"%{q.strip()}%"
    db_mtime = (
        Path(duckdb_path).stat().st_mtime_ns
        if str(duckdb_path) != ":memory:" and Path(duckdb_path).exists()
        else 0
    )
    cache: dict[tuple[Any, ...], Any] = getattr(request.app.state, "metadata_cache", {})

    if type == "competition":
        comp_cache_key = ("competitions", str(duckdb_path), db_mtime)
        rows = cache.get(comp_cache_key)
        if rows is None:
            with request_duckdb_session(request) as conn:
                rows = conn.execute(
                    f"""
                    SELECT
                        ({CANONICAL_COMPETITION_SQL}) AS comp,
                        COUNT(*) AS c,
                        MIN(m.calendar_year) AS min_y,
                        MAX(m.calendar_year) AS max_y,
                        STRING_AGG(DISTINCT m.format, '/') AS fmts,
                        STRING_AGG(DISTINCT m.gender, '/') AS genders
                    FROM matches m
                    GROUP BY 1
                    HAVING comp IS NOT NULL
                    ORDER BY c DESC, comp ASC
                    """
                ).fetchall()
            cache[comp_cache_key] = rows

        q_clean = q.strip().lower()
        alias_terms = COMPETITION_SEARCH_ALIASES.get(q_clean, ())
        items = []
        for comp, c, min_y, max_y, fmts, genders in rows:
            comp_lower = str(comp).lower()
            if q_clean and q_clean not in comp_lower and not any(t in comp_lower for t in alias_terms):
                continue
            yr_span = f"{min_y}–{max_y}" if min_y != max_y else str(min_y)
            items.append(
                {
                    "id": comp,
                    "label": comp,
                    "matches": int(c or 0),
                    "season": yr_span,
                    "format": fmts,
                    "gender": genders,
                }
            )
            if len(items) >= limit:
                break
        return {"type": type, "query": q, "items": items}

    with request_duckdb_session(request) as conn:
        if type == "player":
            rows = conn.execute(
                """
                WITH matched AS (
                    SELECT player_id, name, unique_name, country_primary, batting_hand, bowling_style, bowling_category
                    FROM players
                    WHERE name ILIKE ? OR unique_name ILIKE ? OR COALESCE(full_name, '') ILIKE ?
                    LIMIT 500
                ),
                counts AS (
                    SELECT sq.player_id,
                           COUNT(DISTINCT sq.match_id) AS matches,
                           MODE(tm.name) AS primary_team
                    FROM match_squads sq
                    JOIN matched mp ON sq.player_id = mp.player_id
                    LEFT JOIN teams tm ON sq.team_id = tm.team_id
                    GROUP BY sq.player_id
                )
                SELECT mp.player_id,
                       mp.name,
                       mp.unique_name,
                       COALESCE(mp.country_primary, c.primary_team) AS country,
                       mp.batting_hand,
                       mp.bowling_style,
                       mp.bowling_category,
                       COALESCE(c.matches, 0) AS matches
                FROM matched mp
                LEFT JOIN counts c ON mp.player_id = c.player_id
                ORDER BY COALESCE(c.matches, 0) DESC, mp.name ASC
                LIMIT ?
                """,
                [pattern, pattern, pattern, limit],
            ).fetchall()
            items = [
                {
                    "id": r[0],
                    "label": r[1],
                    "unique_name": r[2],
                    "country": r[3],
                    "batting_hand": r[4],
                    "bowling_style": r[5],
                    "bowling_category": r[6],
                    "matches": int(r[7] or 0),
                }
                for r in rows
            ]
        elif type == "team":
            rows = conn.execute(
                """
                SELECT team_id, name, short_name, team_type
                FROM teams
                WHERE name ILIKE ? OR short_name ILIKE ?
                ORDER BY name
                LIMIT ?
                """,
                [pattern, pattern, limit],
            ).fetchall()
            items = [
                {"id": r[0], "label": r[1], "short_name": r[2], "team_type": r[3]} for r in rows
            ]
        elif type == "venue":
            rows = conn.execute(
                """
                SELECT venue_id, name, city, country, continent
                FROM venues
                WHERE name ILIKE ? OR COALESCE(city, '') ILIKE ? OR country ILIKE ?
                ORDER BY name
                LIMIT ?
                """,
                [pattern, pattern, pattern, limit],
            ).fetchall()
            items = [
                {
                    "id": r[0],
                    "label": r[1],
                    "city": r[2],
                    "country": r[3],
                    "continent": r[4],
                }
                for r in rows
            ]
        elif type == "series":
            rows = conn.execute(
                """
                SELECT series_id, name, season, format
                FROM series
                WHERE name ILIKE ? OR COALESCE(tournament_name, '') ILIKE ?
                ORDER BY start_date DESC NULLS LAST, name
                LIMIT ?
                """,
                [pattern, pattern, limit],
            ).fetchall()
            items = [
                {"id": r[0], "label": r[1], "season": r[2], "format": r[3]} for r in rows
            ]
        elif type == "host_country":
            rows = conn.execute(
                """
                SELECT DISTINCT host_country
                FROM matches
                WHERE host_country IS NOT NULL AND host_country ILIKE ?
                ORDER BY host_country
                LIMIT ?
                """,
                [pattern, limit],
            ).fetchall()
            items = [{"id": r[0], "label": r[0]} for r in rows]
        else:  # season
            rows = conn.execute(
                """
                SELECT DISTINCT season
                FROM matches
                WHERE season ILIKE ?
                ORDER BY season DESC
                LIMIT ?
                """,
                [pattern, limit],
            ).fetchall()
            items = [{"id": r[0], "label": r[0]} for r in rows]

    return {"type": type, "query": q, "items": items}


@router.get("/coverage")
def get_database_coverage(request: Request) -> dict[str, Any]:
    """Return live database coverage totals across formats, eras, and granularities."""
    duckdb_path = request.app.state.settings.duckdb_path
    if str(duckdb_path) != ":memory:" and not Path(duckdb_path).exists():
        raise HTTPException(status_code=503, detail="Analytical database is not initialized.")

    db_mtime = (
        Path(duckdb_path).stat().st_mtime_ns
        if str(duckdb_path) != ":memory:" and Path(duckdb_path).exists()
        else 0
    )
    cache: dict[tuple[Any, ...], Any] = getattr(request.app.state, "metadata_cache", {})
    cov_cache_key = ("coverage", str(duckdb_path), db_mtime)
    cached_cov = cache.get(cov_cache_key)
    if cached_cov is not None:
        return cached_cov

    with request_duckdb_session(request) as conn:
        totals = conn.execute(
            """
            SELECT
                (SELECT COUNT(*) FROM matches),
                (SELECT COUNT(*) FROM deliveries),
                (SELECT COUNT(*) FROM players),
                (SELECT COUNT(*) FROM venues),
                (SELECT MIN(calendar_year) FROM matches),
                (SELECT MAX(calendar_year) FROM matches),
                (SELECT COUNT(*) FROM matches WHERE data_granularity = 'ball_by_ball'),
                (SELECT COUNT(*) FROM matches WHERE data_granularity = 'scorecard_only')
            """
        ).fetchone()

        by_format = conn.execute(
            """
            SELECT
                format,
                gender,
                data_granularity,
                CAST(COUNT(*) AS INTEGER) AS match_count,
                MIN(calendar_year) AS min_year,
                MAX(calendar_year) AS max_year
            FROM matches
            GROUP BY format, gender, data_granularity
            ORDER BY match_count DESC
            """
        ).fetchall()

        by_source = conn.execute(
            """
            SELECT primary_source, CAST(COUNT(*) AS INTEGER) AS match_count
            FROM matches
            GROUP BY primary_source
            ORDER BY match_count DESC
            """
        ).fetchall()

    result = {
        "totals": {
            "matches": int(totals[0] or 0),
            "deliveries": int(totals[1] or 0),
            "players": int(totals[2] or 0),
            "venues": int(totals[3] or 0),
            "min_year": int(totals[4]) if totals[4] is not None else None,
            "max_year": int(totals[5]) if totals[5] is not None else None,
            "ball_by_ball_matches": int(totals[6] or 0),
            "scorecard_only_matches": int(totals[7] or 0),
        },
        "by_format": [
            {
                "format": r[0],
                "gender": r[1],
                "data_granularity": r[2],
                "matches": int(r[3]),
                "min_year": int(r[4]) if r[4] is not None else None,
                "max_year": int(r[5]) if r[5] is not None else None,
            }
            for r in by_format
        ],
        "by_source": [{"source": r[0], "matches": int(r[1])} for r in by_source],
    }
    cache[cov_cache_key] = result
    return result
