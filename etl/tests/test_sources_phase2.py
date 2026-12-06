"""Comprehensive unit & integration tests for Phase 2 multi-source ingestors (Sources A–D)."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import duckdb
import httpx
import pymupdf
from sqlalchemy import select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from backend.app.db.duckdb_client import verify_referential_integrity
from backend.app.db.metadata_db import ETLReviewItem
from etl.cli import app as cli_app
from etl.enrichment import run_post_ingest_enrichment
from etl.sources.afghanistan_backfill.archive_ingestor import AfghanistanArchiveIngestor
from etl.sources.afghanistan_backfill.cricinfo_ingestor import AfghanistanCricinfoIngestor
from etl.sources.charles_davis.pdf_parser import CharlesDavisPDFIngestor, parse_ball_token
from etl.sources.cricsheet.parser import CricsheetIngestor
from etl.sources.historical_scorecards.parser import (
    HistoricalScorecardIngestor,
    overs_text_to_balls,
    parse_dismissal_text,
)


def _sample_cricsheet_match(
    *,
    match_date: str = "2024-06-20",
    teams: list[str] | None = None,
    gender: str = "male",
    venue: str = "Kensington Oval",
    city: str = "Bridgetown",
) -> dict:
    t = teams or ["India", "Afghanistan"]
    return {
        "meta": {"data_version": "1.1.0", "created": "2024-06-21", "revision": 1},
        "info": {
            "balls_per_over": 6,
            "city": city,
            "dates": [match_date],
            "event": {"name": "ICC Men's T20 World Cup", "match_number": 43},
            "gender": gender,
            "match_type": "T20",
            "outcome": {"winner": t[0], "by": {"runs": 5}},
            "overs": 20,
            "player_of_match": ["SA Yadav"],
            "players": {
                t[0]: ["SA Yadav", "V Kohli"],
                t[1]: ["Rashid Khan", "Rahmanullah Gurbaz"],
            },
            "registry": {
                "people": {
                    "SA Yadav": "surya001",
                    "V Kohli": "ba607b88",
                    "Rashid Khan": "b8d490fd",
                    "Rahmanullah Gurbaz": "gurbaz01",
                }
            },
            "season": "2024",
            "team_type": "international",
            "teams": t,
            "toss": {"decision": "bat", "winner": t[0]},
            "venue": venue,
        },
        "innings": [
            {
                "team": t[0],
                "overs": [
                    {
                        "over": 0,
                        "deliveries": [
                            {
                                "batter": "SA Yadav",
                                "bowler": "Rashid Khan",
                                "non_striker": "V Kohli",
                                "runs": {"batter": 4, "extras": 0, "total": 4},
                            },
                            {
                                "batter": "SA Yadav",
                                "bowler": "Rashid Khan",
                                "non_striker": "V Kohli",
                                "runs": {"batter": 6, "extras": 0, "total": 6},
                            },
                            {
                                "batter": "SA Yadav",
                                "bowler": "Rashid Khan",
                                "non_striker": "V Kohli",
                                "runs": {"batter": 0, "extras": 0, "total": 0},
                                "wickets": [{"kind": "bowled", "player_out": "SA Yadav"}],
                            },
                        ],
                    }
                ],
            },
            {
                "team": t[1],
                "overs": [
                    {
                        "over": 0,
                        "deliveries": [
                            {
                                "batter": "Rahmanullah Gurbaz",
                                "bowler": "V Kohli",
                                "non_striker": "Rashid Khan",
                                "runs": {"batter": 4, "extras": 1, "total": 5},
                                "extras": {"noballs": 1},
                            },
                        ],
                    }
                ],
            },
        ],
    }


def _create_pdf_from_lines(pdf_path: Path, lines: list[str]) -> Path:
    doc = pymupdf.open()
    page = doc.new_page()
    y = 50
    for ln in lines:
        page.insert_text((50, y), ln, fontsize=10)
        y += 14
    doc.save(pdf_path)
    doc.close()
    return pdf_path


def test_source_a_cricsheet_zip_and_post_ingest_enrichment(
    duckdb_conn: duckdb.DuckDBPyConnection, metadata_session: Session, tmp_path: Path
) -> None:
    # Pre-seed Kensington Oval so host_country/neutral inference works
    duckdb_conn.execute(
        """
        INSERT INTO venues (venue_id, name, city, country, continent, cricsheet_name)
        VALUES ('vn_kensington', 'Kensington Oval', 'Bridgetown', 'Barbados', 'Americas', 'Kensington Oval')
        """
    )
    zip_path = tmp_path / "t20is_json.zip"
    m1 = _sample_cricsheet_match(match_date="2024-06-20")
    m2 = _sample_cricsheet_match(match_date="2024-06-24", teams=["India", "Australia"])
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("1415743.json", json.dumps(m1))
        zf.writestr("1415751.json", json.dumps(m2))

    report = CricsheetIngestor(zip_path).run(duckdb_conn, metadata_session)
    assert report.matches_added == 2
    assert report.errors == []

    stats = run_post_ingest_enrichment(duckdb_conn)
    assert stats.squad_rows_updated == 8

    # V Kohli played both matches -> match 1 is debut, match 2 is final
    rows = duckdb_conn.execute(
        """
        SELECT m.start_date, s.player_format_match_seq, s.is_debut_in_format,
               s.is_final_in_format, s.home_away_neutral, s.team_result
        FROM match_squads s
        JOIN matches m ON s.match_id = m.match_id
        WHERE s.player_id = 'ba607b88'
        ORDER BY m.start_date
        """
    ).fetchall()
    assert len(rows) == 2
    assert rows[0][1:] == (1, True, False, "neutral", "won")
    assert rows[1][1:] == (2, False, True, "neutral", "won")
    assert verify_referential_integrity(duckdb_conn) == []


def test_source_b_afghanistan_archive_and_cricinfo_backfill(
    duckdb_conn: duckdb.DuckDBPyConnection, metadata_session: Session, tmp_path: Path
) -> None:
    # Seed Rashid Khan with cricinfo_id so Cricinfo objectId resolves directly to canonical ID
    duckdb_conn.execute(
        """
        INSERT INTO players (player_id, name, unique_name, cricsheet_id, cricinfo_id, bowling_style, bowling_category, bowling_arm)
        VALUES ('b8d490fd', 'Rashid Khan', 'Rashid Khan', 'b8d490fd', 793463, 'LB', 'spin', 'right')
        """
    )

    # B1: Archive zip containing 1 AFG Men's, 1 non-AFG Men's, and 1 AFG Women's match
    arch_zip = tmp_path / "pre_nov2024.zip"
    with zipfile.ZipFile(arch_zip, "w") as zf:
        zf.writestr("afg_men.json", json.dumps(_sample_cricsheet_match(match_date="2024-09-18", teams=["Afghanistan", "South Africa"], gender="male")))
        zf.writestr("aus_eng.json", json.dumps(_sample_cricsheet_match(match_date="2024-09-19", teams=["Australia", "England"], gender="male")))
        zf.writestr("afg_w.json", json.dumps(_sample_cricsheet_match(match_date="2024-09-20", teams=["Afghanistan", "Ireland"], gender="female")))

    rep_b1 = AfghanistanArchiveIngestor(arch_zip).run(duckdb_conn, metadata_session)
    assert rep_b1.matches_added == 1  # Only Afghanistan Men's match ingested!

    # B2: Post-Nov 2024 Afghanistan Men's ODI from cached Cricinfo commentary JSON
    ci_dir = tmp_path / "afg_ci"
    ci_dir.mkdir()
    ci_payload = {
        "match": {
            "format": "ODI",
            "gender": "male",
            "startDate": "2024-12-19",
            "season": "2024/25",
            "series": {"name": "Afghanistan tour of Zimbabwe"},
            "ground": {"objectId": 59429, "name": "Harare Sports Club", "city": "Harare", "country": "Zimbabwe"},
            "teams": [
                {"objectId": 40, "name": "Afghanistan"},
                {"objectId": 9, "name": "Zimbabwe"},
            ],
            "toss": {"winnerObjectId": 40, "decision": "bat"},
            "winnerTeamObjectId": 40,
            "resultType": "win",
            "winByRuns": 5,
        },
        "players": [
            {"objectId": 793463, "name": "Rashid Khan", "teamObjectId": 40, "isCaptain": True, "battingOrder": 1},
            {"objectId": 974087, "name": "Rahmanullah Gurbaz", "teamObjectId": 40, "isKeeper": True, "battingOrder": 2},
            {"objectId": 55343, "name": "Sikandar Raza", "teamObjectId": 9, "isCaptain": True, "battingOrder": 1},
        ],
        "innings": [
            {
                "inningNumber": 1,
                "battingTeamObjectId": 40,
                "totalRuns": 11,
                "totalWickets": 1,
                "comments": [
                    {
                        "overNumber": 1, "batsmanPlayerId": 793463, "nonStrikerPlayerId": 974087,
                        "bowlerPlayerId": 55343, "batsmanRuns": 6, "totalRuns": 6,
                        "isSix": True, "speedKph": 89.4, "pitchLine": "stumps", "pitchLength": "full",
                    },
                    {
                        "overNumber": 1, "batsmanPlayerId": 793463, "nonStrikerPlayerId": 974087,
                        "bowlerPlayerId": 55343, "batsmanRuns": 4, "wides": 0, "noballs": 1, "totalRuns": 5,
                        "isFour": True,
                    },
                    {
                        "overNumber": 1, "batsmanPlayerId": 793463, "nonStrikerPlayerId": 974087,
                        "bowlerPlayerId": 55343, "batsmanRuns": 0, "totalRuns": 0,
                        "isWicket": True, "dismissalType": "2", "outPlayerId": 793463,
                    },
                ],
            }
        ],
    }
    (ci_dir / "1457921.json").write_text(json.dumps(ci_payload), encoding="utf-8")

    # Verify HTTP cache helper works with MockTransport too
    mock_transport = httpx.MockTransport(
        lambda req: httpx.Response(200, json={"comments": []})
    )
    with httpx.Client(transport=mock_transport) as mock_client:
        ing = AfghanistanCricinfoIngestor(ci_dir, min_delay_seconds=0.0, client=mock_client)
        cached = ing.fetch_and_cache_commentary(1457900, 1457921, num_innings=1)
        assert cached.exists()
        cached.unlink()  # remove empty mock file before ingesting real fixture

    rep_b2 = AfghanistanCricinfoIngestor(ci_dir).run(duckdb_conn, metadata_session)
    assert rep_b2.matches_added == 1

    # Confirm Rashid Khan resolved to canonical Cricsheet ID 'b8d490fd' & tracking cols preserved
    row = duckdb_conn.execute(
        """
        SELECT d.batter_id, d.release_speed, d.line_bucket, s.is_captain
        FROM deliveries d
        JOIN match_squads s ON d.match_id = s.match_id AND d.batter_id = s.player_id
        WHERE d.source_tag = 'afg_backfill_cricinfo' AND d.runs_batter = 6
        """
    ).fetchone()
    assert row == ("b8d490fd", 89.4, "stumps", True)
    assert verify_referential_integrity(duckdb_conn) == []


def test_source_c_charles_davis_pdf_parser_and_review_queue(
    duckdb_conn: duckdb.DuckDBPyConnection, metadata_session: Session, tmp_path: Path
) -> None:
    assert parse_ball_token("nb+4").runs_batter == 4
    assert parse_ball_token("2wd").wides == 2
    assert parse_ball_token("W(c Marsh)").fielder_name == "Marsh"

    # Valid legacy 8-ball over Test PDF
    valid_pdf = _create_pdf_from_lines(
        tmp_path / "cd_1975_test.pdf",
        [
            "MATCH: Australia v England",
            "FORMAT: TEST",
            "DATE: 1975-01-04",
            "SEASON: 1974/75",
            "VENUE: Sydney Cricket Ground, Australia",
            "BALLS_PER_OVER: 8",
            "WINNER: Australia",
            "INNINGS 1: Australia TOTAL: 15/2",
            "BATTERS: IR Redpath, R Edwards",
            "IN: IM Chappell",
            "IN: GS Chappell",
            "Over 1 (JA Snow): 4 . 1wd 1 2 nb+4 W(c Knott) . 2lb W(b)",
        ],
    )
    # Deliberately broken PDF (unrecognized syntax + bad token -> routes to review queue)
    bad_pdf = _create_pdf_from_lines(
        tmp_path / "cd_broken.pdf",
        [
            "MATCH: Australia v England",
            "FORMAT: TEST",
            "DATE: 1975-01-25",
            "INNINGS 1: Australia TOTAL: 100/1",
            "BATTERS: A, B",
            "Over 1 (Snow): 4 ??? 1",
        ],
    )
    assert bad_pdf.exists()

    report = CharlesDavisPDFIngestor(tmp_path).run(duckdb_conn, metadata_session)
    assert report.matches_added == 1
    assert valid_pdf.exists()

    # Verify 8-ball over deliveries and rolled-up scorecard committed cleanly
    bat_rows = duckdb_conn.execute(
        """
        SELECT p.name, b.runs, b.balls_faced, b.is_dismissed, b.dismissal_kind
        FROM innings_batting b
        JOIN players p ON b.player_id = p.player_id
        WHERE b.source_tag = 'charles_davis_pdf'
        ORDER BY b.batting_position
        """
    ).fetchall()
    # Redpath faced ball 1 (4), ball 2 (.), ball 3 (1wd - not faced), ball 4 (1 -> strike rotates to Edwards)
    # Edwards faced ball 5 (2), ball 6 (nb+4 -> 4 runs, 1 ball), ball 7 (W c Knott -> out for 6)
    # IM Chappell came in, faced ball 8 (.), ball 9 (2lb), ball 10 (W b -> out for 0)
    assert bat_rows[0] == ("IR Redpath", 5, 3, False, None)
    assert bat_rows[1] == ("R Edwards", 6, 3, True, "caught")
    assert bat_rows[2] == ("IM Chappell", 0, 3, True, "bowled")

    # Confirm broken PDF emitted a blocking parse_failure review item
    reviews = metadata_session.execute(select(ETLReviewItem)).scalars().all()
    assert any(r.issue_type == "parse_failure" and "cd_broken.pdf" in r.reference_key for r in reviews)
    assert verify_referential_integrity(duckdb_conn) == []


def test_source_d_historical_scorecards_json_and_html_1877(
    duckdb_conn: duckdb.DuckDBPyConnection, metadata_session: Session, tmp_path: Path
) -> None:
    assert overs_text_to_balls("24.3", balls_per_over=4) == 99
    assert parse_dismissal_text("c Blackham b Shaw") == (True, "caught", "Shaw", "Blackham")
    assert parse_dismissal_text("c & b Ulyett") == (True, "caught and bowled", "Ulyett", "Ulyett")
    assert parse_dismissal_text("retired hurt") == (False, "retired hurt", None, None)

    # 1877 First Ever Test Match (JSON fixture, 4-ball overs!)
    test1_json = {
        "source_match_id": "test_0001_1877",
        "format": "TEST",
        "start_date": "1877-03-15",
        "end_date": "1877-03-19",
        "season": "1876/77",
        "series": "England tour of Australia",
        "match_number_in_series": 1,
        "balls_per_over": 4,
        "team_1": "Australia",
        "team_2": "England",
        "venue": {"name": "Melbourne Cricket Ground", "city": "Melbourne", "country": "Australia"},
        "winner": "Australia",
        "result_type": "win",
        "win_by_runs": 45,
        "innings": [
            {
                "innings_number": 1,
                "batting_team": "Australia",
                "total_runs": 245,
                "total_wickets": 10,
                "overs": "169.3",
                "batting": [
                    {"player": "C Bannerman", "dismissal": "retired hurt", "runs": 165, "fours": 18},
                    {"player": "DW Gregory (c)", "dismissal": "run out (Shaw)", "runs": 1},
                    {"player": "JM Blackham †", "dismissal": "b Shaw", "runs": 17},
                ],
                "bowling": [
                    {"player": "A Shaw", "overs": "55.3", "maidens": 34, "runs_conceded": 51, "wickets": 3},
                    {"player": "J Southerton", "overs": "37", "maidens": 17, "runs_conceded": 61, "wickets": 3},
                ],
            }
        ],
    }
    (tmp_path / "1877_test_1.json").write_text(json.dumps(test1_json), encoding="utf-8")

    # HTML scorecard fixture
    html_doc = """
    <html><body>
    <article data-cricwar-match="true" data-format="TEST" data-start-date="1882-08-28"
             data-season="1882" data-team-1="England" data-team-2="Australia"
             data-venue="Kennington Oval" data-city="London" data-country="England"
             data-bpo="4" data-winner="Australia" data-result="win" data-series="The Ashes 1882">
      <section data-innings="1" data-batting-team="Australia" data-total-runs="63" data-total-wickets="10" data-overs="80">
        <table class="batting"><tbody>
          <tr><td>AC Bannerman</td><td>c Grace b Barlow</td><td>9</td></tr>
          <tr><td>JM Blackham †</td><td>b Peate</td><td>17</td></tr>
        </tbody></table>
        <table class="bowling"><tbody>
          <tr><td>RG Barlow</td><td>31</td><td>22</td><td>19</td><td>5</td></tr>
          <tr><td>E Peate</td><td>38</td><td>24</td><td>31</td><td>4</td></tr>
        </tbody></table>
      </section>
    </article>
    </body></html>
    """
    (tmp_path / "1882_ashes.html").write_text(html_doc, encoding="utf-8")

    report = HistoricalScorecardIngestor(tmp_path).run(duckdb_conn, metadata_session)
    assert report.matches_added == 2
    assert report.errors == []

    # Verify 1877 match granularity, 4-ball over conversion (55.3 * 4 = 223 balls), captain & keeper flags
    m_row = duckdb_conn.execute(
        "SELECT data_granularity, calendar_year, balls_per_over_default FROM matches WHERE match_id = 'hist_test_0001_1877'"
    ).fetchone()
    assert m_row == ("scorecard_only", 1877, 4)

    shaw_balls = duckdb_conn.execute(
        """
        SELECT bw.balls_bowled, bw.wickets FROM innings_bowling bw
        JOIN players p ON bw.player_id = p.player_id
        WHERE bw.match_id = 'hist_test_0001_1877' AND p.name = 'A Shaw'
        """
    ).fetchone()
    assert shaw_balls == (223, 3)

    cap_wk = duckdb_conn.execute(
        """
        SELECT p.name, s.is_captain, s.is_wicketkeeper FROM match_squads s
        JOIN players p ON s.player_id = p.player_id
        WHERE s.match_id = 'hist_test_0001_1877' AND (s.is_captain OR s.is_wicketkeeper)
        ORDER BY p.name
        """
    ).fetchall()
    assert cap_wk == [("DW Gregory", True, False), ("JM Blackham", False, True)]
    assert verify_referential_integrity(duckdb_conn) == []


def test_cli_sync_and_review_list(tmp_path: Path) -> None:
    runner = CliRunner()
    db_file = tmp_path / "sync.duckdb"
    meta_url = f"sqlite:///{(tmp_path / 'sync_meta.sqlite').as_posix()}"

    assert runner.invoke(cli_app, ["init-db", "--duckdb-path", str(db_file), "--metadata-url", meta_url]).exit_code == 0

    cs_file = tmp_path / "1415743.json"
    cs_file.write_text(json.dumps(_sample_cricsheet_match()), encoding="utf-8")

    res = runner.invoke(
        cli_app,
        [
            "sync",
            "--source", "cricsheet",
            "--path", str(cs_file),
            "--duckdb-path", str(db_file),
            "--metadata-url", meta_url,
        ],
    )
    assert res.exit_code == 0, res.output
    assert "added=1" in res.output
    assert "Enrichment complete" in res.output

    rev = runner.invoke(cli_app, ["review-list", "--metadata-url", meta_url])
    assert rev.exit_code == 0
    assert "No pending review items" in rev.output
