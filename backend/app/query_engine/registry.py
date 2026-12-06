"""Allowlisted registry of filter dimensions, group-by dimensions, and base metrics.

Every SQL identifier and expression in the query engine resolves exclusively
through this registry — no raw user text is ever interpolated into SQL.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

Granularity = Literal["scorecard", "ball_by_ball"]
FieldValueType = Literal["id", "string", "number", "date", "boolean"]


@dataclass(frozen=True, slots=True)
class FilterFieldSpec:
    """Allowlisted filterable dimension with per-mode SQL expressions."""

    key: str
    label: str
    category: Literal["entities", "geography", "temporal", "match_context", "ball_by_ball"]
    value_type: FieldValueType
    description: str
    scorecard_expr: dict[str, str] = field(default_factory=dict)  # domain -> SQL expr
    delivery_expr: dict[str, str] = field(default_factory=dict)  # domain -> SQL expr
    allowed_values: tuple[str, ...] = ()
    requires_match_agg_cte: bool = False

    def expr_for(self, domain: str, mode: Granularity) -> str | None:
        mapping = self.scorecard_expr if mode == "scorecard" else self.delivery_expr
        return mapping.get(domain) or mapping.get("*")

    def requires_ball_by_ball(self, domain: str) -> bool:
        return self.expr_for(domain, "scorecard") is None


@dataclass(frozen=True, slots=True)
class GroupBySpec:
    """Allowlisted grouping dimension emitting one or more typed SELECT columns."""

    key: str
    label: str
    category: str
    # Each tuple: (output_key, label, value_type, scorecard_sql_by_domain, delivery_sql_by_domain)
    columns: tuple[
        tuple[str, str, FieldValueType, dict[str, str], dict[str, str]], ...
    ]

    def requires_ball_by_ball(self, domain: str) -> bool:
        for _, _, _, sc_map, _ in self.columns:
            if domain not in sc_map and "*" not in sc_map:
                return True
        return False


@dataclass(frozen=True, slots=True)
class MetricSpec:
    """Allowlisted analytical metric with scorecard and/or ball-by-ball SQL expressions."""

    key: str
    label: str
    domain: Literal["batting", "bowling", "all_round", "fielding", "team"]
    format: str
    higher_is_better: bool | None
    scorecard_sql: str | None
    delivery_sql: str | None
    granularity: Granularity = "scorecard"
    requires_innings_rollup: bool = False
    category: Literal["traditional", "positional", "true", "composite"] = "traditional"


# Canonical multi-year competition normalization across era renames, curly apostrophes,
# and historical year suffixes (e.g. "ICC World Cup" + "ICC Cricket World Cup" + "World Cup" ->
# "ICC Men's Cricket World Cup", pre-2009 England/Australia Tests -> "The Ashes").
CANONICAL_COMPETITION_SQL = """
CASE
    WHEN REPLACE(COALESCE(m.competition_name, ''), CHR(8217), '''') IN (
        'ICC Cricket World Cup', 'ICC World Cup', 'World Cup'
    ) AND m.format = 'ODI' AND m.gender = 'male'
        THEN 'ICC Men''s Cricket World Cup'
    WHEN REPLACE(COALESCE(m.competition_name, ''), CHR(8217), '''') IN (
        'ICC Men''s T20 World Cup', 'ICC World Twenty20', 'World T20'
    ) AND m.format = 'T20I' AND m.gender = 'male'
        THEN 'ICC Men''s T20 World Cup'
    WHEN REPLACE(COALESCE(m.competition_name, ''), CHR(8217), '''') IN (
        'ICC Women''s T20 World Cup', 'Women''s World T20', 'ICC Women''s World Twenty20'
    ) AND m.format = 'T20I' AND m.gender = 'female'
        THEN 'ICC Women''s T20 World Cup'
    WHEN REPLACE(COALESCE(m.competition_name, ''), CHR(8217), '''') IN (
        'Asia Cup', 'Men''s T20 Asia Cup'
    )
        THEN 'Asia Cup'
    WHEN REPLACE(COALESCE(m.competition_name, ''), CHR(8217), '''') IN (
        'Women''s Asia Cup', 'Women''s Twenty20 Asia Cup'
    )
        THEN 'Women''s Asia Cup'
    WHEN m.format = 'TEST' AND m.gender = 'male' AND m.calendar_year >= 1882
         AND (
             m.competition_name = 'The Ashes'
             OR (
                 m.team_1_id IN (SELECT team_id FROM teams WHERE name IN ('England', 'Australia'))
                 AND m.team_2_id IN (SELECT team_id FROM teams WHERE name IN ('England', 'Australia'))
                 AND COALESCE(m.competition_name, '') NOT ILIKE '%centenary%'
                 AND COALESCE(m.competition_name, '') NOT ILIKE '%triangular%'
             )
         )
        THEN 'The Ashes'
    ELSE NULLIF(TRIM(REGEXP_REPLACE(
        REPLACE(COALESCE(m.competition_name, ''), CHR(8217), ''''),
        '\\s*\\(\\d{4}(?:/\\d{2,4})?\\)\\s*$',
        ''
    )), '')
