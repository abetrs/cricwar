"""Golden Statsguru correctness tests, Hypothesis SQL safety fuzzing, and speed benchmark."""

from __future__ import annotations

from datetime import date

import duckdb
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from backend.app.query_engine.ast_validator import QueryValidationError
from backend.app.query_engine.executor import execute_query, preview_query_sql
from backend.app.schemas.query import (
    FilterCondition,
    FilterGroup,
    HavingCondition,
    QueryRequest,
    SortSpec,
)
from etl.base import (
    DeliveryRecord,
    InningsBattingRecord,
    InningsBowlingRecord,
    InningsRecord,
    MatchBundle,
    MatchRecord,
    SourcePriority,
    SquadRecord,
)
from etl.enrichment import run_post_ingest_enrichment
from etl.validation.scorecard_rollup import rollup_scorecards_from_deliveries
from etl.writer.duckdb_writer import DuckDBWriter


def seed_golden_multi_era_dataset(conn: duckdb.DuckDBPyConnection) -> None:
    """Seed a deterministic 3-match multi-era dataset (1877 scorecard_only + 2023 Test + 2024 T20I)."""
    conn.executemany(
        """
        INSERT INTO players (
            player_id, name, unique_name, full_name,
            batting_hand, bowling_style, bowling_category, bowling_arm, country_primary
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            ("p_ban", "C Bannerman", "C Bannerman", "Charles Bannerman", "RHB", "UNK", "UNK", "UNK", "Australia"),
            ("p_shaw", "A Shaw", "A Shaw", "Alfred Shaw", "RHB", "RM", "pace", "right", "England"),
            ("p_kohli", "V Kohli", "V Kohli", "Virat Kohli", "RHB", "RM", "pace", "right", "India"),
            ("p_rohit", "RG Sharma", "RG Sharma", "Rohit Sharma", "RHB", "OB", "spin", "right", "India"),
            ("p_surya", "SA Yadav", "SA Yadav", "Suryakumar Yadav", "RHB", "UNK", "UNK", "UNK", "India"),
            ("p_leach", "MJ Leach", "MJ Leach", "Jack Leach", "LHB", "SLA", "spin", "left", "England"),
            ("p_and", "JM Anderson", "JM Anderson", "James Anderson", "LHB", "RFM", "pace", "right", "England"),
            ("p_rashid", "Rashid Khan", "Rashid Khan", "Rashid Khan", "RHB", "LB", "spin", "right", "Afghanistan"),
            ("p_farooqi", "Fazalhaq Farooqi", "Fazalhaq Farooqi", "Fazalhaq Farooqi", "RHB", "LFM", "pace", "left", "Afghanistan"),
        ],
    )
    conn.executemany(
        """
        INSERT INTO venues (venue_id, name, city, country, continent)
        VALUES (?, ?, ?, ?, ?)
        """,
        [
            ("vn_mcg", "Melbourne Cricket Ground", "Melbourne", "Australia", "Oceania"),
            ("vn_lords", "Lord's", "London", "England", "Europe"),
            ("vn_kensington", "Kensington Oval", "Bridgetown", "Barbados", "Americas"),
        ],
    )

    writer = DuckDBWriter(conn)

    # Match 1: 1877 Test #1 (scorecard_only)
    m1 = MatchBundle(
        match=MatchRecord(
            match_id="m_1877_test1",
            format="TEST",
            start_date=date(1877, 3, 15),
            season="1876/77",
            calendar_year=1877,
            venue_id="vn_mcg",
            host_country="Australia",
            host_continent="Oceania",
            team_1_id="aus",
            team_2_id="eng",
            home_team_id="aus",
            balls_per_over_default=4,
            winner_id="aus",
            result_type="win",
            win_by_runs=45,
            data_granularity="scorecard_only",
            primary_source="historical_scorecard",
            source_priority=int(SourcePriority.HISTORICAL_SCORECARD),
            source_match_id="1877_1",
        ),
        squads=[
            SquadRecord(
                match_id="m_1877_test1", team_id="aus", opposition_id="eng", player_id="p_ban",
                batting_order_xi=1, is_captain=False, home_away_neutral="home", team_result="won",
            ),
            SquadRecord(
                match_id="m_1877_test1", team_id="eng", opposition_id="aus", player_id="p_shaw",
                batting_order_xi=9, is_captain=False, home_away_neutral="away", team_result="lost",
            ),
        ],
        innings=[
            InningsRecord(
                match_id="m_1877_test1", innings_number=1, team_innings_index=1,
                batting_team_id="aus", bowling_team_id="eng",
                total_runs=245, total_wickets=10, legal_balls=679,
                data_granularity="scorecard_only",
            )
        ],
        batting=[
            InningsBattingRecord(
                match_id="m_1877_test1", innings_number=1, team_id="aus", opposition_id="eng",
                player_id="p_ban", batting_position=1, runs=165, balls_faced=None, fours=18,
                is_dismissed=False, dismissal_kind="retired hurt",
                data_granularity="scorecard_only", source_tag="historical_scorecard",
            )
        ],
        bowling=[
            InningsBowlingRecord(
                match_id="m_1877_test1", innings_number=1, team_id="eng", opposition_id="aus",
                player_id="p_shaw", bowling_position=1, overs_text="55.3", balls_bowled=223,
                maidens=34, runs_conceded=51, wickets=3,
                data_granularity="scorecard_only", source_tag="historical_scorecard",
            )
        ],
    )
    writer.upsert_bundle(m1)

    # Match 2: 2023 Away Test at Lord's (ball_by_ball) — Kohli is Captain, India wins!
    # Innings 1: Kohli 20 (out to Anderson RFM pace). Innings 4: Kohli 56* vs Leach (SLA spin) & Anderson.
    m2_deliveries = [
        # Innings 1 (over 0, pace) -> 5x4 = 20 runs, then out on ball 6
        *[
            DeliveryRecord(
                match_id="m_2023_lords", innings_number=1, over_number=0, ball_in_over=b,
                batting_team_id="ind", bowling_team_id="eng",
                batter_id="p_kohli", non_striker_id="p_rohit", bowler_id="p_and",
                runs_batter=4 if b <= 5 else 0, runs_extras=0, runs_total=4 if b <= 5 else 0,
                is_legal_ball=True, is_batter_ball_faced=True,
                is_boundary_four=(b <= 5), is_dot_ball_batter=(b == 6), is_dot_ball_bowler=(b == 6),
                is_wicket=(b == 6), is_bowler_wicket=(b == 6),
                wicket_kind="caught" if b == 6 else None,
                player_out_id="p_kohli" if b == 6 else None,
                fielder_1_id="p_leach" if b == 6 else None,
                phase="new_ball", source_tag="cricsheet",
            )
            for b in range(1, 7)
        ],
        # Innings 4 (over 25 = old_ball, SLA spin Leach): 10 balls -> 9x6 + 1x2 = 56 runs (not out!)
        *[
            DeliveryRecord(
                match_id="m_2023_lords", innings_number=4, over_number=25 + (i // 6),
                ball_in_over=(i % 6) + 1,
                batting_team_id="ind", bowling_team_id="eng",
                batter_id="p_kohli", non_striker_id="p_rohit", bowler_id="p_leach",
                runs_batter=6 if i < 9 else 2, runs_extras=0, runs_total=6 if i < 9 else 2,
                is_legal_ball=True, is_batter_ball_faced=True, is_boundary_six=(i < 9),
                phase="old_ball", source_tag="cricsheet",
            )
            for i in range(10)
        ],
    ]
    m2 = MatchBundle(
        match=MatchRecord(
            match_id="m_2023_lords",
            format="TEST",
            start_date=date(2023, 7, 10),
            season="2023",
            calendar_year=2023,
            venue_id="vn_lords",
            host_country="England",
            host_continent="Europe",
            team_1_id="eng",
            team_2_id="ind",
            home_team_id="eng",
            toss_winner_id="ind",
            toss_decision="bat",
            winner_id="ind",
            result_type="win",
            win_by_wickets=4,
            data_granularity="ball_by_ball",
            primary_source="cricsheet",
            source_priority=int(SourcePriority.CRICSHEET),
            source_match_id="cs_lords_2023",
        ),
        squads=[
            SquadRecord(
                match_id="m_2023_lords", team_id="ind", opposition_id="eng", player_id="p_kohli",
                batting_order_xi=4, is_captain=True, home_away_neutral="away", team_result="won",
            ),
            SquadRecord(
                match_id="m_2023_lords", team_id="ind", opposition_id="eng", player_id="p_rohit",
                batting_order_xi=1, is_captain=False, home_away_neutral="away", team_result="won",
            ),
            SquadRecord(
                match_id="m_2023_lords", team_id="eng", opposition_id="ind", player_id="p_and",
                batting_order_xi=11, home_away_neutral="home", team_result="lost",
            ),
            SquadRecord(
                match_id="m_2023_lords", team_id="eng", opposition_id="ind", player_id="p_leach",
                batting_order_xi=10, home_away_neutral="home", team_result="lost",
            ),
        ],
        innings=[
            InningsRecord(
                match_id="m_2023_lords", innings_number=1, team_innings_index=1,
                batting_team_id="ind", bowling_team_id="eng",
                total_runs=20, total_wickets=1, legal_balls=6, data_granularity="ball_by_ball",
            ),
            InningsRecord(
                match_id="m_2023_lords", innings_number=4, team_innings_index=2,
                batting_team_id="ind", bowling_team_id="eng",
                total_runs=56, total_wickets=0, legal_balls=10, data_granularity="ball_by_ball",
            ),
        ],
        deliveries=m2_deliveries,
    )
    m2.batting, m2.bowling, m2.fielding = rollup_scorecards_from_deliveries(m2)
    writer.upsert_bundle(m2)

    # Match 3: 2024 T20I (ball_by_ball) — Powerplay vs Death + Pace vs Spin + Hawk-Eye buckets
    m3_deliveries = [
        # Over 2 (powerplay) vs Farooqi (LFM pace): 4, 0, 1
        DeliveryRecord(
            match_id="m_2024_t20wc", innings_number=1, over_number=2, ball_in_over=1,
            batting_team_id="ind", bowling_team_id="afg",
            batter_id="p_surya", non_striker_id="p_kohli", bowler_id="p_farooqi",
            runs_batter=4, runs_extras=0, runs_total=4,
            is_legal_ball=True, is_batter_ball_faced=True, is_boundary_four=True,
            phase="powerplay", source_tag="cricsheet",
            line_bucket="outside_off", length_bucket="full", release_speed=138.5, control_flag=True,
        ),
        DeliveryRecord(
            match_id="m_2024_t20wc", innings_number=1, over_number=2, ball_in_over=2,
            batting_team_id="ind", bowling_team_id="afg",
            batter_id="p_surya", non_striker_id="p_kohli", bowler_id="p_farooqi",
            runs_batter=0, runs_extras=0, runs_total=0,
            is_legal_ball=True, is_batter_ball_faced=True, is_dot_ball_batter=True, is_dot_ball_bowler=True,
            phase="powerplay", source_tag="cricsheet",
            line_bucket="outside_off", length_bucket="good", release_speed=140.2, control_flag=False,
        ),
        # Over 17 (death, 1-indexed over 18) vs Rashid Khan (LB spin): 6, 6, 4, W
        DeliveryRecord(
            match_id="m_2024_t20wc", innings_number=1, over_number=17, ball_in_over=1,
            batting_team_id="ind", bowling_team_id="afg",
            batter_id="p_surya", non_striker_id="p_kohli", bowler_id="p_rashid",
            runs_batter=6, runs_extras=0, runs_total=6,
            is_legal_ball=True, is_batter_ball_faced=True, is_boundary_six=True,
            phase="death", source_tag="cricsheet",
            line_bucket="stumps", length_bucket="full", release_speed=91.0, control_flag=True,
        ),
        DeliveryRecord(
            match_id="m_2024_t20wc", innings_number=1, over_number=17, ball_in_over=2,
            batting_team_id="ind", bowling_team_id="afg",
            batter_id="p_surya", non_striker_id="p_kohli", bowler_id="p_rashid",
            runs_batter=6, runs_extras=0, runs_total=6,
            is_legal_ball=True, is_batter_ball_faced=True, is_boundary_six=True,
            phase="death", source_tag="cricsheet",
            line_bucket="stumps", length_bucket="full", release_speed=92.5, control_flag=True,
        ),
        DeliveryRecord(
            match_id="m_2024_t20wc", innings_number=1, over_number=17, ball_in_over=3,
            batting_team_id="ind", bowling_team_id="afg",
            batter_id="p_surya", non_striker_id="p_kohli", bowler_id="p_rashid",
            runs_batter=0, runs_extras=0, runs_total=0,
            is_legal_ball=True, is_batter_ball_faced=True, is_dot_ball_batter=True, is_dot_ball_bowler=True,
            is_wicket=True, is_bowler_wicket=True, wicket_kind="lbw", player_out_id="p_surya",
            phase="death", source_tag="cricsheet",
            line_bucket="stumps", length_bucket="good", release_speed=94.0, control_flag=False,
        ),
    ]
    m3 = MatchBundle(
        match=MatchRecord(
            match_id="m_2024_t20wc",
            format="T20I",
            start_date=date(2024, 6, 20),
            season="2024",
            calendar_year=2024,
            venue_id="vn_kensington",
            host_country="Barbados",
            host_continent="Americas",
            team_1_id="ind",
            team_2_id="afg",
            is_neutral_venue=True,
            winner_id="ind",
            result_type="win",
            win_by_runs=16,
            data_granularity="ball_by_ball",
            primary_source="cricsheet",
            source_priority=int(SourcePriority.CRICSHEET),
            source_match_id="cs_t20wc_43",
        ),
        squads=[
            SquadRecord(
                match_id="m_2024_t20wc", team_id="ind", opposition_id="afg", player_id="p_surya",
                batting_order_xi=4, home_away_neutral="neutral", team_result="won",
            ),
            SquadRecord(
                match_id="m_2024_t20wc", team_id="ind", opposition_id="afg", player_id="p_kohli",
                batting_order_xi=1, home_away_neutral="neutral", team_result="won",
            ),
            SquadRecord(
                match_id="m_2024_t20wc", team_id="afg", opposition_id="ind", player_id="p_rashid",
                batting_order_xi=8, is_captain=True, home_away_neutral="neutral", team_result="lost",
            ),
            SquadRecord(
                match_id="m_2024_t20wc", team_id="afg", opposition_id="ind", player_id="p_farooqi",
                batting_order_xi=11, home_away_neutral="neutral", team_result="lost",
            ),
        ],
        innings=[
            InningsRecord(
                match_id="m_2024_t20wc", innings_number=1, team_innings_index=1,
                batting_team_id="ind", bowling_team_id="afg",
                total_runs=16, total_wickets=1, legal_balls=5, data_granularity="ball_by_ball",
            )
        ],
        deliveries=m3_deliveries,
    )
    m3.batting, m3.bowling, m3.fielding = rollup_scorecards_from_deliveries(m3)
    writer.upsert_bundle(m3)

    run_post_ingest_enrichment(conn)


def test_uniform_all_eras_scorecard_query_1877_to_present(
    duckdb_conn: duckdb.DuckDBPyConnection,
) -> None:
    seed_golden_multi_era_dataset(duckdb_conn)

    req = QueryRequest(
        domain="batting",
        group_by=["player"],
        metrics=["matches", "innings", "runs", "hundreds", "fifties", "high_score"],
        filters=FilterGroup(
            op="AND",
            conditions=[FilterCondition(field="format", operator="eq", value="TEST")],
        ),
        sort=[SortSpec(field="runs", direction="desc")],
    )
    res = execute_query(duckdb_conn, req)
    assert res.meta.granularity_scope == "all_eras"
    assert res.meta.matches_included == 2
    assert res.meta.scorecard_only_excluded == 0

    by_id = {r["player_id"]: r for r in res.rows}
    assert by_id["p_ban"]["runs"] == 165
    assert by_id["p_ban"]["hundreds"] == 1
    assert by_id["p_kohli"]["runs"] == 76
    assert by_id["p_kohli"]["fifties"] == 1
    assert by_id["p_kohli"]["high_score"] == 56


def test_statsguru_compound_filter_away_test_captain_4th_innings_won(
    duckdb_conn: duckdb.DuckDBPyConnection,
) -> None:
    seed_golden_multi_era_dataset(duckdb_conn)

    req = QueryRequest(
        domain="batting",
        group_by=["player"],
        metrics=["matches", "innings", "not_outs", "runs", "balls_faced", "strike_rate"],
        filters=FilterGroup(
            op="AND",
            conditions=[
                FilterCondition(field="format", operator="eq", value="TEST"),
                FilterCondition(field="home_away_neutral", operator="eq", value="away"),
                FilterCondition(field="is_captain", operator="eq", value=True),
                FilterCondition(field="innings_number", operator="eq", value=4),
                FilterCondition(field="team_result", operator="eq", value="won"),
                FilterCondition(field="won_toss", operator="eq", value=True),
                FilterCondition(field="match_aggregate_runs", operator="gte", value=50),
            ],
        ),
    )
    res = execute_query(duckdb_conn, req)
    assert len(res.rows) == 1
    row = res.rows[0]
    assert row["player_id"] == "p_kohli"
    assert row["runs"] == 56
    assert row["not_outs"] == 1
    assert row["balls_faced"] == 10
    assert row["strike_rate"] == 560.0


def test_ball_by_ball_routing_and_excluded_scorecard_transparency(
    duckdb_conn: duckdb.DuckDBPyConnection,
) -> None:
    seed_golden_multi_era_dataset(duckdb_conn)

    # Filtering Test batting by bowler_category='spin' must route to deliveries
    # and report that 1 legacy 1877 Test (scorecard_only) was excluded!
    req = QueryRequest(
        domain="batting",
        group_by=["player", "bowling_style"],
        metrics=["runs", "balls_faced", "strike_rate", "boundary_pct", "fifties", "high_score"],
        filters=FilterGroup(
            op="AND",
            conditions=[
                FilterCondition(field="format", operator="eq", value="TEST"),
                FilterCondition(field="bowler_category", operator="eq", value="spin"),
            ],
        ),
        having=[HavingCondition(metric="balls_faced", operator="gte", value=5)],
    )
    res = execute_query(duckdb_conn, req)
    assert res.meta.granularity_scope == "ball_by_ball_only"
    assert res.meta.matches_included == 1
    assert res.meta.scorecard_only_excluded == 1
    assert res.meta.granularity_notice is not None
    assert "1 legacy scorecard-only" in res.meta.granularity_notice

    assert len(res.rows) == 1
    row = res.rows[0]
    assert row["player_id"] == "p_kohli"
    assert row["bowling_style"] == "SLA"
    assert row["runs"] == 56
    assert row["fifties"] == 1
    assert row["boundary_pct"] == 90.0  # 9 sixes in 10 balls


def test_t20_phase_and_hawkeye_filters_plus_bowling_fielding_team_domains(
    duckdb_conn: duckdb.DuckDBPyConnection,
) -> None:
    seed_golden_multi_era_dataset(duckdb_conn)

    # 1. T20I Death Overs + Hawk-Eye line_bucket='stumps' + over_number 18
    req_t20 = QueryRequest(
        domain="batting",
        group_by=["player", "phase"],
        metrics=["runs", "balls_faced", "strike_rate", "dot_pct", "boundary_pct"],
        filters=FilterGroup(
            op="AND",
            conditions=[
                FilterCondition(field="format", operator="eq", value="T20I"),
                FilterCondition(field="phase", operator="eq", value="death"),
                FilterCondition(field="over_number", operator="between", value=[16, 20]),
                FilterCondition(field="line_bucket", operator="eq", value="stumps"),
            ],
        ),
    )
    res_t20 = execute_query(duckdb_conn, req_t20)
    assert len(res_t20.rows) == 1
    assert res_t20.rows[0]["player_id"] == "p_surya"
    assert res_t20.rows[0]["runs"] == 12
    assert res_t20.rows[0]["balls_faced"] == 3
    assert res_t20.rows[0]["dot_pct"] == 33.33

    # 2. Bowling domain grouped by player (scorecard mode across all eras!)
    req_bowl = QueryRequest(
        domain="bowling",
        group_by=["player"],
        metrics=["matches", "wickets", "runs_conceded", "bowling_average", "economy_rate"],
        sort=[SortSpec(field="wickets", direction="desc")],
    )
    res_bowl = execute_query(duckdb_conn, req_bowl)
    assert res_bowl.meta.granularity_scope == "all_eras"
    assert res_bowl.rows[0]["player_id"] == "p_shaw"
    assert res_bowl.rows[0]["wickets"] == 3

    # 3. Fielding domain
    req_fld = QueryRequest(domain="fielding", group_by=["player"])
    res_fld = execute_query(duckdb_conn, req_fld)
    assert any(r["player_id"] == "p_leach" and r["catches"] == 1 for r in res_fld.rows)

    # 4. Team domain + match_list view mode
    req_team = QueryRequest(domain="team", view_mode="match_list", group_by=["team"])
    res_team = execute_query(duckdb_conn, req_team)
    assert len(res_team.rows) >= 3


@given(malicious_val=st.text(min_size=1, max_size=60))
@settings(max_examples=40)
def test_hypothesis_sql_injection_safety(malicious_val: str) -> None:
    """Fuzz arbitrary strings into filter values & identifiers to prove zero SQL injection."""
    # Arbitrary value must NEVER appear literally in compiled SQL (always parameterized via '?')
    req = QueryRequest(
        domain="batting",
        group_by=["player"],
        filters=FilterGroup(
            op="AND",
            conditions=[FilterCondition(field="host_country", operator="eq", value=malicious_val)],
        ),
    )
    preview = preview_query_sql(req)
    assert "?" in preview.sql
    assert malicious_val in preview.params
    assert "WHERE ((m.host_country = ?))" in preview.sql
    if len(malicious_val) >= 5 and any(ch in malicious_val for ch in "';\"()="):
        assert malicious_val not in preview.sql

    # Arbitrary unknown field name must always be rejected by allowlist validator
    if malicious_val not in {
        "player_id", "batter_id", "bowler_id", "non_striker_id", "team_id", "opposition_id",
        "is_captain", "is_wicketkeeper", "is_debut_in_format", "is_final_in_format",
        "player_format_match_seq", "batting_position", "bowling_position", "host_country",
        "host_continent", "venue_id", "home_away_neutral", "day_night", "start_date", "season",
        "calendar_year", "series_id", "tournament_name", "match_number_in_series", "format",
        "gender", "team_result", "result_type", "toss_winner_id", "won_toss", "toss_decision",
        "innings_number", "team_innings_index", "innings_total_runs", "innings_total_wickets",
        "match_aggregate_runs", "match_aggregate_wickets", "is_dls", "data_granularity", "phase",
        "over_number", "team_score_before", "team_wickets_before", "bowler_category", "bowler_arm",
        "bowling_style", "batter_hand", "dismissal_kind", "line_bucket", "length_bucket",
        "release_speed", "control_flag",
    }:
        bad_req = QueryRequest(
            domain="batting",
            filters=FilterGroup(
                op="AND",
                conditions=[FilterCondition(field=malicious_val, operator="eq", value="x")],
            ),
        )
        with pytest.raises(QueryValidationError):
            preview_query_sql(bad_req)


def test_sub_second_performance_on_100k_deliveries(
    duckdb_conn: duckdb.DuckDBPyConnection,
) -> None:
    """Verify vectorized DuckDB query executes in < 250ms over 100,000 synthetic deliveries."""
    seed_golden_multi_era_dataset(duckdb_conn)

    # Bulk-generate 100,000 synthetic deliveries inside DuckDB directly
    duckdb_conn.execute(
        """
        INSERT INTO deliveries (
            delivery_id, match_id, innings_number, is_super_over, over_number, ball_in_over,
            balls_per_over, batting_team_id, bowling_team_id, batter_id, bowler_id,
            runs_batter, runs_extras, runs_total, extra_type,
            is_legal_ball, is_batter_ball_faced, is_boundary_four, is_boundary_six,
            is_dot_ball_batter, is_dot_ball_bowler, is_wicket, is_bowler_wicket,
            phase, source_tag
        )
        SELECT
            1000000 + i AS delivery_id,
            'm_2024_t20wc' AS match_id,
            1 AS innings_number,
            FALSE AS is_super_over,
            CAST(i % 20 AS INTEGER) AS over_number,
            CAST((i % 6) + 1 AS INTEGER) AS ball_in_over,
            6 AS balls_per_over,
            'ind' AS batting_team_id,
            'afg' AS bowling_team_id,
            CASE WHEN i % 2 = 0 THEN 'p_surya' ELSE 'p_kohli' END AS batter_id,
            CASE WHEN i % 3 = 0 THEN 'p_rashid' ELSE 'p_farooqi' END AS bowler_id,
            CAST(i % 7 AS INTEGER) AS runs_batter,
            0 AS runs_extras,
            CAST(i % 7 AS INTEGER) AS runs_total,
            'none' AS extra_type,
            TRUE, TRUE, (i % 7 = 4), (i % 7 = 6), (i % 7 = 0), (i % 7 = 0),
            (i % 25 = 0), (i % 25 = 0),
            CASE WHEN (i % 20) < 6 THEN 'powerplay' WHEN (i % 20) < 15 THEN 'middle' ELSE 'death' END,
            'benchmark'
        FROM range(100000) t(i)
        """
    )

    req = QueryRequest(
        domain="batting",
        group_by=["player", "phase", "bowler_category"],
        metrics=["runs", "balls_faced", "strike_rate", "boundary_pct", "dot_pct"],
        filters=FilterGroup(
            op="AND",
            conditions=[FilterCondition(field="format", operator="eq", value="T20I")],
        ),
        sort=[SortSpec(field="runs", direction="desc")],
    )
    res = execute_query(duckdb_conn, req)
    assert len(res.rows) == 12  # 2 batters * 3 phases * 2 bowler categories
    assert res.meta.execution_ms < 250.0, f"Query took {res.meta.execution_ms}ms (>250ms budget)"


def test_canonical_competition_filter_and_group_by(
    duckdb_conn: duckdb.DuckDBPyConnection,
) -> None:
    """Verify canonical multi-year competition grouping and filtering across historical renames."""
    seed_golden_multi_era_dataset(duckdb_conn)
    duckdb_conn.execute(
        """
        INSERT INTO teams (team_id, name, short_name, team_type)
        VALUES ('aus', 'Australia', 'AUS', 'international')
        ON CONFLICT (team_id) DO NOTHING
        """
    )
    duckdb_conn.execute(
        """
        INSERT INTO matches (
            match_id, match_fingerprint, format, gender, competition_name, start_date, season,
            calendar_year, host_country, team_1_id, team_2_id, result_type,
            data_granularity, primary_source, source_priority, source_match_id
        ) VALUES
            ('wc_2003', 'wc_2003', 'ODI', 'male', 'ICC World Cup', DATE '2003-03-23', '2002/03', 2003, 'South Africa', 'ind', 'aus', 'win', 'scorecard_only', 'cricsheet', 1, 'wc_2003'),
            ('wc_2011', 'wc_2011', 'ODI', 'male', 'ICC Cricket World Cup', DATE '2011-04-02', '2010/11', 2011, 'India', 'ind', 'aus', 'win', 'ball_by_ball', 'cricsheet', 1, 'wc_2011'),
            ('wc_2019', 'wc_2019', 'ODI', 'male', 'World Cup', DATE '2019-06-09', '2019', 2019, 'England', 'ind', 'aus', 'win', 'ball_by_ball', 'cricsheet', 1, 'wc_2019'),
            ('bbl_15', 'bbl_15', 'FRANCHISE_T20', 'male', 'Big Bash League', DATE '2016-01-10', '2015/16', 2016, 'Australia', 'ind', 'aus', 'win', 'ball_by_ball', 'cricsheet', 1, 'bbl_15'),
            ('ashes_93', 'ashes_93', 'TEST', 'male', 'Australia in England (1993)', DATE '1993-06-03', '1993', 1993, 'England', 'eng', 'aus', 'win', 'scorecard_only', 'cricsheet', 1, 'ashes_93')
        """
    )
    for mid, fmt_runs in [("wc_2003", 82), ("wc_2011", 91), ("wc_2019", 77), ("bbl_15", 55), ("ashes_93", 104)]:
        duckdb_conn.execute(
            """
            INSERT INTO innings (
                match_id, innings_number, team_innings_index,
                batting_team_id, bowling_team_id, total_runs, total_wickets, legal_balls, data_granularity
            )
            VALUES (?, 1, 1, 'ind', 'aus', ?, 5, 120, 'scorecard_only')
            """,
            [mid, fmt_runs],
        )
        duckdb_conn.execute(
            """
            INSERT INTO innings_batting (
                match_id, innings_number, player_id, team_id, opposition_id,
                batting_position, runs, balls_faced, is_dismissed, did_not_bat,
                data_granularity, source_tag
            ) VALUES (?, 1, 'p_kohli', 'ind', 'aus', 3, ?, 60, TRUE, FALSE, 'scorecard_only', 'cricsheet')
            """,
            [mid, fmt_runs],
        )

    grouped = execute_query(
        duckdb_conn,
        QueryRequest(
            domain="batting",
            group_by=["competition"],
            metrics=["matches", "runs"],
            filters=FilterGroup(
                op="AND",
                conditions=[
                    FilterCondition(
                        field="competition",
                        operator="in",
                        value=["ICC Men's Cricket World Cup", "Big Bash League", "The Ashes"],
                    )
                ],
            ),
            sort=[SortSpec(field="matches", direction="desc")],
        ),
    )
    by_comp = {row["competition"]: row for row in grouped.rows}
    assert set(by_comp.keys()) == {"ICC Men's Cricket World Cup", "Big Bash League", "The Ashes"}
    assert by_comp["ICC Men's Cricket World Cup"]["matches"] == 3
    assert by_comp["ICC Men's Cricket World Cup"]["runs"] == 82 + 91 + 77
    assert by_comp["Big Bash League"]["matches"] == 1
    assert by_comp["The Ashes"]["matches"] == 1

