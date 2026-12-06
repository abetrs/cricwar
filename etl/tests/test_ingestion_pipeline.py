"""Unit & integration tests for ScorecardRollup, MatchReconciler, BaseIngestor, DuckDBWriter & CLI."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from pathlib import Path

import duckdb
from sqlalchemy import select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from backend.app.db.duckdb_client import verify_referential_integrity
from backend.app.db.metadata_db import ETLReviewItem, ETLRun
from etl.base import (
    BaseIngestor,
    DeliveryRecord,
    InningsBattingRecord,
    InningsBowlingRecord,
    InningsRecord,
    MatchBundle,
    MatchRecord,
    SourcePriority,
    SquadRecord,
)
from etl.cli import app as cli_app
from etl.entity_resolution.resolver import EntityResolver
from etl.validation.reconciler import MatchReconciler
from etl.validation.scorecard_rollup import format_overs_text, rollup_scorecards_from_deliveries


def _seed_players_and_venue(conn: duckdb.DuckDBPyConnection) -> None:
    conn.executemany(
        """
        INSERT INTO players (
            player_id, name, unique_name, batting_hand, bowling_style, bowling_category, bowling_arm
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        [
            ("p_bat1", "Batter One", "Batter One", "RHB", "UNK", "UNK", "UNK"),
            ("p_bat2", "Batter Two", "Batter Two", "LHB", "UNK", "UNK", "UNK"),
            ("p_bat3", "Batter Three", "Batter Three", "RHB", "UNK", "UNK", "UNK"),
            ("p_bat4", "Batter Four", "Batter Four", "RHB", "UNK", "UNK", "UNK"),
            ("p_bowl1", "Bowler One", "Bowler One", "RHB", "RF", "pace", "right"),
            ("p_bowl2", "Bowler Two", "Bowler Two", "LHB", "SLA", "spin", "left"),
            ("p_wk", "Keeper One", "Keeper One", "RHB", "UNK", "UNK", "UNK"),
            ("p_fld", "Fielder One", "Fielder One", "RHB", "UNK", "UNK", "UNK"),
        ],
    )
    conn.execute(
        """
        INSERT INTO venues (venue_id, name, city, country, continent)
        VALUES ('vn_test', 'Test Ground', 'Melbourne', 'Australia', 'Oceania')
        """
    )


