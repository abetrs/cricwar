"""Analytical service for Player Directory, Player Profile, Splits, and Appearances."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

import duckdb

from backend.app.query_engine.executor import execute_drilldown, execute_query
from backend.app.schemas.query import (
    DrilldownRequest,
    DrilldownResponse,
    FilterCondition,
    FilterGroup,
    QueryRequest,
    SortSpec,
)


@dataclass(slots=True)
class PlayerFilterParams:
    """Active filter ribbon state for a Player View request."""

    format: str | None = None
    year_min: int | None = None
    year_max: int | None = None
    opposition_id: str | None = None
    host_country: str | None = None
    home_away_neutral: str | None = None
    powerplay_filter: str | None = None
    over_min: int | None = None
    over_max: int | None = None

    def is_ball_level(self) -> bool:
        return bool(
            self.powerplay_filter
            or self.over_min is not None
            or self.over_max is not None
        )

    def to_filter_group(
        self, player_id: str, *, include_ball_filters: bool = True
    ) -> FilterGroup:
        conds: list[FilterCondition] = [
            FilterCondition(field="player_id", operator="eq", value=player_id)
        ]
        if self.format and self.format != "ALL":
            conds.append(FilterCondition(field="format", operator="eq", value=self.format))
        if self.year_min is not None and self.year_max is not None:
            conds.append(
                FilterCondition(
                    field="calendar_year",
                    operator="between",
                    value=[self.year_min, self.year_max],
                )
            )
        elif self.year_min is not None:
            conds.append(FilterCondition(field="calendar_year", operator="gte", value=self.year_min))
        elif self.year_max is not None:
            conds.append(FilterCondition(field="calendar_year", operator="lte", value=self.year_max))
        if self.opposition_id:
            conds.append(
                FilterCondition(field="opposition_id", operator="eq", value=self.opposition_id)
            )
        if self.host_country:
            conds.append(
                FilterCondition(field="host_country", operator="eq", value=self.host_country)
            )
        if self.home_away_neutral:
            conds.append(
                FilterCondition(
                    field="home_away_neutral", operator="eq", value=self.home_away_neutral
                )
            )
        if include_ball_filters:
            if self.powerplay_filter:
                conds.append(
                    FilterCondition(
                        field="powerplay_filter", operator="eq", value=self.powerplay_filter
                    )
                )
            if self.over_min is not None and self.over_max is not None:
                conds.append(
                    FilterCondition(
                        field="over_number",
                        operator="between",
                        value=[self.over_min, self.over_max],
                    )
                )
            elif self.over_min is not None:
                conds.append(
                    FilterCondition(field="over_number", operator="gte", value=self.over_min)
                )
            elif self.over_max is not None:
                conds.append(
                    FilterCondition(field="over_number", operator="lte", value=self.over_max)
                )
        return FilterGroup(op="AND", conditions=conds)


_BAT_SCORECARD_METRICS = [
    "matches",
    "innings",
    "not_outs",
    "runs",
    "balls_faced",
    "batting_average",
    "strike_rate",
    "high_score",
    "fifties",
    "hundreds",
    "fours",
    "sixes",
    "pos_avg_index",
    "pos_adj_avg",
    "pos_sr_index",
    "pos_adj_sr",
    "pos_rpi_index",
    "pos_adj_rpi",
    "cricwar",
]

_BAT_BBB_METRICS = [
    "matches",
    "innings",
    "not_outs",
    "runs",
    "balls_faced",
    "batting_average",
    "strike_rate",
    "fours",
    "sixes",
    "boundary_pct",
    "dot_pct",
    "balls_per_dismissal",
    "true_avg_index",
    "true_adj_avg",
    "true_sr_index",
    "true_adj_sr",
    "true_rpi_index",
    "true_adj_rpi",
    "true_boundary_pct_index",
    "true_adj_boundary_pct",
    "true_dot_pct_index",
    "true_adj_dot_pct",
]

_BOWL_SCORECARD_METRICS = [
    "matches",
    "innings",
    "balls_bowled",
    "overs",
    "runs_conceded",
    "wickets",
    "bowling_average",
    "economy_rate",
    "bowling_strike_rate",
    "five_wickets",
    "pos_bowl_avg_index",
    "pos_adj_bowl_avg",
    "pos_econ_index",
    "pos_adj_econ",
    "pos_bowl_sr_index",
    "pos_adj_bowl_sr",
    "cricwar",
]

_BOWL_BBB_METRICS = [
    "matches",
    "innings",
    "balls_bowled",
    "overs",
    "runs_conceded",
    "wickets",
    "bowling_average",
    "economy_rate",
    "bowling_strike_rate",
    "dot_pct",
    "boundary_conceded_pct",
    "true_bowl_avg_index",
    "true_adj_bowl_avg",
    "true_econ_index",
    "true_adj_econ",
    "true_bowl_sr_index",
    "true_adj_bowl_sr",
    "true_bowl_dot_pct_index",
    "true_adj_bowl_dot_pct",
]


def list_players_directory(
    conn: duckdb.DuckDBPyConnection,
    *,
    q: str = "",
    format_filter: str | None = None,
    sort_by: Literal["matches", "runs", "wickets", "name"] = "matches",
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """Return a searchable, paginated directory of players with career summary totals."""
    where_clauses: list[str] = []
    params: list[Any] = []
    if q.strip():
        pat = f"%{q.strip()}%"
        where_clauses.append(
            "(p.name ILIKE ? OR p.unique_name ILIKE ? OR COALESCE(p.full_name, '') ILIKE ?)"
        )
        params.extend([pat, pat, pat])

    fmt_sql = ""
    fmt_params: list[Any] = []
    if format_filter and format_filter != "ALL":
        fmt_sql = "AND m.format = ?"
        fmt_params.append(format_filter)

    player_where = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""

    order_map = {
        "matches": "COALESCE(sq_agg.matches, 0) DESC, COALESCE(bat_agg.runs, 0) DESC, fp.name ASC",
        "runs": "COALESCE(bat_agg.runs, 0) DESC, COALESCE(sq_agg.matches, 0) DESC, fp.name ASC",
        "wickets": "COALESCE(bowl_agg.wickets, 0) DESC, COALESCE(sq_agg.matches, 0) DESC, fp.name ASC",
        "name": "fp.name ASC",
    }
    order_clause = order_map.get(sort_by, order_map["matches"])

    # Compute total matching players
    if format_filter and format_filter != "ALL":
        total_sql = f"""
            SELECT COUNT(DISTINCT p.player_id)
            FROM players p
            JOIN match_squads sq ON p.player_id = sq.player_id
            JOIN matches m ON sq.match_id = m.match_id
            {player_where}
            {"AND" if player_where else "WHERE"} m.format = ?
        """
        total_row = conn.execute(total_sql, [*params, format_filter]).fetchone()
    else:
        total_sql = f"SELECT COUNT(*) FROM players p {player_where}"
        total_row = conn.execute(total_sql, params).fetchone()
    total = int(total_row[0]) if total_row else 0

    sql = f"""
        WITH filtered_p AS (
            SELECT player_id, name, unique_name, full_name, country_primary,
                   batting_hand, bowling_style, bowling_category, cricsheet_id, cricinfo_id
            FROM players p
            {player_where}
        ),
        sq_agg AS (
            SELECT
                sq.player_id,
                CAST(COUNT(DISTINCT sq.match_id) AS INTEGER) AS matches,
                MIN(m.calendar_year) AS debut_year,
                MAX(m.calendar_year) AS last_year,
                MODE(tm.name) AS primary_team,
                LIST(DISTINCT m.format ORDER BY m.format) AS formats
            FROM match_squads sq
            JOIN filtered_p fp ON sq.player_id = fp.player_id
            JOIN matches m ON sq.match_id = m.match_id
            LEFT JOIN teams tm ON sq.team_id = tm.team_id
            WHERE 1=1 {fmt_sql}
            GROUP BY sq.player_id
        ),
        bat_agg AS (
            SELECT
                b.player_id,
                CAST(COALESCE(SUM(b.runs) FILTER (WHERE NOT b.did_not_bat), 0) AS INTEGER) AS runs,
                ROUND(
                    CAST(SUM(b.runs) FILTER (WHERE NOT b.did_not_bat) AS DOUBLE) /
                    NULLIF(SUM(CASE WHEN NOT b.did_not_bat AND b.is_dismissed THEN 1 ELSE 0 END), 0),
                    2
                ) AS bat_avg
            FROM innings_batting b
            JOIN filtered_p fp ON b.player_id = fp.player_id
            JOIN matches m ON b.match_id = m.match_id
            WHERE 1=1 {fmt_sql}
            GROUP BY b.player_id
        ),
        bowl_agg AS (
            SELECT
                bw.player_id,
                CAST(COALESCE(SUM(bw.wickets) FILTER (WHERE NOT bw.did_not_bowl), 0) AS INTEGER) AS wickets,
                ROUND(
                    CAST(SUM(bw.runs_conceded) FILTER (WHERE NOT bw.did_not_bowl) AS DOUBLE) /
                    NULLIF(SUM(bw.wickets) FILTER (WHERE NOT bw.did_not_bowl), 0),
                    2
                ) AS bowl_avg
            FROM innings_bowling bw
            JOIN filtered_p fp ON bw.player_id = fp.player_id
            JOIN matches m ON bw.match_id = m.match_id
            WHERE 1=1 {fmt_sql}
            GROUP BY bw.player_id
        )
        SELECT
            fp.player_id, fp.name, fp.unique_name, fp.full_name,
            COALESCE(fp.country_primary, sq_agg.primary_team) AS country,
            fp.batting_hand, fp.bowling_style, fp.bowling_category,
            fp.cricsheet_id, fp.cricinfo_id,
            COALESCE(sq_agg.matches, 0) AS matches,
            sq_agg.debut_year, sq_agg.last_year, sq_agg.formats,
            COALESCE(bat_agg.runs, 0) AS runs, bat_agg.bat_avg,
            COALESCE(bowl_agg.wickets, 0) AS wickets, bowl_agg.bowl_avg
        FROM filtered_p fp
        {"JOIN" if (format_filter and format_filter != "ALL") else "LEFT JOIN"} sq_agg
          ON fp.player_id = sq_agg.player_id
        LEFT JOIN bat_agg ON fp.player_id = bat_agg.player_id
        LEFT JOIN bowl_agg ON fp.player_id = bowl_agg.player_id
        ORDER BY {order_clause}
        LIMIT ? OFFSET ?
    """
    rows = conn.execute(sql, [*params, *fmt_params, *fmt_params, *fmt_params, limit, offset]).fetchall()
    items = [
        {
            "player_id": r[0],
            "name": r[1],
            "unique_name": r[2],
            "full_name": r[3],
            "country": r[4],
            "batting_hand": r[5],
            "bowling_style": r[6],
            "bowling_category": r[7],
            "cricsheet_id": r[8],
            "cricinfo_id": int(r[9]) if r[9] is not None else None,
            "matches": int(r[10] or 0),
            "debut_year": int(r[11]) if r[11] is not None else None,
            "last_year": int(r[12]) if r[12] is not None else None,
            "formats": list(r[13]) if r[13] else [],
            "runs": int(r[14] or 0),
            "batting_average": float(r[15]) if r[15] is not None else None,
            "wickets": int(r[16] or 0),
            "bowling_average": float(r[17]) if r[17] is not None else None,
        }
        for r in rows
    ]
    return {"total": total, "limit": limit, "offset": offset, "items": items}


def get_player_profile(
    conn: duckdb.DuckDBPyConnection,
    player_id: str,
    filters: PlayerFilterParams,
) -> dict[str, Any] | None:
    """Fetch player biography, all-format career table, filter options, and filtered KPIs."""
    prow = conn.execute(
        """
        SELECT player_id, name, unique_name, full_name, country_primary,
               batting_hand, bowling_style, bowling_category, bowling_arm,
               cricsheet_id, cricinfo_id
        FROM players
        WHERE player_id = ?
        """,
        [player_id],
    ).fetchone()
    if prow is None:
        return None

    # Teams, span, formats, oppositions, host countries
    meta_row = conn.execute(
        """
        SELECT
            CAST(COUNT(DISTINCT sq.match_id) AS INTEGER) AS total_matches,
            MIN(m.calendar_year) AS debut_year,
            MAX(m.calendar_year) AS last_year,
            MODE(tm.name) AS primary_team,
            LIST(DISTINCT tm.name ORDER BY tm.name) AS teams,
            LIST(DISTINCT m.format ORDER BY m.format) AS formats,
            LIST(DISTINCT m.host_country ORDER BY m.host_country) FILTER (WHERE m.host_country IS NOT NULL) AS countries
        FROM match_squads sq
        JOIN matches m ON sq.match_id = m.match_id
        LEFT JOIN teams tm ON sq.team_id = tm.team_id
        WHERE sq.player_id = ?
        """,
        [player_id],
    ).fetchone()

    opp_rows = conn.execute(
        """
        SELECT DISTINCT opp.team_id, opp.name
        FROM match_squads sq
        JOIN matches m ON sq.match_id = m.match_id
        JOIN teams opp ON opp.team_id = CASE WHEN sq.team_id = m.team_1_id THEN m.team_2_id ELSE m.team_1_id END
        WHERE sq.player_id = ? AND opp.name IS NOT NULL
        ORDER BY opp.name
        """,
        [player_id],
    ).fetchall()

    cricinfo_id = int(prow[10]) if prow[10] is not None else None
    espn_url = (
        f"https://www.espncricinfo.com/cricketers/player-{cricinfo_id}"
        if cricinfo_id is not None
        else None
    )

    bio = {
        "player_id": prow[0],
        "name": prow[1],
        "unique_name": prow[2],
        "full_name": prow[3],
        "country": prow[4] or (meta_row[3] if meta_row else None),
        "batting_hand": prow[5],
        "bowling_style": prow[6],
        "bowling_category": prow[7],
        "bowling_arm": prow[8],
        "cricsheet_id": prow[9],
        "cricinfo_id": cricinfo_id,
        "espn_player_url": espn_url,
        "total_matches": int(meta_row[0] or 0) if meta_row else 0,
        "debut_year": int(meta_row[1]) if (meta_row and meta_row[1] is not None) else None,
        "last_year": int(meta_row[2]) if (meta_row and meta_row[2] is not None) else None,
        "teams": list(meta_row[4]) if (meta_row and meta_row[4]) else [],
        "formats": list(meta_row[5]) if (meta_row and meta_row[5]) else [],
    }

    # All-format career summary (unfiltered by format so user always sees full career matrix)
    career_filter = FilterGroup(
        op="AND", conditions=[FilterCondition(field="player_id", operator="eq", value=player_id)]
    )
    bat_fmt_res = execute_query(
        conn,
        QueryRequest(
            domain="batting",
            group_by=["format"],
            metrics=[
                "matches", "innings", "not_outs", "runs", "batting_average",
                "strike_rate", "high_score", "fifties", "hundreds",
                "pos_avg_index", "pos_adj_avg", "pos_sr_index", "pos_adj_sr", "cricwar",
            ],
            filters=career_filter,
            limit=20,
        ),
    )
    bowl_fmt_res = execute_query(
        conn,
        QueryRequest(
            domain="bowling",
            group_by=["format"],
            metrics=[
                "matches", "innings", "overs", "runs_conceded", "wickets",
                "bowling_average", "economy_rate", "bowling_strike_rate",
                "five_wickets", "pos_bowl_avg_index", "pos_adj_bowl_avg",
                "pos_econ_index", "pos_adj_econ", "cricwar",
            ],
            filters=career_filter,
            limit=20,
        ),
    )

    # Filtered Active KPI Summary (respects full filter ribbon including powerplays & overs)
    active_fg = filters.to_filter_group(player_id, include_ball_filters=True)
    is_bbb = filters.is_ball_level()

    bat_kpi_res = execute_query(
        conn,
        QueryRequest(
            domain="batting",
            group_by=["player"],
            metrics=_BAT_BBB_METRICS if is_bbb else _BAT_SCORECARD_METRICS,
            filters=active_fg,
            limit=1,
        ),
    )
    bowl_kpi_res = execute_query(
        conn,
        QueryRequest(
            domain="bowling",
            group_by=["player"],
            metrics=_BOWL_BBB_METRICS if is_bbb else _BOWL_SCORECARD_METRICS,
            filters=active_fg,
            limit=1,
        ),
    )

    return {
        "bio": bio,
        "granularity_scope": "ball_by_ball_only" if is_bbb else "all_eras",
        "granularity_notice": bat_kpi_res.meta.granularity_notice or bowl_kpi_res.meta.granularity_notice,
        "active_batting": bat_kpi_res.rows[0] if bat_kpi_res.rows else None,
        "active_bowling": bowl_kpi_res.rows[0] if bowl_kpi_res.rows else None,
        "format_batting": bat_fmt_res.rows,
        "format_bowling": bowl_fmt_res.rows,
        "filter_options": {
            "formats": bio["formats"],
            "host_countries": list(meta_row[6]) if (meta_row and meta_row[6]) else [],
            "oppositions": [{"id": r[0], "label": r[1]} for r in opp_rows],
        },
    }


def get_player_splits(
    conn: duckdb.DuckDBPyConnection,
    player_id: str,
    discipline: Literal["batting", "bowling"],
    filters: PlayerFilterParams,
) -> dict[str, Any]:
    """Compute multi-dimensional career splits for a player under the active filter ribbon."""
    is_bbb = filters.is_ball_level()
    fg = filters.to_filter_group(player_id, include_ball_filters=True)

    if discipline == "batting":
        split_metrics = (
            [
                "matches", "innings", "runs", "balls_faced", "batting_average", "strike_rate",
                "boundary_pct", "dot_pct", "true_avg_index", "true_adj_avg",
                "true_sr_index", "true_adj_sr", "true_boundary_pct_index", "true_dot_pct_index",
            ]
            if is_bbb
            else [
                "matches", "innings", "not_outs", "runs", "batting_average", "strike_rate",
                "high_score", "fifties", "hundreds",
                "pos_avg_index", "pos_adj_avg", "pos_sr_index", "pos_adj_sr", "cricwar",
            ]
        )
        phase_metrics = [
            "matches", "innings", "runs", "balls_faced", "batting_average",
            "strike_rate", "fours", "sixes", "boundary_pct", "dot_pct",
            "true_avg_index", "true_adj_avg", "true_sr_index", "true_adj_sr",
            "true_boundary_pct_index", "true_dot_pct_index",
        ]
        pos_group = "batting_position"
        default_sort_metric = "runs"
    else:
        split_metrics = (
            [
                "matches", "innings", "overs", "runs_conceded", "wickets",
                "bowling_average", "economy_rate", "dot_pct",
                "true_bowl_avg_index", "true_adj_bowl_avg", "true_econ_index",
                "true_adj_econ", "true_bowl_dot_pct_index",
            ]
            if is_bbb
            else [
                "matches", "innings", "overs", "runs_conceded", "wickets",
                "bowling_average", "economy_rate", "bowling_strike_rate",
                "five_wickets", "pos_bowl_avg_index", "pos_adj_bowl_avg",
                "pos_econ_index", "pos_adj_econ", "cricwar",
            ]
        )
        phase_metrics = [
            "matches", "innings", "overs", "runs_conceded", "wickets",
            "bowling_average", "economy_rate", "bowling_strike_rate",
            "dot_pct", "boundary_conceded_pct",
            "true_bowl_avg_index", "true_adj_bowl_avg", "true_econ_index",
            "true_adj_econ", "true_bowl_dot_pct_index", "true_adj_bowl_dot_pct",
        ]
        pos_group = "bowling_role"
        default_sort_metric = "wickets"

    def _run(group_key: str, sort_field: str, sort_dir: Literal["asc", "desc"] = "desc", metrics: list[str] | None = None, filter_group: FilterGroup | None = None) -> list[dict[str, Any]]:
        res = execute_query(
            conn,
            QueryRequest(
                domain=discipline,
                group_by=[group_key],
                metrics=metrics or split_metrics,
                filters=filter_group or fg,
                sort=[SortSpec(field=sort_field, direction=sort_dir)],
                limit=200,
            ),
        )
        return res.rows

    by_year = _run("calendar_year", "calendar_year", "asc")
    by_country = _run("host_country", default_sort_metric, "desc")
    by_opposition = _run("opposition", default_sort_metric, "desc")
    by_home_away = _run("home_away_neutral", default_sort_metric, "desc")
    by_position_or_role = _run(
        pos_group,
        "batting_position" if pos_group == "batting_position" else default_sort_metric,
        "asc" if pos_group == "batting_position" else "desc",
    )
    # Phase / Powerplay split always runs at ball-by-ball granularity using all filters
    by_phase_powerplay = _run("phase_group", default_sort_metric, "desc", metrics=phase_metrics, filter_group=fg)

    return {
        "player_id": player_id,
        "discipline": discipline,
        "granularity_scope": "ball_by_ball_only" if is_bbb else "all_eras",
        "by_year": by_year,
        "by_country": by_country,
        "by_opposition": by_opposition,
        "by_home_away": by_home_away,
        "by_position_or_role": by_position_or_role,
        "by_phase_powerplay": by_phase_powerplay,
    }


def get_player_appearances(
    conn: duckdb.DuckDBPyConnection,
    player_id: str,
    discipline: Literal["batting", "bowling"],
    filters: PlayerFilterParams,
    *,
    limit: int = 100,
    offset: int = 0,
) -> DrilldownResponse:
    """Return a paginated, filterable appearance log for a player with ESPNcricinfo links."""
    fg = filters.to_filter_group(player_id, include_ball_filters=True)
    return execute_drilldown(
        conn,
        DrilldownRequest(
            query=QueryRequest(
                domain=discipline,
                group_by=["player"],
                filters=fg,
            ),
            slice_filters={},
            limit=limit,
            offset=offset,
        ),
    )
