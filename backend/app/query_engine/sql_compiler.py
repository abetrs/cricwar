"""Strictly parameterized DuckDB SQL compiler for ValidatedQueryPlan."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from backend.app.query_engine.ast_validator import ValidatedQueryPlan
from backend.app.query_engine.registry import (
    BATTING_CTX_JOIN_METRICS,
    BOWLING_CTX_JOIN_METRICS,
    FILTER_FIELDS,
    Granularity,
    build_pos_batting_ir_sql,
    build_pos_bowling_ir_sql,
    build_true_batting_sql,
)
from backend.app.schemas.query import ColumnMeta, FilterCondition, FilterGroup, HavingCondition

TOTAL_ROWS_SENTINEL = "__cricwar_total_rows"


@dataclass(slots=True)
class CompiledQuery:
    """Compiled main query, total-row count query, and optional coverage query."""

    sql: str
    params: list[Any]
    count_sql: str
    count_params: list[Any]
    matches_sql: str
    matches_params: list[Any]
    excluded_scorecard_sql: str | None
    excluded_scorecard_params: list[Any]
    columns: list[ColumnMeta]


def _compile_condition(
    cond: FilterCondition,
    domain: str,
    granularity: Granularity,
    params: list[Any],
    *,
    skip_unsupported: bool = False,
) -> str | None:
    spec = FILTER_FIELDS[cond.field]
    expr = spec.expr_for(domain, granularity)
    if expr is None:
        if skip_unsupported:
            return None
        raise ValueError(f"Missing SQL expression for filter {cond.field!r}")

    op = cond.operator
    if cond.field == "powerplay_filter":
        if op == "eq" and cond.value == "any_powerplay":
            return "(dp.is_any_powerplay = TRUE)"
        if op == "neq" and cond.value == "any_powerplay":
            return "(dp.is_any_powerplay = FALSE)"
        if op in {"in", "not_in"} and "any_powerplay" in cond.value:
            others = [v for v in cond.value if v != "any_powerplay"]
            if not others:
                return "(dp.is_any_powerplay = TRUE)" if op == "in" else "(dp.is_any_powerplay = FALSE)"
            placeholders = ", ".join("?" for _ in others)
            params.extend(others)
            if op == "in":
                return f"(dp.is_any_powerplay = TRUE OR dp.phase_group IN ({placeholders}))"
            return f"(NOT dp.is_any_powerplay AND dp.phase_group NOT IN ({placeholders}))"

    if op == "is_null":
        return f"({expr} IS NULL)"
    if op == "not_null":
        return f"({expr} IS NOT NULL)"
    if op == "eq":
        params.append(cond.value)
        return f"({expr} = ?)"
    if op == "neq":
        params.append(cond.value)
        return f"({expr} != ?)"
    if op == "gt":
        params.append(cond.value)
        return f"({expr} > ?)"
    if op == "gte":
        params.append(cond.value)
        return f"({expr} >= ?)"
    if op == "lt":
        params.append(cond.value)
        return f"({expr} < ?)"
    if op == "lte":
        params.append(cond.value)
        return f"({expr} <= ?)"
    if op == "between":
        params.append(cond.value[0])
        params.append(cond.value[1])
        return f"({expr} BETWEEN ? AND ?)"
    if op in {"in", "not_in"}:
        placeholders = ", ".join("?" for _ in cond.value)
        params.extend(cond.value)
        kw = "IN" if op == "in" else "NOT IN"
        return f"({expr} {kw} ({placeholders}))"
    raise ValueError(f"Unsupported filter operator: {op!r}")


def _compile_filter_group(
    group: FilterGroup | None,
    domain: str,
    granularity: Granularity,
    params: list[Any],
    *,
    skip_unsupported: bool = False,
) -> str | None:
    if group is None or not group.conditions:
        return None
    parts: list[str] = []
    for item in group.conditions:
        if isinstance(item, FilterGroup):
            sub = _compile_filter_group(
                item, domain, granularity, params, skip_unsupported=skip_unsupported
            )
            if sub:
                parts.append(sub)
        else:
            sub = _compile_condition(
                item, domain, granularity, params, skip_unsupported=skip_unsupported
            )
            if sub:
                parts.append(sub)

    if not parts:
        return None
    if group.op == "NOT":
        inner = " AND ".join(parts)
        return f"(NOT ({inner}))"
    joiner = f" {group.op} "
    return "(" + joiner.join(parts) + ")"


def _compile_having_condition(
    hc: HavingCondition, expr: str, params: list[Any]
) -> str:
    op = hc.operator
    if op == "between":
        assert isinstance(hc.value, list)
        params.append(hc.value[0])
        params.append(hc.value[1])
        return f"({expr} BETWEEN ? AND ?)"
    op_map = {
        "eq": "=",
        "neq": "!=",
        "gt": ">",
        "gte": ">=",
        "lt": "<",
        "lte": "<=",
    }
    params.append(hc.value)
    return f"({expr} {op_map[op]} ?)"


def _build_from_clause(plan: ValidatedQueryPlan) -> str:
    domain = plan.request.domain
    if plan.granularity == "scorecard":
        if domain == "team":
            base = """
            FROM innings inn
            JOIN matches m ON inn.match_id = m.match_id
            LEFT JOIN teams tm ON inn.batting_team_id = tm.team_id
            LEFT JOIN teams opp ON inn.bowling_team_id = opp.team_id
            LEFT JOIN venues v ON m.venue_id = v.venue_id
            LEFT JOIN series ser ON m.series_id = ser.series_id
            """
        else:
            table_map = {
                "batting": "innings_batting",
                "bowling": "innings_bowling",
                "fielding": "innings_fielding",
            }
            fact_table = table_map[domain]
            base = f"""
            FROM {fact_table} b
            JOIN matches m ON b.match_id = m.match_id
            JOIN innings inn ON b.match_id = inn.match_id AND b.innings_number = inn.innings_number
            LEFT JOIN match_squads sq ON b.match_id = sq.match_id AND b.player_id = sq.player_id
            LEFT JOIN players p ON b.player_id = p.player_id
            LEFT JOIN teams tm ON b.team_id = tm.team_id
            LEFT JOIN teams opp ON b.opposition_id = opp.team_id
            LEFT JOIN venues v ON m.venue_id = v.venue_id
            LEFT JOIN series ser ON m.series_id = ser.series_id
            """
            if plan.needs_batting_pos_ctx_join:
                base += (
                    "\nLEFT JOIN innings_batting_positional_ctx pctx ON b.match_id = pctx.match_id "
                    "AND b.innings_number = pctx.innings_number AND b.player_id = pctx.player_id"
                )
            if plan.needs_bowling_role_join and domain == "bowling":
                base += (
                    "\nLEFT JOIN innings_bowling_roles br ON b.match_id = br.match_id "
                    "AND b.innings_number = br.innings_number AND b.player_id = br.player_id"
                )
            if plan.needs_bowling_role_ctx_join:
                base += (
                    "\nLEFT JOIN innings_bowling_role_ctx bctx ON b.match_id = bctx.match_id "
                    "AND b.innings_number = bctx.innings_number AND b.player_id = bctx.player_id"
                )
    else:
        if domain == "team":
            base = """
            FROM deliveries d
            JOIN matches m ON d.match_id = m.match_id
            JOIN innings inn ON d.match_id = inn.match_id AND d.innings_number = inn.innings_number
            LEFT JOIN players bat_p ON d.batter_id = bat_p.player_id
            LEFT JOIN players bowl_p ON d.bowler_id = bowl_p.player_id
            LEFT JOIN teams tm ON d.batting_team_id = tm.team_id
            LEFT JOIN teams opp ON d.bowling_team_id = opp.team_id
            LEFT JOIN venues v ON m.venue_id = v.venue_id
            LEFT JOIN series ser ON m.series_id = ser.series_id
            """
        else:
            if domain == "batting":
                sq_player = "d.batter_id"
                tm_col = "d.batting_team_id"
                opp_col = "d.bowling_team_id"
            else:
                sq_player = "d.bowler_id"
                tm_col = "d.bowling_team_id"
                opp_col = "d.batting_team_id"

            base = f"""
            FROM deliveries d
            JOIN matches m ON d.match_id = m.match_id
            JOIN innings inn ON d.match_id = inn.match_id AND d.innings_number = inn.innings_number
            LEFT JOIN match_squads sq ON d.match_id = sq.match_id AND {sq_player} = sq.player_id
            LEFT JOIN players bat_p ON d.batter_id = bat_p.player_id
            LEFT JOIN players bowl_p ON d.bowler_id = bowl_p.player_id
            LEFT JOIN teams tm ON {tm_col} = tm.team_id
            LEFT JOIN teams opp ON {opp_col} = opp.team_id
            LEFT JOIN venues v ON m.venue_id = v.venue_id
            LEFT JOIN series ser ON m.series_id = ser.series_id
            """
        if plan.needs_delivery_phases_join or plan.needs_true_ctx_join:
            base += "\nLEFT JOIN delivery_phases dp ON d.delivery_id = dp.delivery_id"
        if plan.needs_true_ctx_join:
            base += (
                "\nLEFT JOIN match_pitch_factors mpf ON d.match_id = mpf.match_id"
                "\nLEFT JOIN true_context_baselines tcb "
                "ON m.format = tcb.format AND m.gender = tcb.gender "
                "AND m.calendar_year = tcb.calendar_year "
                "AND LEAST(d.innings_number, 4) = tcb.innings_bucket "
                "AND COALESCE(bowl_p.bowling_category, 'unknown') = tcb.bowler_cat "
                "AND dp.phase_group = tcb.phase_group"
            )
        if plan.needs_batting_pos_join:
            base += (
                "\nLEFT JOIN innings_batting ib ON d.match_id = ib.match_id "
                "AND d.innings_number = ib.innings_number AND d.batter_id = ib.player_id"
            )
        if plan.needs_bowling_pos_join:
            base += (
                "\nLEFT JOIN innings_bowling ibw ON d.match_id = ibw.match_id "
                "AND d.innings_number = ibw.innings_number AND d.bowler_id = ibw.player_id"
            )
        if plan.needs_bowling_role_join:
            base += (
                "\nLEFT JOIN innings_bowling_roles br ON d.match_id = br.match_id "
                "AND d.innings_number = br.innings_number AND d.bowler_id = br.player_id"
            )

    if plan.needs_match_agg_cte:
        base += "\nLEFT JOIN _match_agg ma ON m.match_id = ma.match_id"
    return base


def _match_agg_cte_sql() -> str:
    return (
        "_match_agg AS (\n"
        "    SELECT match_id,\n"
        "           CAST(SUM(total_runs) AS INTEGER) AS match_total_runs,\n"
        "           CAST(SUM(total_wickets) AS INTEGER) AS match_total_wickets\n"
        "    FROM innings\n"
        "    WHERE NOT is_super_over\n"
        "    GROUP BY match_id\n"
        ")"
    )


def compile_query(plan: ValidatedQueryPlan) -> CompiledQuery:
    """Compile a ValidatedQueryPlan into parameterized DuckDB SQL queries."""
    req = plan.request
    domain = req.domain
    gran = plan.granularity

    # 1. Build SELECT dimensions & GROUP BY expressions (deduplicating repeated output keys)
    columns_meta: list[ColumnMeta] = []
    select_dims: list[str] = []
    group_by_exprs: list[str] = []
    seen_dim_keys: set[str] = set()

    for gspec in plan.group_specs:
        for out_key, label, val_type, sc_map, del_map in gspec.columns:
            if out_key in seen_dim_keys:
                continue
            seen_dim_keys.add(out_key)
            expr_map = sc_map if gran == "scorecard" else del_map
            sql_expr = expr_map.get(domain) or expr_map["*"]
            select_dims.append(f'{sql_expr} AS "{out_key}"')
            group_by_exprs.append(sql_expr)
            columns_meta.append(
                ColumnMeta(key=out_key, label=label, type=val_type, role="dimension")
            )

    # 2. Build WHERE clause + params
    where_params: list[Any] = []
    where_parts: list[str] = []
    if gran == "ball_by_ball" and not req.include_super_overs:
        where_parts.append("(NOT d.is_super_over)")
    elif gran == "scorecard" and domain == "team" and not req.include_super_overs:
        where_parts.append("(NOT inn.is_super_over)")

    user_where = _compile_filter_group(req.filters, domain, gran, where_params)
    if user_where:
        where_parts.append(user_where)
    where_sql = ("WHERE " + " AND ".join(where_parts)) if where_parts else ""

    from_clause = _build_from_clause(plan)

    # 3. Build metric SELECT expressions & HAVING expressions
    metric_expr_by_key: dict[str, str] = {}
    select_metrics: list[str] = []
    all_metrics = plan.metric_specs + plan.extra_having_metrics

    if plan.needs_innings_rollup:
        # In ball_by_ball mode with high_score/50s/100s/5w, roll up filtered deliveries to innings
        # level first, then aggregate to final group_by grain.
        entity_col = "d.batter_id" if domain == "batting" else "d.bowler_id"
        ir_dim_select = ",\n        ".join(select_dims)
        ir_dim_group = ", ".join(group_by_exprs)
        dim_aliases = [f'ir."{k}"' for k in seen_dim_keys]

        for mspec in plan.metric_specs:
            columns_meta.append(
                ColumnMeta(
                    key=mspec.key,
                    label=mspec.label,
                    type="number",
                    role="metric",
                    format=mspec.format,
                    higher_is_better=mspec.higher_is_better,
                    category=mspec.category,
                )
            )

        # Compute base per-innings sums in CTE `_ir`
        rpi_c = "tcb.mu_phase_rpi" if plan.is_phase_scoped else "tcb.mu_inn_rpi"
        mod_rpi_c = "tcb.mod_phase_rpi" if plan.is_phase_scoped else "tcb.mod_inn_rpi"
        true_ir_cols = ""
        if plan.needs_true_ctx_join:
            true_ir_cols = (
                ",\n           SUM(CASE WHEN d.is_batter_ball_faced THEN tcb.mu_rpb * COALESCE(mpf.pitch_rpb_factor, 1.0) ELSE 0.0 END) AS inn_exp_runs"
                ",\n           SUM(CASE WHEN d.is_batter_ball_faced THEN tcb.mu_wkt_prob * COALESCE(mpf.pitch_wkt_factor, 1.0) ELSE 0.0 END) AS inn_exp_dis"
                ",\n           SUM(CASE WHEN d.is_batter_ball_faced THEN tcb.mu_bdry_prob * COALESCE(mpf.pitch_bdry_factor, 1.0) ELSE 0.0 END) AS inn_exp_bdry"
                ",\n           SUM(CASE WHEN d.is_batter_ball_faced THEN tcb.mu_dot_prob * COALESCE(mpf.pitch_dot_factor, 1.0) ELSE 0.0 END) AS inn_exp_dot"
                ",\n           SUM(CASE WHEN d.is_batter_ball_faced THEN tcb.mod_rpb ELSE 0.0 END) AS inn_mod_runs"
                ",\n           SUM(CASE WHEN d.is_batter_ball_faced THEN tcb.mod_wkt_prob ELSE 0.0 END) AS inn_mod_dis"
                ",\n           SUM(CASE WHEN d.is_batter_ball_faced THEN tcb.mod_bdry_prob ELSE 0.0 END) AS inn_mod_bdry"
                ",\n           SUM(CASE WHEN d.is_batter_ball_faced THEN tcb.mod_dot_prob ELSE 0.0 END) AS inn_mod_dot"
                f",\n           AVG({rpi_c} * COALESCE(mpf.pitch_rpi_factor, 1.0)) FILTER (WHERE d.is_batter_ball_faced) AS inn_exp_rpi"
                f",\n           AVG({mod_rpi_c}) FILTER (WHERE d.is_batter_ball_faced) AS inn_mod_rpi"
                ",\n           SUM(CASE WHEN d.is_legal_ball THEN tcb.mu_bowl_rpb * COALESCE(mpf.pitch_rpb_factor, 1.0) ELSE 0.0 END) AS inn_bowl_exp_runs"
                ",\n           SUM(CASE WHEN d.is_legal_ball THEN tcb.mu_bowl_wkt_prob * COALESCE(mpf.pitch_wkt_factor, 1.0) ELSE 0.0 END) AS inn_bowl_exp_wkts"
                ",\n           SUM(CASE WHEN d.is_legal_ball THEN tcb.mu_bowl_dot_prob * COALESCE(mpf.pitch_dot_factor, 1.0) ELSE 0.0 END) AS inn_bowl_exp_dot"
                ",\n           SUM(CASE WHEN d.is_legal_ball THEN tcb.mod_bowl_rpb ELSE 0.0 END) AS inn_bowl_mod_runs"
                ",\n           SUM(CASE WHEN d.is_legal_ball THEN tcb.mod_bowl_wkt_prob ELSE 0.0 END) AS inn_bowl_mod_wkts"
                ",\n           SUM(CASE WHEN d.is_legal_ball THEN tcb.mod_bowl_dot_prob ELSE 0.0 END) AS inn_bowl_mod_dot"
            )

        ir_cte = (
            "_ir AS (\n"
            f"    SELECT {ir_dim_select},\n"
            f"           d.match_id AS _mid,\n"
            f"           d.innings_number AS _inn,\n"
            f"           {entity_col} AS _eid,\n"
            f"           MAX(m.format) AS _fmt,\n"
            f"           CAST(COALESCE(SUM(d.runs_batter), 0) AS INTEGER) AS inn_runs,\n"
            f"           CAST(SUM(CASE WHEN d.is_batter_ball_faced THEN 1 ELSE 0 END) AS INTEGER) AS inn_balls,\n"
            f"           CAST(SUM(CASE WHEN d.is_wicket AND d.player_out_id = d.batter_id "
            f"                AND LOWER(COALESCE(d.wicket_kind, '')) NOT IN ('retired hurt', 'retired not out') "
            f"                THEN 1 ELSE 0 END) AS INTEGER) AS inn_dis,\n"
            f"           CAST(SUM(CASE WHEN d.is_boundary_four THEN 1 ELSE 0 END) AS INTEGER) AS inn_fours,\n"
            f"           CAST(SUM(CASE WHEN d.is_boundary_six THEN 1 ELSE 0 END) AS INTEGER) AS inn_sixes,\n"
            f"           CAST(SUM(CASE WHEN d.is_batter_ball_faced AND (d.is_boundary_four OR d.is_boundary_six) THEN 1 ELSE 0 END) AS INTEGER) AS inn_bf_bdry,\n"
            f"           CAST(SUM(CASE WHEN d.is_batter_ball_faced AND d.is_dot_ball_batter THEN 1 ELSE 0 END) AS INTEGER) AS inn_dot_bat,\n"
            f"           CAST(SUM(CASE WHEN d.is_legal_ball THEN 1 ELSE 0 END) AS INTEGER) AS inn_legal,\n"
            f"           CAST(COALESCE(SUM(d.runs_batter + d.wides + d.noballs), 0) AS INTEGER) AS inn_runs_conc,\n"
            f"           CAST(SUM(CASE WHEN d.is_bowler_wicket THEN 1 ELSE 0 END) AS INTEGER) AS inn_wickets,\n"
            f"           CAST(SUM(CASE WHEN d.is_legal_ball AND d.is_dot_ball_bowler THEN 1 ELSE 0 END) AS INTEGER) AS inn_dot_bowl,\n"
            f"           CAST(SUM(CASE WHEN d.is_legal_ball AND (d.is_boundary_four OR d.is_boundary_six) THEN 1 ELSE 0 END) AS INTEGER) AS inn_conc_bdry"
            f"{true_ir_cols}\n"
            f"    {from_clause}\n"
            f"    {where_sql}\n"
            f"    GROUP BY {ir_dim_group}, d.match_id, d.innings_number, {entity_col}\n"
            ")"
        )
        ir_metric_map = {
            "matches": "CAST(COUNT(DISTINCT ir._mid) AS INTEGER)",
            "innings": "CAST(COUNT(*) AS INTEGER)",
            "not_outs": "CAST(COUNT(*) - COALESCE(SUM(ir.inn_dis), 0) AS INTEGER)",
            "dismissals": "CAST(COALESCE(SUM(ir.inn_dis), 0) AS INTEGER)",
            "runs": "CAST(COALESCE(SUM(ir.inn_runs), 0) AS INTEGER)",
            "balls_faced": "CAST(COALESCE(SUM(ir.inn_balls), 0) AS INTEGER)",
            "batting_average": "ROUND(CAST(SUM(ir.inn_runs) AS DOUBLE) / NULLIF(SUM(ir.inn_dis), 0), 2)",
            "strike_rate": "ROUND((CAST(SUM(ir.inn_runs) AS DOUBLE) * 100.0) / NULLIF(SUM(ir.inn_balls), 0), 2)",
            "high_score": "CAST(MAX(ir.inn_runs) AS INTEGER)",
            "fifties": "CAST(COUNT(*) FILTER (WHERE ir.inn_runs >= 50 AND ir.inn_runs < 100) AS INTEGER)",
            "hundreds": "CAST(COUNT(*) FILTER (WHERE ir.inn_runs >= 100) AS INTEGER)",
            "fours": "CAST(COALESCE(SUM(ir.inn_fours), 0) AS INTEGER)",
            "sixes": "CAST(COALESCE(SUM(ir.inn_sixes), 0) AS INTEGER)",
            "boundary_pct": "ROUND((CAST(SUM(ir.inn_bf_bdry) AS DOUBLE) * 100.0) / NULLIF(SUM(ir.inn_balls), 0), 2)",
            "dot_pct": (
                "ROUND((CAST(SUM(ir.inn_dot_bat) AS DOUBLE) * 100.0) / NULLIF(SUM(ir.inn_balls), 0), 2)"
                if domain == "batting"
                else "ROUND((CAST(SUM(ir.inn_dot_bowl) AS DOUBLE) * 100.0) / NULLIF(SUM(ir.inn_legal), 0), 2)"
            ),
            "balls_per_dismissal": "ROUND(CAST(SUM(ir.inn_balls) AS DOUBLE) / NULLIF(SUM(ir.inn_dis), 0), 1)",
            "balls_per_boundary": "ROUND(CAST(SUM(ir.inn_balls) AS DOUBLE) / NULLIF(SUM(ir.inn_bf_bdry), 0), 1)",
            "balls_bowled": "CAST(COALESCE(SUM(ir.inn_legal), 0) AS INTEGER)",
            "overs": "ROUND(CAST(COALESCE(SUM(ir.inn_legal), 0) AS DOUBLE) / 6.0, 1)",
            "maidens": "CAST(0 AS INTEGER)",
            "runs_conceded": "CAST(COALESCE(SUM(ir.inn_runs_conc), 0) AS INTEGER)",
            "wickets": "CAST(COALESCE(SUM(ir.inn_wickets), 0) AS INTEGER)",
            "bowling_average": "ROUND(CAST(SUM(ir.inn_runs_conc) AS DOUBLE) / NULLIF(SUM(ir.inn_wickets), 0), 2)",
            "economy_rate": "ROUND((CAST(SUM(ir.inn_runs_conc) AS DOUBLE) * 6.0) / NULLIF(SUM(ir.inn_legal), 0), 2)",
            "bowling_strike_rate": "ROUND(CAST(SUM(ir.inn_legal) AS DOUBLE) / NULLIF(SUM(ir.inn_wickets), 0), 1)",
            "five_wickets": "CAST(COUNT(*) FILTER (WHERE ir.inn_wickets >= 5) AS INTEGER)",
            "boundary_conceded_pct": "ROUND((CAST(SUM(ir.inn_conc_bdry) AS DOUBLE) * 100.0) / NULLIF(SUM(ir.inn_legal), 0), 2)",
        }
        ctx_keys = BATTING_CTX_JOIN_METRICS if domain == "batting" else BOWLING_CTX_JOIN_METRICS
        for mk in ctx_keys:
            ir_metric_map[mk] = (
                build_pos_batting_ir_sql(mk)
                if domain == "batting"
                else build_pos_bowling_ir_sql(mk)
            )
        if plan.needs_true_ctx_join:
            if domain == "batting":
                ir_metric_map.update({
                    "true_avg_index": "ROUND(100.0 * ((CAST(SUM(ir.inn_runs) AS DOUBLE) / NULLIF(SUM(ir.inn_dis), 0)) / NULLIF(SUM(ir.inn_exp_runs) / NULLIF(SUM(ir.inn_exp_dis), 0), 0)), 1)",
                    "true_adj_avg": "ROUND(((CAST(SUM(ir.inn_runs) AS DOUBLE) / NULLIF(SUM(ir.inn_dis), 0)) / NULLIF(SUM(ir.inn_exp_runs) / NULLIF(SUM(ir.inn_exp_dis), 0), 0)) * (SUM(ir.inn_mod_runs) / NULLIF(SUM(ir.inn_mod_dis), 0)), 2)",
                    "true_sr_index": "ROUND(100.0 * (CAST(SUM(ir.inn_runs) AS DOUBLE) / NULLIF(SUM(ir.inn_exp_runs), 0)), 1)",
                    "true_adj_sr": "ROUND((CAST(SUM(ir.inn_runs) AS DOUBLE) / NULLIF(SUM(ir.inn_exp_runs), 0)) * ((SUM(ir.inn_mod_runs) * 100.0) / NULLIF(SUM(ir.inn_balls), 0)), 2)",
                    "true_rpi_index": "ROUND(100.0 * ((CAST(SUM(ir.inn_runs) AS DOUBLE) / NULLIF(COUNT(*), 0)) / NULLIF(AVG(ir.inn_exp_rpi), 0)), 1)",
                    "true_adj_rpi": "ROUND(((CAST(SUM(ir.inn_runs) AS DOUBLE) / NULLIF(COUNT(*), 0)) / NULLIF(AVG(ir.inn_exp_rpi), 0)) * AVG(ir.inn_mod_rpi), 2)",
                    "true_boundary_pct_index": "ROUND(100.0 * (CAST(SUM(ir.inn_bf_bdry) AS DOUBLE) / NULLIF(SUM(ir.inn_exp_bdry), 0)), 1)",
                    "true_adj_boundary_pct": "ROUND((CAST(SUM(ir.inn_bf_bdry) AS DOUBLE) / NULLIF(SUM(ir.inn_exp_bdry), 0)) * ((SUM(ir.inn_mod_bdry) * 100.0) / NULLIF(SUM(ir.inn_balls), 0)), 2)",
                    "true_dot_pct_index": "ROUND(100.0 * (SUM(ir.inn_exp_dot) / NULLIF(CAST(SUM(ir.inn_dot_bat) AS DOUBLE), 0)), 1)",
                    "true_adj_dot_pct": "ROUND((CAST(SUM(ir.inn_dot_bat) AS DOUBLE) / NULLIF(SUM(ir.inn_exp_dot), 0)) * ((SUM(ir.inn_mod_dot) * 100.0) / NULLIF(SUM(ir.inn_balls), 0)), 2)",
                })
            elif domain == "bowling":
                ir_metric_map.update({
                    "true_bowl_avg_index": "ROUND(100.0 * ((SUM(ir.inn_bowl_exp_runs) / NULLIF(SUM(ir.inn_bowl_exp_wkts), 0)) / NULLIF(CAST(SUM(ir.inn_runs_conc) AS DOUBLE) / NULLIF(SUM(ir.inn_wickets), 0), 0)), 1)",
                    "true_adj_bowl_avg": "ROUND((SUM(ir.inn_bowl_mod_runs) / NULLIF(SUM(ir.inn_bowl_mod_wkts), 0)) * ((CAST(SUM(ir.inn_runs_conc) AS DOUBLE) / NULLIF(SUM(ir.inn_wickets), 0)) / NULLIF(SUM(ir.inn_bowl_exp_runs) / NULLIF(SUM(ir.inn_bowl_exp_wkts), 0), 0)), 2)",
                    "true_econ_index": "ROUND(100.0 * (SUM(ir.inn_bowl_exp_runs) / NULLIF(CAST(SUM(ir.inn_runs_conc) AS DOUBLE), 0)), 1)",
                    "true_adj_econ": "ROUND((CAST(SUM(ir.inn_runs_conc) AS DOUBLE) / NULLIF(SUM(ir.inn_bowl_exp_runs), 0)) * ((SUM(ir.inn_bowl_mod_runs) * 6.0) / NULLIF(SUM(ir.inn_legal), 0)), 2)",
                    "true_bowl_sr_index": "ROUND(100.0 * (CAST(SUM(ir.inn_wickets) AS DOUBLE) / NULLIF(SUM(ir.inn_bowl_exp_wkts), 0)), 1)",
                    "true_adj_bowl_sr": "ROUND((SUM(ir.inn_bowl_exp_wkts) / NULLIF(CAST(SUM(ir.inn_wickets) AS DOUBLE), 0)) * (CAST(SUM(ir.inn_legal) AS DOUBLE) / NULLIF(SUM(ir.inn_bowl_mod_wkts), 0)), 1)",
                    "true_bowl_dot_pct_index": "ROUND(100.0 * (CAST(SUM(ir.inn_dot_bowl) AS DOUBLE) / NULLIF(SUM(ir.inn_bowl_exp_dot), 0)), 1)",
                    "true_adj_bowl_dot_pct": "ROUND((CAST(SUM(ir.inn_dot_bowl) AS DOUBLE) / NULLIF(SUM(ir.inn_bowl_exp_dot), 0)) * ((SUM(ir.inn_bowl_mod_dot) * 100.0) / NULLIF(SUM(ir.inn_legal), 0)), 2)",
                })

        for mspec in all_metrics:
            metric_expr_by_key[mspec.key] = ir_metric_map[mspec.key]
        for mspec in plan.metric_specs:
            select_metrics.append(f'{metric_expr_by_key[mspec.key]} AS "{mspec.key}"')

        having_params: list[Any] = []
        having_parts = [
            _compile_having_condition(hc, metric_expr_by_key[hc.metric], having_params)
            for hc in req.having
        ]
        having_sql = ("HAVING " + " AND ".join(having_parts)) if having_parts else ""

        ir_joins: list[str] = []
        if plan.needs_batting_pos_ctx_join:
            ir_joins.append(
                "LEFT JOIN innings_batting_positional_ctx pctx "
                "ON ir._mid = pctx.match_id AND ir._inn = pctx.innings_number AND ir._eid = pctx.player_id"
            )
        if plan.needs_bowling_role_ctx_join:
            ir_joins.append(
                "LEFT JOIN innings_bowling_role_ctx bctx "
                "ON ir._mid = bctx.match_id AND ir._inn = bctx.innings_number AND ir._eid = bctx.player_id"
            )
        ir_join_sql = ("\n" + "\n".join(ir_joins)) if ir_joins else ""

        ctes = ([_match_agg_cte_sql()] if plan.needs_match_agg_cte else []) + [ir_cte]
        with_sql = "WITH " + ",\n".join(ctes)
        agg_select = ",\n    ".join(dim_aliases + select_metrics)
        agg_select_main = ",\n    ".join(
            [*dim_aliases, *select_metrics, f'CAST(COUNT(*) OVER () AS BIGINT) AS "{TOTAL_ROWS_SENTINEL}"']
        )
        agg_group = ", ".join(dim_aliases)

        base_agg_sql = (
            f"{with_sql}\n"
            f"SELECT\n    {agg_select}\n"
            f"FROM _ir ir{ir_join_sql}\n"
            f"GROUP BY {agg_group}\n"
            f"{having_sql}"
        )
        main_agg_sql = (
            f"{with_sql}\n"
            f"SELECT\n    {agg_select_main}\n"
            f"FROM _ir ir{ir_join_sql}\n"
            f"GROUP BY {agg_group}\n"
            f"{having_sql}"
        )
    else:
        for mspec in all_metrics:
            if gran == "ball_by_ball" and mspec.key in {"true_rpi_index", "true_adj_rpi"}:
                m_sql = build_true_batting_sql(
                    mspec.key,
                    phase_scoped=plan.is_phase_scoped,
                    team_level=(domain == "team"),
                )
            else:
                m_sql = mspec.scorecard_sql if gran == "scorecard" else mspec.delivery_sql
            assert m_sql is not None
            metric_expr_by_key[mspec.key] = m_sql

        for mspec in plan.metric_specs:
            select_metrics.append(f'{metric_expr_by_key[mspec.key]} AS "{mspec.key}"')
            columns_meta.append(
                ColumnMeta(
                    key=mspec.key,
                    label=mspec.label,
                    type="number",
                    role="metric",
                    format=mspec.format,
                    higher_is_better=mspec.higher_is_better,
                    category=mspec.category,
                )
            )

        having_params = []
        having_parts = [
            _compile_having_condition(hc, metric_expr_by_key[hc.metric], having_params)
            for hc in req.having
        ]
        having_sql = ("HAVING " + " AND ".join(having_parts)) if having_parts else ""

        with_sql = f"WITH {_match_agg_cte_sql()}\n" if plan.needs_match_agg_cte else ""
        agg_select = ",\n    ".join(select_dims + select_metrics)
        agg_select_main = ",\n    ".join(
            [*select_dims, *select_metrics, f'CAST(COUNT(*) OVER () AS BIGINT) AS "{TOTAL_ROWS_SENTINEL}"']
        )
        agg_group = ", ".join(group_by_exprs)

        base_agg_sql = (
            f"{with_sql}"
            f"SELECT\n    {agg_select}\n"
            f"{from_clause}\n"
            f"{where_sql}\n"
            f"GROUP BY {agg_group}\n"
            f"{having_sql}"
        )
        main_agg_sql = (
            f"{with_sql}"
            f"SELECT\n    {agg_select_main}\n"
            f"{from_clause}\n"
            f"{where_sql}\n"
            f"GROUP BY {agg_group}\n"
            f"{having_sql}"
        )

    # 4. ORDER BY, LIMIT, OFFSET
    order_clauses: list[str] = []
    if req.sort:
        for s in req.sort:
            direction = "ASC" if s.direction == "asc" else "DESC"
            order_clauses.append(f'"{s.field}" {direction} NULLS LAST')
    elif plan.metric_specs:
        order_clauses.append(f'"{plan.metric_specs[0].key}" DESC NULLS LAST')
    order_sql = ("ORDER BY " + ", ".join(order_clauses)) if order_clauses else ""

    main_params = [*where_params, *having_params, req.limit, req.offset]
    main_sql = f"{main_agg_sql}\n{order_sql}\nLIMIT ? OFFSET ?"

    count_params = [*where_params, *having_params]
    count_sql = f"SELECT COUNT(*) FROM ({base_agg_sql}) _cnt"

    # 5. Included matches count & excluded scorecard-only match count (for granularity transparency)
    with_match = f"WITH {_match_agg_cte_sql()}\n" if plan.needs_match_agg_cte else ""
    matches_sql = (
        f"{with_match}SELECT CAST(COUNT(DISTINCT m.match_id) AS INTEGER) "
        f"{from_clause} {where_sql}"
    )
    matches_params = list(where_params)

    excluded_sql: str | None = None
    excluded_params: list[Any] = []
    if gran == "ball_by_ball":
        # Count legacy scorecard_only matches that match all scorecard-compatible filters
        sc_where = _compile_filter_group(
            req.filters, domain, "scorecard", excluded_params, skip_unsupported=True
        )
        if domain == "team":
            sc_from = (
                "FROM innings inn "
                "JOIN matches m ON inn.match_id = m.match_id "
                "LEFT JOIN teams tm ON inn.batting_team_id = tm.team_id "
                "LEFT JOIN teams opp ON inn.bowling_team_id = opp.team_id "
                "LEFT JOIN venues v ON m.venue_id = v.venue_id "
                "LEFT JOIN series ser ON m.series_id = ser.series_id "
            )
        else:
            sc_table = "innings_batting" if domain == "batting" else "innings_bowling"
            sc_from = (
                f"FROM {sc_table} b "
                "JOIN matches m ON b.match_id = m.match_id "
                "JOIN innings inn ON b.match_id = inn.match_id AND b.innings_number = inn.innings_number "
                "LEFT JOIN match_squads sq ON b.match_id = sq.match_id AND b.player_id = sq.player_id "
                "LEFT JOIN players p ON b.player_id = p.player_id "
                "LEFT JOIN teams tm ON b.team_id = tm.team_id "
                "LEFT JOIN teams opp ON b.opposition_id = opp.team_id "
                "LEFT JOIN venues v ON m.venue_id = v.venue_id "
                "LEFT JOIN series ser ON m.series_id = ser.series_id "
            )
            if plan.needs_bowling_role_join and domain == "bowling":
                sc_from += (
                    "LEFT JOIN innings_bowling_roles br ON b.match_id = br.match_id "
                    "AND b.innings_number = br.innings_number AND b.player_id = br.player_id "
                )
        if plan.needs_match_agg_cte:
            sc_from += "LEFT JOIN _match_agg ma ON m.match_id = ma.match_id "
        conds = ["m.data_granularity = 'scorecard_only'"]
        if sc_where:
            conds.append(sc_where)
        excluded_sql = (
            f"{with_match}SELECT CAST(COUNT(DISTINCT m.match_id) AS INTEGER) "
            f"{sc_from} WHERE " + " AND ".join(conds)
        )

    return CompiledQuery(
        sql=main_sql,
        params=main_params,
        count_sql=count_sql,
        count_params=count_params,
        matches_sql=matches_sql,
        matches_params=matches_params,
        excluded_scorecard_sql=excluded_sql,
        excluded_scorecard_params=excluded_params,
        columns=columns_meta,
    )