END
""".strip()

COMPETITION_SEARCH_ALIASES: dict[str, tuple[str, ...]] = {
    "ipl": ("indian premier league",),
    "bbl": ("big bash league",),
    "cpl": ("caribbean premier league",),
    "psl": ("pakistan super league",),
    "wpl": ("women's premier league",),
    "mlc": ("major league cricket",),
    "ilt20": ("international league t20",),
    "sa20": ("sa20",),
    "wc": ("world cup",),
    "cwc": ("cricket world cup",),
    "odwc": ("cricket world cup", "women's world cup"),
    "t20wc": ("t20 world cup",),
    "wt20": ("t20 world cup",),
    "ct": ("champions trophy",),
    "bgt": ("border-gavaskar",),
    "ashes": ("the ashes", "women's ashes"),
    "hundred": ("the hundred",),
}


# ============================================================================
# 1. FILTERABLE DIMENSIONS
# ============================================================================

FILTER_FIELDS: dict[str, FilterFieldSpec] = {
    # --- Entities ---
    "player_id": FilterFieldSpec(
        key="player_id",
        label="Player",
        category="entities",
        value_type="id",
        description="Canonical player_id (batter in batting, bowler in bowling, fielder in fielding).",
        scorecard_expr={
            "batting": "b.player_id",
            "bowling": "b.player_id",
            "fielding": "b.player_id",
        },
        delivery_expr={"batting": "d.batter_id", "bowling": "d.bowler_id"},
    ),
    "batter_id": FilterFieldSpec(
        key="batter_id",
        label="Batter",
        category="entities",
        value_type="id",
        description="Canonical batter player_id (enables head-to-head matchups).",
        scorecard_expr={"batting": "b.player_id"},
        delivery_expr={"*": "d.batter_id"},
    ),
    "bowler_id": FilterFieldSpec(
        key="bowler_id",
        label="Bowler",
        category="entities",
        value_type="id",
        description="Canonical bowler player_id (enables head-to-head matchups).",
        scorecard_expr={"bowling": "b.player_id"},
        delivery_expr={"*": "d.bowler_id"},
    ),
    "non_striker_id": FilterFieldSpec(
        key="non_striker_id",
        label="Non-Striker",
        category="entities",
        value_type="id",
        description="Partner at the non-striker end (ball-by-ball only).",
        delivery_expr={"*": "d.non_striker_id"},
    ),
    "team_id": FilterFieldSpec(
        key="team_id",
        label="Team",
        category="entities",
        value_type="id",
        description="Player's or batting/bowling team.",
        scorecard_expr={"*": "b.team_id", "team": "inn.batting_team_id"},
        delivery_expr={
            "batting": "d.batting_team_id",
            "bowling": "d.bowling_team_id",
            "team": "d.batting_team_id",
        },
    ),
    "opposition_id": FilterFieldSpec(
        key="opposition_id",
        label="Opposition",
        category="entities",
        value_type="id",
        description="Opposing team.",
        scorecard_expr={"*": "b.opposition_id", "team": "inn.bowling_team_id"},
        delivery_expr={
            "batting": "d.bowling_team_id",
            "bowling": "d.batting_team_id",
            "team": "d.bowling_team_id",
        },
    ),
    "is_captain": FilterFieldSpec(
        key="is_captain",
        label="Captain",
        category="entities",
        value_type="boolean",
        description="Player served as team captain in the match.",
        scorecard_expr={"batting": "sq.is_captain", "bowling": "sq.is_captain", "fielding": "sq.is_captain"},
        delivery_expr={"*": "sq.is_captain"},
    ),
    "is_wicketkeeper": FilterFieldSpec(
        key="is_wicketkeeper",
        label="Wicketkeeper",
        category="entities",
        value_type="boolean",
        description="Player served as designated wicketkeeper in the match.",
        scorecard_expr={"batting": "sq.is_wicketkeeper", "bowling": "sq.is_wicketkeeper", "fielding": "sq.is_wicketkeeper"},
        delivery_expr={"*": "sq.is_wicketkeeper"},
    ),
    "is_debut_in_format": FilterFieldSpec(
        key="is_debut_in_format",
        label="Debut Match",
        category="entities",
        value_type="boolean",
        description="Player's first match in this format.",
        scorecard_expr={"batting": "sq.is_debut_in_format", "bowling": "sq.is_debut_in_format", "fielding": "sq.is_debut_in_format"},
        delivery_expr={"*": "sq.is_debut_in_format"},
    ),
    "is_final_in_format": FilterFieldSpec(
        key="is_final_in_format",
        label="Final / Latest Match",
        category="entities",
        value_type="boolean",
        description="Player's latest/final match in this format.",
        scorecard_expr={"batting": "sq.is_final_in_format", "bowling": "sq.is_final_in_format", "fielding": "sq.is_final_in_format"},
        delivery_expr={"*": "sq.is_final_in_format"},
    ),
    "player_format_match_seq": FilterFieldSpec(
        key="player_format_match_seq",
        label="Career Match Number",
        category="entities",
        value_type="number",
        description="Player's Nth career match in this format (1 = debut).",
        scorecard_expr={"batting": "sq.player_format_match_seq", "bowling": "sq.player_format_match_seq"},
        delivery_expr={"*": "sq.player_format_match_seq"},
    ),
    "batting_position": FilterFieldSpec(
        key="batting_position",
        label="Batting Position",
        category="entities",
        value_type="number",
        description="Order in which batter walked to the crease (1–11).",
        scorecard_expr={"batting": "b.batting_position"},
        delivery_expr={"batting": "ib.batting_position"},
    ),
    "bowling_position": FilterFieldSpec(
        key="bowling_position",
        label="Bowling Position",
        category="entities",
        value_type="number",
        description="Order in which bowler was introduced in the innings (1–11).",
        scorecard_expr={"bowling": "b.bowling_position"},
        delivery_expr={"bowling": "ibw.bowling_position"},
    ),
    "bowling_role": FilterFieldSpec(
        key="bowling_role",
        label="Bowling Tactical Role",
        category="entities",
        value_type="string",
        description="Automated per-innings bowling role (New Ball, First Change, Death Bowler, Middle Spin, etc.).",
        scorecard_expr={"bowling": "br.bowling_role"},
        delivery_expr={"*": "br.bowling_role"},
        allowed_values=(
            "test_new_ball",
            "test_first_change",
            "test_old_ball_pace",
            "test_second_new_ball",
            "test_primary_spinner",
            "test_support_spinner",
            "wb_powerplay_specialist",
            "wb_middle_pace",
            "wb_middle_spin",
            "wb_death_bowler",
            "wb_all_phase",
        ),
    ),
    # --- Geography & Conditions ---
    "host_country": FilterFieldSpec(
        key="host_country",
        label="Host Country",
        category="geography",
        value_type="string",
        description="Country hosting the match.",
        scorecard_expr={"*": "m.host_country"},
        delivery_expr={"*": "m.host_country"},
    ),
    "host_continent": FilterFieldSpec(
        key="host_continent",
        label="Host Continent",
        category="geography",
        value_type="string",
        description="Continent hosting the match.",
        scorecard_expr={"*": "m.host_continent"},
        delivery_expr={"*": "m.host_continent"},
        allowed_values=("Asia", "Europe", "Oceania", "Africa", "Americas"),
    ),
    "venue_id": FilterFieldSpec(
        key="venue_id",
        label="Ground / Venue",
        category="geography",
        value_type="id",
        description="Canonical stadium venue_id.",
        scorecard_expr={"*": "m.venue_id"},
        delivery_expr={"*": "m.venue_id"},
    ),
    "home_away_neutral": FilterFieldSpec(
        key="home_away_neutral",
        label="Home / Away / Neutral",
        category="geography",
        value_type="string",
        description="Venue status from the team/player's perspective.",
        scorecard_expr={
            "batting": "COALESCE(sq.home_away_neutral, CASE WHEN m.is_neutral_venue OR m.home_team_id IS NULL THEN 'neutral' WHEN m.home_team_id = b.team_id THEN 'home' ELSE 'away' END)",
            "bowling": "COALESCE(sq.home_away_neutral, CASE WHEN m.is_neutral_venue OR m.home_team_id IS NULL THEN 'neutral' WHEN m.home_team_id = b.team_id THEN 'home' ELSE 'away' END)",
            "fielding": "COALESCE(sq.home_away_neutral, CASE WHEN m.is_neutral_venue OR m.home_team_id IS NULL THEN 'neutral' WHEN m.home_team_id = b.team_id THEN 'home' ELSE 'away' END)",
            "team": "CASE WHEN m.is_neutral_venue OR m.home_team_id IS NULL THEN 'neutral' WHEN m.home_team_id = inn.batting_team_id THEN 'home' ELSE 'away' END",
        },
        delivery_expr={
            "batting": "COALESCE(sq.home_away_neutral, CASE WHEN m.is_neutral_venue OR m.home_team_id IS NULL THEN 'neutral' WHEN m.home_team_id = d.batting_team_id THEN 'home' ELSE 'away' END)",
            "bowling": "COALESCE(sq.home_away_neutral, CASE WHEN m.is_neutral_venue OR m.home_team_id IS NULL THEN 'neutral' WHEN m.home_team_id = d.bowling_team_id THEN 'home' ELSE 'away' END)",
            "team": "CASE WHEN m.is_neutral_venue OR m.home_team_id IS NULL THEN 'neutral' WHEN m.home_team_id = d.batting_team_id THEN 'home' ELSE 'away' END",
        },
        allowed_values=("home", "away", "neutral"),
    ),
    "day_night": FilterFieldSpec(
        key="day_night",
        label="Day / Day-Night",
        category="geography",
        value_type="string",
        description="Lighting condition of the match.",
        scorecard_expr={"*": "m.day_night"},
        delivery_expr={"*": "m.day_night"},
        allowed_values=("day", "day_night", "night"),
    ),
    # --- Temporal ---
    "start_date": FilterFieldSpec(
        key="start_date",
        label="Match Date",
        category="temporal",
        value_type="date",
        description="Match start date (ISO YYYY-MM-DD).",
        scorecard_expr={"*": "m.start_date"},
        delivery_expr={"*": "m.start_date"},
    ),
    "season": FilterFieldSpec(
        key="season",
        label="Season",
        category="temporal",
        value_type="string",
        description="Cricket season string (e.g. '2024/25', '1876/77').",
        scorecard_expr={"*": "m.season"},
        delivery_expr={"*": "m.season"},
    ),
    "calendar_year": FilterFieldSpec(
        key="calendar_year",
        label="Calendar Year",
        category="temporal",
        value_type="number",
        description="4-digit calendar year of match start.",
        scorecard_expr={"*": "m.calendar_year"},
        delivery_expr={"*": "m.calendar_year"},
    ),
    "series_id": FilterFieldSpec(
        key="series_id",
        label="Series",
        category="temporal",
        value_type="id",
        description="Canonical series_id.",
        scorecard_expr={"*": "m.series_id"},
        delivery_expr={"*": "m.series_id"},
    ),
    "competition": FilterFieldSpec(
        key="competition",
        label="Competition (All Years)",
        category="temporal",
        value_type="string",
        description="Canonical multi-year competition or tournament name (unifies editions across all years).",
        scorecard_expr={"*": CANONICAL_COMPETITION_SQL},
        delivery_expr={"*": CANONICAL_COMPETITION_SQL},
    ),
    "tournament_name": FilterFieldSpec(
        key="tournament_name",
        label="Tournament / Competition",
        category="temporal",
        value_type="string",
        description="Competition or tournament name.",
        scorecard_expr={"*": CANONICAL_COMPETITION_SQL},
        delivery_expr={"*": CANONICAL_COMPETITION_SQL},
    ),
    "match_number_in_series": FilterFieldSpec(
        key="match_number_in_series",
        label="Match Number in Series",
        category="temporal",
        value_type="number",
        description="Ordinal match number within the bilateral series or tournament.",
        scorecard_expr={"*": "m.match_number_in_series"},
        delivery_expr={"*": "m.match_number_in_series"},
    ),
    # --- Match Context ---
    "format": FilterFieldSpec(
        key="format",
        label="Format",
        category="match_context",
        value_type="string",
        description="Match format (TEST, ODI, T20I, FRANCHISE_T20, FC, LIST_A, OTHER_T20).",
        scorecard_expr={"*": "m.format"},
        delivery_expr={"*": "m.format"},
        allowed_values=("TEST", "ODI", "T20I", "FRANCHISE_T20", "FC", "LIST_A", "OTHER_T20"),
    ),
    "gender": FilterFieldSpec(
        key="gender",
        label="Gender",
        category="match_context",
        value_type="string",
        description="Men's or Women's cricket.",
        scorecard_expr={"*": "m.gender"},
        delivery_expr={"*": "m.gender"},
        allowed_values=("male", "female"),
    ),
    "team_result": FilterFieldSpec(
        key="team_result",
        label="Match Result (Team Perspective)",
        category="match_context",
        value_type="string",
        description="Whether the player's team won, lost, drew, tied, or had no result.",
        scorecard_expr={
            "batting": "COALESCE(sq.team_result, CASE WHEN m.result_type = 'win' AND m.winner_id = b.team_id THEN 'won' WHEN m.result_type = 'win' THEN 'lost' WHEN m.result_type = 'draw' THEN 'drawn' WHEN m.result_type = 'tie' THEN 'tied' ELSE 'no_result' END)",
            "bowling": "COALESCE(sq.team_result, CASE WHEN m.result_type = 'win' AND m.winner_id = b.team_id THEN 'won' WHEN m.result_type = 'win' THEN 'lost' WHEN m.result_type = 'draw' THEN 'drawn' WHEN m.result_type = 'tie' THEN 'tied' ELSE 'no_result' END)",
            "fielding": "COALESCE(sq.team_result, CASE WHEN m.result_type = 'win' AND m.winner_id = b.team_id THEN 'won' WHEN m.result_type = 'win' THEN 'lost' WHEN m.result_type = 'draw' THEN 'drawn' WHEN m.result_type = 'tie' THEN 'tied' ELSE 'no_result' END)",
            "team": "CASE WHEN m.result_type = 'win' AND m.winner_id = inn.batting_team_id THEN 'won' WHEN m.result_type = 'win' THEN 'lost' WHEN m.result_type = 'draw' THEN 'drawn' WHEN m.result_type = 'tie' THEN 'tied' ELSE 'no_result' END",
        },
        delivery_expr={
            "batting": "COALESCE(sq.team_result, CASE WHEN m.result_type = 'win' AND m.winner_id = d.batting_team_id THEN 'won' WHEN m.result_type = 'win' THEN 'lost' WHEN m.result_type = 'draw' THEN 'drawn' WHEN m.result_type = 'tie' THEN 'tied' ELSE 'no_result' END)",
            "bowling": "COALESCE(sq.team_result, CASE WHEN m.result_type = 'win' AND m.winner_id = d.bowling_team_id THEN 'won' WHEN m.result_type = 'win' THEN 'lost' WHEN m.result_type = 'draw' THEN 'drawn' WHEN m.result_type = 'tie' THEN 'tied' ELSE 'no_result' END)",
            "team": "CASE WHEN m.result_type = 'win' AND m.winner_id = d.batting_team_id THEN 'won' WHEN m.result_type = 'win' THEN 'lost' WHEN m.result_type = 'draw' THEN 'drawn' WHEN m.result_type = 'tie' THEN 'tied' ELSE 'no_result' END",
        },
        allowed_values=("won", "lost", "drawn", "tied", "no_result"),
    ),
    "result_type": FilterFieldSpec(
        key="result_type",
        label="Match Outcome Type",
        category="match_context",
        value_type="string",
        description="Match outcome category.",
        scorecard_expr={"*": "m.result_type"},
        delivery_expr={"*": "m.result_type"},
        allowed_values=("win", "draw", "tie", "no_result", "abandoned", "awarded"),
    ),
    "toss_winner_id": FilterFieldSpec(
        key="toss_winner_id",
        label="Toss Winner",
        category="match_context",
        value_type="id",
        description="Team that won the toss.",
        scorecard_expr={"*": "m.toss_winner_id"},
        delivery_expr={"*": "m.toss_winner_id"},
    ),
    "won_toss": FilterFieldSpec(
        key="won_toss",
        label="Team Won Toss",
        category="match_context",
        value_type="boolean",
        description="Whether the player's/queried team won the toss.",
        scorecard_expr={
            "*": "(m.toss_winner_id = b.team_id)",
            "team": "(m.toss_winner_id = inn.batting_team_id)",
        },
        delivery_expr={
            "batting": "(m.toss_winner_id = d.batting_team_id)",
            "bowling": "(m.toss_winner_id = d.bowling_team_id)",
            "team": "(m.toss_winner_id = d.batting_team_id)",
        },
    ),
    "toss_decision": FilterFieldSpec(
        key="toss_decision",
        label="Toss Decision",
        category="match_context",
        value_type="string",
        description="Whether the toss winner elected to bat or field.",
        scorecard_expr={"*": "m.toss_decision"},
        delivery_expr={"*": "m.toss_decision"},
        allowed_values=("bat", "field"),
    ),
    "innings_number": FilterFieldSpec(
        key="innings_number",
        label="Match Innings Number",
        category="match_context",
        value_type="number",
        description="Innings number of the match (1, 2, 3, or 4).",
        scorecard_expr={"*": "inn.innings_number"},
        delivery_expr={"*": "d.innings_number"},
    ),
    "team_innings_index": FilterFieldSpec(
        key="team_innings_index",
        label="Team Innings (1st/2nd)",
        category="match_context",
        value_type="number",
        description="Team's 1st or 2nd innings in multi-innings matches.",
        scorecard_expr={"*": "inn.team_innings_index"},
        delivery_expr={"*": "inn.team_innings_index"},
    ),
    "innings_total_runs": FilterFieldSpec(
        key="innings_total_runs",
        label="Team Innings Total Runs",
        category="match_context",
        value_type="number",
        description="Final team score in that innings.",
        scorecard_expr={"*": "inn.total_runs"},
        delivery_expr={"*": "inn.total_runs"},
    ),
    "innings_total_wickets": FilterFieldSpec(
        key="innings_total_wickets",
        label="Team Innings Total Wickets",
        category="match_context",
        value_type="number",
        description="Final wickets lost in that innings.",
        scorecard_expr={"*": "inn.total_wickets"},
        delivery_expr={"*": "inn.total_wickets"},
    ),
    "match_aggregate_runs": FilterFieldSpec(
        key="match_aggregate_runs",
        label="Match Aggregate Runs",
        category="match_context",
        value_type="number",
        description="Combined runs scored across all innings of the match.",
        scorecard_expr={"*": "ma.match_total_runs"},
        delivery_expr={"*": "ma.match_total_runs"},
        requires_match_agg_cte=True,
    ),
    "match_aggregate_wickets": FilterFieldSpec(
        key="match_aggregate_wickets",
        label="Match Aggregate Wickets",
        category="match_context",
        value_type="number",
        description="Combined wickets fallen across all innings of the match.",
        scorecard_expr={"*": "ma.match_total_wickets"},
        delivery_expr={"*": "ma.match_total_wickets"},
        requires_match_agg_cte=True,
    ),
    "is_dls": FilterFieldSpec(
        key="is_dls",
        label="DLS Affected",
        category="match_context",
        value_type="boolean",
        description="Match affected by Duckworth-Lewis-Stern.",
        scorecard_expr={"*": "m.is_dls"},
        delivery_expr={"*": "m.is_dls"},
    ),
    "data_granularity": FilterFieldSpec(
        key="data_granularity",
        label="Data Granularity",
        category="match_context",
        value_type="string",
        description="Filter explicitly by 'ball_by_ball' or 'scorecard_only' matches.",
        scorecard_expr={"*": "m.data_granularity"},
        delivery_expr={"*": "m.data_granularity"},
        allowed_values=("ball_by_ball", "scorecard_only"),
    ),
    # --- Ball-by-Ball Granular Filters ---
    "phase": FilterFieldSpec(
        key="phase",
        label="Phase of Play",
        category="ball_by_ball",
        value_type="string",
        description="T20/ODI: powerplay, middle, death; Test: new_ball, old_ball, post_80.",
        delivery_expr={"*": "d.phase"},
        allowed_values=("powerplay", "middle", "death", "new_ball", "old_ball", "post_80"),
    ),
    "powerplay_filter": FilterFieldSpec(
        key="powerplay_filter",
        label="Powerplay / Phase Filter",
        category="ball_by_ball",
        value_type="string",
        description="Historical ICC powerplay & Test ball-age phase filter (Any Powerplay, Mandatory PP, Batting PP, Bowling PP, Middle, Death, New Ball, 1st Change, Old Ball, Worn Ball, 2nd New Ball).",
        delivery_expr={"*": "dp.phase_group"},
        allowed_values=(
            "any_powerplay",
            "mandatory_pp",
            "batting_pp",
            "bowling_pp",
            "middle",
            "death",
            "unrestricted",
            "new_ball",
            "first_change",
            "old_ball",
            "worn_ball",
            "second_new_ball",
        ),
    ),
    "powerplay_type": FilterFieldSpec(
        key="powerplay_type",
        label="Granular Powerplay Type",
        category="ball_by_ball",
        value_type="string",
        description="Exact historical ICC powerplay & Test ball-age classification.",
        delivery_expr={"*": "dp.powerplay_type"},
        allowed_values=(
            "PP1_MANDATORY",
            "PP2_BOWLING",
            "PP3_BOWLING",
            "PP3_BATTING",
            "PP2_MIDDLE",
            "PP3_DEATH",
            "MANDATORY_PP_15",
            "T20_MANDATORY_PP",
            "T20_BATTING_SURGE",
            "MIDDLE_OVERS",
            "DEATH_OVERS",
            "UNRESTRICTED_ERA",
            "TEST_NEW_BALL",
            "TEST_FIRST_CHANGE",
            "TEST_OLD_BALL",
            "TEST_WORN_BALL",
            "TEST_SECOND_NEW_BALL",
        ),
    ),
    "powerplay_era_regime": FilterFieldSpec(
        key="powerplay_era_regime",
        label="Powerplay Rule Era",
        category="ball_by_ball",
        value_type="string",
        description="Historical ICC fielding-restriction rule era.",
        delivery_expr={"*": "dp.powerplay_era_regime"},
        allowed_values=(
            "UNRESTRICTED_ERA",
            "MANDATORY_PP_15",
            "ODI_2005_2008",
            "ODI_2008_2012",
            "ODI_2012_2015",
            "ODI_2015_PRESENT",
            "T20_STANDARD",
            "TEST_MULTIDAY",
        ),
    ),
    "over_number": FilterFieldSpec(
        key="over_number",
        label="Over Number (1-indexed)",
        category="ball_by_ball",
        value_type="number",
        description="1-indexed over number in the innings (e.g., 16..20 for T20 death overs).",
        delivery_expr={"*": "(d.over_number + 1)"},
    ),
    "team_score_before": FilterFieldSpec(
        key="team_score_before",
        label="Live Team Score",
        category="ball_by_ball",
        value_type="number",
        description="Team score prior to delivery.",
        delivery_expr={"*": "d.team_score_before"},
    ),
    "team_wickets_before": FilterFieldSpec(
        key="team_wickets_before",
        label="Live Team Wickets Lost",
        category="ball_by_ball",
        value_type="number",
        description="Wickets lost prior to delivery (0–9).",
        delivery_expr={"*": "d.team_wickets_before"},
    ),
    "bowler_category": FilterFieldSpec(
        key="bowler_category",
        label="Bowler Category (Pace / Spin)",
        category="ball_by_ball",
        value_type="string",
        description="Pace vs Spin bowling.",
        scorecard_expr={"bowling": "p.bowling_category"},
        delivery_expr={"*": "bowl_p.bowling_category"},
        allowed_values=("pace", "spin"),
    ),
    "bowler_arm": FilterFieldSpec(
        key="bowler_arm",
        label="Bowler Arm (Left / Right)",
        category="ball_by_ball",
        value_type="string",
        description="Left-arm vs Right-arm bowler.",
        scorecard_expr={"bowling": "p.bowling_arm"},
        delivery_expr={"*": "bowl_p.bowling_arm"},
        allowed_values=("right", "left"),
    ),
    "bowling_style": FilterFieldSpec(
        key="bowling_style",
        label="Specific Bowling Style",
        category="ball_by_ball",
        value_type="string",
        description="Canonical bowling style code (RF, RFM, RM, LF, LFM, OB, LB, SLA, LWS).",
        scorecard_expr={"bowling": "p.bowling_style"},
        delivery_expr={"*": "bowl_p.bowling_style"},
        allowed_values=("RF", "RFM", "RMF", "RM", "LF", "LFM", "LMF", "LM", "OB", "LB", "SLA", "LWS"),
    ),
    "batter_hand": FilterFieldSpec(
        key="batter_hand",
        label="Batting Hand (RHB / LHB)",
        category="ball_by_ball",
        value_type="string",
        description="Right-handed vs Left-handed batter.",
        scorecard_expr={"batting": "p.batting_hand"},
        delivery_expr={"*": "bat_p.batting_hand"},
        allowed_values=("RHB", "LHB"),
    ),
    "dismissal_kind": FilterFieldSpec(
        key="dismissal_kind",
        label="Dismissal Type",
        category="ball_by_ball",
        value_type="string",
        description="Mode of dismissal (bowled, caught, lbw, stumped, run out, etc.).",
        scorecard_expr={"batting": "b.dismissal_kind"},
        delivery_expr={"*": "d.wicket_kind"},
    ),
    "line_bucket": FilterFieldSpec(
        key="line_bucket",
        label="Ball Line (Hawk-Eye)",
        category="ball_by_ball",
        value_type="string",
        description="Spatial pitch line bucket (requires ball-tracking data).",
        delivery_expr={"*": "d.line_bucket"},
        allowed_values=("wide_outside_off", "outside_off", "stumps", "leg", "wide_leg"),
    ),
    "length_bucket": FilterFieldSpec(
        key="length_bucket",
        label="Ball Length (Hawk-Eye)",
        category="ball_by_ball",
        value_type="string",
        description="Spatial pitch length bucket (requires ball-tracking data).",
        delivery_expr={"*": "d.length_bucket"},
        allowed_values=("yorker", "full", "good", "short_of_length", "bouncer"),
    ),
    "release_speed": FilterFieldSpec(
        key="release_speed",
        label="Release Speed (km/h)",
        category="ball_by_ball",
        value_type="number",
        description="Delivery speed in km/h (requires ball-tracking data).",
        delivery_expr={"*": "d.release_speed"},
    ),
    "control_flag": FilterFieldSpec(
        key="control_flag",
        label="Controlled Shot",
        category="ball_by_ball",
        value_type="boolean",
        description="Whether batter was in control of the shot (requires tracking data).",
        delivery_expr={"*": "d.control_flag"},
    ),
}

# ============================================================================
# 2. GROUP-BY DIMENSIONS
# ============================================================================

GROUP_BY_DIMENSIONS: dict[str, GroupBySpec] = {
    "player": GroupBySpec(
        key="player",
        label="Player",
        category="entities",
        columns=(
            (
                "player_id",
                "Player ID",
                "id",
                {"batting": "b.player_id", "bowling": "b.player_id", "fielding": "b.player_id"},
                {"batting": "d.batter_id", "bowling": "d.bowler_id"},
            ),
            (
                "player_name",
                "Player",
                "string",
                {"batting": "p.name", "bowling": "p.name", "fielding": "p.name"},
                {"batting": "bat_p.name", "bowling": "bowl_p.name"},
            ),
        ),
    ),
    "batter": GroupBySpec(
        key="batter",
        label="Batter",
        category="entities",
        columns=(
            ("batter_id", "Batter ID", "id", {"batting": "b.player_id"}, {"*": "d.batter_id"}),
            ("batter_name", "Batter", "string", {"batting": "p.name"}, {"*": "bat_p.name"}),
        ),
    ),
    "bowler": GroupBySpec(
        key="bowler",
        label="Bowler",
        category="entities",
        columns=(
            ("bowler_id", "Bowler ID", "id", {"bowling": "b.player_id"}, {"*": "d.bowler_id"}),
            ("bowler_name", "Bowler", "string", {"bowling": "p.name"}, {"*": "bowl_p.name"}),
        ),
    ),
    "team": GroupBySpec(
        key="team",
        label="Team",
        category="entities",
        columns=(
            (
                "team_id",
                "Team ID",
                "id",
                {"*": "b.team_id", "team": "inn.batting_team_id"},
                {"batting": "d.batting_team_id", "bowling": "d.bowling_team_id", "team": "d.batting_team_id"},
            ),
            ("team_name", "Team", "string", {"*": "tm.name"}, {"*": "tm.name"}),
        ),
    ),
    "opposition": GroupBySpec(
        key="opposition",
        label="Opposition",
        category="entities",
        columns=(
            (
                "opposition_id",
                "Opposition ID",
                "id",
                {"*": "b.opposition_id", "team": "inn.bowling_team_id"},
                {"batting": "d.bowling_team_id", "bowling": "d.batting_team_id", "team": "d.bowling_team_id"},
            ),
            ("opposition_name", "Opposition", "string", {"*": "opp.name"}, {"*": "opp.name"}),
        ),
    ),
    "batting_position": GroupBySpec(
        key="batting_position",
        label="Batting Position",
        category="entities",
        columns=(
            ("batting_position", "Position", "number", {"batting": "b.batting_position"}, {"batting": "ib.batting_position"}),
        ),
    ),
    "bowling_role": GroupBySpec(
        key="bowling_role",
        label="Bowling Tactical Role",
        category="entities",
        columns=(
            ("bowling_role", "Bowling Role", "string", {"bowling": "br.bowling_role"}, {"*": "br.bowling_role"}),
        ),
    ),
    "venue": GroupBySpec(
        key="venue",
        label="Ground / Venue",
        category="geography",
        columns=(
            ("venue_id", "Venue ID", "id", {"*": "m.venue_id"}, {"*": "m.venue_id"}),
            ("venue_name", "Ground", "string", {"*": "v.name"}, {"*": "v.name"}),
        ),
    ),
    "host_country": GroupBySpec(
        key="host_country",
        label="Host Country",
        category="geography",
        columns=(("host_country", "Host Country", "string", {"*": "m.host_country"}, {"*": "m.host_country"}),),
    ),
    "host_continent": GroupBySpec(
        key="host_continent",
        label="Host Continent",
        category="geography",
        columns=(("host_continent", "Host Continent", "string", {"*": "m.host_continent"}, {"*": "m.host_continent"}),),
    ),
    "home_away_neutral": GroupBySpec(
        key="home_away_neutral",
        label="Home / Away / Neutral",
        category="geography",
        columns=(
            (
                "home_away_neutral",
                "Home/Away",
                "string",
                FILTER_FIELDS["home_away_neutral"].scorecard_expr,
                FILTER_FIELDS["home_away_neutral"].delivery_expr,
            ),
        ),
    ),
    "calendar_year": GroupBySpec(
        key="calendar_year",
        label="Year",
        category="temporal",
        columns=(("calendar_year", "Year", "number", {"*": "m.calendar_year"}, {"*": "m.calendar_year"}),),
    ),
    "season": GroupBySpec(
        key="season",
        label="Season",
        category="temporal",
        columns=(("season", "Season", "string", {"*": "m.season"}, {"*": "m.season"}),),
    ),
    "series": GroupBySpec(
        key="series",
        label="Series",
        category="temporal",
        columns=(
            ("series_id", "Series ID", "id", {"*": "m.series_id"}, {"*": "m.series_id"}),
            (
                "series_name",
                "Series",
                "string",
                {"*": "COALESCE(ser.name, m.competition_name)"},
                {"*": "COALESCE(ser.name, m.competition_name)"},
            ),
        ),
    ),
    "competition": GroupBySpec(
        key="competition",
        label="Competition",
        category="temporal",
        columns=(
            (
                "competition",
                "Competition",
                "string",
                {"*": CANONICAL_COMPETITION_SQL},
                {"*": CANONICAL_COMPETITION_SQL},
            ),
        ),
    ),
    "format": GroupBySpec(
        key="format",
        label="Format",
        category="match_context",
        columns=(("format", "Format", "string", {"*": "m.format"}, {"*": "m.format"}),),
    ),
    "innings_number": GroupBySpec(
        key="innings_number",
        label="Innings Number",
        category="match_context",
        columns=(("innings_number", "Innings #", "number", {"*": "inn.innings_number"}, {"*": "d.innings_number"}),),
    ),
    "phase": GroupBySpec(
        key="phase",
        label="Phase of Play",
        category="ball_by_ball",
        columns=(("phase", "Phase", "string", {}, {"*": "d.phase"}),),
    ),
    "phase_group": GroupBySpec(
        key="phase_group",
        label="Powerplay / Phase Bucket",
        category="ball_by_ball",
        columns=(("phase_group", "Phase / Powerplay", "string", {}, {"*": "dp.phase_group"}),),
    ),
    "powerplay_type": GroupBySpec(
        key="powerplay_type",
        label="Powerplay Type",
        category="ball_by_ball",
        columns=(("powerplay_type", "Powerplay Type", "string", {}, {"*": "dp.powerplay_type"}),),
    ),
    "powerplay_era_regime": GroupBySpec(
        key="powerplay_era_regime",
        label="Powerplay Rule Era",
        category="ball_by_ball",
        columns=(("powerplay_era_regime", "Powerplay Era", "string", {}, {"*": "dp.powerplay_era_regime"}),),
    ),
    "bowler_category": GroupBySpec(
        key="bowler_category",
        label="Pace / Spin",
        category="ball_by_ball",
        columns=(
            (
                "bowler_category",
                "Bowler Type",
                "string",
                {"bowling": "p.bowling_category"},
                {"*": "bowl_p.bowling_category"},
            ),
        ),
    ),
    "bowling_style": GroupBySpec(
        key="bowling_style",
        label="Bowling Style",
        category="ball_by_ball",
        columns=(
            (
                "bowling_style",
                "Bowling Style",
                "string",
                {"bowling": "p.bowling_style"},
                {"*": "bowl_p.bowling_style"},
            ),
        ),
    ),
    "batter_hand": GroupBySpec(
        key="batter_hand",
        label="Batting Hand",
        category="ball_by_ball",
        columns=(
            (
                "batter_hand",
                "Batting Hand",
                "string",
                {"batting": "p.batting_hand"},
                {"*": "bat_p.batting_hand"},
            ),
        ),
    ),
    "match": GroupBySpec(
        key="match",
        label="Match",
        category="match_context",
        columns=(
            ("match_id", "Match ID", "id", {"*": "m.match_id"}, {"*": "m.match_id"}),
            ("start_date", "Date", "date", {"*": "m.start_date"}, {"*": "m.start_date"}),
            ("format", "Format", "string", {"*": "m.format"}, {"*": "m.format"}),
            ("venue_name", "Ground", "string", {"*": "v.name"}, {"*": "v.name"}),
        ),
    ),
    "innings": GroupBySpec(
        key="innings",
        label="Innings (Match-by-Match)",
        category="match_context",
        columns=(
            ("match_id", "Match ID", "id", {"*": "m.match_id"}, {"*": "m.match_id"}),
            ("innings_number", "Innings #", "number", {"*": "inn.innings_number"}, {"*": "d.innings_number"}),
            ("start_date", "Date", "date", {"*": "m.start_date"}, {"*": "m.start_date"}),
            ("opposition_name", "Opposition", "string", {"*": "opp.name"}, {"*": "opp.name"}),
            ("venue_name", "Ground", "string", {"*": "v.name"}, {"*": "v.name"}),
        ),
    ),
}

# ============================================================================
# 3. BASE METRICS REGISTRY (Phase 4 Formula Engine appends custom metrics here)
# ============================================================================

_DEL_BAT_DISMISSAL = (
    "d.is_wicket AND d.player_out_id = d.batter_id "
    "AND LOWER(COALESCE(d.wicket_kind, '')) NOT IN ('retired hurt', 'retired not out')"
)

# ============================================================================
# Shared SQL Formula Builders (used identically by single-stream & multi-stream)
# ============================================================================


def phase_filter_to_sql(phase: str | None) -> str | None:
    """Convert an allowlisted phase slug to a delivery_phases predicate."""
    if not phase:
        return None
    if phase == "any_powerplay":
        return "dp.is_any_powerplay = TRUE"
    allowed = set(FILTER_FIELDS["powerplay_filter"].allowed_values)
    if phase not in allowed:
        raise ValueError(f"Unsupported phase qualifier: {phase!r}")
    return f"dp.phase_group = '{phase}'"


def phase_filter_to_bowling_roles(phase: str | None) -> tuple[str, ...] | None:
    """Map a phase filter onto tactical bowling roles for Scorecard Positional qualifiers."""
    if not phase:
        return None
    mapping: dict[str, tuple[str, ...]] = {
        "any_powerplay": ("wb_powerplay_specialist", "test_new_ball"),
        "mandatory_pp": ("wb_powerplay_specialist", "test_new_ball"),
        "bowling_pp": ("wb_powerplay_specialist",),
        "middle": (
            "wb_middle_pace",
            "wb_middle_spin",
            "wb_all_phase",
            "test_first_change",
            "test_old_ball_pace",
            "test_primary_spinner",
            "test_support_spinner",
        ),
        "death": ("wb_death_bowler",),
        "new_ball": ("test_new_ball",),
        "first_change": ("test_first_change",),
        "old_ball": ("test_old_ball_pace", "test_primary_spinner", "test_support_spinner"),
        "worn_ball": ("test_old_ball_pace", "test_primary_spinner", "test_support_spinner"),
        "second_new_ball": ("test_second_new_ball",),
    }
    return mapping.get(phase)


def _sc_bat_cond(extra: str | None = None) -> str:
    return f"(NOT b.did_not_bat) AND ({extra})" if extra else "(NOT b.did_not_bat)"


def _sc_bowl_cond(extra: str | None = None) -> str:
    return f"(NOT b.did_not_bowl) AND ({extra})" if extra else "(NOT b.did_not_bowl)"


def _del_cond(base: str, extra: str | None = None) -> str:
    return f"({base}) AND ({extra})" if extra else f"({base})"


def build_pos_batting_sql(metric: str, extra_cond: str | None = None) -> str:
    """Return Scorecard Positional batting SQL (pitch/match-par built into baseline)."""
    w = _sc_bat_cond(extra_cond)
    w_bf = _sc_bat_cond(f"b.balls_faced > 0 AND ({extra_cond})" if extra_cond else "b.balls_faced > 0")
    act_avg = (
        f"(CAST(SUM(b.runs) FILTER (WHERE {w}) AS DOUBLE) / "
        f"NULLIF(SUM(CASE WHEN {w} AND b.is_dismissed THEN 1 ELSE 0 END), 0))"
    )
    exp_avg = f"(AVG(pctx.blended_expected_avg) FILTER (WHERE {w}))"
    mod_avg = f"(AVG(pctx.modern_pos_avg) FILTER (WHERE {w}))"

    act_sr = (
        f"((CAST(SUM(b.runs) FILTER (WHERE {w_bf}) AS DOUBLE) * 100.0) / "
        f"NULLIF(SUM(b.balls_faced) FILTER (WHERE {w_bf}), 0))"
    )
    exp_sr = (
        f"(SUM(pctx.blended_expected_sr * b.balls_faced) FILTER (WHERE {w_bf} AND pctx.blended_expected_sr IS NOT NULL) / "
        f"NULLIF(SUM(b.balls_faced) FILTER (WHERE {w_bf} AND pctx.blended_expected_sr IS NOT NULL), 0))"
    )
    mod_sr = (
        f"(SUM(pctx.modern_pos_sr * b.balls_faced) FILTER (WHERE {w_bf} AND pctx.modern_pos_sr IS NOT NULL) / "
        f"NULLIF(SUM(b.balls_faced) FILTER (WHERE {w_bf} AND pctx.modern_pos_sr IS NOT NULL), 0))"
    )

    act_rpi = f"(AVG(CAST(b.runs AS DOUBLE)) FILTER (WHERE {w}))"
    exp_rpi = f"(AVG(pctx.mu_pos_rpi * COALESCE(pctx.pitch_difficulty_factor, 1.0)) FILTER (WHERE {w}))"
    mod_rpi = f"(AVG(pctx.modern_pos_rpi) FILTER (WHERE {w}))"

    if metric == "match_factor":
        peer_avg = (
            f"(SUM(pctx.match_other_runs) FILTER (WHERE {w}) / "
            f"NULLIF(SUM(pctx.match_other_outs) FILTER (WHERE {w}), 0))"
        )
        return f"ROUND({act_avg} / NULLIF({peer_avg}, 0), 2)"
    if metric == "pos_avg_index":
        return f"ROUND(100.0 * ({act_avg} / NULLIF({exp_avg}, 0)), 1)"
    if metric == "pos_adj_avg":
        return f"ROUND(({act_avg} / NULLIF({exp_avg}, 0)) * {mod_avg}, 2)"
    if metric == "pos_sr_index":
        return f"ROUND(100.0 * ({act_sr} / NULLIF({exp_sr}, 0)), 1)"
    if metric == "pos_adj_sr":
        return f"ROUND(({act_sr} / NULLIF({exp_sr}, 0)) * {mod_sr}, 2)"
    if metric == "pos_rpi_index":
        return f"ROUND(100.0 * ({act_rpi} / NULLIF({exp_rpi}, 0)), 1)"
    if metric == "pos_adj_rpi":
        return f"ROUND(({act_rpi} / NULLIF({exp_rpi}, 0)) * {mod_rpi}, 2)"
    if metric in {"cricwar", "bat_cricwar"}:
        return (
            f"ROUND(SUM(CASE "
            f"WHEN m.format IN ('TEST', 'FC') THEN "
            f"  (CAST(b.runs AS DOUBLE) - CASE WHEN b.is_dismissed THEN COALESCE(pctx.blended_expected_avg, pctx.mu_pos_avg, 28.0) * 0.85 ELSE 0.0 END) / 35.0 "
            f"WHEN m.format IN ('ODI', 'LIST_A') THEN "
            f"  (0.5 * (CAST(b.runs AS DOUBLE) - CASE WHEN b.is_dismissed THEN COALESCE(pctx.blended_expected_avg, pctx.mu_pos_avg, 26.0) * 0.85 ELSE 0.0 END) + "
            f"   0.5 * (CAST(b.runs AS DOUBLE) - CASE WHEN COALESCE(b.balls_faced, 0) > 0 THEN (CAST(b.balls_faced AS DOUBLE) * COALESCE(pctx.blended_expected_sr, pctx.mu_pos_sr, 80.0) * 0.85 / 100.0) ELSE CAST(b.runs AS DOUBLE) END)) / 22.0 "
            f"ELSE "
            f"  (0.5 * (CAST(b.runs AS DOUBLE) - CASE WHEN b.is_dismissed THEN COALESCE(pctx.blended_expected_avg, pctx.mu_pos_avg, 20.0) * 0.85 ELSE 0.0 END) + "
            f"   0.5 * (CAST(b.runs AS DOUBLE) - CASE WHEN COALESCE(b.balls_faced, 0) > 0 THEN (CAST(b.balls_faced AS DOUBLE) * COALESCE(pctx.blended_expected_sr, pctx.mu_pos_sr, 125.0) * 0.85 / 100.0) ELSE CAST(b.runs AS DOUBLE) END)) / 12.0 "
            f"END) FILTER (WHERE {w}), 2)"
        )
    raise ValueError(f"Unsupported positional batting metric: {metric!r}")


def build_pos_bowling_sql(metric: str, extra_cond: str | None = None) -> str:
    """Return Scorecard Positional bowling SQL (pitch/match-par built into baseline, indices inverted)."""
    w = _sc_bowl_cond(extra_cond)
    w_ctx = _sc_bowl_cond(f"bctx.blended_expected_avg IS NOT NULL AND ({extra_cond})" if extra_cond else "bctx.blended_expected_avg IS NOT NULL")

    act_avg = (
        f"(CAST(SUM(b.runs_conceded) FILTER (WHERE {w}) AS DOUBLE) / "
        f"NULLIF(SUM(b.wickets) FILTER (WHERE {w}), 0))"
    )
    exp_avg = (
        f"(SUM(bctx.blended_expected_avg * b.balls_bowled) FILTER (WHERE {w_ctx}) / "
        f"NULLIF(SUM(b.balls_bowled) FILTER (WHERE {w_ctx}), 0))"
    )
    mod_avg = (
        f"(SUM(bctx.modern_role_avg * b.balls_bowled) FILTER (WHERE {w_ctx}) / "
        f"NULLIF(SUM(b.balls_bowled) FILTER (WHERE {w_ctx}), 0))"
    )

    act_econ = (
        f"((CAST(SUM(b.runs_conceded) FILTER (WHERE {w}) AS DOUBLE) * 6.0) / "
        f"NULLIF(SUM(b.balls_bowled) FILTER (WHERE {w}), 0))"
    )
    exp_econ = (
        f"(SUM(bctx.blended_expected_econ * b.balls_bowled) FILTER (WHERE {w_ctx}) / "
        f"NULLIF(SUM(b.balls_bowled) FILTER (WHERE {w_ctx}), 0))"
    )
    mod_econ = (
        f"(SUM(bctx.modern_role_econ * b.balls_bowled) FILTER (WHERE {w_ctx}) / "
        f"NULLIF(SUM(b.balls_bowled) FILTER (WHERE {w_ctx}), 0))"
    )

    act_sr = (
        f"(CAST(SUM(b.balls_bowled) FILTER (WHERE {w}) AS DOUBLE) / "
        f"NULLIF(SUM(b.wickets) FILTER (WHERE {w}), 0))"
    )
    exp_sr = (
        f"(SUM(bctx.blended_expected_sr * b.balls_bowled) FILTER (WHERE {w_ctx}) / "
        f"NULLIF(SUM(b.balls_bowled) FILTER (WHERE {w_ctx}), 0))"
    )
    mod_sr = (
        f"(SUM(bctx.modern_role_sr * b.balls_bowled) FILTER (WHERE {w_ctx}) / "
        f"NULLIF(SUM(b.balls_bowled) FILTER (WHERE {w_ctx}), 0))"
    )

    if metric in {"match_factor", "bowl_match_factor"}:
        peer_bowl_avg = (
            f"(SUM(bctx.match_other_runs) FILTER (WHERE {w}) / "
            f"NULLIF(SUM(bctx.match_other_wkts) FILTER (WHERE {w}), 0))"
        )
        return f"ROUND({peer_bowl_avg} / NULLIF({act_avg}, 0), 2)"
    if metric == "pos_bowl_avg_index":
        return f"ROUND(100.0 * ({exp_avg} / NULLIF({act_avg}, 0)), 1)"
    if metric == "pos_adj_bowl_avg":
        return f"ROUND({mod_avg} * ({act_avg} / NULLIF({exp_avg}, 0)), 2)"
    if metric == "pos_econ_index":
        return f"ROUND(100.0 * ({exp_econ} / NULLIF({act_econ}, 0)), 1)"
    if metric == "pos_adj_econ":
        return f"ROUND({mod_econ} * ({act_econ} / NULLIF({exp_econ}, 0)), 2)"
    if metric == "pos_bowl_sr_index":
        return f"ROUND(100.0 * ({exp_sr} / NULLIF({act_sr}, 0)), 1)"
    if metric == "pos_adj_bowl_sr":
        return f"ROUND({mod_sr} * ({act_sr} / NULLIF({exp_sr}, 0)), 1)"
    if metric in {"cricwar", "bowl_cricwar"}:
        return (
            f"ROUND(SUM(CASE "
            f"WHEN m.format IN ('TEST', 'FC') THEN "
            f"  ((CAST(b.wickets AS DOUBLE) * COALESCE(bctx.blended_expected_avg, bctx.mu_role_avg, 32.0) * 1.15) - CAST(b.runs_conceded AS DOUBLE)) / 35.0 "
            f"WHEN m.format IN ('ODI', 'LIST_A') THEN "
            f"  (0.5 * ((CAST(b.wickets AS DOUBLE) * COALESCE(bctx.blended_expected_avg, bctx.mu_role_avg, 32.0) * 1.15) - CAST(b.runs_conceded AS DOUBLE)) + "
            f"   0.5 * (((CAST(b.balls_bowled AS DOUBLE) / 6.0) * COALESCE(bctx.blended_expected_econ, bctx.mu_role_econ, 5.2) * 1.15) - CAST(b.runs_conceded AS DOUBLE))) / 22.0 "
            f"ELSE "
            f"  (0.5 * ((CAST(b.wickets AS DOUBLE) * COALESCE(bctx.blended_expected_avg, bctx.mu_role_avg, 26.0) * 1.15) - CAST(b.runs_conceded AS DOUBLE)) + "
            f"   0.5 * (((CAST(b.balls_bowled AS DOUBLE) / 6.0) * COALESCE(bctx.blended_expected_econ, bctx.mu_role_econ, 7.8) * 1.15) - CAST(b.runs_conceded AS DOUBLE))) / 12.0 "
            f"END) FILTER (WHERE {w}), 2)"
        )
    raise ValueError(f"Unsupported positional bowling metric: {metric!r}")


def build_pos_batting_ir_sql(metric: str) -> str:
    """Compute batting Match Factor / Positional / CricWAR on ball-by-ball innings rollup `ir` joined to `pctx`."""
    act_avg = "(CAST(SUM(ir.inn_runs) AS DOUBLE) / NULLIF(SUM(ir.inn_dis), 0))"
    peer_avg = (
        "(SUM(pctx.match_other_runs) FILTER (WHERE pctx.match_other_runs IS NOT NULL) / "
        "NULLIF(SUM(pctx.match_other_outs) FILTER (WHERE pctx.match_other_outs IS NOT NULL), 0))"
    )
    exp_avg = "AVG(pctx.blended_expected_avg)"
    mod_avg = "AVG(pctx.modern_pos_avg)"

    act_sr = (
        "((CAST(SUM(ir.inn_runs) FILTER (WHERE ir.inn_balls > 0) AS DOUBLE) * 100.0) / "
        "NULLIF(SUM(ir.inn_balls) FILTER (WHERE ir.inn_balls > 0), 0))"
    )
    exp_sr = (
        "(SUM(pctx.blended_expected_sr * ir.inn_balls) FILTER (WHERE ir.inn_balls > 0 AND pctx.blended_expected_sr IS NOT NULL) / "
        "NULLIF(SUM(ir.inn_balls) FILTER (WHERE ir.inn_balls > 0 AND pctx.blended_expected_sr IS NOT NULL), 0))"
    )
    mod_sr = (
        "(SUM(pctx.modern_pos_sr * ir.inn_balls) FILTER (WHERE ir.inn_balls > 0 AND pctx.modern_pos_sr IS NOT NULL) / "
        "NULLIF(SUM(ir.inn_balls) FILTER (WHERE ir.inn_balls > 0 AND pctx.modern_pos_sr IS NOT NULL), 0))"
    )

    act_rpi = "AVG(CAST(ir.inn_runs AS DOUBLE))"
    exp_rpi = "AVG(pctx.mu_pos_rpi * COALESCE(pctx.pitch_difficulty_factor, 1.0))"
    mod_rpi = "AVG(pctx.modern_pos_rpi)"

    if metric == "match_factor":
        return f"ROUND({act_avg} / NULLIF({peer_avg}, 0), 2)"
    if metric == "pos_avg_index":
        return f"ROUND(100.0 * ({act_avg} / NULLIF({exp_avg}, 0)), 1)"
    if metric == "pos_adj_avg":
        return f"ROUND(({act_avg} / NULLIF({exp_avg}, 0)) * {mod_avg}, 2)"
    if metric == "pos_sr_index":
        return f"ROUND(100.0 * ({act_sr} / NULLIF({exp_sr}, 0)), 1)"
    if metric == "pos_adj_sr":
        return f"ROUND(({act_sr} / NULLIF({exp_sr}, 0)) * {mod_sr}, 2)"
    if metric == "pos_rpi_index":
        return f"ROUND(100.0 * ({act_rpi} / NULLIF({exp_rpi}, 0)), 1)"
    if metric == "pos_adj_rpi":
        return f"ROUND(({act_rpi} / NULLIF({exp_rpi}, 0)) * {mod_rpi}, 2)"
    if metric in {"cricwar", "bat_cricwar"}:
        return (
            "ROUND(SUM(CASE "
            "WHEN ir._fmt IN ('TEST', 'FC') THEN "
            "  (CAST(ir.inn_runs AS DOUBLE) - CASE WHEN ir.inn_dis > 0 THEN COALESCE(pctx.blended_expected_avg, pctx.mu_pos_avg, 28.0) * 0.85 ELSE 0.0 END) / 35.0 "
            "WHEN ir._fmt IN ('ODI', 'LIST_A') THEN "
            "  (0.5 * (CAST(ir.inn_runs AS DOUBLE) - CASE WHEN ir.inn_dis > 0 THEN COALESCE(pctx.blended_expected_avg, pctx.mu_pos_avg, 26.0) * 0.85 ELSE 0.0 END) + "
            "   0.5 * (CAST(ir.inn_runs AS DOUBLE) - CASE WHEN COALESCE(ir.inn_balls, 0) > 0 THEN (CAST(ir.inn_balls AS DOUBLE) * COALESCE(pctx.blended_expected_sr, pctx.mu_pos_sr, 80.0) * 0.85 / 100.0) ELSE CAST(ir.inn_runs AS DOUBLE) END)) / 22.0 "
            "ELSE "
            "  (0.5 * (CAST(ir.inn_runs AS DOUBLE) - CASE WHEN ir.inn_dis > 0 THEN COALESCE(pctx.blended_expected_avg, pctx.mu_pos_avg, 20.0) * 0.85 ELSE 0.0 END) + "
            "   0.5 * (CAST(ir.inn_runs AS DOUBLE) - CASE WHEN COALESCE(ir.inn_balls, 0) > 0 THEN (CAST(ir.inn_balls AS DOUBLE) * COALESCE(pctx.blended_expected_sr, pctx.mu_pos_sr, 125.0) * 0.85 / 100.0) ELSE CAST(ir.inn_runs AS DOUBLE) END)) / 12.0 "
            "END), 2)"
        )
    raise ValueError(f"Unsupported batting IR metric: {metric!r}")


def build_pos_bowling_ir_sql(metric: str) -> str:
    """Compute bowling Match Factor / Positional / CricWAR on ball-by-ball innings rollup `ir` joined to `bctx`."""
    act_avg = "(CAST(SUM(ir.inn_runs_conc) AS DOUBLE) / NULLIF(SUM(ir.inn_wickets), 0))"
    peer_bowl_avg = (
        "(SUM(bctx.match_other_runs) FILTER (WHERE bctx.match_other_runs IS NOT NULL) / "
        "NULLIF(SUM(bctx.match_other_wkts) FILTER (WHERE bctx.match_other_wkts IS NOT NULL), 0))"
    )
    exp_avg = (
        "(SUM(bctx.blended_expected_avg * ir.inn_legal) FILTER (WHERE bctx.blended_expected_avg IS NOT NULL) / "
        "NULLIF(SUM(ir.inn_legal) FILTER (WHERE bctx.blended_expected_avg IS NOT NULL), 0))"
    )
    mod_avg = (
        "(SUM(bctx.modern_role_avg * ir.inn_legal) FILTER (WHERE bctx.blended_expected_avg IS NOT NULL) / "
        "NULLIF(SUM(ir.inn_legal) FILTER (WHERE bctx.blended_expected_avg IS NOT NULL), 0))"
    )

    act_econ = "((CAST(SUM(ir.inn_runs_conc) AS DOUBLE) * 6.0) / NULLIF(SUM(ir.inn_legal), 0))"
    exp_econ = (
        "(SUM(bctx.blended_expected_econ * ir.inn_legal) FILTER (WHERE bctx.blended_expected_avg IS NOT NULL) / "
        "NULLIF(SUM(ir.inn_legal) FILTER (WHERE bctx.blended_expected_avg IS NOT NULL), 0))"
    )
    mod_econ = (
        "(SUM(bctx.modern_role_econ * ir.inn_legal) FILTER (WHERE bctx.blended_expected_avg IS NOT NULL) / "
        "NULLIF(SUM(ir.inn_legal) FILTER (WHERE bctx.blended_expected_avg IS NOT NULL), 0))"
    )

    act_sr = "(CAST(SUM(ir.inn_legal) AS DOUBLE) / NULLIF(SUM(ir.inn_wickets), 0))"
    exp_sr = (
        "(SUM(bctx.blended_expected_sr * ir.inn_legal) FILTER (WHERE bctx.blended_expected_avg IS NOT NULL) / "
        "NULLIF(SUM(ir.inn_legal) FILTER (WHERE bctx.blended_expected_avg IS NOT NULL), 0))"
    )
    mod_sr = (
        "(SUM(bctx.modern_role_sr * ir.inn_legal) FILTER (WHERE bctx.blended_expected_avg IS NOT NULL) / "
        "NULLIF(SUM(ir.inn_legal) FILTER (WHERE bctx.blended_expected_avg IS NOT NULL), 0))"
    )

    if metric in {"match_factor", "bowl_match_factor"}:
        return f"ROUND({peer_bowl_avg} / NULLIF({act_avg}, 0), 2)"
    if metric == "pos_bowl_avg_index":
        return f"ROUND(100.0 * ({exp_avg} / NULLIF({act_avg}, 0)), 1)"
    if metric == "pos_adj_bowl_avg":
        return f"ROUND({mod_avg} * ({act_avg} / NULLIF({exp_avg}, 0)), 2)"
    if metric == "pos_econ_index":
        return f"ROUND(100.0 * ({exp_econ} / NULLIF({act_econ}, 0)), 1)"
    if metric == "pos_adj_econ":
        return f"ROUND({mod_econ} * ({act_econ} / NULLIF({exp_econ}, 0)), 2)"
    if metric == "pos_bowl_sr_index":
        return f"ROUND(100.0 * ({exp_sr} / NULLIF({act_sr}, 0)), 1)"
    if metric == "pos_adj_bowl_sr":
        return f"ROUND({mod_sr} * ({act_sr} / NULLIF({exp_sr}, 0)), 1)"
    if metric in {"cricwar", "bowl_cricwar"}:
        return (
            "ROUND(SUM(CASE "
            "WHEN ir._fmt IN ('TEST', 'FC') THEN "
            "  ((CAST(ir.inn_wickets AS DOUBLE) * COALESCE(bctx.blended_expected_avg, bctx.mu_role_avg, 32.0) * 1.15) - CAST(ir.inn_runs_conc AS DOUBLE)) / 35.0 "
            "WHEN ir._fmt IN ('ODI', 'LIST_A') THEN "
            "  (0.5 * ((CAST(ir.inn_wickets AS DOUBLE) * COALESCE(bctx.blended_expected_avg, bctx.mu_role_avg, 32.0) * 1.15) - CAST(ir.inn_runs_conc AS DOUBLE)) + "
            "   0.5 * (((CAST(ir.inn_legal AS DOUBLE) / 6.0) * COALESCE(bctx.blended_expected_econ, bctx.mu_role_econ, 5.2) * 1.15) - CAST(ir.inn_runs_conc AS DOUBLE))) / 22.0 "
            "ELSE "
            "  (0.5 * ((CAST(ir.inn_wickets AS DOUBLE) * COALESCE(bctx.blended_expected_avg, bctx.mu_role_avg, 26.0) * 1.15) - CAST(ir.inn_runs_conc AS DOUBLE)) + "
            "   0.5 * (((CAST(ir.inn_legal AS DOUBLE) / 6.0) * COALESCE(bctx.blended_expected_econ, bctx.mu_role_econ, 7.8) * 1.15) - CAST(ir.inn_runs_conc AS DOUBLE))) / 12.0 "
            "END), 2)"
        )
    raise ValueError(f"Unsupported bowling IR metric: {metric!r}")


def build_true_batting_sql(
    metric: str,
    extra_cond: str | None = None,
    *,
    phase_scoped: bool = False,
    team_level: bool = False,
) -> str:
    """Return Delivery-level True batting SQL normalized for era, pitch, innings, pace/spin & phase."""
    w_all = extra_cond if extra_cond else "TRUE"
    w_bf = _del_cond("d.is_batter_ball_faced", extra_cond)
    w_dis = _del_cond(_DEL_BAT_DISMISSAL, extra_cond)
    w_bdry = _del_cond("d.is_batter_ball_faced AND (d.is_boundary_four OR d.is_boundary_six)", extra_cond)
    w_dot = _del_cond("d.is_batter_ball_faced AND d.is_dot_ball_batter", extra_cond)

    runs = f"CAST(COALESCE(SUM(d.runs_batter) FILTER (WHERE {w_all}), 0) AS DOUBLE)"
    bf = f"NULLIF(CAST(SUM(CASE WHEN {w_bf} THEN 1 ELSE 0 END) AS DOUBLE), 0)"
    dis = f"NULLIF(CAST(SUM(CASE WHEN {w_dis} THEN 1 ELSE 0 END) AS DOUBLE), 0)"
    bdry = f"CAST(SUM(CASE WHEN {w_bdry} THEN 1 ELSE 0 END) AS DOUBLE)"
    dots = f"CAST(SUM(CASE WHEN {w_dot} THEN 1 ELSE 0 END) AS DOUBLE)"

    exp_runs = f"SUM(CASE WHEN {w_bf} THEN tcb.mu_rpb * COALESCE(mpf.pitch_rpb_factor, 1.0) ELSE 0.0 END)"
    exp_dis = f"NULLIF(SUM(CASE WHEN {w_bf} THEN tcb.mu_wkt_prob * COALESCE(mpf.pitch_wkt_factor, 1.0) ELSE 0.0 END), 0)"
    exp_bdry = f"NULLIF(SUM(CASE WHEN {w_bf} THEN tcb.mu_bdry_prob * COALESCE(mpf.pitch_bdry_factor, 1.0) ELSE 0.0 END), 0)"
    exp_dots = f"NULLIF(SUM(CASE WHEN {w_bf} THEN tcb.mu_dot_prob * COALESCE(mpf.pitch_dot_factor, 1.0) ELSE 0.0 END), 0)"

    mod_runs = f"SUM(CASE WHEN {w_bf} THEN tcb.mod_rpb ELSE 0.0 END)"
    mod_dis = f"NULLIF(SUM(CASE WHEN {w_bf} THEN tcb.mod_wkt_prob ELSE 0.0 END), 0)"
    mod_bdry = f"SUM(CASE WHEN {w_bf} THEN tcb.mod_bdry_prob ELSE 0.0 END)"
    mod_dots = f"SUM(CASE WHEN {w_bf} THEN tcb.mod_dot_prob ELSE 0.0 END)"

    app_expr = (
        "d.match_id || ':' || CAST(d.innings_number AS VARCHAR) || ':' || d.batter_id"
        if team_level
        else "d.match_id || ':' || CAST(d.innings_number AS VARCHAR)"
    )
    apps = f"NULLIF(CAST(COUNT(DISTINCT {app_expr}) FILTER (WHERE {w_all}) AS DOUBLE), 0)"
    rpi_col = "tcb.mu_phase_rpi" if phase_scoped else "tcb.mu_inn_rpi"
    mod_rpi_col = "tcb.mod_phase_rpi" if phase_scoped else "tcb.mod_inn_rpi"
    exp_rpi = f"(AVG({rpi_col} * COALESCE(mpf.pitch_rpi_factor, 1.0)) FILTER (WHERE {w_bf}))"
    mod_rpi = f"(AVG({mod_rpi_col}) FILTER (WHERE {w_bf}))"
    act_rpi = f"({runs} / {apps})"

    if metric == "true_avg_index":
        return f"ROUND(100.0 * (({runs} / {dis}) / NULLIF({exp_runs} / {exp_dis}, 0)), 1)"
    if metric == "true_adj_avg":
        return f"ROUND((({runs} / {dis}) / NULLIF({exp_runs} / {exp_dis}, 0)) * ({mod_runs} / {mod_dis}), 2)"
    if metric == "true_sr_index":
        return f"ROUND(100.0 * ({runs} / NULLIF({exp_runs}, 0)), 1)"
    if metric == "true_adj_sr":
        return f"ROUND(({runs} / NULLIF({exp_runs}, 0)) * (({mod_runs} * 100.0) / {bf}), 2)"
    if metric == "true_rpi_index":
        return f"ROUND(100.0 * ({act_rpi} / NULLIF({exp_rpi}, 0)), 1)"
    if metric == "true_adj_rpi":
        return f"ROUND(({act_rpi} / NULLIF({exp_rpi}, 0)) * {mod_rpi}, 2)"
    if metric == "true_boundary_pct_index":
        return f"ROUND(100.0 * ({bdry} / {exp_bdry}), 1)"
    if metric == "true_adj_boundary_pct":
        return f"ROUND(({bdry} / {exp_bdry}) * (({mod_bdry} * 100.0) / {bf}), 2)"
    if metric == "true_dot_pct_index":
        return f"ROUND(100.0 * ({exp_dots} / NULLIF({dots}, 0)), 1)"
    if metric == "true_adj_dot_pct":
        return f"ROUND(({dots} / {exp_dots}) * (({mod_dots} * 100.0) / {bf}), 2)"
    raise ValueError(f"Unsupported True batting metric: {metric!r}")


def build_true_bowling_sql(metric: str, extra_cond: str | None = None) -> str:
    """Return Delivery-level True bowling SQL normalized for era, pitch, innings, pace/spin & phase."""
    w_all = extra_cond if extra_cond else "TRUE"
    w_leg = _del_cond("d.is_legal_ball", extra_cond)
    w_wkt = _del_cond("d.is_bowler_wicket", extra_cond)
    w_dot = _del_cond("d.is_dot_ball_bowler", extra_cond)

    runs_conc = f"CAST(COALESCE(SUM(d.runs_batter + d.wides + d.noballs) FILTER (WHERE {w_all}), 0) AS DOUBLE)"
    legal = f"NULLIF(CAST(SUM(CASE WHEN {w_leg} THEN 1 ELSE 0 END) AS DOUBLE), 0)"
    wkts = f"NULLIF(CAST(SUM(CASE WHEN {w_wkt} THEN 1 ELSE 0 END) AS DOUBLE), 0)"
    dots = f"CAST(SUM(CASE WHEN {w_dot} THEN 1 ELSE 0 END) AS DOUBLE)"

    exp_runs = f"SUM(CASE WHEN {w_leg} THEN tcb.mu_bowl_rpb * COALESCE(mpf.pitch_rpb_factor, 1.0) ELSE 0.0 END)"
    exp_wkts = f"NULLIF(SUM(CASE WHEN {w_leg} THEN tcb.mu_bowl_wkt_prob * COALESCE(mpf.pitch_wkt_factor, 1.0) ELSE 0.0 END), 0)"
    exp_dots = f"NULLIF(SUM(CASE WHEN {w_leg} THEN tcb.mu_bowl_dot_prob * COALESCE(mpf.pitch_dot_factor, 1.0) ELSE 0.0 END), 0)"

    mod_runs = f"SUM(CASE WHEN {w_leg} THEN tcb.mod_bowl_rpb ELSE 0.0 END)"
    mod_wkts = f"NULLIF(SUM(CASE WHEN {w_leg} THEN tcb.mod_bowl_wkt_prob ELSE 0.0 END), 0)"
    mod_dots = f"SUM(CASE WHEN {w_leg} THEN tcb.mod_bowl_dot_prob ELSE 0.0 END)"

    act_avg = f"({runs_conc} / {wkts})"
    exp_avg = f"({exp_runs} / {exp_wkts})"
    mod_avg = f"({mod_runs} / {mod_wkts})"

    if metric == "true_bowl_avg_index":
        return f"ROUND(100.0 * ({exp_avg} / NULLIF({act_avg}, 0)), 1)"
    if metric == "true_adj_bowl_avg":
        return f"ROUND({mod_avg} * ({act_avg} / NULLIF({exp_avg}, 0)), 2)"
    if metric == "true_econ_index":
        return f"ROUND(100.0 * ({exp_runs} / NULLIF({runs_conc}, 0)), 1)"
    if metric == "true_adj_econ":
        return f"ROUND(({runs_conc} / NULLIF({exp_runs}, 0)) * (({mod_runs} * 6.0) / {legal}), 2)"
    if metric == "true_bowl_sr_index":
        return f"ROUND(100.0 * (CAST(SUM(CASE WHEN {w_wkt} THEN 1 ELSE 0 END) AS DOUBLE) / {exp_wkts}), 1)"
    if metric == "true_adj_bowl_sr":
        return f"ROUND(({exp_wkts} / {wkts}) * ({legal} / {mod_wkts}), 1)"
    if metric == "true_bowl_dot_pct_index":
        return f"ROUND(100.0 * ({dots} / {exp_dots}), 1)"
    if metric == "true_adj_bowl_dot_pct":
        return f"ROUND(({dots} / {exp_dots}) * (({mod_dots} * 100.0) / {legal}), 2)"
    raise ValueError(f"Unsupported True bowling metric: {metric!r}")


POSITIONAL_BATTING_METRICS: frozenset[str] = frozenset({
    "pos_avg_index",
    "pos_adj_avg",
    "pos_sr_index",
    "pos_adj_sr",
    "pos_rpi_index",
    "pos_adj_rpi",
    "cricwar",
    "bat_cricwar",
})
BATTING_CTX_JOIN_METRICS: frozenset[str] = POSITIONAL_BATTING_METRICS | {"match_factor"}

POSITIONAL_BOWLING_METRICS: frozenset[str] = frozenset({
    "pos_bowl_avg_index",
    "pos_adj_bowl_avg",
    "pos_econ_index",
    "pos_adj_econ",
    "pos_bowl_sr_index",
    "pos_adj_bowl_sr",
    "cricwar",
    "bowl_cricwar",
})
BOWLING_CTX_JOIN_METRICS: frozenset[str] = POSITIONAL_BOWLING_METRICS | {
    "match_factor",
    "bowl_match_factor",
}

TRUE_BATTING_METRICS: frozenset[str] = frozenset({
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
})

TRUE_BOWLING_METRICS: frozenset[str] = frozenset({
    "true_bowl_avg_index",
    "true_adj_bowl_avg",
    "true_econ_index",
    "true_adj_econ",
    "true_bowl_sr_index",
    "true_adj_bowl_sr",
    "true_bowl_dot_pct_index",
    "true_adj_bowl_dot_pct",
})

ALL_ROUND_COMPOSITE_METRICS: frozenset[str] = frozenset({
    "true_avg_diff",
    "pos_index_diff",
    "combined_cricwar",
})

BASE_METRICS: dict[str, dict[str, MetricSpec]] = {
    "batting": {
        "matches": MetricSpec(
            "matches", "Matches", "batting", "0", None,
            "CAST(COUNT(DISTINCT b.match_id) AS INTEGER)",
            "CAST(COUNT(DISTINCT d.match_id) AS INTEGER)",
        ),
        "innings": MetricSpec(
            "innings", "Innings", "batting", "0", None,
            "CAST(COUNT(*) FILTER (WHERE NOT b.did_not_bat) AS INTEGER)",
            "CAST(COUNT(DISTINCT d.match_id || ':' || CAST(d.innings_number AS VARCHAR)) AS INTEGER)",
        ),
        "not_outs": MetricSpec(
            "not_outs", "Not Outs", "batting", "0", None,
            "CAST(COUNT(*) FILTER (WHERE NOT b.did_not_bat AND NOT b.is_dismissed) AS INTEGER)",
            (
                "CAST(COUNT(DISTINCT d.match_id || ':' || CAST(d.innings_number AS VARCHAR)) "
                f"- SUM(CASE WHEN {_DEL_BAT_DISMISSAL} THEN 1 ELSE 0 END) AS INTEGER)"
            ),
        ),
        "dismissals": MetricSpec(
            "dismissals", "Dismissals", "batting", "0", False,
            "CAST(SUM(CASE WHEN NOT b.did_not_bat AND b.is_dismissed THEN 1 ELSE 0 END) AS INTEGER)",
            f"CAST(SUM(CASE WHEN {_DEL_BAT_DISMISSAL} THEN 1 ELSE 0 END) AS INTEGER)",
        ),
        "runs": MetricSpec(
            "runs", "Runs", "batting", "0", True,
            "CAST(COALESCE(SUM(b.runs) FILTER (WHERE NOT b.did_not_bat), 0) AS INTEGER)",
            "CAST(COALESCE(SUM(d.runs_batter), 0) AS INTEGER)",
        ),
        "balls_faced": MetricSpec(
            "balls_faced", "Balls Faced", "batting", "0", None,
            "CAST(COALESCE(SUM(b.balls_faced) FILTER (WHERE NOT b.did_not_bat), 0) AS INTEGER)",
            "CAST(SUM(CASE WHEN d.is_batter_ball_faced THEN 1 ELSE 0 END) AS INTEGER)",
        ),
        "batting_average": MetricSpec(
            "batting_average", "Average", "batting", "0.00", True,
            (
                "ROUND(CAST(SUM(b.runs) FILTER (WHERE NOT b.did_not_bat) AS DOUBLE) / "
                "NULLIF(SUM(CASE WHEN NOT b.did_not_bat AND b.is_dismissed THEN 1 ELSE 0 END), 0), 2)"
            ),
            (
                "ROUND(CAST(SUM(d.runs_batter) AS DOUBLE) / "
                f"NULLIF(SUM(CASE WHEN {_DEL_BAT_DISMISSAL} THEN 1 ELSE 0 END), 0), 2)"
            ),
        ),
        "match_factor": MetricSpec(
            "match_factor", "Match Factor", "batting", "0.00", True,
            build_pos_batting_sql("match_factor"),
            build_pos_batting_ir_sql("match_factor"),
            requires_innings_rollup=True,
            category="traditional",
        ),
        "strike_rate": MetricSpec(
            "strike_rate", "Strike Rate", "batting", "0.00", True,
            (
                "ROUND((CAST(SUM(b.runs) FILTER (WHERE NOT b.did_not_bat) AS DOUBLE) * 100.0) / "
                "NULLIF(SUM(b.balls_faced) FILTER (WHERE NOT b.did_not_bat), 0), 2)"
            ),
            (
                "ROUND((CAST(SUM(d.runs_batter) AS DOUBLE) * 100.0) / "
                "NULLIF(SUM(CASE WHEN d.is_batter_ball_faced THEN 1 ELSE 0 END), 0), 2)"
            ),
        ),
        "high_score": MetricSpec(
            "high_score", "High Score", "batting", "0", True,
            "CAST(MAX(b.runs) FILTER (WHERE NOT b.did_not_bat) AS INTEGER)",
            "CAST(MAX(ir.inn_runs) AS INTEGER)",
            requires_innings_rollup=True,
        ),
        "fifties": MetricSpec(
            "fifties", "50s", "batting", "0", True,
            "CAST(COUNT(*) FILTER (WHERE NOT b.did_not_bat AND b.runs >= 50 AND b.runs < 100) AS INTEGER)",
            "CAST(COUNT(*) FILTER (WHERE ir.inn_runs >= 50 AND ir.inn_runs < 100) AS INTEGER)",
            requires_innings_rollup=True,
        ),
        "hundreds": MetricSpec(
            "hundreds", "100s", "batting", "0", True,
            "CAST(COUNT(*) FILTER (WHERE NOT b.did_not_bat AND b.runs >= 100) AS INTEGER)",
            "CAST(COUNT(*) FILTER (WHERE ir.inn_runs >= 100) AS INTEGER)",
            requires_innings_rollup=True,
        ),
        "fours": MetricSpec(
            "fours", "4s", "batting", "0", True,
            "CAST(COALESCE(SUM(b.fours) FILTER (WHERE NOT b.did_not_bat), 0) AS INTEGER)",
            "CAST(SUM(CASE WHEN d.is_boundary_four THEN 1 ELSE 0 END) AS INTEGER)",
        ),
        "sixes": MetricSpec(
            "sixes", "6s", "batting", "0", True,
            "CAST(COALESCE(SUM(b.sixes) FILTER (WHERE NOT b.did_not_bat), 0) AS INTEGER)",
            "CAST(SUM(CASE WHEN d.is_boundary_six THEN 1 ELSE 0 END) AS INTEGER)",
        ),
        "boundary_pct": MetricSpec(
            "boundary_pct", "Boundary %", "batting", "0.00%", True,
            None,
            (
                "ROUND((CAST(SUM(CASE WHEN d.is_boundary_four OR d.is_boundary_six THEN 1 ELSE 0 END) AS DOUBLE) * 100.0) / "
                "NULLIF(SUM(CASE WHEN d.is_batter_ball_faced THEN 1 ELSE 0 END), 0), 2)"
            ),
            granularity="ball_by_ball",
        ),
        "dot_pct": MetricSpec(
            "dot_pct", "Dot Ball %", "batting", "0.00%", False,
            None,
            (
                "ROUND((CAST(SUM(CASE WHEN d.is_dot_ball_batter THEN 1 ELSE 0 END) AS DOUBLE) * 100.0) / "
                "NULLIF(SUM(CASE WHEN d.is_batter_ball_faced THEN 1 ELSE 0 END), 0), 2)"
            ),
            granularity="ball_by_ball",
        ),
        "balls_per_dismissal": MetricSpec(
            "balls_per_dismissal", "Balls / Dismissal", "batting", "0.0", True,
            (
                "ROUND(CAST(SUM(b.balls_faced) FILTER (WHERE NOT b.did_not_bat) AS DOUBLE) / "
                "NULLIF(SUM(CASE WHEN NOT b.did_not_bat AND b.is_dismissed THEN 1 ELSE 0 END), 0), 1)"
            ),
            (
                "ROUND(CAST(SUM(CASE WHEN d.is_batter_ball_faced THEN 1 ELSE 0 END) AS DOUBLE) / "
                f"NULLIF(SUM(CASE WHEN {_DEL_BAT_DISMISSAL} THEN 1 ELSE 0 END), 0), 1)"
            ),
        ),
        "balls_per_boundary": MetricSpec(
            "balls_per_boundary", "Balls / Boundary", "batting", "0.0", False,
            None,
            (
                "ROUND(CAST(SUM(CASE WHEN d.is_batter_ball_faced THEN 1 ELSE 0 END) AS DOUBLE) / "
                "NULLIF(SUM(CASE WHEN d.is_boundary_four OR d.is_boundary_six THEN 1 ELSE 0 END), 0), 1)"
            ),
            granularity="ball_by_ball",
        ),
        "pos_avg_index": MetricSpec(
            "pos_avg_index", "Positional Average Index", "batting", "0.0", True,
            build_pos_batting_sql("pos_avg_index"),
            build_pos_batting_ir_sql("pos_avg_index"),
            requires_innings_rollup=True,
            category="positional",
        ),
        "pos_adj_avg": MetricSpec(
            "pos_adj_avg", "Positional Adjusted Average", "batting", "0.00", True,
            build_pos_batting_sql("pos_adj_avg"),
            build_pos_batting_ir_sql("pos_adj_avg"),
            requires_innings_rollup=True,
            category="positional",
        ),
        "pos_sr_index": MetricSpec(
            "pos_sr_index", "Positional Strike Rate Index", "batting", "0.0", True,
            build_pos_batting_sql("pos_sr_index"),
            build_pos_batting_ir_sql("pos_sr_index"),
            requires_innings_rollup=True,
            category="positional",
        ),
        "pos_adj_sr": MetricSpec(
            "pos_adj_sr", "Positional Adjusted Strike Rate", "batting", "0.00", True,
            build_pos_batting_sql("pos_adj_sr"),
            build_pos_batting_ir_sql("pos_adj_sr"),
            requires_innings_rollup=True,
            category="positional",
        ),
        "pos_rpi_index": MetricSpec(
            "pos_rpi_index", "Positional RPI Index", "batting", "0.0", True,
            build_pos_batting_sql("pos_rpi_index"),
            build_pos_batting_ir_sql("pos_rpi_index"),
            requires_innings_rollup=True,
            category="positional",
        ),
        "pos_adj_rpi": MetricSpec(
            "pos_adj_rpi", "Positional Adjusted RPI", "batting", "0.00", True,
            build_pos_batting_sql("pos_adj_rpi"),
            build_pos_batting_ir_sql("pos_adj_rpi"),
            requires_innings_rollup=True,
            category="positional",
        ),
        "true_avg_index": MetricSpec(
            "true_avg_index", "True Average Index", "batting", "0.0", True,
            None,
            build_true_batting_sql("true_avg_index"),
            granularity="ball_by_ball",
            category="true",
        ),
        "true_adj_avg": MetricSpec(
            "true_adj_avg", "True Adjusted Average", "batting", "0.00", True,
            None,
            build_true_batting_sql("true_adj_avg"),
            granularity="ball_by_ball",
            category="true",
        ),
        "true_sr_index": MetricSpec(
            "true_sr_index", "True Strike Rate Index", "batting", "0.0", True,
            None,
            build_true_batting_sql("true_sr_index"),
            granularity="ball_by_ball",
            category="true",
        ),
        "true_adj_sr": MetricSpec(
            "true_adj_sr", "True Adjusted Strike Rate", "batting", "0.00", True,
            None,
            build_true_batting_sql("true_adj_sr"),
            granularity="ball_by_ball",
            category="true",
        ),
        "true_rpi_index": MetricSpec(
            "true_rpi_index", "True RPI Index", "batting", "0.0", True,
            None,
            build_true_batting_sql("true_rpi_index"),
            granularity="ball_by_ball",
            category="true",
        ),
        "true_adj_rpi": MetricSpec(
            "true_adj_rpi", "True Adjusted RPI", "batting", "0.00", True,
            None,
            build_true_batting_sql("true_adj_rpi"),
            granularity="ball_by_ball",
            category="true",
        ),
        "true_boundary_pct_index": MetricSpec(
            "true_boundary_pct_index", "True Boundary % Index", "batting", "0.0", True,
            None,
            build_true_batting_sql("true_boundary_pct_index"),
            granularity="ball_by_ball",
            category="true",
        ),
        "true_adj_boundary_pct": MetricSpec(
            "true_adj_boundary_pct", "True Adjusted Boundary %", "batting", "0.00%", True,
            None,
            build_true_batting_sql("true_adj_boundary_pct"),
            granularity="ball_by_ball",
            category="true",
        ),
        "true_dot_pct_index": MetricSpec(
            "true_dot_pct_index", "True Dot % Index", "batting", "0.0", True,
            None,
            build_true_batting_sql("true_dot_pct_index"),
            granularity="ball_by_ball",
            category="true",
        ),
        "true_adj_dot_pct": MetricSpec(
            "true_adj_dot_pct", "True Adjusted Dot %", "batting", "0.00%", False,
            None,
            build_true_batting_sql("true_adj_dot_pct"),
            granularity="ball_by_ball",
            category="true",
        ),
        "cricwar": MetricSpec(
            "cricwar", "CricWAR (Bat)", "batting", "0.00", True,
            build_pos_batting_sql("cricwar"),
            build_pos_batting_ir_sql("cricwar"),
            requires_innings_rollup=True,
            category="composite",
        ),
    },
    "bowling": {
        "matches": MetricSpec(
            "matches", "Matches", "bowling", "0", None,
            "CAST(COUNT(DISTINCT b.match_id) AS INTEGER)",
            "CAST(COUNT(DISTINCT d.match_id) AS INTEGER)",
        ),
        "innings": MetricSpec(
            "innings", "Innings", "bowling", "0", None,
            "CAST(COUNT(*) FILTER (WHERE NOT b.did_not_bowl) AS INTEGER)",
            "CAST(COUNT(DISTINCT d.match_id || ':' || CAST(d.innings_number AS VARCHAR)) AS INTEGER)",
        ),
        "balls_bowled": MetricSpec(
            "balls_bowled", "Balls Bowled", "bowling", "0", None,
            "CAST(COALESCE(SUM(b.balls_bowled) FILTER (WHERE NOT b.did_not_bowl), 0) AS INTEGER)",
            "CAST(SUM(CASE WHEN d.is_legal_ball THEN 1 ELSE 0 END) AS INTEGER)",
        ),
        "overs": MetricSpec(
            "overs", "Overs (6-ball eq)", "bowling", "0.0", None,
            "ROUND(CAST(COALESCE(SUM(b.balls_bowled) FILTER (WHERE NOT b.did_not_bowl), 0) AS DOUBLE) / 6.0, 1)",
            "ROUND(CAST(SUM(CASE WHEN d.is_legal_ball THEN 1 ELSE 0 END) AS DOUBLE) / 6.0, 1)",
        ),
        "maidens": MetricSpec(
            "maidens", "Maidens", "bowling", "0", True,
            "CAST(COALESCE(SUM(b.maidens) FILTER (WHERE NOT b.did_not_bowl), 0) AS INTEGER)",
            "CAST(0 AS INTEGER)",  # Scorecard-exact; over-level maiden aggregation handled via scorecard
        ),
        "runs_conceded": MetricSpec(
            "runs_conceded", "Runs Conceded", "bowling", "0", False,
            "CAST(COALESCE(SUM(b.runs_conceded) FILTER (WHERE NOT b.did_not_bowl), 0) AS INTEGER)",
            "CAST(COALESCE(SUM(d.runs_batter + d.wides + d.noballs), 0) AS INTEGER)",
        ),
        "wickets": MetricSpec(
            "wickets", "Wickets", "bowling", "0", True,
            "CAST(COALESCE(SUM(b.wickets) FILTER (WHERE NOT b.did_not_bowl), 0) AS INTEGER)",
            "CAST(SUM(CASE WHEN d.is_bowler_wicket THEN 1 ELSE 0 END) AS INTEGER)",
        ),
        "bowling_average": MetricSpec(
            "bowling_average", "Bowling Avg", "bowling", "0.00", False,
            (
                "ROUND(CAST(SUM(b.runs_conceded) FILTER (WHERE NOT b.did_not_bowl) AS DOUBLE) / "
                "NULLIF(SUM(b.wickets) FILTER (WHERE NOT b.did_not_bowl), 0), 2)"
            ),
            (
                "ROUND(CAST(SUM(d.runs_batter + d.wides + d.noballs) AS DOUBLE) / "
                "NULLIF(SUM(CASE WHEN d.is_bowler_wicket THEN 1 ELSE 0 END), 0), 2)"
            ),
        ),
        "economy_rate": MetricSpec(
            "economy_rate", "Economy", "bowling", "0.00", False,
            (
                "ROUND((CAST(SUM(b.runs_conceded) FILTER (WHERE NOT b.did_not_bowl) AS DOUBLE) * 6.0) / "
                "NULLIF(SUM(b.balls_bowled) FILTER (WHERE NOT b.did_not_bowl), 0), 2)"
            ),
            (
                "ROUND((CAST(SUM(d.runs_batter + d.wides + d.noballs) AS DOUBLE) * 6.0) / "
                "NULLIF(SUM(CASE WHEN d.is_legal_ball THEN 1 ELSE 0 END), 0), 2)"
            ),
        ),
        "bowling_strike_rate": MetricSpec(
            "bowling_strike_rate", "Bowling SR", "bowling", "0.0", False,
            (
                "ROUND(CAST(SUM(b.balls_bowled) FILTER (WHERE NOT b.did_not_bowl) AS DOUBLE) / "
                "NULLIF(SUM(b.wickets) FILTER (WHERE NOT b.did_not_bowl), 0), 1)"
            ),
            (
                "ROUND(CAST(SUM(CASE WHEN d.is_legal_ball THEN 1 ELSE 0 END) AS DOUBLE) / "
                "NULLIF(SUM(CASE WHEN d.is_bowler_wicket THEN 1 ELSE 0 END), 0), 1)"
            ),
        ),
        "match_factor": MetricSpec(
            "match_factor", "Match Factor", "bowling", "0.00", True,
            build_pos_bowling_sql("match_factor"),
            build_pos_bowling_ir_sql("match_factor"),
            requires_innings_rollup=True,
            category="traditional",
        ),
        "five_wickets": MetricSpec(
            "five_wickets", "5w", "bowling", "0", True,
            "CAST(COUNT(*) FILTER (WHERE NOT b.did_not_bowl AND b.wickets >= 5) AS INTEGER)",
            "CAST(COUNT(*) FILTER (WHERE ir.inn_wickets >= 5) AS INTEGER)",
            requires_innings_rollup=True,
        ),
        "dot_pct": MetricSpec(
            "dot_pct", "Dot Ball %", "bowling", "0.00%", True,
            None,
            (
                "ROUND((CAST(SUM(CASE WHEN d.is_dot_ball_bowler THEN 1 ELSE 0 END) AS DOUBLE) * 100.0) / "
                "NULLIF(SUM(CASE WHEN d.is_legal_ball THEN 1 ELSE 0 END), 0), 2)"
            ),
            granularity="ball_by_ball",
        ),
        "boundary_conceded_pct": MetricSpec(
            "boundary_conceded_pct", "Boundary % Conceded", "bowling", "0.00%", False,
            None,
            (
                "ROUND((CAST(SUM(CASE WHEN d.is_boundary_four OR d.is_boundary_six THEN 1 ELSE 0 END) AS DOUBLE) * 100.0) / "
                "NULLIF(SUM(CASE WHEN d.is_legal_ball THEN 1 ELSE 0 END), 0), 2)"
            ),
            granularity="ball_by_ball",
        ),
        "pos_bowl_avg_index": MetricSpec(
            "pos_bowl_avg_index", "Positional Bowling Average Index", "bowling", "0.0", True,
            build_pos_bowling_sql("pos_bowl_avg_index"),
            build_pos_bowling_ir_sql("pos_bowl_avg_index"),
            requires_innings_rollup=True,
            category="positional",
        ),
        "pos_adj_bowl_avg": MetricSpec(
            "pos_adj_bowl_avg", "Positional Adjusted Bowling Average", "bowling", "0.00", False,
            build_pos_bowling_sql("pos_adj_bowl_avg"),
            build_pos_bowling_ir_sql("pos_adj_bowl_avg"),
            requires_innings_rollup=True,
            category="positional",
        ),
        "pos_econ_index": MetricSpec(
            "pos_econ_index", "Positional Economy Index", "bowling", "0.0", True,
            build_pos_bowling_sql("pos_econ_index"),
            build_pos_bowling_ir_sql("pos_econ_index"),
            requires_innings_rollup=True,
            category="positional",
        ),
        "pos_adj_econ": MetricSpec(
            "pos_adj_econ", "Positional Adjusted Economy", "bowling", "0.00", False,
            build_pos_bowling_sql("pos_adj_econ"),
            build_pos_bowling_ir_sql("pos_adj_econ"),
            requires_innings_rollup=True,
            category="positional",
        ),
        "pos_bowl_sr_index": MetricSpec(
            "pos_bowl_sr_index", "Positional Bowling SR Index", "bowling", "0.0", True,
            build_pos_bowling_sql("pos_bowl_sr_index"),
            build_pos_bowling_ir_sql("pos_bowl_sr_index"),
            requires_innings_rollup=True,
            category="positional",
        ),
        "pos_adj_bowl_sr": MetricSpec(
            "pos_adj_bowl_sr", "Positional Adjusted Bowling SR", "bowling", "0.0", False,
            build_pos_bowling_sql("pos_adj_bowl_sr"),
            build_pos_bowling_ir_sql("pos_adj_bowl_sr"),
            requires_innings_rollup=True,
            category="positional",
        ),
        "true_bowl_avg_index": MetricSpec(
            "true_bowl_avg_index", "True Bowling Average Index", "bowling", "0.0", True,
            None,
            build_true_bowling_sql("true_bowl_avg_index"),
            granularity="ball_by_ball",
            category="true",
        ),
        "true_adj_bowl_avg": MetricSpec(
            "true_adj_bowl_avg", "True Adjusted Bowling Average", "bowling", "0.00", False,
            None,
            build_true_bowling_sql("true_adj_bowl_avg"),
            granularity="ball_by_ball",
            category="true",
        ),
        "true_econ_index": MetricSpec(
            "true_econ_index", "True Economy Index", "bowling", "0.0", True,
            None,
            build_true_bowling_sql("true_econ_index"),
            granularity="ball_by_ball",
            category="true",
        ),
        "true_adj_econ": MetricSpec(
            "true_adj_econ", "True Adjusted Economy", "bowling", "0.00", False,
            None,
            build_true_bowling_sql("true_adj_econ"),
            granularity="ball_by_ball",
            category="true",
        ),
        "true_bowl_sr_index": MetricSpec(
            "true_bowl_sr_index", "True Bowling SR Index", "bowling", "0.0", True,
            None,
            build_true_bowling_sql("true_bowl_sr_index"),
            granularity="ball_by_ball",
            category="true",
        ),
        "true_adj_bowl_sr": MetricSpec(
            "true_adj_bowl_sr", "True Adjusted Bowling SR", "bowling", "0.0", False,
            None,
            build_true_bowling_sql("true_adj_bowl_sr"),
            granularity="ball_by_ball",
            category="true",
        ),
        "true_bowl_dot_pct_index": MetricSpec(
            "true_bowl_dot_pct_index", "True Bowling Dot % Index", "bowling", "0.0", True,
            None,
            build_true_bowling_sql("true_bowl_dot_pct_index"),
            granularity="ball_by_ball",
            category="true",
        ),
        "true_adj_bowl_dot_pct": MetricSpec(
            "true_adj_bowl_dot_pct", "True Adjusted Bowling Dot %", "bowling", "0.00%", True,
            None,
            build_true_bowling_sql("true_adj_bowl_dot_pct"),
            granularity="ball_by_ball",
            category="true",
        ),
        "cricwar": MetricSpec(
            "cricwar", "CricWAR (Bowl)", "bowling", "0.00", True,
            build_pos_bowling_sql("cricwar"),
            build_pos_bowling_ir_sql("cricwar"),
            requires_innings_rollup=True,
            category="composite",
        ),
    },
    "all_round": {
        "bat_matches": MetricSpec("bat_matches", "Bat Matches", "all_round", "0", None, "bat_matches", "bat_matches", category="traditional"),
        "bat_innings": MetricSpec("bat_innings", "Bat Innings", "all_round", "0", None, "bat_innings", "bat_innings", category="traditional"),
        "runs": MetricSpec("runs", "Runs", "all_round", "0", True, "runs", "runs", category="traditional"),
        "balls_faced": MetricSpec("balls_faced", "Balls Faced", "all_round", "0", None, "balls_faced", "balls_faced", category="traditional"),
        "batting_average": MetricSpec("batting_average", "Bat Average", "all_round", "0.00", True, "batting_average", "batting_average", category="traditional"),
        "match_factor": MetricSpec("match_factor", "Bat Match Factor", "all_round", "0.00", True, "match_factor", "match_factor", category="traditional"),
        "strike_rate": MetricSpec("strike_rate", "Bat SR", "all_round", "0.00", True, "strike_rate", "strike_rate", category="traditional"),
        "pos_avg_index": MetricSpec("pos_avg_index", "Positional Average Index", "all_round", "0.0", True, "pos_avg_index", "pos_avg_index", category="positional"),
        "pos_adj_avg": MetricSpec("pos_adj_avg", "Positional Adjusted Average", "all_round", "0.00", True, "pos_adj_avg", "pos_adj_avg", category="positional"),
        "pos_sr_index": MetricSpec("pos_sr_index", "Positional Strike Rate Index", "all_round", "0.0", True, "pos_sr_index", "pos_sr_index", category="positional"),
        "pos_adj_sr": MetricSpec("pos_adj_sr", "Positional Adjusted Strike Rate", "all_round", "0.00", True, "pos_adj_sr", "pos_adj_sr", category="positional"),
        "true_avg_index": MetricSpec("true_avg_index", "True Average Index", "all_round", "0.0", True, None, "true_avg_index", granularity="ball_by_ball", category="true"),
        "true_adj_avg": MetricSpec("true_adj_avg", "True Adjusted Average", "all_round", "0.00", True, None, "true_adj_avg", granularity="ball_by_ball", category="true"),
        "true_sr_index": MetricSpec("true_sr_index", "True Strike Rate Index", "all_round", "0.0", True, None, "true_sr_index", granularity="ball_by_ball", category="true"),
        "true_adj_sr": MetricSpec("true_adj_sr", "True Adjusted Strike Rate", "all_round", "0.00", True, None, "true_adj_sr", granularity="ball_by_ball", category="true"),
        "bat_cricwar": MetricSpec("bat_cricwar", "CricWAR (Bat)", "all_round", "0.00", True, "bat_cricwar", "bat_cricwar", category="composite"),
        "bowl_matches": MetricSpec("bowl_matches", "Bowl Matches", "all_round", "0", None, "bowl_matches", "bowl_matches", category="traditional"),
        "bowl_innings": MetricSpec("bowl_innings", "Bowl Innings", "all_round", "0", None, "bowl_innings", "bowl_innings", category="traditional"),
        "overs": MetricSpec("overs", "Overs", "all_round", "0.0", None, "overs", "overs", category="traditional"),
        "balls_bowled": MetricSpec("balls_bowled", "Balls Bowled", "all_round", "0", None, "balls_bowled", "balls_bowled", category="traditional"),
        "runs_conceded": MetricSpec("runs_conceded", "Runs Conceded", "all_round", "0", False, "runs_conceded", "runs_conceded", category="traditional"),
        "wickets": MetricSpec("wickets", "Wickets", "all_round", "0", True, "wickets", "wickets", category="traditional"),
        "bowling_average": MetricSpec("bowling_average", "Bowl Average", "all_round", "0.00", False, "bowling_average", "bowling_average", category="traditional"),
        "economy_rate": MetricSpec("economy_rate", "Economy", "all_round", "0.00", False, "economy_rate", "economy_rate", category="traditional"),
        "bowling_strike_rate": MetricSpec("bowling_strike_rate", "Bowl SR", "all_round", "0.0", False, "bowling_strike_rate", "bowling_strike_rate", category="traditional"),
        "bowl_match_factor": MetricSpec("bowl_match_factor", "Bowl Match Factor", "all_round", "0.00", True, "bowl_match_factor", "bowl_match_factor", category="traditional"),
        "pos_bowl_avg_index": MetricSpec("pos_bowl_avg_index", "Positional Bowling Average Index", "all_round", "0.0", True, "pos_bowl_avg_index", "pos_bowl_avg_index", category="positional"),
        "pos_adj_bowl_avg": MetricSpec("pos_adj_bowl_avg", "Positional Adjusted Bowling Average", "all_round", "0.00", False, "pos_adj_bowl_avg", "pos_adj_bowl_avg", category="positional"),
        "pos_econ_index": MetricSpec("pos_econ_index", "Positional Economy Index", "all_round", "0.0", True, "pos_econ_index", "pos_econ_index", category="positional"),
        "pos_adj_econ": MetricSpec("pos_adj_econ", "Positional Adjusted Economy", "all_round", "0.00", False, "pos_adj_econ", "pos_adj_econ", category="positional"),
        "true_bowl_avg_index": MetricSpec("true_bowl_avg_index", "True Bowling Average Index", "all_round", "0.0", True, None, "true_bowl_avg_index", granularity="ball_by_ball", category="true"),
        "true_adj_bowl_avg": MetricSpec("true_adj_bowl_avg", "True Adjusted Bowling Average", "all_round", "0.00", False, None, "true_adj_bowl_avg", granularity="ball_by_ball", category="true"),
        "true_econ_index": MetricSpec("true_econ_index", "True Economy Index", "all_round", "0.0", True, None, "true_econ_index", granularity="ball_by_ball", category="true"),
        "true_adj_econ": MetricSpec("true_adj_econ", "True Adjusted Economy", "all_round", "0.00", False, None, "true_adj_econ", granularity="ball_by_ball", category="true"),
        "bowl_cricwar": MetricSpec("bowl_cricwar", "CricWAR (Bowl)", "all_round", "0.00", True, "bowl_cricwar", "bowl_cricwar", category="composite"),
        "true_avg_diff": MetricSpec("true_avg_diff", "True Avg Differential", "all_round", "0.00", True, None, "true_avg_diff", granularity="ball_by_ball", category="composite"),
        "pos_index_diff": MetricSpec("pos_index_diff", "Positional Index Differential", "all_round", "0.0", True, "pos_index_diff", "pos_index_diff", category="composite"),
        "combined_cricwar": MetricSpec("combined_cricwar", "Combined CricWAR", "all_round", "0.00", True, "combined_cricwar", "combined_cricwar", category="composite"),
    },
    "fielding": {
        "matches": MetricSpec(
            "matches", "Matches", "fielding", "0", None,
            "CAST(COUNT(DISTINCT b.match_id) AS INTEGER)", None,
        ),
        "catches": MetricSpec(
            "catches", "Catches (Outfield)", "fielding", "0", True,
            "CAST(COALESCE(SUM(b.catches), 0) AS INTEGER)", None,
        ),
        "catches_wk": MetricSpec(
            "catches_wk", "Catches (WK)", "fielding", "0", True,
            "CAST(COALESCE(SUM(b.catches_wk), 0) AS INTEGER)", None,
        ),
        "stumpings": MetricSpec(
            "stumpings", "Stumpings", "fielding", "0", True,
            "CAST(COALESCE(SUM(b.stumpings), 0) AS INTEGER)", None,
        ),
        "run_outs_direct": MetricSpec(
            "run_outs_direct", "Run Outs (Direct)", "fielding", "0", True,
            "CAST(COALESCE(SUM(b.run_outs_direct), 0) AS INTEGER)", None,
        ),
        "run_outs_assist": MetricSpec(
            "run_outs_assist", "Run Outs (Assist)", "fielding", "0", True,
            "CAST(COALESCE(SUM(b.run_outs_assist), 0) AS INTEGER)", None,
        ),
        "total_dismissals": MetricSpec(
            "total_dismissals", "Total Dismissals", "fielding", "0", True,
            "CAST(COALESCE(SUM(b.catches + b.catches_wk + b.stumpings + b.run_outs_direct + b.run_outs_assist), 0) AS INTEGER)",
            None,
        ),
    },
    "team": {
        "matches": MetricSpec(
            "matches", "Matches", "team", "0", None,
            "CAST(COUNT(DISTINCT inn.match_id) AS INTEGER)",
            "CAST(COUNT(DISTINCT d.match_id) AS INTEGER)",
        ),
        "innings": MetricSpec(
            "innings", "Innings", "team", "0", None,
            "CAST(COUNT(*) AS INTEGER)",
            "CAST(COUNT(DISTINCT d.match_id || ':' || CAST(d.innings_number AS VARCHAR)) AS INTEGER)",
        ),
        "wins": MetricSpec(
            "wins", "Wins", "team", "0", True,
            "CAST(COUNT(DISTINCT inn.match_id) FILTER (WHERE m.result_type = 'win' AND m.winner_id = inn.batting_team_id) AS INTEGER)",
            "CAST(COUNT(DISTINCT d.match_id) FILTER (WHERE m.result_type = 'win' AND m.winner_id = d.batting_team_id) AS INTEGER)",
        ),
        "total_runs": MetricSpec(
            "total_runs", "Total Runs", "team", "0", True,
            "CAST(COALESCE(SUM(inn.total_runs), 0) AS INTEGER)",
            "CAST(COALESCE(SUM(d.runs_total), 0) AS INTEGER)",
        ),
        "total_wickets": MetricSpec(
            "total_wickets", "Wickets Lost", "team", "0", False,
            "CAST(COALESCE(SUM(inn.total_wickets), 0) AS INTEGER)",
            "CAST(SUM(CASE WHEN d.is_wicket THEN 1 ELSE 0 END) AS INTEGER)",
        ),
        "runs_per_wicket": MetricSpec(
            "runs_per_wicket", "Runs / Wicket", "team", "0.00", True,
            "ROUND(CAST(SUM(inn.total_runs) AS DOUBLE) / NULLIF(SUM(inn.total_wickets), 0), 2)",
            "ROUND(CAST(SUM(d.runs_total) AS DOUBLE) / NULLIF(SUM(CASE WHEN d.is_wicket THEN 1 ELSE 0 END), 0), 2)",
        ),
        "run_rate": MetricSpec(
            "run_rate", "Run Rate", "team", "0.00", True,
            "ROUND((CAST(SUM(inn.total_runs) AS DOUBLE) * 6.0) / NULLIF(SUM(inn.legal_balls), 0), 2)",
            "ROUND((CAST(SUM(d.runs_total) AS DOUBLE) * 6.0) / NULLIF(SUM(CASE WHEN d.is_legal_ball THEN 1 ELSE 0 END), 0), 2)",
        ),
        "boundary_pct": MetricSpec(
            "boundary_pct", "Boundary %", "team", "0.00%", True,
            None,
            (
                "ROUND((CAST(SUM(CASE WHEN d.is_boundary_four OR d.is_boundary_six THEN 1 ELSE 0 END) AS DOUBLE) * 100.0) / "
                "NULLIF(SUM(CASE WHEN d.is_legal_ball THEN 1 ELSE 0 END), 0), 2)"
            ),
            granularity="ball_by_ball",
        ),
        "dot_pct": MetricSpec(
            "dot_pct", "Dot Ball %", "team", "0.00%", False,
            None,
            (
                "ROUND((CAST(SUM(CASE WHEN d.is_legal_ball AND d.runs_total = 0 THEN 1 ELSE 0 END) AS DOUBLE) * 100.0) / "
                "NULLIF(SUM(CASE WHEN d.is_legal_ball THEN 1 ELSE 0 END), 0), 2)"
            ),
            granularity="ball_by_ball",
        ),
    },
}

DEFAULT_METRICS_BY_DOMAIN: dict[str, list[str]] = {
    "batting": ["matches", "innings", "runs", "batting_average", "strike_rate", "pos_avg_index", "pos_adj_avg", "cricwar"],
    "bowling": ["matches", "innings", "overs", "wickets", "bowling_average", "economy_rate", "pos_bowl_avg_index", "pos_adj_bowl_avg", "cricwar"],
    "all_round": ["runs", "batting_average", "pos_avg_index", "wickets", "bowling_average", "pos_bowl_avg_index", "pos_index_diff", "combined_cricwar"],
    "fielding": ["matches", "catches", "catches_wk", "stumpings", "run_outs_direct", "total_dismissals"],
    "team": ["matches", "wins", "innings", "total_runs", "runs_per_wicket", "run_rate"],
}
