"""Pydantic v2 schemas for the dynamic Query, Multi-Domain, & Drill-Down AST."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

Domain = Literal["batting", "bowling", "all_round", "fielding", "team"]
SourceDomain = Literal["batting", "bowling", "team_bat", "team_bowl"]
ViewMode = Literal["aggregate", "innings_list", "match_list"]
FilterOperator = Literal[
    "eq",
    "neq",
    "in",
    "not_in",
    "between",
    "gt",
    "gte",
    "lt",
    "lte",
    "is_null",
    "not_null",
]
HavingOperator = Literal["eq", "neq", "gt", "gte", "lt", "lte", "between"]


class FilterCondition(BaseModel):
    """Leaf predicate in the composable Filter AST."""

    field: str = Field(..., min_length=1, max_length=64)
    operator: FilterOperator
    value: Any = None

    @model_validator(mode="after")
    def _validate_operator_value(self) -> FilterCondition:
        if self.operator in {"is_null", "not_null"}:
            return self
        if self.operator == "between":
            if not isinstance(self.value, (list, tuple)) or len(self.value) != 2:
                raise ValueError("Operator 'between' requires a 2-element [min, max] list.")
            return self
        if self.operator in {"in", "not_in"}:
            if not isinstance(self.value, (list, tuple)) or len(self.value) == 0:
                raise ValueError(f"Operator '{self.operator}' requires a non-empty list.")
            return self
        if self.value is None:
            raise ValueError(f"Operator '{self.operator}' requires a non-null value.")
        return self


class FilterGroup(BaseModel):
    """Logical group combining leaf predicates and nested groups via AND / OR / NOT."""

    op: Literal["AND", "OR", "NOT"] = "AND"
    conditions: list[FilterCondition | FilterGroup] = Field(default_factory=list)


FilterGroup.model_rebuild()


class QualifiedMetricSpec(BaseModel):
    """Inline-qualified metric allowing per-axis / per-spoke phase, domain & pace/spin slicing."""

    alias: str = Field(..., min_length=1, max_length=80)
    metric: str = Field(..., min_length=1, max_length=64)
    source_domain: SourceDomain | None = None
    phase: str | None = None
    bowler_category: Literal["pace", "spin"] | None = None
    label: str | None = None


class HavingCondition(BaseModel):
    """Post-aggregation qualification cutoff with optional inline phase/context scoping."""

    metric: str = Field(..., min_length=1, max_length=64)
    operator: HavingOperator
    value: int | float | list[int | float]
    phase: str | None = None
    source_domain: SourceDomain | None = None
    bowler_category: Literal["pace", "spin"] | None = None

    @model_validator(mode="after")
    def _validate_having(self) -> HavingCondition:
        if self.operator == "between":
            if not isinstance(self.value, list) or len(self.value) != 2:
                raise ValueError("HAVING 'between' requires a 2-element numeric list.")
        elif isinstance(self.value, list):
            raise ValueError(f"HAVING '{self.operator}' requires a scalar numeric value.")
        return self


class SortSpec(BaseModel):
    """Ordering clause referencing any selected group-by dimension or metric."""

    field: str = Field(..., min_length=1, max_length=80)
    direction: Literal["asc", "desc"] = "desc"


class QueryRequest(BaseModel):
    """Full dynamic analytical query payload."""

    domain: Domain = "batting"
    view_mode: ViewMode = "aggregate"
    group_by: list[str] = Field(default_factory=lambda: ["player"])
    metrics: list[str] = Field(default_factory=list)
    qualified_metrics: list[QualifiedMetricSpec] = Field(default_factory=list)
    filters: FilterGroup | None = None
    having: list[HavingCondition] = Field(default_factory=list)
    sort: list[SortSpec] = Field(default_factory=list)
    limit: int = Field(default=100, ge=1, le=10000)
    offset: int = Field(default=0, ge=0)
    include_super_overs: bool = False
    include_sql_debug: bool = False


class ColumnMeta(BaseModel):
    """Typed column descriptor returned alongside query rows for frontend shelves."""

    key: str
    label: str
    type: Literal["id", "string", "number", "date", "boolean"]
    role: Literal["dimension", "metric"]
    format: str | None = None
    higher_is_better: bool | None = None
    category: str | None = None


class QueryMeta(BaseModel):
    """Execution diagnostics and hybrid granularity transparency metadata."""

    total_rows: int
    returned_rows: int
    execution_ms: float
    granularity_scope: Literal["all_eras", "ball_by_ball_only"]
    matches_included: int
    scorecard_only_excluded: int
    granularity_notice: str | None = None
    sql_debug: str | None = None


class QueryResponse(BaseModel):
    """Response envelope returned by POST /api/v1/query."""

    columns: list[ColumnMeta]
    rows: list[dict[str, Any]]
    meta: QueryMeta


class SQLPreviewResponse(BaseModel):
    """Dry-run compiled SQL + parameter preview returned by POST /api/v1/query/sql-preview."""

    sql: str
    params: list[Any]
    granularity_scope: Literal["all_eras", "ball_by_ball_only"]
    ball_level_triggers: list[str]


class DrilldownRequest(BaseModel):
    """Data-point-to-matches drill-down request for any table cell or chart mark."""

    query: QueryRequest
    slice_filters: dict[str, Any] = Field(default_factory=dict)
    limit: int = Field(default=200, ge=1, le=500)
    offset: int = Field(default=0, ge=0)


class DrilldownItem(BaseModel):
    """Single contributing match/innings row returned inside the Drill-Down Drawer."""

    match_id: str
    start_date: str | None = None
    format: str
    competition: str | None = None
    venue_name: str | None = None
    host_country: str | None = None
    team_name: str | None = None
    opposition_name: str | None = None
    innings_number: int | None = None
    player_id: str | None = None
    player_name: str | None = None
    stat_summary: str
    runs: int | None = None
    balls: int | None = None
    wickets: int | None = None
    is_dismissed: bool | None = None
    batting_position: int | None = None
    bowling_role: str | None = None
    result_text: str | None = None
    data_granularity: str
    cricinfo_match_id: int | None = None
    external_match_url: str | None = None


class DrilldownResponse(BaseModel):
    """Response envelope returned by POST /api/v1/query/drilldown."""

    domain: Domain
    granularity_scope: Literal["all_eras", "ball_by_ball_only"]
    total_items: int
    returned_items: int
    execution_ms: float
    items: list[DrilldownItem]