def _build_ball_by_ball_bundle(
    *,
    match_id: str = "m_cricsheet_001",
    checksum: str = "chk_v1",
    break_total: bool = False,
) -> MatchBundle:
    """Build a synthetic match exercising every tricky cricket scoring edge case:
    - Over 0 (p_bowl1): 4 (four), wide (1), noball+6 (1 nb + 6 bat), 0 (dot), 1 (legbye),
      caught by WK (p_bat1 out), 0 (dot), 0 (dot) => 6 legal balls, 13 runs (10+1w+1nb+1lb), 1 wkt
      Wait: let's count exact legal balls in Over 0:
        b1: 4 (legal 1)
        b2: wide 1 (illegal)
        b3: noball 1 + batter 6 (illegal; batter balls faced +1!)
        b4: 0 (legal 2)
        b5: legbye 1 (legal 3)
        b6: caught by p_wk -> p_bat1 out (legal 4)
        b7: retired hurt -> p_bat3 leaves crease, NOT a dismissal (legal 5)
        b8: run out direct by p_fld -> p_bat2 (non-striker) out! (legal 6)
      Total Over 0 runs = 4 + 1 + 7 + 0 + 1 + 0 + 0 + 0 = 13, dismissals = 2 (p_bat1, p_bat2).
    - Over 1 (p_bowl2): 6 legal balls with 2 legbyes and 0 runs off bat/wides/noballs -> MAIDEN!
      Total Over 1 runs = 2, dismissals = 0.
    - Super Over (innings 5, is_super_over=True): 1 ball for 6 runs -> excluded from career scorecard.
    """
    match = MatchRecord(
        match_id=match_id,
        format="T20I",
        gender="male",
        start_date=date(2025, 2, 10),
        season="2024/25",
        venue_id="vn_test",
        host_country="Australia",
        host_continent="Oceania",
        team_1_id="ind",
        team_2_id="aus",
        home_team_id="aus",
        is_super_over=True,
        result_type="tie",
        data_granularity="ball_by_ball",
        primary_source="cricsheet",
        source_priority=int(SourcePriority.CRICSHEET),
        source_match_id="cs_12345",
        source_checksum=checksum,
    )
    squads = [
        SquadRecord(match_id=match_id, team_id="ind", opposition_id="aus", player_id="p_bat1", batting_order_xi=1),
        SquadRecord(match_id=match_id, team_id="ind", opposition_id="aus", player_id="p_bat2", batting_order_xi=2),
        SquadRecord(match_id=match_id, team_id="ind", opposition_id="aus", player_id="p_bat3", batting_order_xi=3),
        SquadRecord(match_id=match_id, team_id="ind", opposition_id="aus", player_id="p_bat4", batting_order_xi=4),
        SquadRecord(match_id=match_id, team_id="aus", opposition_id="ind", player_id="p_bowl1", batting_order_xi=1),
        SquadRecord(match_id=match_id, team_id="aus", opposition_id="ind", player_id="p_bowl2", batting_order_xi=2),
        SquadRecord(match_id=match_id, team_id="aus", opposition_id="ind", player_id="p_wk", batting_order_xi=3, is_wicketkeeper=True),
        SquadRecord(match_id=match_id, team_id="aus", opposition_id="ind", player_id="p_fld", batting_order_xi=4),
    ]
    innings = [
        InningsRecord(
            match_id=match_id,
            innings_number=1,
            is_super_over=False,
            team_innings_index=1,
            batting_team_id="ind",
            bowling_team_id="aus",
            total_runs=999 if break_total else 15,
            total_wickets=2,
            legal_balls=12,
            overs_bowled_text="2",
            data_granularity="ball_by_ball",
        ),
        InningsRecord(
            match_id=match_id,
            innings_number=5,
            is_super_over=True,
            team_innings_index=1,
            batting_team_id="ind",
            bowling_team_id="aus",
            total_runs=6,
            total_wickets=0,
            legal_balls=1,
            overs_bowled_text="0.1",
            data_granularity="ball_by_ball",
        ),
    ]

    deliveries = [
        # Over 0 (p_bowl1)
        DeliveryRecord(
            match_id=match_id, innings_number=1, over_number=0, ball_in_over=1,
            batting_team_id="ind", bowling_team_id="aus",
            batter_id="p_bat1", non_striker_id="p_bat2", bowler_id="p_bowl1",
            runs_batter=4, runs_extras=0, runs_total=4,
            is_legal_ball=True, is_batter_ball_faced=True, is_boundary_four=True,
            phase="powerplay", source_tag="cricsheet",
        ),
        DeliveryRecord(
            match_id=match_id, innings_number=1, over_number=0, ball_in_over=2,
            batting_team_id="ind", bowling_team_id="aus",
            batter_id="p_bat1", non_striker_id="p_bat2", bowler_id="p_bowl1",
            runs_batter=0, runs_extras=1, runs_total=1, extra_type="wide", wides=1,
            is_legal_ball=False, is_batter_ball_faced=False,
            phase="powerplay", source_tag="cricsheet",
        ),
        DeliveryRecord(
            match_id=match_id, innings_number=1, over_number=0, ball_in_over=3,
            batting_team_id="ind", bowling_team_id="aus",
            batter_id="p_bat1", non_striker_id="p_bat2", bowler_id="p_bowl1",
            runs_batter=6, runs_extras=1, runs_total=7, extra_type="noball", noballs=1,
            is_legal_ball=False, is_batter_ball_faced=True, is_boundary_six=True,
            phase="powerplay", source_tag="cricsheet",
        ),
        DeliveryRecord(
            match_id=match_id, innings_number=1, over_number=0, ball_in_over=4,
            batting_team_id="ind", bowling_team_id="aus",
            batter_id="p_bat1", non_striker_id="p_bat2", bowler_id="p_bowl1",
            runs_batter=0, runs_extras=0, runs_total=0,
            is_legal_ball=True, is_batter_ball_faced=True, is_dot_ball_batter=True, is_dot_ball_bowler=True,
            phase="powerplay", source_tag="cricsheet",
        ),
        DeliveryRecord(
            match_id=match_id, innings_number=1, over_number=0, ball_in_over=5,
            batting_team_id="ind", bowling_team_id="aus",
            batter_id="p_bat1", non_striker_id="p_bat2", bowler_id="p_bowl1",
            runs_batter=0, runs_extras=1, runs_total=1, extra_type="legbye", legbyes=1,
            is_legal_ball=True, is_batter_ball_faced=True,
            phase="powerplay", source_tag="cricsheet",
        ),
        DeliveryRecord(
            match_id=match_id, innings_number=1, over_number=0, ball_in_over=6,
            batting_team_id="ind", bowling_team_id="aus",
            batter_id="p_bat1", non_striker_id="p_bat2", bowler_id="p_bowl1",
            runs_batter=0, runs_extras=0, runs_total=0,
            is_legal_ball=True, is_batter_ball_faced=True,
            is_wicket=True, is_bowler_wicket=True, wicket_kind="caught",
            player_out_id="p_bat1", fielder_1_id="p_wk",
            phase="powerplay", source_tag="cricsheet",
        ),
        DeliveryRecord(
            match_id=match_id, innings_number=1, over_number=0, ball_in_over=7,
            batting_team_id="ind", bowling_team_id="aus",
            batter_id="p_bat3", non_striker_id="p_bat2", bowler_id="p_bowl1",
            runs_batter=0, runs_extras=0, runs_total=0,
            is_legal_ball=True, is_batter_ball_faced=True,
            is_wicket=True, is_bowler_wicket=False, wicket_kind="retired hurt",
            player_out_id="p_bat3",
            phase="powerplay", source_tag="cricsheet",
        ),
        DeliveryRecord(
            match_id=match_id, innings_number=1, over_number=0, ball_in_over=8,
            batting_team_id="ind", bowling_team_id="aus",
            batter_id="p_bat3", non_striker_id="p_bat2", bowler_id="p_bowl1",
            runs_batter=0, runs_extras=0, runs_total=0,
            is_legal_ball=True, is_batter_ball_faced=True,
            is_wicket=True, is_bowler_wicket=False, wicket_kind="run out",
            player_out_id="p_bat2", fielder_1_id="p_fld",
            phase="powerplay", source_tag="cricsheet",
        ),
        # Over 1 (p_bowl2): Maiden over despite 2 legbyes!
        *[
            DeliveryRecord(
                match_id=match_id, innings_number=1, over_number=1, ball_in_over=b,
                batting_team_id="ind", bowling_team_id="aus",
                batter_id="p_bat3", non_striker_id=None, bowler_id="p_bowl2",
                runs_batter=0,
                runs_extras=2 if b == 3 else 0,
                runs_total=2 if b == 3 else 0,
                extra_type="legbye" if b == 3 else "none",
                legbyes=2 if b == 3 else 0,
                is_legal_ball=True, is_batter_ball_faced=True,
                phase="powerplay", source_tag="cricsheet",
            )
            for b in range(1, 7)
        ],
        # Super over delivery (excluded from career scorecards)
        DeliveryRecord(
            match_id=match_id, innings_number=5, is_super_over=True, over_number=0, ball_in_over=1,
            batting_team_id="ind", bowling_team_id="aus",
            batter_id="p_bat1", non_striker_id="p_bat2", bowler_id="p_bowl1",
            runs_batter=6, runs_extras=0, runs_total=6,
            is_legal_ball=True, is_batter_ball_faced=True, is_boundary_six=True,
            phase="super_over", source_tag="cricsheet",
        ),
    ]
    return MatchBundle(match=match, squads=squads, innings=innings, deliveries=deliveries)


