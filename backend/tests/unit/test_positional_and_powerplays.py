"""Golden-math unit tests for Modules 1, 2, 3, and Drill-Down."""

from __future__ import annotations

import duckdb

from backend.app.db.duckdb_client import apply_migrations
from backend.app.query_engine.executor import execute_drilldown, execute_query
from backend.app.query_engine.registry import BASE_METRICS
from backend.app.schemas.query import (
    DrilldownRequest,
    FilterCondition,
    FilterGroup,
    HavingCondition,
    QualifiedMetricSpec,
    QueryRequest,
)
from backend.app.services.player_service import (
    PlayerFilterParams,
    get_player_appearances,
    get_player_profile,
    get_player_splits,
    list_players_directory,
)
from etl.metrics.positional_builder import run_positional_metrics_pipeline
from etl.metrics.powerplay_tagger import run_powerplay_pipeline
from etl.metrics.survival import fit_km_conditional_expectation
from etl.metrics.true_metrics_builder import run_true_metrics_pipeline


def _seed_golden_db() -> duckdb.DuckDBPyConnection:
    conn = duckdb.connect(":memory:")
    apply_migrations(conn)

    # Teams & Venue
    conn.execute("INSERT INTO teams (team_id, name, short_name, team_type) VALUES ('t_ind', 'India', 'IND', 'international'), ('t_aus', 'Australia', 'AUS', 'international')")
    conn.execute("INSERT INTO venues (venue_id, name, city, country, continent) VALUES ('v_mcg', 'MCG', 'Melbourne', 'Australia', 'Oceania')")

    # Players:
    # p_star (elite #4 batter), p_peer1, p_peer2 (average #4 batters), p_finisher (high not-out #6)
    # p_pace (death/new-ball pacer), p_spin (middle spinner), p_avg_pace (average peer pacer)
    players = [
        ("p_star", "Star Batter", "Star Batter", "India", "RHB", None, None, None, "cs_star", 1001),
        ("p_peer1", "Peer One", "Peer One", "Australia", "RHB", None, None, None, "cs_p1", 1002),
        ("p_peer2", "Peer Two", "Peer Two", "Australia", "LHB", None, None, None, "cs_p2", 1003),
        ("p_fin", "Cool Finisher", "Cool Finisher", "India", "RHB", None, None, None, "cs_fin", 1004),
        ("p_pace", "Ace Pacer", "Ace Pacer", "India", "RHB", "RF", "pace", "right", "cs_pace", 2001),
        ("p_avg_pace", "Peer Pacer", "Peer Pacer", "Australia", "RHB", "RFM", "pace", "right", "cs_ap", 2002),
        ("p_spin", "Ace Spinner", "Ace Spinner", "India", "RHB", "OB", "spin", "right", "cs_spin", 2003),
    ]
    conn.executemany(
        """
        INSERT INTO players (
            player_id, name, unique_name, country_primary, batting_hand,
            bowling_style, bowling_category, bowling_arm, cricsheet_id, cricinfo_id
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        players,
    )

    # Matches spanning historical ODI eras + modern ODI + T20I + Test (ball age)
    matches = [
        ("m_pre92", "fp_pre92", "ODI", "male", "1987-10-15", 1987, "1987/88", "v_mcg", "Australia", "Oceania", "t_ind", "t_aus", "t_aus", False, "win", "t_ind", 20, None, "ball_by_ball", "cricsheet", 100, "500001"),
        ("m_1999", "fp_1999", "ODI", "male", "1999-06-10", 1999, "1999", "v_mcg", "Australia", "Oceania", "t_ind", "t_aus", "t_aus", False, "win", "t_ind", 15, None, "ball_by_ball", "cricsheet", 100, "500002"),
        ("m_2007", "fp_2007", "ODI", "male", "2007-02-10", 2007, "2006/07", "v_mcg", "Australia", "Oceania", "t_ind", "t_aus", "t_aus", False, "win", "t_aus", None, 4, "ball_by_ball", "cricsheet", 100, "500003"),
        ("m_2011", "fp_2011", "ODI", "male", "2011-03-20", 2011, "2010/11", "v_mcg", "Australia", "Oceania", "t_ind", "t_aus", "t_aus", False, "win", "t_ind", None, 5, "ball_by_ball", "cricsheet", 100, "500004"),
        ("m_2014", "fp_2014", "ODI", "male", "2014-01-15", 2014, "2013/14", "v_mcg", "Australia", "Oceania", "t_ind", "t_aus", "t_aus", False, "win", "t_ind", 30, None, "ball_by_ball", "cricsheet", 100, "500005"),
        ("m_2024", "fp_2024", "ODI", "male", "2024-02-15", 2024, "2023/24", "v_mcg", "Australia", "Oceania", "t_ind", "t_aus", "t_aus", False, "win", "t_ind", 40, None, "ball_by_ball", "cricsheet", 100, "500006"),
        ("m_t20", "fp_t20", "FRANCHISE_T20", "male", "2024-01-10", 2024, "2023/24", "v_mcg", "Australia", "Oceania", "t_ind", "t_aus", "t_aus", False, "win", "t_ind", 10, None, "ball_by_ball", "cricsheet", 100, "500007"),
        ("m_test", "fp_test", "TEST", "male", "2024-03-01", 2024, "2023/24", "v_mcg", "Australia", "Oceania", "t_ind", "t_aus", "t_aus", False, "win", "t_ind", 80, None, "ball_by_ball", "cricsheet", 100, "500008"),
    ]
    conn.executemany(
        """
        INSERT INTO matches (
            match_id, match_fingerprint, format, gender, start_date, calendar_year, season,
            venue_id, host_country, host_continent, team_1_id, team_2_id,
            home_team_id, is_neutral_venue, result_type, winner_id, win_by_runs,
            win_by_wickets, data_granularity, primary_source, source_priority, source_match_id
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        matches,
    )

    # Innings + Squads + Batting/Bowling scorecards across ODIs, T20, Test
    for mid in ["m_pre92", "m_1999", "m_2007", "m_2011", "m_2014", "m_2024", "m_t20", "m_test"]:
        conn.execute(
            "INSERT INTO innings (match_id, innings_number, team_innings_index, batting_team_id, bowling_team_id, total_runs, total_wickets, legal_balls, data_granularity) "
            "VALUES (?, 1, 1, 't_ind', 't_aus', 260, 6, 300, 'ball_by_ball'), (?, 2, 1, 't_aus', 't_ind', 230, 8, 300, 'ball_by_ball')",
            [mid, mid],
        )
        for pid, tid, oid, han in [
            ("p_star", "t_ind", "t_aus", "away"),
            ("p_fin", "t_ind", "t_aus", "away"),
            ("p_pace", "t_ind", "t_aus", "away"),
            ("p_spin", "t_ind", "t_aus", "away"),
            ("p_peer1", "t_aus", "t_ind", "home"),
            ("p_peer2", "t_aus", "t_ind", "home"),
            ("p_avg_pace", "t_aus", "t_ind", "home"),
        ]:
            conn.execute(
                "INSERT INTO match_squads (match_id, player_id, team_id, opposition_id, home_away_neutral, team_result) "
                "VALUES (?, ?, ?, ?, ?, 'won')",
                [mid, pid, tid, oid, han],
            )

    # Seed batting scorecards in 2011, 2014, 2024 ODIs:
    # In 2011 & 2014 (within +-3 yrs of each other):
    #   p_star bats #4 and scores 80 (80b, out) twice -> Actual Avg = 80.0
    #   p_peer1 & p_peer2 bat #4 and score 40 (50b, out) each -> Leave-one-out peer mu_pos_avg = 40.0
    #   Therefore p_star PAI = 100 * 80 / 40 = 200.0!
    # In 2024 (Modern era, outside +-3 yrs of 2011/2014):
    #   p_peer1 & p_peer2 bat #4 and score 50 (50b, out) -> Modern pos avg = 50.0
    #   Therefore p_star Modern Eq Avg = (200/100) * 50 = 100.0!
    bat_rows = [
        # 2011 ODI
        ("m_2011", 1, "p_star", "t_ind", "t_aus", 4, 80, 80, 8, 1, True, "caught", False),
        ("m_2011", 1, "p_fin", "t_ind", "t_aus", 6, 45, 35, 4, 1, False, None, False),
        ("m_2011", 2, "p_peer1", "t_aus", "t_ind", 4, 40, 50, 4, 0, True, "bowled", False),
        ("m_2011", 2, "p_peer2", "t_aus", "t_ind", 4, 40, 50, 3, 0, True, "lbw", False),
        # 2014 ODI
        ("m_2014", 1, "p_star", "t_ind", "t_aus", 4, 80, 80, 7, 2, True, "caught", False),
        ("m_2014", 1, "p_fin", "t_ind", "t_aus", 6, 55, 40, 5, 2, False, None, False),
        ("m_2014", 2, "p_peer1", "t_aus", "t_ind", 4, 40, 50, 4, 0, True, "caught", False),
        ("m_2014", 2, "p_peer2", "t_aus", "t_ind", 4, 40, 50, 4, 0, True, "bowled", False),
        # 2024 ODI (Modern Era baseline at #4 = 50.0, SR = 100.0; #6 = 30.0)
        ("m_2024", 1, "p_fin", "t_ind", "t_aus", 6, 30, 25, 3, 1, True, "caught", False),
        ("m_2024", 2, "p_peer1", "t_aus", "t_ind", 4, 50, 50, 5, 1, True, "caught", False),
        ("m_2024", 2, "p_peer2", "t_aus", "t_ind", 4, 50, 50, 4, 1, True, "lbw", False),
    ]
    conn.executemany(
        """
        INSERT INTO innings_batting (
            match_id, innings_number, player_id, team_id, opposition_id,
            batting_position, runs, balls_faced, fours, sixes, is_dismissed,
            dismissal_kind, did_not_bat, data_granularity, source_tag
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ball_by_ball', 'cricsheet')
        """,
        bat_rows,
    )

    # Bowling scorecards in 2011, 2014, 2024:
    # p_pace bowls death overs (45-49) and takes 2/20 (30 balls) -> avg 10, econ 4.0
    # p_avg_pace bowls death overs (45-49) and takes 2/40 (30 balls) -> avg 20, econ 8.0
    # p_spin bowls middle overs (20-29) and takes 2/30 (60 balls)
    bowl_rows = [
        ("m_2011", 2, "p_pace", "t_ind", "t_aus", 1, 30, 0, 20, 2, 0, 0, False),
        ("m_2011", 1, "p_avg_pace", "t_aus", "t_ind", 1, 30, 0, 40, 2, 0, 0, False),
        ("m_2011", 2, "p_spin", "t_ind", "t_aus", 3, 60, 1, 30, 2, 0, 0, False),
        ("m_2014", 2, "p_pace", "t_ind", "t_aus", 1, 30, 0, 20, 2, 0, 0, False),
        ("m_2014", 1, "p_avg_pace", "t_aus", "t_ind", 1, 30, 0, 40, 2, 0, 0, False),
        ("m_2024", 1, "p_avg_pace", "t_aus", "t_ind", 1, 30, 0, 50, 2, 0, 0, False),
    ]
    conn.executemany(
        """
        INSERT INTO innings_bowling (
            match_id, innings_number, player_id, team_id, opposition_id,
            bowling_position, balls_bowled, maidens, runs_conceded, wickets,
            wides, noballs, did_not_bowl, data_granularity, source_tag
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ball_by_ball', 'cricsheet')
        """,
        bowl_rows,
    )

    # Explicit Cricsheet powerplay blocks for 2007, 2011, 2014 ODIs + BBL Surge in T20
    pp_rows = [
        ("m_2007", 1, 1, 0.1, 9.6, "mandatory"),
        ("m_2007", 1, 2, 10.1, 14.6, "fielding"),
        ("m_2007", 1, 3, 15.1, 19.6, "fielding"),
        ("m_2011", 1, 1, 0.1, 9.6, "mandatory"),
        ("m_2011", 1, 2, 10.1, 14.6, "fielding"),
        ("m_2011", 1, 3, 35.1, 39.6, "batting"),
        ("m_2014", 1, 1, 0.1, 9.6, "mandatory"),
        ("m_2014", 1, 2, 35.1, 39.6, "batting"),
        ("m_t20", 1, 1, 0.1, 5.6, "mandatory"),
        ("m_t20", 1, 2, 12.1, 13.6, "batting"),
    ]
    conn.executemany(
        "INSERT INTO innings_powerplays (match_id, innings_number, pp_seq, from_over, to_over, raw_type) VALUES (?, ?, ?, ?, ?, ?)",
        pp_rows,
    )

    # Deliveries covering every historical ODI regime + T20 Surge + Death/Middle bowling roles
    del_rows = []
    did = 1

    def add_ball(mid: str, inn: int, ov: int, ball: int, bat: str, bowl: str, rbat: int, is_wkt: bool = False):
        nonlocal did
        b_tid = "t_ind" if inn == 1 else "t_aus"
        bw_tid = "t_aus" if inn == 1 else "t_ind"
        del_rows.append(
            (
                did, mid, inn, ov, ball, bat, "p_fin", bowl, b_tid, bw_tid,
                rbat, 0, rbat, 0, 0, 0, 0, True, True, rbat == 4, rbat == 6,
                rbat == 0, rbat == 0, is_wkt, "caught" if is_wkt else None,
                bat if is_wkt else None, is_wkt, False, "middle", "cricsheet",
            )
        )
        did += 1

    # Pre-1992 unrestricted
    add_ball("m_pre92", 1, 5, 1, "p_star", "p_avg_pace", 4)
    # 1999 MANDATORY_PP_15 (over 12 = mandatory_pp, over 25 = middle)
    add_ball("m_1999", 1, 12, 1, "p_star", "p_avg_pace", 4)
    add_ball("m_1999", 1, 25, 1, "p_star", "p_avg_pace", 1)
    # 2007 ODI_2005_2008 (over 12 = PP2_BOWLING, over 17 = PP3_BOWLING)
    add_ball("m_2007", 1, 12, 1, "p_star", "p_avg_pace", 2)
    add_ball("m_2007", 1, 17, 1, "p_star", "p_avg_pace", 4)
    # 2011 ODI_2008_2012 (over 5 = PP1, over 12 = Bowling PP, over 37 = Batting PP, overs 45-48 = Death)
    add_ball("m_2011", 1, 5, 1, "p_star", "p_avg_pace", 4)
    add_ball("m_2011", 1, 12, 1, "p_star", "p_avg_pace", 1)
    add_ball("m_2011", 1, 37, 1, "p_star", "p_avg_pace", 6)
    # Give p_avg_pace & p_pace >= 2 overs (12 balls) in overs 45-47 so both classify as wb_death_bowler
    for mid in ["m_2011", "m_2014", "m_2024"]:
        for ov in [45, 46]:
            for bno in range(1, 7):
                add_ball(mid, 1, ov, bno, "p_star", "p_avg_pace", 1)
                if mid != "m_2024":
                    add_ball(mid, 2, ov, bno, "p_peer1", "p_pace", 1)
    # Give p_spin middle overs (20-21) in 2011 so he classifies as wb_middle_spin
    for ov in [20, 21]:
        for bno in range(1, 7):
            add_ball("m_2011", 2, ov, bno, "p_peer1", "p_spin", 1)
    # 2014 Batting PP (over 36)
    add_ball("m_2014", 1, 36, 1, "p_star", "p_avg_pace", 4)
    # 2024 ODI_2015_PRESENT (over 4 = PP1, over 25 = PP2_MIDDLE)
    add_ball("m_2024", 1, 4, 1, "p_star", "p_avg_pace", 4)
    add_ball("m_2024", 1, 25, 1, "p_star", "p_avg_pace", 2)
    # T20 BBL Surge (over 2 = T20_MANDATORY_PP, over 13 = T20_BATTING_SURGE)
    add_ball("m_t20", 1, 2, 1, "p_star", "p_avg_pace", 4)
    add_ball("m_t20", 1, 13, 1, "p_star", "p_avg_pace", 6)
    # 2024 Batting & Bowling in Test (ball-age buckets 5, 22, 45, 70, 85)
    for ov in [5, 22, 45, 70, 85]:
        add_ball("m_test", 1, ov, 1, "p_star", "p_avg_pace", 4)
        add_ball("m_test", 1, ov, 2, "p_peer1", "p_pace", 0, is_wkt=(ov == 5))

    # Give p_star a bowling spell in m_2011 and a dismissal on deliveries for True Avg Diff
    conn.execute(
        "INSERT INTO innings_bowling (match_id, innings_number, player_id, team_id, opposition_id, bowling_position, balls_bowled, maidens, runs_conceded, wickets, wides, noballs, did_not_bowl, data_granularity, source_tag) "
        "VALUES ('m_2011', 2, 'p_star', 't_ind', 't_aus', 2, 30, 0, 25, 2, 0, 0, FALSE, 'ball_by_ball', 'cricsheet')"
    )
    add_ball("m_2011", 1, 5, 2, "p_star", "p_avg_pace", 0, is_wkt=True)
    for ov in [45, 46]:
        for bno in range(1, 7):
            add_ball("m_2011", 2, ov, bno, "p_peer2", "p_star", 1, is_wkt=(bno == 6 and ov == 45))

    conn.executemany(
        """
        INSERT INTO deliveries (
            delivery_id, match_id, innings_number, over_number, ball_in_over,
            batter_id, non_striker_id, bowler_id, batting_team_id, bowling_team_id,
            runs_batter, runs_extras, runs_total, wides, noballs, byes, legbyes,
            is_legal_ball, is_batter_ball_faced, is_boundary_four, is_boundary_six,
            is_dot_ball_batter, is_dot_ball_bowler, is_wicket, wicket_kind,
            player_out_id, is_bowler_wicket, is_super_over, phase, source_tag
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        del_rows,
    )

    run_powerplay_pipeline(conn, cricsheet_zip_dir=None)
    run_positional_metrics_pipeline(conn)
    run_true_metrics_pipeline(conn)
    return conn


def test_streamlined_taxonomy_has_no_shrunk_duplicates() -> None:
    for dom, specs in BASE_METRICS.items():
        for k, spec in specs.items():
            assert "shrunk" not in k, f"Unexpected shrunk metric {k} in domain {dom}"
            assert "shrunk" not in spec.label.lower(), f"Unexpected shrunk label {spec.label}"


def test_km_survival_monotonicity_and_bounds() -> None:
    scores = [0, 5, 10, 18, 25, 35, 50, 75, 100, 120]
    events = [True, True, False, True, False, True, True, False, True, True]
    lookup = fit_km_conditional_expectation(scores, events)
    assert lookup[0] > 0
    for r0 in [0, 10, 25, 50, 75]:
        assert lookup[r0] >= r0, f"Expected E[R | R >= {r0}] >= {r0}, got {lookup[r0]}"
    assert lookup[50] > lookup[10]


def test_golden_positional_pitch_adjusted_pairs() -> None:
    conn = _seed_golden_db()
    res = execute_query(
        conn,
        QueryRequest(
            domain="batting",
            group_by=["player"],
            metrics=["innings", "runs", "batting_average", "match_factor", "pos_avg_index", "pos_adj_avg", "pos_sr_index", "pos_adj_sr", "pos_rpi_index", "pos_adj_rpi", "cricwar"],
            filters=FilterGroup(
                op="AND",
                conditions=[
                    FilterCondition(field="format", operator="eq", value="ODI"),
                    FilterCondition(field="player_id", operator="eq", value="p_star"),
                ],
            ),
        ),
    )
    assert len(res.rows) == 1
    row = res.rows[0]
    assert row["batting_average"] == 80.0
    assert row["match_factor"] > 1.1
    assert BASE_METRICS["batting"]["match_factor"].category == "traditional"
    assert BASE_METRICS["bowling"]["match_factor"].category == "traditional"
    assert row["pos_avg_index"] > 150.0
    assert row["pos_adj_avg"] > 75.0
    assert row["cricwar"] > 0


def test_golden_bowling_roles_and_inverted_positional_metrics() -> None:
    conn = _seed_golden_db()
    roles = dict(
        conn.execute(
            "SELECT player_id, bowling_role FROM innings_bowling_roles WHERE match_id = 'm_2011'"
        ).fetchall()
    )
    assert roles["p_pace"] == "wb_death_bowler"
    assert roles["p_avg_pace"] == "wb_death_bowler"
    assert roles["p_spin"] == "wb_middle_spin"

    res = execute_query(
        conn,
        QueryRequest(
            domain="bowling",
            group_by=["player"],
            metrics=["wickets", "bowling_average", "economy_rate", "match_factor", "pos_bowl_avg_index", "pos_adj_bowl_avg", "pos_econ_index", "pos_adj_econ", "pos_bowl_sr_index", "pos_adj_bowl_sr", "cricwar"],
            filters=FilterGroup(
                op="AND",
                conditions=[
                    FilterCondition(field="bowling_role", operator="eq", value="wb_death_bowler"),
                    FilterCondition(field="player_id", operator="eq", value="p_pace"),
                ],
            ),
        ),
    )
    assert len(res.rows) == 1
    row = res.rows[0]
    assert row["bowling_average"] == 10.0
    assert row["match_factor"] > 1.5
    assert row["pos_bowl_avg_index"] > 150.0
    assert row["pos_econ_index"] > 150.0
    assert row["pos_adj_bowl_avg"] < 20.0


def test_historical_powerplays_5bucket_test_ball_age_and_true_metrics() -> None:
    conn = _seed_golden_db()
    phase_map = {
        (r[0], r[1]): (r[2], r[3], r[4], r[5])
        for r in conn.execute(
            "SELECT match_id, over_number, powerplay_era_regime, powerplay_type, phase_group, is_any_powerplay FROM delivery_phases"
        ).fetchall()
    }
    assert phase_map[("m_pre92", 5)] == ("UNRESTRICTED_ERA", "UNRESTRICTED_ERA", "unrestricted", False)
    assert phase_map[("m_1999", 12)] == ("MANDATORY_PP_15", "MANDATORY_PP_15", "mandatory_pp", True)
    assert phase_map[("m_2007", 12)] == ("ODI_2005_2008", "PP2_BOWLING", "bowling_pp", True)
    assert phase_map[("m_2007", 17)] == ("ODI_2005_2008", "PP3_BOWLING", "bowling_pp", True)
    assert phase_map[("m_2011", 37)] == ("ODI_2008_2012", "PP3_BATTING", "batting_pp", True)
    assert phase_map[("m_2014", 36)] == ("ODI_2012_2015", "PP3_BATTING", "batting_pp", True)
    assert phase_map[("m_2024", 4)] == ("ODI_2015_PRESENT", "PP1_MANDATORY", "mandatory_pp", True)
    assert phase_map[("m_2024", 25)] == ("ODI_2015_PRESENT", "PP2_MIDDLE", "middle", False)
    assert phase_map[("m_t20", 13)] == ("T20_STANDARD", "T20_BATTING_SURGE", "batting_pp", True)

    # Verify all 5 Test ball-age buckets
    assert phase_map[("m_test", 5)] == ("TEST_MULTIDAY", "TEST_NEW_BALL", "new_ball", False)
    assert phase_map[("m_test", 22)] == ("TEST_MULTIDAY", "TEST_FIRST_CHANGE", "first_change", False)
    assert phase_map[("m_test", 45)] == ("TEST_MULTIDAY", "TEST_OLD_BALL", "old_ball", False)
    assert phase_map[("m_test", 70)] == ("TEST_MULTIDAY", "TEST_WORN_BALL", "worn_ball", False)
    assert phase_map[("m_test", 85)] == ("TEST_MULTIDAY", "TEST_SECOND_NEW_BALL", "second_new_ball", False)

    # Delivery-level True Batting Metrics
    true_bat = execute_query(
        conn,
        QueryRequest(
            domain="batting",
            group_by=["player"],
            metrics=["runs", "true_avg_index", "true_adj_avg", "true_sr_index", "true_adj_sr", "true_boundary_pct_index", "true_adj_boundary_pct", "true_dot_pct_index", "true_adj_dot_pct"],
            filters=FilterGroup(op="AND", conditions=[FilterCondition(field="player_id", operator="eq", value="p_star")]),
        ),
    )
    assert len(true_bat.rows) == 1
    assert true_bat.rows[0]["true_sr_index"] is not None
    assert true_bat.rows[0]["true_adj_sr"] is not None

    # Delivery-level True Bowling Metrics
    true_bowl = execute_query(
        conn,
        QueryRequest(
            domain="bowling",
            group_by=["player"],
            metrics=["wickets", "true_bowl_avg_index", "true_adj_bowl_avg", "true_econ_index", "true_adj_econ", "true_bowl_dot_pct_index", "true_adj_bowl_dot_pct"],
            filters=FilterGroup(op="AND", conditions=[FilterCondition(field="player_id", operator="eq", value="p_star")]),
        ),
    )
    assert len(true_bowl.rows) == 1
    assert true_bowl.rows[0]["true_econ_index"] is not None

    # Req #3 Team Spider Chart mixing 5 spokes across phases, batting/bowling & Positional/True!
    spider_res = execute_query(
        conn,
        QueryRequest(
            domain="team",
            group_by=["team"],
            metrics=[],
            qualified_metrics=[
                QualifiedMetricSpec(alias="sp1", metric="true_econ_index", source_domain="team_bowl", phase="any_powerplay", label="Powerplay True Economy Index"),
                QualifiedMetricSpec(alias="sp2", metric="pos_econ_index", source_domain="team_bowl", phase="middle", label="Middle Positional Economy Index"),
                QualifiedMetricSpec(alias="sp3", metric="true_sr_index", source_domain="team_bat", phase="death", label="Death True SR Index"),
                QualifiedMetricSpec(alias="sp4", metric="true_avg_index", source_domain="team_bat", phase="any_powerplay", label="Powerplay True Avg Index"),
                QualifiedMetricSpec(alias="sp5", metric="true_adj_econ", source_domain="team_bowl", phase="death", label="Death True Adj Economy"),
            ],
            filters=FilterGroup(op="AND", conditions=[FilterCondition(field="format", operator="eq", value="ODI")]),
        ),
    )
    assert len(spider_res.rows) == 2
    assert {c.key for c in spider_res.columns} == {"team_id", "team_name", "sp1", "sp2", "sp3", "sp4", "sp5"}

    # Computing scorecard metrics (Positional Avg Index, Match Factor, True Avg Index) over ball-level powerplay filter succeeds!
    bbb_pos_res = execute_query(
        conn,
        QueryRequest(
            domain="batting",
            group_by=["player"],
            metrics=["runs", "match_factor", "pos_avg_index", "true_avg_index"],
            filters=FilterGroup(
                op="AND",
                conditions=[
                    FilterCondition(field="format", operator="eq", value="ODI"),
                    FilterCondition(field="powerplay_filter", operator="eq", value="any_powerplay"),
                    FilterCondition(field="player_id", operator="eq", value="p_star"),
                ],
            ),
        ),
    )
    assert bbb_pos_res.meta.granularity_scope == "ball_by_ball_only"
    assert len(bbb_pos_res.rows) == 1
    assert bbb_pos_res.rows[0]["runs"] > 0
    assert bbb_pos_res.rows[0]["pos_avg_index"] is not None
    assert bbb_pos_res.rows[0]["true_avg_index"] is not None


def test_all_round_mode_and_unlimited_stacked_qualifiers() -> None:
    conn = _seed_golden_db()

    # Unfiltered All-Round preserves specialists (both p_peer1 batter-only and p_pace bowler-only)
    all_res = execute_query(
        conn,
        QueryRequest(
            domain="all_round",
            group_by=["player"],
            metrics=["bat_innings", "runs", "bowl_innings", "wickets", "pos_index_diff", "combined_cricwar", "true_avg_diff"],
            filters=FilterGroup(op="AND", conditions=[FilterCondition(field="format", operator="eq", value="ODI")]),
        ),
    )
    pids = {r["player_id"] for r in all_res.rows}
    assert "p_star" in pids
    assert "p_peer1" in pids  # specialist batter preserved
    assert "p_pace" in pids  # specialist bowler preserved

    # Stacked unlimited HAVING qualifiers (including phase-scoped Death Overs Balls >= 12)
    filtered_res = execute_query(
        conn,
        QueryRequest(
            domain="all_round",
            group_by=["player"],
            metrics=["bat_innings", "runs", "overs", "wickets", "combined_cricwar"],
            filters=FilterGroup(op="AND", conditions=[FilterCondition(field="format", operator="eq", value="ODI")]),
            having=[
                HavingCondition(metric="bat_innings", operator="gte", value=2),
                HavingCondition(metric="overs", operator="gte", value=5.0),
                HavingCondition(metric="balls_bowled", operator="gte", value=12, phase="death", source_domain="bowling"),
            ],
        ),
    )
    assert len(filtered_res.rows) == 1
    assert filtered_res.rows[0]["player_id"] == "p_star"


def test_drilldown_and_player_service_with_espn_links() -> None:
    conn = _seed_golden_db()

    dd = execute_drilldown(
        conn,
        DrilldownRequest(
            query=QueryRequest(
                domain="batting",
                group_by=["player"],
                filters=FilterGroup(
                    op="AND",
                    conditions=[FilterCondition(field="format", operator="eq", value="ODI")],
                ),
            ),
            slice_filters={"player_id": "p_star"},
        ),
    )
    assert dd.total_items == 2
    assert all(
        item.external_match_url and item.external_match_url.startswith("https://www.espncricinfo.com/ci/engine/match/")
        for item in dd.items
    )

    directory = list_players_directory(conn, q="Star")
    assert directory["total"] == 1
    assert directory["items"][0]["player_id"] == "p_star"

    profile = get_player_profile(conn, "p_star", PlayerFilterParams(format="ODI"))
    assert profile is not None
    assert profile["bio"]["espn_player_url"] == "https://www.espncricinfo.com/cricketers/player-1001"
    assert profile["active_batting"]["pos_avg_index"] > 150.0
    assert profile["active_batting"]["pos_adj_avg"] > 75.0

    splits = get_player_splits(conn, "p_star", "batting", PlayerFilterParams(format="ODI"))
    assert len(splits["by_year"]) == 2
    assert len(splits["by_position_or_role"]) == 1
    assert len(splits["by_phase_powerplay"]) >= 2

    apps = get_player_appearances(conn, "p_star", "batting", PlayerFilterParams(format="ODI"))
    assert apps.total_items == 2
