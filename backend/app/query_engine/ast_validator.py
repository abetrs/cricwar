"""Query AST validator and automatic granularity router (scorecard vs deliveries)."""

from __future__ import annotations

from dataclasses import dataclass, field

from backend.app.query_engine.registry import (
    BASE_METRICS,
    BATTING_CTX_JOIN_METRICS,
    BOWLING_CTX_JOIN_METRICS,
    DEFAULT_METRICS_BY_DOMAIN,
    FILTER_FIELDS,
    GROUP_BY_DIMENSIONS,
    TRUE_BATTING_METRICS,
    TRUE_BOWLING_METRICS,
    Granularity,
    GroupBySpec,
    MetricSpec,
)
from backend.app.schemas.query import FilterCondition, FilterGroup, QueryRequest


class QueryValidationError(ValueError):
    """Raised when a QueryRequest references unknown fields, metrics, or invalid combinations."""


@dataclass(slots=True)
class ValidatedQueryPlan:
    """Validated, table-routed query execution plan ready for SQL compilation."""

    request: QueryRequest
    granularity: Granularity
    ball_level_triggers: list[str]
    group_specs: list[GroupBySpec]
    metric_specs: list[MetricSpec]
    extra_having_metrics: list[MetricSpec] = field(default_factory=list)
    needs_match_agg_cte: bool = False
    needs_batting_pos_join: bool = False
    needs_bowling_pos_join: bool = False
    needs_bowling_role_join: bool = False
    needs_delivery_phases_join: bool = False
    needs_batting_pos_ctx_join: bool = False
    needs_bowling_role_ctx_join: bool = False
    needs_true_ctx_join: bool = False
    is_phase_scoped: bool = False
    needs_innings_rollup: bool = False


def _iter_filter_conditions(group: FilterGroup | None) -> list[FilterCondition]:
    if group is None:
        return []
    out: list[FilterCondition] = []
    for item in group.conditions:
        if isinstance(item, FilterGroup):
            out.extend(_iter_filter_conditions(item))
        else:
            out.append(item)
    return out