class _StubIngestor(BaseIngestor):
    def __init__(self, source_name: str, priority: SourcePriority, bundles: list[MatchBundle]) -> None:
        self.source_name = source_name
        self.source_priority = priority
        self._bundles = bundles

    def iter_bundles(
        self, *, resolver: EntityResolver, limit: int | None = None
    ) -> Iterator[MatchBundle]:
        yield from (self._bundles[:limit] if limit is not None else self._bundles)


def test_format_overs_text_handles_six_and_eight_ball_overs() -> None:
    assert format_overs_text(14, 6) == "2.2"
    assert format_overs_text(12, 6) == "2"
    assert format_overs_text(14, 8) == "1.6"
    assert format_overs_text(16, 8) == "2"


def test_scorecard_rollup_cricket_edge_cases() -> None:
    bundle = _build_ball_by_ball_bundle()
    batting, bowling, fielding = rollup_scorecards_from_deliveries(bundle)

    bat_by_id = {b.player_id: b for b in batting}
    # p_bat1: 4 + 6 = 10 runs (super over 6 excluded!), 5 balls faced (wide excluded, noball included!)
    assert bat_by_id["p_bat1"].runs == 10
    assert bat_by_id["p_bat1"].balls_faced == 5
    assert bat_by_id["p_bat1"].fours == 1
    assert bat_by_id["p_bat1"].sixes == 1
    assert bat_by_id["p_bat1"].is_dismissed is True
    assert bat_by_id["p_bat1"].bowler_id == "p_bowl1"

    # p_bat2: Diamond duck run out at non-striker end!
    assert bat_by_id["p_bat2"].did_not_bat is False
    assert bat_by_id["p_bat2"].runs == 0
    assert bat_by_id["p_bat2"].balls_faced == 0
    assert bat_by_id["p_bat2"].is_dismissed is True
    assert bat_by_id["p_bat2"].bowler_id is None

    # p_bat3: retired hurt is NOT a dismissal
    assert bat_by_id["p_bat3"].is_dismissed is False

    # p_bat4: in squad but never came to crease -> did_not_bat=True
    assert bat_by_id["p_bat4"].did_not_bat is True

    bowl_by_id = {bw.player_id: bw for bw in bowling}
    # p_bowl1: 6 legal balls (1 over), runs_conceded = 4 + 1w + 1nb + 6 = 12 (excludes 1 legbye & super over!)
    assert bowl_by_id["p_bowl1"].balls_bowled == 6
    assert bowl_by_id["p_bowl1"].overs_text == "1"
    assert bowl_by_id["p_bowl1"].runs_conceded == 12
    assert bowl_by_id["p_bowl1"].wickets == 1  # caught only; not retired hurt or run out
    assert bowl_by_id["p_bowl1"].maidens == 0

    # p_bowl2: 6 legal balls, 0 bowler runs (2 legbyes don't break a maiden!)
    assert bowl_by_id["p_bowl2"].runs_conceded == 0
    assert bowl_by_id["p_bowl2"].maidens == 1

    fld_by_id = {f.player_id: f for f in fielding}
    assert fld_by_id["p_wk"].catches_wk == 1
    assert fld_by_id["p_wk"].catches == 0
    assert fld_by_id["p_fld"].run_outs_direct == 1


