"""Executes compiled DuckDB analytical queries and packages response metadata."""

from __future__ import annotations

import time
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import duckdb

from backend.app.query_engine.ast_validator import QueryValidationError, validate_and_route
from backend.app.query_engine.multi_domain import (
    compile_and_execute_multi_stream,
    should_use_multi_stream,
)
from backend.app.query_engine.registry import DEFAULT_METRICS_BY_DOMAIN
from backend.app.query_engine.sql_compiler import (
    TOTAL_ROWS_SENTINEL,
    _build_from_clause,
    _compile_filter_group,
    _match_agg_cte_sql,
    compile_query,
)
from backend.app.schemas.query import (
    DrilldownItem,
    DrilldownRequest,
    DrilldownResponse,
    FilterCondition,
    FilterGroup,
    QueryMeta,
    QueryRequest,
    QueryResponse,
    SQLPreviewResponse,
)


def _serialize_value(val: Any) -> Any:
    if isinstance(val, Decimal):
        return float(val)
    if isinstance(val, (date, datetime)):
        return val.isoformat()
    return val


def preview_query_sql(request: QueryRequest) -> SQLPreviewResponse:
    """Validate and compile a QueryRequest into SQL without executing it."""
    if should_use_multi_stream(request):
        res = compile_and_execute_multi_stream(None, request, preview_only=True)
        assert isinstance(res, SQLPreviewResponse)
        return res
    plan = validate_and_route(request)
    compiled = compile_query(plan)
    scope = "ball_by_ball_only" if plan.granularity == "ball_by_ball" else "all_eras"
    return SQLPreviewResponse(
        sql=compiled.sql,
        params=compiled.params,
        granularity_scope=scope,
        ball_level_triggers=plan.ball_level_triggers,
    )


def execute_query(conn: duckdb.DuckDBPyConnection, request: QueryRequest) -> QueryResponse:
    """Validate, compile, execute, and annotate a dynamic analytical query."""
    if should_use_multi_stream(request):
        res = compile_and_execute_multi_stream(conn, request, preview_only=False)
        assert isinstance(res, QueryResponse)
        return res
    t0 = time.perf_counter()
    plan = validate_and_route(request)
    compiled = compile_query(plan)

    cursor = conn.execute(compiled.sql, compiled.params)
    col_names = [desc[0] for desc in (cursor.description or [])]
    raw_rows = cursor.fetchall()
    total_idx = col_names.index(TOTAL_ROWS_SENTINEL) if TOTAL_ROWS_SENTINEL in col_names else -1
    visible_indices = [i for i in range(len(col_names)) if i != total_idx]
    rows = [
        {col_names[i]: _serialize_value(row[i]) for i in visible_indices}
        for row in raw_rows
    ]

    if total_idx >= 0 and raw_rows:
        total_rows = int(raw_rows[0][total_idx])
    elif total_idx >= 0 and request.offset == 0:
        total_rows = 0
    else:
        total_row = conn.execute(compiled.count_sql, compiled.count_params).fetchone()
        total_rows = int(total_row[0]) if total_row else len(rows)

    matches_row = conn.execute(compiled.matches_sql, compiled.matches_params).fetchone()
    matches_included = int(matches_row[0]) if matches_row else 0

    scorecard_excluded = 0
    granularity_notice: str | None = None
    scope = "ball_by_ball_only" if plan.granularity == "ball_by_ball" else "all_eras"

    if compiled.excluded_scorecard_sql is not None:
        exc_row = conn.execute(
            compiled.excluded_scorecard_sql, compiled.excluded_scorecard_params
        ).fetchone()
        scorecard_excluded = int(exc_row[0]) if exc_row else 0
        triggers_str = ", ".join(plan.ball_level_triggers)
        if scorecard_excluded > 0:
            granularity_notice = (
                f"Computed from {matches_included} ball-by-ball match(es); "
                f"{scorecard_excluded} legacy scorecard-only match(es) excluded by "
                f"ball-level query requirements ({triggers_str})."
            )
        else:
            granularity_notice = (
                f"Ball-by-ball scope active ({triggers_str}); "
                f"{matches_included} match(es) included."
            )

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return QueryResponse(
        columns=compiled.columns,
        rows=rows,
        meta=QueryMeta(
            total_rows=total_rows,
            returned_rows=len(rows),
            execution_ms=elapsed_ms,
            granularity_scope=scope,
            matches_included=matches_included,
            scorecard_only_excluded=scorecard_excluded,
            granularity_notice=granularity_notice,
            sql_debug=compiled.sql if request.include_sql_debug else None,
        ),
    )