def validate_and_route(request: QueryRequest) -> ValidatedQueryPlan:
    """Validate every identifier against allowlists and route to scorecard vs deliveries."""
    domain = request.domain
    domain_metrics = BASE_METRICS.get(domain)
    if domain_metrics is None:
        raise QueryValidationError(f"Unsupported domain: {domain!r}")

    # Resolve view_mode shortcuts into group_by dimensions
    group_keys = list(request.group_by)
    if request.view_mode == "match_list":
        if "match" not in group_keys:
            group_keys.append("match")
    elif request.view_mode == "innings_list" and "innings" not in group_keys:
        group_keys.append("innings")

    if not group_keys:
        group_keys = ["team"] if domain == "team" else ["player"]

    # Validate group_by keys
    group_specs: list[GroupBySpec] = []
    ball_triggers: list[str] = []
    for gk in group_keys:
        if gk not in GROUP_BY_DIMENSIONS:
            raise QueryValidationError(f"Unknown group_by dimension: {gk!r}")
        spec = GROUP_BY_DIMENSIONS[gk]
        if spec.requires_ball_by_ball(domain):
            ball_triggers.append(f"group_by:{gk}")
        group_specs.append(spec)

    # Validate metrics (apply defaults when omitted)
    requested_metrics = request.metrics or DEFAULT_METRICS_BY_DOMAIN[domain]
    metric_specs: list[MetricSpec] = []
    seen_metrics: set[str] = set()
    for mk in requested_metrics:
        if mk not in domain_metrics:
            raise QueryValidationError(f"Unknown metric {mk!r} for domain {domain!r}")
        if mk in seen_metrics:
            continue
        seen_metrics.add(mk)
        mspec = domain_metrics[mk]
        if mspec.granularity == "ball_by_ball" or mspec.scorecard_sql is None:
            ball_triggers.append(f"metric:{mk}")
        metric_specs.append(mspec)

    # Validate HAVING metrics
    extra_having: list[MetricSpec] = []
    for hc in request.having:
        if hc.metric not in domain_metrics:
            raise QueryValidationError(f"Unknown HAVING metric {hc.metric!r} for domain {domain!r}")
        mspec = domain_metrics[hc.metric]
        if mspec.granularity == "ball_by_ball" or mspec.scorecard_sql is None:
            ball_triggers.append(f"having:{hc.metric}")
        if hc.metric not in seen_metrics:
            seen_metrics.add(hc.metric)
            extra_having.append(mspec)

    # Validate filters & inspect required joins/granularity
    needs_match_agg = False
    needs_bat_pos = "batting_position" in group_keys
    needs_bowl_pos = False
    needs_bowl_role = "bowling_role" in group_keys
    needs_del_phases = any(
        gk in {"phase_group", "powerplay_type", "powerplay_era_regime"} for gk in group_keys
    )
    for cond in _iter_filter_conditions(request.filters):
        if cond.field not in FILTER_FIELDS:
            raise QueryValidationError(f"Unknown filter field: {cond.field!r}")
        fspec = FILTER_FIELDS[cond.field]
        if fspec.requires_match_agg_cte:
            needs_match_agg = True
        if cond.field == "batting_position":
            needs_bat_pos = True
        if cond.field == "bowling_position":
            needs_bowl_pos = True
        if cond.field == "bowling_role":
            needs_bowl_role = True
        if cond.field in {"powerplay_filter", "powerplay_type", "powerplay_era_regime"}:
            needs_del_phases = True
        if fspec.requires_ball_by_ball(domain):
            ball_triggers.append(f"filter:{cond.field}")

    # Determine granularity mode
    granularity: Granularity = "ball_by_ball" if ball_triggers else "scorecard"
    if granularity == "ball_by_ball" and domain == "fielding":
        raise QueryValidationError(
            f"Domain {domain!r} does not support ball-by-ball triggers: {ball_triggers}"
        )

    # Ensure every chosen field/group/metric is actually supported in the chosen granularity
    all_metrics = metric_specs + extra_having
    for mspec in all_metrics:
        if granularity == "ball_by_ball" and mspec.delivery_sql is None:
            raise QueryValidationError(
                f"Metric {mspec.key!r} is an innings-level positional/role metric and cannot "
                f"be combined with ball-level filters ({sorted(set(ball_triggers))})."
            )
    for cond in _iter_filter_conditions(request.filters):
        fspec = FILTER_FIELDS[cond.field]
        if fspec.expr_for(domain, granularity) is None:
            raise QueryValidationError(
                f"Filter field {cond.field!r} is not supported for domain {domain!r}"
            )
    for gspec in group_specs:
        for _, _, _, sc_map, del_map in gspec.columns:
            target_map = sc_map if granularity == "scorecard" else del_map
            if domain not in target_map and "*" not in target_map:
                raise QueryValidationError(
                    f"Group-by {gspec.key!r} is not supported for domain {domain!r}"
                )

    # Validate sort keys against output columns
    valid_sort_keys: set[str] = set()
    for gspec in group_specs:
        for out_key, _, _, _, _ in gspec.columns:
            valid_sort_keys.add(out_key)
    for mspec in metric_specs:
        valid_sort_keys.add(mspec.key)
    for s in request.sort:
        if s.field not in valid_sort_keys:
            raise QueryValidationError(
                f"Sort field {s.field!r} is not in selected dimensions or metrics: "
                f"{sorted(valid_sort_keys)}"
            )

    needs_true_ctx = any(
        m.key in TRUE_BATTING_METRICS or m.key in TRUE_BOWLING_METRICS for m in all_metrics
    )
    if needs_true_ctx:
        needs_del_phases = True
    is_phase_scoped = any(
        c.field in {"powerplay_filter", "powerplay_type", "phase", "over_number"}
        for c in _iter_filter_conditions(request.filters)
    ) or any(
        gk in {"phase", "phase_group", "powerplay_type"} for gk in group_keys
    )
    needs_bat_pos_ctx = domain == "batting" and any(
        m.key in BATTING_CTX_JOIN_METRICS for m in all_metrics
    )
    needs_bowl_role_ctx = domain == "bowling" and any(
        m.key in BOWLING_CTX_JOIN_METRICS for m in all_metrics
    )
    needs_innings_rollup = (
        granularity == "ball_by_ball" and any(m.requires_innings_rollup for m in all_metrics)
    )

    return ValidatedQueryPlan(
        request=request,
        granularity=granularity,
        ball_level_triggers=sorted(set(ball_triggers)),
        group_specs=group_specs,
        metric_specs=metric_specs,
        extra_having_metrics=extra_having,
        needs_match_agg_cte=needs_match_agg,
        needs_batting_pos_join=needs_bat_pos,
        needs_bowling_pos_join=needs_bowl_pos,
        needs_bowling_role_join=needs_bowl_role,
        needs_delivery_phases_join=needs_del_phases,
        needs_batting_pos_ctx_join=needs_bat_pos_ctx,
        needs_bowling_role_ctx_join=needs_bowl_role_ctx,
        needs_true_ctx_join=needs_true_ctx,
        is_phase_scoped=is_phase_scoped,
        needs_innings_rollup=needs_innings_rollup,
    )