def test_idempotent_upsert_and_source_priority_upgrade(
    duckdb_conn: duckdb.DuckDBPyConnection, metadata_session: Session
) -> None:
    _seed_players_and_venue(duckdb_conn)

    # 1. First ingest a historical scorecard-only match (Priority 5)
    sc_match = MatchRecord(
        match_id="m_legacy_001",
        format="T20I",
        gender="male",
        start_date=date(2025, 2, 10),
        season="2024/25",
        venue_id="vn_test",
        team_1_id="ind",
        team_2_id="aus",
        result_type="tie",
        data_granularity="scorecard_only",
        primary_source="historical_scorecard",
        source_priority=int(SourcePriority.HISTORICAL_SCORECARD),
        source_match_id="hist_12345",
        source_checksum="hist_v1",
    )
    sc_bundle = MatchBundle(
        match=sc_match,
        innings=[
            InningsRecord(
                match_id="m_legacy_001", innings_number=1, team_innings_index=1,
                batting_team_id="ind", bowling_team_id="aus",
                total_runs=15, total_wickets=2, data_granularity="scorecard_only",
            )
        ],
        batting=[
            InningsBattingRecord(
                match_id="m_legacy_001", innings_number=1, team_id="ind", opposition_id="aus",
                player_id="p_bat1", runs=10, is_dismissed=True,
                data_granularity="scorecard_only", source_tag="historical_scorecard",
            )
        ],
        bowling=[
            InningsBowlingRecord(
                match_id="m_legacy_001", innings_number=1, team_id="aus", opposition_id="ind",
                player_id="p_bowl1", runs_conceded=12, wickets=1,
                data_granularity="scorecard_only", source_tag="historical_scorecard",
            )
        ],
    )

    rep1 = _StubIngestor("historical_scorecard", SourcePriority.HISTORICAL_SCORECARD, [sc_bundle]).run(
        duckdb_conn, metadata_session
    )
    assert rep1.matches_added == 1

    # 2. Upgrade the same physical match with Cricsheet ball_by_ball (Priority 1)
    bbb_bundle = _build_ball_by_ball_bundle(match_id="m_cricsheet_new_id", checksum="cs_v1")
    rep2 = _StubIngestor("cricsheet", SourcePriority.CRICSHEET, [bbb_bundle]).run(
        duckdb_conn, metadata_session
    )
    assert rep2.matches_upgraded == 1

    # Canonical match_id ('m_legacy_001') MUST be preserved; granularity upgraded to ball_by_ball!
    row = duckdb_conn.execute(
        "SELECT match_id, data_granularity, primary_source FROM matches"
    ).fetchone()
    assert row == ("m_legacy_001", "ball_by_ball", "cricsheet")
    assert duckdb_conn.execute("SELECT COUNT(*) FROM deliveries WHERE match_id = 'm_legacy_001'").fetchone()[0] == 15
    assert duckdb_conn.execute("SELECT COUNT(*) FROM context_par_batting WHERE match_id = 'm_legacy_001'").fetchone()[0] >= 1

    # 3. Re-running identical Cricsheet bundle is idempotently skipped
    rep3 = _StubIngestor("cricsheet", SourcePriority.CRICSHEET, [bbb_bundle]).run(
        duckdb_conn, metadata_session
    )
    assert rep3.matches_skipped == 1

    # 4. Lower-priority scorecard re-run must NOT downgrade ball_by_ball match
    rep4 = _StubIngestor("historical_scorecard", SourcePriority.HISTORICAL_SCORECARD, [sc_bundle]).run(
        duckdb_conn, metadata_session
    )
    assert rep4.matches_skipped == 1

    assert verify_referential_integrity(duckdb_conn) == []