_SLICE_KEY_TO_FILTER: dict[str, str] = {
    "player_id": "player_id",
    "batter_id": "batter_id",
    "bowler_id": "bowler_id",
    "team_id": "team_id",
    "opposition_id": "opposition_id",
    "venue_id": "venue_id",
    "host_country": "host_country",
    "host_continent": "host_continent",
    "home_away_neutral": "home_away_neutral",
    "calendar_year": "calendar_year",
    "season": "season",
    "series_id": "series_id",
    "competition": "competition",
    "format": "format",
    "innings_number": "innings_number",
    "batting_position": "batting_position",
    "bowling_role": "bowling_role",
    "phase": "phase",
    "phase_group": "powerplay_filter",
    "powerplay_filter": "powerplay_filter",
    "powerplay_type": "powerplay_type",
    "powerplay_era_regime": "powerplay_era_regime",
    "bowler_category": "bowler_category",
    "bowling_style": "bowling_style",
    "batter_hand": "batter_hand",
}


def _format_overs(balls: int | None) -> str:
    if not balls:
        return "0.0"
    return f"{balls // 6}.{balls % 6}"


def _format_result_text(
    result_type: str | None,
    winner_name: str | None,
    win_by_runs: int | None,
    win_by_wickets: int | None,
    win_by_innings: bool | None,
) -> str:
    if result_type == "win" and winner_name:
        if win_by_innings and win_by_runs:
            return f"{winner_name} won by an innings and {win_by_runs} runs"
        if win_by_runs:
            return f"{winner_name} won by {win_by_runs} runs"
        if win_by_wickets:
            return f"{winner_name} won by {win_by_wickets} wickets"
        return f"{winner_name} won"
    if result_type:
        return result_type.replace("_", " ").title()
    return "—"


