"""Multi-stream DuckDB query compiler & executor for All-Round Mode, Qualified Axes/Spokes & Mixed Granularity."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import duckdb

from backend.app.query_engine.ast_validator import (
    QueryValidationError,
    _iter_filter_conditions,
)
from backend.app.query_engine.registry import (
    ALL_ROUND_COMPOSITE_METRICS,
    BASE_METRICS,
    BATTING_CTX_JOIN_METRICS,
    BOWLING_CTX_JOIN_METRICS,
    DEFAULT_METRICS_BY_DOMAIN,
    FILTER_FIELDS,
    GROUP_BY_DIMENSIONS,
    TRUE_BATTING_METRICS,
    TRUE_BOWLING_METRICS,
    MetricSpec,
    build_pos_batting_ir_sql,
    build_pos_batting_sql,
    build_pos_bowling_ir_sql,
    build_pos_bowling_sql,
    build_true_batting_sql,
    build_true_bowling_sql,
    phase_filter_to_bowling_roles,
    phase_filter_to_sql,
)
from backend.app.query_engine.sql_compiler import (
    TOTAL_ROWS_SENTINEL,
    _compile_filter_group,
    _compile_having_condition,
    _match_agg_cte_sql,
)
from backend.app.schemas.query import (
    ColumnMeta,
    HavingCondition,
    QueryMeta,
    QueryRequest,
    QueryResponse,
    SQLPreviewResponse,
)

StreamName = str  # 'sc_bat' | 'sc_bowl' | 'bbb_bat' | 'bbb_bowl'

_BAT_KEYS: frozenset[str] = frozenset(BASE_METRICS["batting"].keys()) | {
    "bat_matches",
    "bat_innings",
    "bat_cricwar",
    "wins",
    "total_runs",
    "total_wickets",
    "runs_per_wicket",
    "run_rate",
}
_BOWL_KEYS: frozenset[str] = frozenset(BASE_METRICS["bowling"].keys()) | {
    "bowl_matches",
    "bowl_innings",
    "bowl_cricwar",
}
_COLLISION_BOWL_KEYS: frozenset[str] = frozenset({
    "bowl_matches",
    "bowl_innings",
    "balls_bowled",
    "overs",
    "maidens",
    "runs_conceded",
    "wickets",
    "bowling_average",
    "economy_rate",
    "bowling_strike_rate",
    "bowl_match_factor",
    "five_wickets",
    "boundary_conceded_pct",
    "pos_bowl_avg_index",
    "pos_adj_bowl_avg",
    "pos_econ_index",
    "pos_adj_econ",
    "pos_bowl_sr_index",
    "pos_adj_bowl_sr",
    "true_bowl_avg_index",
    "true_adj_bowl_avg",
    "true_econ_index",
    "true_adj_econ",
    "true_bowl_sr_index",
    "true_adj_bowl_sr",
    "true_bowl_dot_pct_index",
    "true_adj_bowl_dot_pct",
    "bowl_cricwar",
})

_BBB_FILTER_FIELDS: frozenset[str] = frozenset({
    "phase",
    "powerplay_filter",
    "powerplay_type",
    "powerplay_era_regime",
    "over_number",
    "team_score_before",
    "team_wickets_before",
    "line_bucket",
    "length_bucket",
    "release_speed",
    "control_flag",
})


def should_use_multi_stream(request: QueryRequest) -> bool:
    """Determine if a QueryRequest requires multi-stream cohort joining."""
    if request.domain == "all_round":
        return True
    if request.qualified_metrics:
        return True
    if any(
        hc.phase or hc.source_domain or hc.bowler_category for hc in request.having
    ):
        return True

    # Also detect mixed scorecard-only Positional + ball-by-ball True metrics in one table
    dom_metrics = BASE_METRICS.get(request.domain, {})
    req_keys = list(request.metrics or DEFAULT_METRICS_BY_DOMAIN.get(request.domain, []))
    req_keys += [hc.metric for hc in request.having]
    has_sc_only = any(
        k in BATTING_CTX_JOIN_METRICS
        or k in BOWLING_CTX_JOIN_METRICS
        or (dom_metrics.get(k) and dom_metrics[k].delivery_sql is None)
        for k in req_keys
    )
    has_bbb_metric = any(
        dom_metrics.get(k) and dom_metrics[k].granularity == "ball_by_ball" for k in req_keys
    )
    has_global_ball_filter = any(
        c.field in _BBB_FILTER_FIELDS or FILTER_FIELDS.get(c.field, None) and FILTER_FIELDS[c.field].requires_ball_by_ball(request.domain)
        for c in _iter_filter_conditions(request.filters)
    )
    return has_sc_only and has_bbb_metric and not has_global_ball_filter


def _sanitize_alias(alias: str) -> str:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", alias):
        raise QueryValidationError(f"Invalid metric alias {alias!r}")
    return alias


def _canonical_metric_spec(metric: str, source_domain: str | None, req_domain: str) -> MetricSpec:
    # Normalize prefixed keys to underlying discipline key for SQL builders
    if metric in BASE_METRICS.get(req_domain, {}):
        return BASE_METRICS[req_domain][metric]
    if source_domain in {"bowling", "team_bowl"} and metric in BASE_METRICS["bowling"]:
        return BASE_METRICS["bowling"][metric]
    if source_domain in {"batting", "team_bat"} and metric in BASE_METRICS["batting"]:
        return BASE_METRICS["batting"][metric]
    if metric in BASE_METRICS["all_round"]:
        return BASE_METRICS["all_round"][metric]
    if metric in BASE_METRICS["batting"]:
        return BASE_METRICS["batting"][metric]
    if metric in BASE_METRICS["bowling"]:
        return BASE_METRICS["bowling"][metric]
    if metric in BASE_METRICS["team"]:
        return BASE_METRICS["team"][metric]
    raise QueryValidationError(f"Unknown metric {metric!r}")


def _resolve_discipline(metric: str, source_domain: str | None, req_domain: str) -> str:
    if source_domain in {"batting", "team_bat"}:
        return "batting"
    if source_domain in {"bowling", "team_bowl"}:
        return "bowling"
    if req_domain == "bowling" and metric in _BOWL_KEYS:
        return "bowling"
    if metric in _COLLISION_BOWL_KEYS:
        return "bowling"
    if req_domain == "bowling":
        return "bowling"
    return "batting"


def _phase_human(phase: str | None, bowler_cat: str | None) -> str:
    labels = {
        "any_powerplay": "Powerplay",
        "mandatory_pp": "PP1",
        "batting_pp": "Batting PP",
        "bowling_pp": "Bowling PP",
        "middle": "Middle",
        "death": "Death",
        "unrestricted": "Unrestricted",
        "new_ball": "New Ball",
        "first_change": "1st Change",
        "old_ball": "Old Ball",
        "worn_ball": "Worn Ball",
        "second_new_ball": "2nd New Ball",
    }
    parts: list[str] = []
    if phase:
        parts.append(labels.get(phase, phase))
    if bowler_cat:
        parts.append("vs Spin" if bowler_cat == "spin" else "vs Pace")
    return " ".join(parts)


def _stream_for_metric(
    metric: str,
    discipline: str,
    phase: str | None,
    bowler_cat: str | None,
    global_has_bbb_filter: bool,
) -> StreamName:
    is_pos = metric in BATTING_CTX_JOIN_METRICS or metric in BOWLING_CTX_JOIN_METRICS
    if is_pos:
        if phase or bowler_cat:
            tag = re.sub(r"[^A-Za-z0-9_]", "_", f"{phase or 'all'}_{bowler_cat or 'all'}")
            return f"{'bbb_ir_bat' if discipline == 'batting' else 'bbb_ir_bowl'}__{tag}"
        if global_has_bbb_filter:
            return "bbb_ir_bat" if discipline == "batting" else "bbb_ir_bowl"
        return "sc_bat" if discipline == "batting" else "sc_bowl"

    is_true = metric in TRUE_BATTING_METRICS or metric in TRUE_BOWLING_METRICS
    is_bbb_only = is_true or metric in {"boundary_pct", "dot_pct", "boundary_conceded_pct", "balls_per_boundary"}
    if is_bbb_only or phase or bowler_cat or global_has_bbb_filter:
        return "bbb_bat" if discipline == "batting" else "bbb_bowl"
    return "sc_bat" if discipline == "batting" else "sc_bowl"


def _del_trad_batting_sql(metric: str, extra_cond: str | None) -> str:
    w_all = extra_cond if extra_cond else "TRUE"
    w_bf = f"(d.is_batter_ball_faced) AND ({extra_cond})" if extra_cond else "d.is_batter_ball_faced"
    w_dis = (
        f"({w_all}) AND d.is_wicket AND d.player_out_id = d.batter_id "
        "AND LOWER(COALESCE(d.wicket_kind, '')) NOT IN ('retired hurt', 'retired not out')"
    )
    if metric in {"matches", "bat_matches"}:
        return f"CAST(COUNT(DISTINCT d.match_id) FILTER (WHERE {w_all}) AS INTEGER)"
    if metric in {"innings", "bat_innings"}:
        return f"CAST(COUNT(DISTINCT d.match_id || ':' || CAST(d.innings_number AS VARCHAR)) FILTER (WHERE {w_all}) AS INTEGER)"
    if metric == "wins":
        return f"CAST(COUNT(DISTINCT d.match_id) FILTER (WHERE ({w_all}) AND m.result_type = 'win' AND m.winner_id = d.batting_team_id) AS INTEGER)"
    if metric == "runs":
        return f"CAST(COALESCE(SUM(d.runs_batter) FILTER (WHERE {w_all}), 0) AS INTEGER)"
    if metric == "total_runs":
        return f"CAST(COALESCE(SUM(d.runs_total) FILTER (WHERE {w_all}), 0) AS INTEGER)"
    if metric == "total_wickets":
        return f"CAST(SUM(CASE WHEN ({w_all}) AND d.is_wicket THEN 1 ELSE 0 END) AS INTEGER)"
    if metric == "runs_per_wicket":
        return f"ROUND(CAST(SUM(d.runs_total) FILTER (WHERE {w_all}) AS DOUBLE) / NULLIF(SUM(CASE WHEN ({w_all}) AND d.is_wicket THEN 1 ELSE 0 END), 0), 2)"
    if metric == "run_rate":
        return f"ROUND((CAST(SUM(d.runs_total) FILTER (WHERE {w_all}) AS DOUBLE) * 6.0) / NULLIF(SUM(CASE WHEN ({w_all}) AND d.is_legal_ball THEN 1 ELSE 0 END), 0), 2)"
    if metric == "balls_faced":
        return f"CAST(SUM(CASE WHEN {w_bf} THEN 1 ELSE 0 END) AS INTEGER)"
    if metric == "not_outs":
        return (
            f"CAST(COUNT(DISTINCT d.match_id || ':' || CAST(d.innings_number AS VARCHAR)) FILTER (WHERE {w_all}) "
            f"- SUM(CASE WHEN {w_dis} THEN 1 ELSE 0 END) AS INTEGER)"
        )
    if metric == "dismissals":
        return f"CAST(SUM(CASE WHEN {w_dis} THEN 1 ELSE 0 END) AS INTEGER)"
    if metric == "batting_average":
        return f"ROUND(CAST(SUM(d.runs_batter) FILTER (WHERE {w_all}) AS DOUBLE) / NULLIF(SUM(CASE WHEN {w_dis} THEN 1 ELSE 0 END), 0), 2)"
    if metric == "strike_rate":
        return f"ROUND((CAST(SUM(d.runs_batter) FILTER (WHERE {w_all}) AS DOUBLE) * 100.0) / NULLIF(SUM(CASE WHEN {w_bf} THEN 1 ELSE 0 END), 0), 2)"
    if metric == "fours":
        return f"CAST(SUM(CASE WHEN ({w_all}) AND d.is_boundary_four THEN 1 ELSE 0 END) AS INTEGER)"
    if metric == "sixes":
        return f"CAST(SUM(CASE WHEN ({w_all}) AND d.is_boundary_six THEN 1 ELSE 0 END) AS INTEGER)"
    if metric == "boundary_pct":
        return f"ROUND((CAST(SUM(CASE WHEN ({w_bf}) AND (d.is_boundary_four OR d.is_boundary_six) THEN 1 ELSE 0 END) AS DOUBLE) * 100.0) / NULLIF(SUM(CASE WHEN {w_bf} THEN 1 ELSE 0 END), 0), 2)"
    if metric == "dot_pct":
        return f"ROUND((CAST(SUM(CASE WHEN ({w_bf}) AND d.is_dot_ball_batter THEN 1 ELSE 0 END) AS DOUBLE) * 100.0) / NULLIF(SUM(CASE WHEN {w_bf} THEN 1 ELSE 0 END), 0), 2)"
    raise QueryValidationError(f"Metric {metric!r} is not supported at delivery granularity.")


def _del_trad_bowling_sql(metric: str, extra_cond: str | None) -> str:
    w_all = extra_cond if extra_cond else "TRUE"
    w_leg = f"(d.is_legal_ball) AND ({extra_cond})" if extra_cond else "d.is_legal_ball"
    w_wkt = f"(d.is_bowler_wicket) AND ({extra_cond})" if extra_cond else "d.is_bowler_wicket"
    if metric in {"matches", "bowl_matches"}:
        return f"CAST(COUNT(DISTINCT d.match_id) FILTER (WHERE {w_all}) AS INTEGER)"
    if metric in {"innings", "bowl_innings"}:
        return f"CAST(COUNT(DISTINCT d.match_id || ':' || CAST(d.innings_number AS VARCHAR)) FILTER (WHERE {w_all}) AS INTEGER)"
    if metric == "balls_bowled":
        return f"CAST(SUM(CASE WHEN {w_leg} THEN 1 ELSE 0 END) AS INTEGER)"
    if metric == "overs":
        return f"ROUND(CAST(SUM(CASE WHEN {w_leg} THEN 1 ELSE 0 END) AS DOUBLE) / 6.0, 1)"
    if metric == "runs_conceded":
        return f"CAST(COALESCE(SUM(d.runs_batter + d.wides + d.noballs) FILTER (WHERE {w_all}), 0) AS INTEGER)"
    if metric == "wickets":
        return f"CAST(SUM(CASE WHEN {w_wkt} THEN 1 ELSE 0 END) AS INTEGER)"
    if metric == "bowling_average":
        return f"ROUND(CAST(SUM(d.runs_batter + d.wides + d.noballs) FILTER (WHERE {w_all}) AS DOUBLE) / NULLIF(SUM(CASE WHEN {w_wkt} THEN 1 ELSE 0 END), 0), 2)"
    if metric == "economy_rate":
        return f"ROUND((CAST(SUM(d.runs_batter + d.wides + d.noballs) FILTER (WHERE {w_all}) AS DOUBLE) * 6.0) / NULLIF(SUM(CASE WHEN {w_leg} THEN 1 ELSE 0 END), 0), 2)"
    if metric == "bowling_strike_rate":
        return f"ROUND(CAST(SUM(CASE WHEN {w_leg} THEN 1 ELSE 0 END) AS DOUBLE) / NULLIF(SUM(CASE WHEN {w_wkt} THEN 1 ELSE 0 END), 0), 1)"
    if metric == "dot_pct":
        return f"ROUND((CAST(SUM(CASE WHEN ({w_leg}) AND d.is_dot_ball_bowler THEN 1 ELSE 0 END) AS DOUBLE) * 100.0) / NULLIF(SUM(CASE WHEN {w_leg} THEN 1 ELSE 0 END), 0), 2)"
    if metric == "boundary_conceded_pct":
        return f"ROUND((CAST(SUM(CASE WHEN ({w_leg}) AND (d.is_boundary_four OR d.is_boundary_six) THEN 1 ELSE 0 END) AS DOUBLE) * 100.0) / NULLIF(SUM(CASE WHEN {w_leg} THEN 1 ELSE 0 END), 0), 2)"
    raise QueryValidationError(f"Metric {metric!r} is not supported at delivery granularity.")


def _sc_metric_sql(metric: str, discipline: str, phase: str | None, bowler_cat: str | None) -> str:
    extra_parts: list[str] = []
    if discipline == "bowling":
        if phase:
            roles = phase_filter_to_bowling_roles(phase)
            if not roles:
                raise QueryValidationError(f"Bowling role mapping does not support phase {phase!r}")
            roles_list = ", ".join(f"'{r}'" for r in roles)
            extra_parts.append(f"br.bowling_role IN ({roles_list})")
        if bowler_cat:
            extra_parts.append(f"p.bowling_category = '{bowler_cat}'")
    extra_cond = " AND ".join(extra_parts) if extra_parts else None

    if discipline == "batting":
        if metric in BATTING_CTX_JOIN_METRICS:
            return build_pos_batting_sql(metric, extra_cond)
        if metric in {"bat_matches", "matches"}:
            return BASE_METRICS["batting"]["matches"].scorecard_sql or ""
        if metric in {"bat_innings", "innings"}:
            return BASE_METRICS["batting"]["innings"].scorecard_sql or ""
        if metric == "wins":
            return "CAST(COUNT(DISTINCT b.match_id) FILTER (WHERE m.result_type = 'win' AND m.winner_id = b.team_id) AS INTEGER)"
        if metric == "total_runs":
            return "CAST(COALESCE(SUM(inn.total_runs) / NULLIF(COUNT(DISTINCT b.player_id), 0), 0) AS INTEGER)"
        spec = BASE_METRICS["batting"].get(metric)
        if spec and spec.scorecard_sql:
            return spec.scorecard_sql
    else:
        if metric in BOWLING_CTX_JOIN_METRICS:
            return build_pos_bowling_sql(metric, extra_cond)
        if metric in {"bowl_matches", "matches"}:
            return BASE_METRICS["bowling"]["matches"].scorecard_sql or ""
        if metric in {"bowl_innings", "innings"}:
            return BASE_METRICS["bowling"]["innings"].scorecard_sql or ""
        spec = BASE_METRICS["bowling"].get(metric)
        if spec and spec.scorecard_sql:
            return spec.scorecard_sql
    raise QueryValidationError(f"Unsupported scorecard metric {metric!r} in multi-stream mode.")


def _bbb_metric_sql(
    metric: str,
    discipline: str,
    phase: str | None,
    bowler_cat: str | None,
    *,
    global_phase_scoped: bool,
    team_level: bool,
) -> str:
    parts: list[str] = []
    if phase:
        p_sql = phase_filter_to_sql(phase)
        if p_sql:
            parts.append(p_sql)
    if bowler_cat:
        parts.append(f"bowl_p.bowling_category = '{bowler_cat}'")
    extra_cond = " AND ".join(parts) if parts else None

    if discipline == "batting":
        if metric in TRUE_BATTING_METRICS:
            return build_true_batting_sql(
                metric,
                extra_cond,
                phase_scoped=(bool(phase) or global_phase_scoped),
                team_level=team_level,
            )
        return _del_trad_batting_sql(metric, extra_cond)
    if metric in TRUE_BOWLING_METRICS:
        return build_true_bowling_sql(metric, extra_cond)
    return _del_trad_bowling_sql(metric, extra_cond)


@dataclass(slots=True)
class _CompiledField:
    alias: str
    label: str
    stream: StreamName | None  # None for outer composite expression
    stream_expr: str | None
    outer_expr: str
    spec: MetricSpec
    is_visible: bool


def compile_and_execute_multi_stream(
    conn: duckdb.DuckDBPyConnection | None,
    request: QueryRequest,
    *,
    preview_only: bool = False,
) -> QueryResponse | SQLPreviewResponse:
    """Compile and optionally execute a multi-stream analytical query in DuckDB."""
    t0 = time.perf_counter()
    req_domain = request.domain
    group_keys = list(request.group_by) or (["team"] if req_domain == "team" else ["player"])
    if request.view_mode == "match_list" and "match" not in group_keys:
        group_keys.append("match")
    elif request.view_mode == "innings_list" and "innings" not in group_keys:
        group_keys.append("innings")

    # Validate group_by keys against batting/bowling expressions
    dim_specs = []
    seen_dim_keys: set[str] = set()
    dim_cols: list[tuple[str, str, str, dict[str, str], dict[str, str]]] = []
    for gk in group_keys:
        if gk not in GROUP_BY_DIMENSIONS:
            raise QueryValidationError(f"Unknown group_by dimension: {gk!r}")
        gspec = GROUP_BY_DIMENSIONS[gk]
        dim_specs.append(gspec)
        for col_tuple in gspec.columns:
            out_key = col_tuple[0]
            if out_key in seen_dim_keys:
                continue
            seen_dim_keys.add(out_key)
            sc_map, del_map = col_tuple[3], col_tuple[4]
            for gran_map in (sc_map, del_map):
                if "*" not in gran_map and ("batting" not in gran_map or "bowling" not in gran_map):
                    raise QueryValidationError(
                        f"Group-by {gk!r} is not supported across batting and bowling in multi-stream mode."
                    )
            dim_cols.append(col_tuple)

    conds = _iter_filter_conditions(request.filters)
    for c in conds:
        if c.field not in FILTER_FIELDS:
            raise QueryValidationError(f"Unknown filter field: {c.field!r}")
    global_has_bbb_filter = any(
        c.field in _BBB_FILTER_FIELDS or FILTER_FIELDS[c.field].requires_ball_by_ball("batting")
        for c in conds
    )
    global_phase_scoped = any(
        c.field in {"powerplay_filter", "powerplay_type", "phase", "over_number"}
        for c in conds
    ) or any(gk in {"phase", "phase_group", "powerplay_type"} for gk in group_keys)
    needs_match_agg = any(FILTER_FIELDS[c.field].requires_match_agg_cte for c in conds)
    needs_bat_pos = any(c.field == "batting_position" for c in conds) or "batting_position" in group_keys
    needs_bowl_pos = any(c.field == "bowling_position" for c in conds)
    needs_bowl_role = any(c.field == "bowling_role" for c in conds) or "bowling_role" in group_keys

    # Collect visible fields + HAVING helper fields
    fields: list[_CompiledField] = []
    seen_aliases: set[str] = set()
    stream_selects: dict[StreamName, list[str]] = {
        "sc_bat": [],
        "sc_bowl": [],
        "bbb_bat": [],
        "bbb_bowl": [],
        "bbb_ir_bat": [],
        "bbb_ir_bowl": [],
    }
    stream_flags: dict[StreamName, dict[str, bool]] = {
        s: {"pos": False, "true": False, "role": False} for s in stream_selects
    }
    stream_extra_cond: dict[StreamName, str | None] = {s: None for s in stream_selects}

    def add_field(
        alias: str,
        metric: str,
        source_domain: str | None,
        phase: str | None,
        bowler_cat: str | None,
        custom_label: str | None,
        *,
        is_visible: bool,
    ) -> _CompiledField:
        safe_alias = _sanitize_alias(alias)
        for existing in fields:
            if existing.alias == safe_alias:
                return existing

        spec = _canonical_metric_spec(metric, source_domain, req_domain)
        if custom_label:
            label = custom_label
        else:
            q_txt = _phase_human(phase, bowler_cat)
            label = f"{q_txt} {spec.label}" if q_txt else spec.label

        # Composite metrics resolved on top of underlying fields
        if metric in ALL_ROUND_COMPOSITE_METRICS:
            if metric == "true_avg_diff":
                f_bat = add_field("_dep_true_adj_avg", "true_adj_avg", "batting", phase, bowler_cat, None, is_visible=False)
                f_bowl = add_field("_dep_true_adj_bowl_avg", "true_adj_bowl_avg", "bowling", phase, bowler_cat, None, is_visible=False)
                outer = f"ROUND({f_bat.outer_expr} - {f_bowl.outer_expr}, 2)"
            elif metric == "pos_index_diff":
                f_bat = add_field("_dep_pos_avg_index", "pos_avg_index", "batting", None, None, None, is_visible=False)
                f_bowl = add_field("_dep_pos_bowl_avg_index", "pos_bowl_avg_index", "bowling", None, None, None, is_visible=False)
                outer = f"ROUND(({f_bat.outer_expr} + {f_bowl.outer_expr}) - 200.0, 1)"
            else:  # combined_cricwar
                f_bat = add_field("_dep_bat_cricwar", "bat_cricwar", "batting", None, None, None, is_visible=False)
                f_bowl = add_field("_dep_bowl_cricwar", "bowl_cricwar", "bowling", None, None, None, is_visible=False)
                outer = f"ROUND(COALESCE({f_bat.outer_expr}, 0.0) + COALESCE({f_bowl.outer_expr}, 0.0), 2)"
            cf = _CompiledField(safe_alias, label, None, None, outer, spec, is_visible)
            fields.append(cf)
            seen_aliases.add(safe_alias)
            return cf

        discipline = _resolve_discipline(metric, source_domain, req_domain)
        sname = _stream_for_metric(metric, discipline, phase, bowler_cat, global_has_bbb_filter)
        team_level = req_domain == "team" or source_domain in {"team_bat", "team_bowl"}
        if sname not in stream_selects:
            stream_selects[sname] = []
            stream_flags[sname] = {"pos": False, "true": False, "role": False}
            parts: list[str] = []
            if phase:
                p_sql = phase_filter_to_sql(phase)
                if p_sql:
                    parts.append(p_sql)
            if bowler_cat:
                parts.append(f"bowl_p.bowling_category = '{bowler_cat}'")
            stream_extra_cond[sname] = " AND ".join(parts) if parts else None

        if sname.startswith("sc_"):
            expr = _sc_metric_sql(metric, discipline, phase, bowler_cat)
            if metric in BATTING_CTX_JOIN_METRICS or metric in BOWLING_CTX_JOIN_METRICS:
                stream_flags[sname]["pos"] = True
            if phase and discipline == "bowling":
                stream_flags[sname]["role"] = True
        elif sname.startswith("bbb_ir_"):
            expr = (
                build_pos_batting_ir_sql(metric)
                if discipline == "batting"
                else build_pos_bowling_ir_sql(metric)
            )
            stream_flags[sname]["pos"] = True
        else:
            expr = _bbb_metric_sql(
                metric,
                discipline,
                phase,
                bowler_cat,
                global_phase_scoped=global_phase_scoped,
                team_level=team_level,
            )
            if metric in TRUE_BATTING_METRICS or metric in TRUE_BOWLING_METRICS:
                stream_flags[sname]["true"] = True

        stream_selects[sname].append(f'{expr} AS "{safe_alias}"')
        outer = f'_{sname}."{safe_alias}"'
        cf = _CompiledField(safe_alias, label, sname, expr, outer, spec, is_visible)
        fields.append(cf)
        seen_aliases.add(safe_alias)
        return cf

    base_metrics = list(request.metrics)
    if not base_metrics and not request.qualified_metrics:
        base_metrics = list(DEFAULT_METRICS_BY_DOMAIN.get(req_domain, ["runs"]))

    for mk in base_metrics:
        add_field(mk, mk, None, None, None, None, is_visible=True)

    for qm in request.qualified_metrics:
        add_field(qm.alias, qm.metric, qm.source_domain, qm.phase, qm.bowler_category, qm.label, is_visible=True)

    # Resolve HAVING expressions (supporting unlimited phase-scoped rules!)
    having_exprs: list[tuple[HavingCondition, str]] = []
    for idx, hc in enumerate(request.having):
        if hc.phase or hc.source_domain or hc.bowler_category:
            h_alias = f"_hav_{idx}_{hc.metric}"
            cf = add_field(
                h_alias,
                hc.metric,
                hc.source_domain,
                hc.phase,
                hc.bowler_category,
                None,
                is_visible=False,
            )
            having_exprs.append((hc, cf.outer_expr))
        else:
            existing = next((f for f in fields if f.alias == hc.metric), None)
            if existing is None:
                existing = add_field(
                    f"_hav_{hc.metric}",
                    hc.metric,
                    None,
                    None,
                    None,
                    None,
                    is_visible=False,
                )
            having_exprs.append((hc, existing.outer_expr))

    active_streams = [s for s, cols in stream_selects.items() if cols]
    if not active_streams:
        raise QueryValidationError("No metrics resolved for multi-stream query.")

    # Build CTEs with parameterized global filters
    ctes: list[str] = []
    cte_params: list[Any] = []
    if needs_match_agg:
        ctes.append(_match_agg_cte_sql())

    def compile_stream_cte(sname: StreamName) -> str:
        base_kind = sname.split("__", 1)[0]
        is_bat = base_kind.endswith("_bat")
        sub_dom = "batting" if is_bat else "bowling"
        gran = "scorecard" if base_kind.startswith("sc_") else "ball_by_ball"

        dim_selects: list[str] = []
        dim_groups: list[str] = []
        for out_key, _, _, sc_map, del_map in dim_cols:
            m = sc_map if gran == "scorecard" else del_map
            expr = m.get(sub_dom) or m["*"]
            dim_selects.append(f'{expr} AS "{out_key}"')
            dim_groups.append(expr)

        where_parts: list[str] = []
        if gran == "scorecard":
            tbl = "innings_batting" if is_bat else "innings_bowling"
            from_sql = f"""
            FROM {tbl} b
            JOIN matches m ON b.match_id = m.match_id
            JOIN innings inn ON b.match_id = inn.match_id AND b.innings_number = inn.innings_number
            LEFT JOIN match_squads sq ON b.match_id = sq.match_id AND b.player_id = sq.player_id
            LEFT JOIN players p ON b.player_id = p.player_id
            LEFT JOIN teams tm ON b.team_id = tm.team_id
            LEFT JOIN teams opp ON b.opposition_id = opp.team_id
            LEFT JOIN venues v ON m.venue_id = v.venue_id
            LEFT JOIN series ser ON m.series_id = ser.series_id
            """
            where_parts.append("(NOT b.did_not_bat)" if is_bat else "(NOT b.did_not_bowl)")
            if not request.include_super_overs:
                where_parts.append("(NOT inn.is_super_over)")
            if stream_flags[sname]["pos"]:
                if is_bat:
                    from_sql += (
                        "\nLEFT JOIN innings_batting_positional_ctx pctx ON b.match_id = pctx.match_id "
                        "AND b.innings_number = pctx.innings_number AND b.player_id = pctx.player_id"
                    )
                else:
                    from_sql += (
                        "\nLEFT JOIN innings_bowling_role_ctx bctx ON b.match_id = bctx.match_id "
                        "AND b.innings_number = bctx.innings_number AND b.player_id = bctx.player_id"
                    )
            if not is_bat and (needs_bowl_role or stream_flags[sname]["role"]):
                from_sql += (
                    "\nLEFT JOIN innings_bowling_roles br ON b.match_id = br.match_id "
                    "AND b.innings_number = br.innings_number AND b.player_id = br.player_id"
                )
        else:
            sq_player = "d.batter_id" if is_bat else "d.bowler_id"
            tm_col = "d.batting_team_id" if is_bat else "d.bowling_team_id"
            opp_col = "d.bowling_team_id" if is_bat else "d.batting_team_id"
            from_sql = f"""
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
            LEFT JOIN delivery_phases dp ON d.delivery_id = dp.delivery_id
            """
            if stream_flags[sname]["true"]:
                from_sql += (
                    "\nLEFT JOIN match_pitch_factors mpf ON d.match_id = mpf.match_id"
                    "\nLEFT JOIN true_context_baselines tcb "
                    "ON m.format = tcb.format AND m.gender = tcb.gender "
                    "AND m.calendar_year = tcb.calendar_year "
                    "AND LEAST(d.innings_number, 4) = tcb.innings_bucket "
                    "AND COALESCE(bowl_p.bowling_category, 'unknown') = tcb.bowler_cat "
                    "AND dp.phase_group = tcb.phase_group"
                )
            if needs_bat_pos and is_bat:
                from_sql += (
                    "\nLEFT JOIN innings_batting ib ON d.match_id = ib.match_id "
                    "AND d.innings_number = ib.innings_number AND d.batter_id = ib.player_id"
                )
            if needs_bowl_pos and not is_bat:
                from_sql += (
                    "\nLEFT JOIN innings_bowling ibw ON d.match_id = ibw.match_id "
                    "AND d.innings_number = ibw.innings_number AND d.bowler_id = ibw.player_id"
                )
            if needs_bowl_role and not is_bat:
                from_sql += (
                    "\nLEFT JOIN innings_bowling_roles br ON d.match_id = br.match_id "
                    "AND d.innings_number = br.innings_number AND d.bowler_id = br.player_id"
                )
            if not request.include_super_overs:
                where_parts.append("(NOT d.is_super_over)")

        if needs_match_agg:
            from_sql += "\nLEFT JOIN _match_agg ma ON m.match_id = ma.match_id"

        # Compile global filters applicable to this stream (skipping cross-discipline fields cleanly)
        user_where = _compile_filter_group(
            request.filters, sub_dom, gran, cte_params, skip_unsupported=True
        )
        if user_where:
            where_parts.append(user_where)
        if stream_extra_cond.get(sname):
            where_parts.append(f"({stream_extra_cond[sname]})")
        where_sql = ("WHERE " + " AND ".join(where_parts)) if where_parts else ""

        if base_kind.startswith("bbb_ir_"):
            sq_player = "d.batter_id" if is_bat else "d.bowler_id"
            ir_name = f"_{sname}_ir"
            ctes.append(
                f"{ir_name} AS (\n"
                f"    SELECT\n"
                f"        {', '.join(dim_selects)},\n"
                f"        d.match_id AS _mid,\n"
                f"        d.innings_number AS _inn,\n"
                f"        {sq_player} AS _eid,\n"
                f"        MAX(m.format) AS _fmt,\n"
                f"        CAST(COALESCE(SUM(d.runs_batter), 0) AS INTEGER) AS inn_runs,\n"
                f"        CAST(SUM(CASE WHEN d.is_batter_ball_faced THEN 1 ELSE 0 END) AS INTEGER) AS inn_balls,\n"
                f"        CAST(SUM(CASE WHEN d.is_wicket AND d.player_out_id = d.batter_id "
                f"             AND LOWER(COALESCE(d.wicket_kind, '')) NOT IN ('retired hurt', 'retired not out') "
                f"             THEN 1 ELSE 0 END) AS INTEGER) AS inn_dis,\n"
                f"        CAST(SUM(CASE WHEN d.is_legal_ball THEN 1 ELSE 0 END) AS INTEGER) AS inn_legal,\n"
                f"        CAST(COALESCE(SUM(d.runs_batter + d.wides + d.noballs), 0) AS INTEGER) AS inn_runs_conc,\n"
                f"        CAST(SUM(CASE WHEN d.is_bowler_wicket THEN 1 ELSE 0 END) AS INTEGER) AS inn_wickets\n"
                f"    {from_sql}\n"
                f"    {where_sql}\n"
                f"    GROUP BY {', '.join(dim_groups)}, d.match_id, d.innings_number, {sq_player}\n"
                f")"
            )
            ir_dim_aliases = [f'ir."{col[0]}"' for col in dim_cols]
            ir_dim_selects = [f'ir."{col[0]}" AS "{col[0]}"' for col in dim_cols]
            ctx_join = (
                "\n    LEFT JOIN innings_batting_positional_ctx pctx "
                "ON ir._mid = pctx.match_id AND ir._inn = pctx.innings_number AND ir._eid = pctx.player_id"
                if is_bat
                else "\n    LEFT JOIN innings_bowling_role_ctx bctx "
                "ON ir._mid = bctx.match_id AND ir._inn = bctx.innings_number AND ir._eid = bctx.player_id"
            )
            sel = ",\n        ".join(ir_dim_selects + stream_selects[sname])
            grp = ", ".join(ir_dim_aliases)
            return (
                f"_{sname} AS (\n"
                f"    SELECT\n        {sel}\n"
                f"    FROM {ir_name} ir{ctx_join}\n"
                f"    GROUP BY {grp}\n"
                f")"
            )

        sel = ",\n        ".join(dim_selects + stream_selects[sname])
        grp = ", ".join(dim_groups)
        return (
            f"_{sname} AS (\n"
            f"    SELECT\n        {sel}\n"
            f"    {from_sql}\n"
            f"    {where_sql}\n"
            f"    GROUP BY {grp}\n"
            f")"
        )

    for sname in active_streams:
        ctes.append(compile_stream_cte(sname))

    # Build unified spine across active streams
    dim_col_names = [f'"{col[0]}"' for col in dim_cols]
    dim_cols_csv = ", ".join(dim_col_names)
    spine_unions = "\n    UNION\n    ".join(
        f"SELECT {dim_cols_csv} FROM _{s}" for s in active_streams
    )
    ctes.append(f"_spine AS (\n    {spine_unions}\n)")

    # Join keys prefer _id columns if present, else all dimension columns
    id_keys = [col[0] for col in dim_cols if col[2] == "id"]
    join_keys = id_keys if id_keys else [col[0] for col in dim_cols]

    outer_joins = []
    for sname in active_streams:
        on_cond = " AND ".join(
            f'_sp."{jk}" IS NOT DISTINCT FROM _{sname}."{jk}"' for jk in join_keys
        )
        outer_joins.append(f"LEFT JOIN _{sname} ON {on_cond}")

    columns_meta: list[ColumnMeta] = []
    outer_dim_selects: list[str] = []
    for out_key, label, val_type, _, _ in dim_cols:
        outer_dim_selects.append(f'_sp."{out_key}" AS "{out_key}"')
        columns_meta.append(ColumnMeta(key=out_key, label=label, type=val_type, role="dimension"))

    outer_metric_selects: list[str] = []
    for cf in fields:
        if not cf.is_visible:
            continue
        outer_metric_selects.append(f'{cf.outer_expr} AS "{cf.alias}"')
        columns_meta.append(
            ColumnMeta(
                key=cf.alias,
                label=cf.label,
                type="number",
                role="metric",
                format=cf.spec.format,
                higher_is_better=cf.spec.higher_is_better,
                category=cf.spec.category,
            )
        )

    outer_where_params: list[Any] = []
    outer_where_parts: list[str] = []
    for hc, expr in having_exprs:
        outer_where_parts.append(_compile_having_condition(hc, expr, outer_where_params))
    outer_where_sql = ("WHERE " + " AND ".join(outer_where_parts)) if outer_where_parts else ""

    valid_sort_keys = {c.key for c in columns_meta}
    for s in request.sort:
        if s.field not in valid_sort_keys:
            raise QueryValidationError(
                f"Sort field {s.field!r} is not in selected columns: {sorted(valid_sort_keys)}"
            )

    order_clauses: list[str] = []
    if request.sort:
        for s in request.sort:
            direction = "ASC" if s.direction == "asc" else "DESC"
            order_clauses.append(f'"{s.field}" {direction} NULLS LAST')
    elif outer_metric_selects:
        first_m = next(cf.alias for cf in fields if cf.is_visible)
        order_clauses.append(f'"{first_m}" DESC NULLS LAST')
    order_sql = ("ORDER BY " + ", ".join(order_clauses)) if order_clauses else ""

    with_sql = "WITH " + ",\n".join(ctes)
    sel_all = ",\n    ".join(outer_dim_selects + outer_metric_selects)
    sel_all_main = ",\n    ".join(
        [*outer_dim_selects, *outer_metric_selects, f'CAST(COUNT(*) OVER () AS BIGINT) AS "{TOTAL_ROWS_SENTINEL}"']
    )
    joins_sql = "\n".join(outer_joins)
    base_outer = f"{with_sql}\nSELECT\n    {sel_all}\nFROM _spine _sp\n{joins_sql}\n{outer_where_sql}"
    main_outer = f"{with_sql}\nSELECT\n    {sel_all_main}\nFROM _spine _sp\n{joins_sql}\n{outer_where_sql}"

    main_sql = f"{main_outer}\n{order_sql}\nLIMIT ? OFFSET ?"
    main_params = [*cte_params, *outer_where_params, request.limit, request.offset]
    count_sql = f"SELECT COUNT(*) FROM ({base_outer}) _cnt"
    count_params = [*cte_params, *outer_where_params]

    has_bbb_stream = any(s.startswith("bbb_") for s in active_streams)
    has_sc_stream = any(s.startswith("sc_") for s in active_streams)
    scope = "ball_by_ball_only" if (has_bbb_stream and not has_sc_stream) else "all_eras"

    if preview_only:
        return SQLPreviewResponse(
            sql=main_sql,
            params=main_params,
            granularity_scope=scope,
            ball_level_triggers=[s for s in active_streams if s.startswith("bbb_")],
        )

    assert conn is not None
    cursor = conn.execute(main_sql, main_params)
    col_names = [d[0] for d in (cursor.description or [])]
    raw_rows = cursor.fetchall()
    total_idx = col_names.index(TOTAL_ROWS_SENTINEL) if TOTAL_ROWS_SENTINEL in col_names else -1
    visible_indices = [i for i in range(len(col_names)) if i != total_idx]

    def _ser(v: Any) -> Any:
        if isinstance(v, Decimal):
            return float(v)
        if isinstance(v, (date, datetime)):
            return v.isoformat()
        return v

    rows = [
        {col_names[i]: _ser(row[i]) for i in visible_indices}
        for row in raw_rows
    ]
    if total_idx >= 0 and raw_rows:
        total_rows = int(raw_rows[0][total_idx])
    elif total_idx >= 0 and request.offset == 0:
        total_rows = 0
    else:
        total_row = conn.execute(count_sql, count_params).fetchone()
        total_rows = int(total_row[0]) if total_row else len(rows)

    # Approximate match count across global filters cleanly (only join tables actually referenced)
    m_params: list[Any] = []
    m_where = _compile_filter_group(request.filters, "batting", "scorecard", m_params, skip_unsupported=True)
    m_joins: list[str] = []
    if m_where:
        if "inn." in m_where or "b." in m_where or "sq." in m_where or "p." in m_where:
            m_joins.append("JOIN innings inn ON m.match_id = inn.match_id")
        if "b." in m_where:
            m_joins.append("LEFT JOIN innings_batting b ON inn.match_id = b.match_id AND inn.innings_number = b.innings_number")
        if "sq." in m_where:
            m_joins.append("LEFT JOIN match_squads sq ON b.match_id = sq.match_id AND b.player_id = sq.player_id")
        if "p." in m_where:
            m_joins.append("LEFT JOIN players p ON b.player_id = p.player_id")
        if "v." in m_where:
            m_joins.append("LEFT JOIN venues v ON m.venue_id = v.venue_id")
        if "ser." in m_where:
            m_joins.append("LEFT JOIN series ser ON m.series_id = ser.series_id")
        if "tm." in m_where:
            m_joins.append("LEFT JOIN teams tm ON inn.batting_team_id = tm.team_id")
        if "opp." in m_where:
            m_joins.append("LEFT JOIN teams opp ON inn.bowling_team_id = opp.team_id")
    m_count_expr = "COUNT(DISTINCT m.match_id)" if m_joins else "COUNT(*)"
    m_sql = (
        f"SELECT CAST({m_count_expr} AS INTEGER) FROM matches m "
        + " ".join(m_joins)
        + (f" WHERE {m_where}" if m_where else "")
    )
    matches_included = int((conn.execute(m_sql, m_params).fetchone() or [0])[0] or 0)

    notice: str | None = None
    if has_bbb_stream and has_sc_stream:
        notice = "Hybrid Multi-Stream Cohort: Positional metrics span All Eras (1877–2026); True delivery metrics span ball-by-ball matches."
    elif has_bbb_stream:
        notice = f"Delivery-level True/Phase metrics computed across ball-by-ball streams ({matches_included} match(es) in scope)."

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return QueryResponse(
        columns=columns_meta,
        rows=rows,
        meta=QueryMeta(
            total_rows=total_rows,
            returned_rows=len(rows),
            execution_ms=elapsed_ms,
            granularity_scope=scope,
            matches_included=matches_included,
            scorecard_only_excluded=0,
            granularity_notice=notice,
            sql_debug=main_sql if request.include_sql_debug else None,
        ),
    )