def test_reconciliation_failure_routes_to_review_queue(
    duckdb_conn: duckdb.DuckDBPyConnection, metadata_session: Session
) -> None:
    _seed_players_and_venue(duckdb_conn)
    bad_bundle = _build_ball_by_ball_bundle(break_total=True)

    # Confirm direct validator rejects it
    res = MatchReconciler().validate(bad_bundle)
    assert res.is_valid is False
    assert any("runs mismatch" in err for err in res.errors)

    # Confirm BaseIngestor blocks write & routes to SQLite review queue
    report = _StubIngestor("charles_davis_pdf", SourcePriority.CHARLES_DAVIS_PDF, [bad_bundle]).run(
        duckdb_conn, metadata_session
    )
    assert report.matches_added == 0
    assert report.queued_reviews == 1
    assert duckdb_conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0] == 0

    reviews = metadata_session.execute(select(ETLReviewItem)).scalars().all()
    runs = metadata_session.execute(select(ETLRun)).scalars().all()
    assert len(reviews) == 1
    assert reviews[0].issue_type == "reconciliation_failure"
    assert len(runs) == 1
    assert runs[0].status == "partial"


def test_cli_init_load_register_and_verify(tmp_path: Path) -> None:
    runner = CliRunner()
    db_file = tmp_path / "cli.duckdb"
    meta_url = f"sqlite:///{(tmp_path / 'cli_meta.sqlite').as_posix()}"

    r1 = runner.invoke(
        cli_app, ["init-db", "--duckdb-path", str(db_file), "--metadata-url", meta_url]
    )
    assert r1.exit_code == 0, r1.output

    people_csv = tmp_path / "people.csv"
    people_csv.write_text(
        "identifier,name,unique_name,key_cricinfo\nba607b88,V Kohli,V Kohli,253802\n",
        encoding="utf-8",
    )
    r2 = runner.invoke(
        cli_app, ["load-register", "--people-csv", str(people_csv), "--duckdb-path", str(db_file)]
    )
    assert r2.exit_code == 0, r2.output
    assert "1 players" in r2.output

    r3 = runner.invoke(cli_app, ["verify", "--duckdb-path", str(db_file)])
    assert r3.exit_code == 0, r3.output
    assert "Referential integrity: OK" in r3.output