def execute_drilldown(
    conn: duckdb.DuckDBPyConnection, request: DrilldownRequest
) -> DrilldownResponse:
    """Resolve an aggregated table cell or chart mark to its contributing matches & innings."""
    t0 = time.perf_counter()
    base_q = request.query
    domain = "batting" if base_q.domain == "all_round" else base_q.domain

    # Build combined filter AST = base_q.filters AND slice_filters
    slice_conds: list[FilterCondition] = []
    match_id_filter: str | None = None
    for k, v in request.slice_filters.items():
        if v is None:
            continue
        if k == "match_id":
            match_id_filter = str(v)
            continue
        mapped = _SLICE_KEY_TO_FILTER.get(k)
        if mapped:
            slice_conds.append(FilterCondition(field=mapped, operator="eq", value=v))

    combined_filters: FilterGroup | None = base_q.filters
    if slice_conds:
        if base_q.filters and base_q.filters.conditions:
            combined_filters = FilterGroup(op="AND", conditions=[base_q.filters, *slice_conds])
        else:
            combined_filters = FilterGroup(op="AND", conditions=slice_conds)

    # Probe plan with safe base metrics so ball-by-ball triggers from filters/slice_filters route properly
    # without failing on innings-only metrics from the parent query.
    probe_req = QueryRequest(
        domain=domain,
        view_mode="aggregate",
        group_by=["team"] if domain == "team" else ["player"],
        metrics=DEFAULT_METRICS_BY_DOMAIN[domain][:1],
        filters=combined_filters,
        include_super_overs=base_q.include_super_overs,
    )
    try:
        plan = validate_and_route(probe_req)
    except QueryValidationError:
        raise

    gran = plan.granularity
    scope = "ball_by_ball_only" if gran == "ball_by_ball" else "all_eras"

    # Always join bowling roles when bowling so we can show tactical role badge
    if domain == "bowling":
        plan.needs_bowling_role_join = True

    from_clause = _build_from_clause(plan)
    from_clause += "\nLEFT JOIN teams win_tm ON m.winner_id = win_tm.team_id"

    where_params: list[Any] = []
    where_parts: list[str] = []
    if gran == "ball_by_ball" and not base_q.include_super_overs:
        where_parts.append("(NOT d.is_super_over)")
    elif gran == "scorecard" and domain == "team" and not base_q.include_super_overs:
        where_parts.append("(NOT inn.is_super_over)")
    if domain == "batting" and gran == "scorecard":
        where_parts.append("(NOT b.did_not_bat)")
    elif domain == "bowling" and gran == "scorecard":
        where_parts.append("(NOT b.did_not_bowl)")

    user_where = _compile_filter_group(combined_filters, domain, gran, where_params)
    if user_where:
        where_parts.append(user_where)
    if match_id_filter:
        where_parts.append("(m.match_id = ?)")
        where_params.append(match_id_filter)

    where_sql = ("WHERE " + " AND ".join(where_parts)) if where_parts else ""
    with_sql = f"WITH {_match_agg_cte_sql()}\n" if plan.needs_match_agg_cte else ""

    if gran == "scorecard":
        if domain == "batting":
            inner_sql = f"""
            SELECT
                m.match_id, m.start_date, m.format,
                COALESCE(ser.name, m.competition_name) AS competition,
                v.name AS venue_name, m.host_country,
                tm.name AS team_name, opp.name AS opposition_name,
                b.innings_number, b.player_id, p.name AS player_name,
                CAST(b.runs AS INTEGER) AS runs,
                CAST(b.balls_faced AS INTEGER) AS balls,
                CAST(NULL AS INTEGER) AS wickets,
                b.is_dismissed,
                CAST(b.batting_position AS INTEGER) AS batting_position,
                CAST(NULL AS VARCHAR) AS bowling_role,
                b.dismissal_kind,
                m.result_type, win_tm.name AS winner_name, m.win_by_runs, m.win_by_wickets, m.win_by_innings,
                m.data_granularity, m.cricinfo_match_id, m.external_match_url
            {from_clause}
            {where_sql}
            """
        elif domain == "bowling":
            inner_sql = f"""
            SELECT
                m.match_id, m.start_date, m.format,
                COALESCE(ser.name, m.competition_name) AS competition,
                v.name AS venue_name, m.host_country,
                tm.name AS team_name, opp.name AS opposition_name,
                b.innings_number, b.player_id, p.name AS player_name,
                CAST(b.runs_conceded AS INTEGER) AS runs,
                CAST(b.balls_bowled AS INTEGER) AS balls,
                CAST(b.wickets AS INTEGER) AS wickets,
                CAST(NULL AS BOOLEAN) AS is_dismissed,
                CAST(NULL AS INTEGER) AS batting_position,
                br.bowling_role,
                CAST(NULL AS VARCHAR) AS dismissal_kind,
                m.result_type, win_tm.name AS winner_name, m.win_by_runs, m.win_by_wickets, m.win_by_innings,
                m.data_granularity, m.cricinfo_match_id, m.external_match_url
            {from_clause}
            {where_sql}
            """
        elif domain == "fielding":
            inner_sql = f"""
            SELECT
                m.match_id, m.start_date, m.format,
                COALESCE(ser.name, m.competition_name) AS competition,
                v.name AS venue_name, m.host_country,
                tm.name AS team_name, opp.name AS opposition_name,
                b.innings_number, b.player_id, p.name AS player_name,
                CAST(b.catches + b.catches_wk + b.stumpings + b.run_outs_direct + b.run_outs_assist AS INTEGER) AS runs,
                CAST(b.catches + b.catches_wk AS INTEGER) AS balls,
                CAST(b.stumpings AS INTEGER) AS wickets,
                CAST(NULL AS BOOLEAN) AS is_dismissed,
                CAST(NULL AS INTEGER) AS batting_position,
                CAST(NULL AS VARCHAR) AS bowling_role,
                CAST(NULL AS VARCHAR) AS dismissal_kind,
                m.result_type, win_tm.name AS winner_name, m.win_by_runs, m.win_by_wickets, m.win_by_innings,
                m.data_granularity, m.cricinfo_match_id, m.external_match_url
            {from_clause}
            {where_sql}
            """
        else:  # team scorecard
            inner_sql = f"""
            SELECT
                m.match_id, m.start_date, m.format,
                COALESCE(ser.name, m.competition_name) AS competition,
                v.name AS venue_name, m.host_country,
                tm.name AS team_name, opp.name AS opposition_name,
                inn.innings_number, CAST(NULL AS VARCHAR) AS player_id, CAST(NULL AS VARCHAR) AS player_name,
                CAST(inn.total_runs AS INTEGER) AS runs,
                CAST(inn.legal_balls AS INTEGER) AS balls,
                CAST(inn.total_wickets AS INTEGER) AS wickets,
                CAST(NULL AS BOOLEAN) AS is_dismissed,
                CAST(NULL AS INTEGER) AS batting_position,
                CAST(NULL AS VARCHAR) AS bowling_role,
                CAST(NULL AS VARCHAR) AS dismissal_kind,
                m.result_type, win_tm.name AS winner_name, m.win_by_runs, m.win_by_wickets, m.win_by_innings,
                m.data_granularity, m.cricinfo_match_id, m.external_match_url
            {from_clause}
            {where_sql}
            """
    else:  # ball_by_ball
        if domain == "batting":
            inner_sql = f"""
            SELECT
                m.match_id, m.start_date, m.format,
                COALESCE(ser.name, m.competition_name) AS competition,
                v.name AS venue_name, m.host_country,
                tm.name AS team_name, opp.name AS opposition_name,
                d.innings_number, d.batter_id AS player_id, bat_p.name AS player_name,
                CAST(COALESCE(SUM(d.runs_batter), 0) AS INTEGER) AS runs,
                CAST(SUM(CASE WHEN d.is_batter_ball_faced THEN 1 ELSE 0 END) AS INTEGER) AS balls,
                CAST(NULL AS INTEGER) AS wickets,
                BOOL_OR(d.is_wicket AND d.player_out_id = d.batter_id
                        AND LOWER(COALESCE(d.wicket_kind, '')) NOT IN ('retired hurt', 'retired not out')) AS is_dismissed,
                CAST(NULL AS INTEGER) AS batting_position,
                CAST(NULL AS VARCHAR) AS bowling_role,
                MAX(CASE WHEN d.is_wicket AND d.player_out_id = d.batter_id THEN d.wicket_kind END) AS dismissal_kind,
                m.result_type, win_tm.name AS winner_name, m.win_by_runs, m.win_by_wickets, m.win_by_innings,
                m.data_granularity, m.cricinfo_match_id, m.external_match_url
            {from_clause}
            {where_sql}
            GROUP BY
                m.match_id, m.start_date, m.format, ser.name, m.competition_name,
                v.name, m.host_country, tm.name, opp.name, d.innings_number,
                d.batter_id, bat_p.name, m.result_type, win_tm.name, m.win_by_runs, m.win_by_wickets, m.win_by_innings, m.data_granularity, m.cricinfo_match_id, m.external_match_url
            """
        elif domain == "bowling":
            inner_sql = f"""
            SELECT
                m.match_id, m.start_date, m.format,
                COALESCE(ser.name, m.competition_name) AS competition,
                v.name AS venue_name, m.host_country,
                tm.name AS team_name, opp.name AS opposition_name,
                d.innings_number, d.bowler_id AS player_id, bowl_p.name AS player_name,
                CAST(COALESCE(SUM(d.runs_batter + d.wides + d.noballs), 0) AS INTEGER) AS runs,
                CAST(SUM(CASE WHEN d.is_legal_ball THEN 1 ELSE 0 END) AS INTEGER) AS balls,
                CAST(SUM(CASE WHEN d.is_bowler_wicket THEN 1 ELSE 0 END) AS INTEGER) AS wickets,
                CAST(NULL AS BOOLEAN) AS is_dismissed,
                CAST(NULL AS INTEGER) AS batting_position,
                MAX(br.bowling_role) AS bowling_role,
                CAST(NULL AS VARCHAR) AS dismissal_kind,
                m.result_type, win_tm.name AS winner_name, m.win_by_runs, m.win_by_wickets, m.win_by_innings,
                m.data_granularity, m.cricinfo_match_id, m.external_match_url
            {from_clause}
            {where_sql}
            GROUP BY
                m.match_id, m.start_date, m.format, ser.name, m.competition_name,
                v.name, m.host_country, tm.name, opp.name, d.innings_number,
                d.bowler_id, bowl_p.name, m.result_type, win_tm.name, m.win_by_runs, m.win_by_wickets, m.win_by_innings, m.data_granularity, m.cricinfo_match_id, m.external_match_url
            """
        else:  # team ball_by_ball
            inner_sql = f"""
            SELECT
                m.match_id, m.start_date, m.format,
                COALESCE(ser.name, m.competition_name) AS competition,
                v.name AS venue_name, m.host_country,
                tm.name AS team_name, opp.name AS opposition_name,
                d.innings_number, CAST(NULL AS VARCHAR) AS player_id, CAST(NULL AS VARCHAR) AS player_name,
                CAST(COALESCE(SUM(d.runs_total), 0) AS INTEGER) AS runs,
                CAST(SUM(CASE WHEN d.is_legal_ball THEN 1 ELSE 0 END) AS INTEGER) AS balls,
                CAST(SUM(CASE WHEN d.is_wicket THEN 1 ELSE 0 END) AS INTEGER) AS wickets,
                CAST(NULL AS BOOLEAN) AS is_dismissed,
                CAST(NULL AS INTEGER) AS batting_position,
                CAST(NULL AS VARCHAR) AS bowling_role,
                CAST(NULL AS VARCHAR) AS dismissal_kind,
                m.result_type, win_tm.name AS winner_name, m.win_by_runs, m.win_by_wickets, m.win_by_innings,
                m.data_granularity, m.cricinfo_match_id, m.external_match_url
            {from_clause}
            {where_sql}
            GROUP BY
                m.match_id, m.start_date, m.format, ser.name, m.competition_name,
                v.name, m.host_country, tm.name, opp.name, d.innings_number,
                m.result_type, win_tm.name, m.win_by_runs, m.win_by_wickets, m.win_by_innings,
                m.data_granularity, m.cricinfo_match_id, m.external_match_url
            """

    count_row = conn.execute(
        f"{with_sql}SELECT COUNT(*) FROM ({inner_sql}) _dd", where_params
    ).fetchone()
    total_items = int(count_row[0]) if count_row else 0

    rows = conn.execute(
        f"{with_sql}SELECT * FROM ({inner_sql}) _dd "
        "ORDER BY start_date DESC NULLS LAST, match_id DESC, innings_number ASC "
        "LIMIT ? OFFSET ?",
        [*where_params, request.limit, request.offset],
    ).fetchall()

    items: list[DrilldownItem] = []
    for r in rows:
        (
            mid, sdate, fmt, comp, vname, hcountry, tname, oname,
            inn_no, pid, pname, runs, balls, wkts, is_dis, bpos, brole,
            dkind, rtype, wname, wbr, wbw, wbi, dgran, ci_id, ext_url,
        ) = r
        if domain == "batting":
            star = "" if is_dis else "*"
            balls_str = f" ({balls}b)" if balls is not None and balls > 0 else ""
            dis_str = f" · {dkind}" if is_dis and dkind else ""
            summary = f"{runs}{star}{balls_str}{dis_str}"
        elif domain == "bowling":
            ov = _format_overs(balls)
            summary = f"{wkts}/{runs} ({ov} ov)"
        elif domain == "fielding":
            summary = f"{runs} dis ({balls} ct, {wkts} st)"
        else:
            ov = _format_overs(balls)
            summary = f"{runs}/{wkts} ({ov} ov)"

        items.append(
            DrilldownItem(
                match_id=mid,
                start_date=_serialize_value(sdate),
                format=fmt,
                competition=comp,
                venue_name=vname,
                host_country=hcountry,
                team_name=tname,
                opposition_name=oname,
                innings_number=inn_no,
                player_id=pid,
                player_name=pname,
                stat_summary=summary,
                runs=runs,
                balls=balls,
                wickets=wkts,
                is_dismissed=is_dis,
                batting_position=bpos,
                bowling_role=brole,
                result_text=_format_result_text(rtype, wname, wbr, wbw, wbi),
                data_granularity=dgran,
                cricinfo_match_id=int(ci_id) if ci_id is not None else None,
                external_match_url=ext_url,
            )
        )

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return DrilldownResponse(
        domain=domain,
        granularity_scope=scope,
        total_items=total_items,
        returned_items=len(items),
        execution_ms=elapsed_ms,
        items=items,
    )
