"""Fast bulk ingestor for real Charles Davis Test Match scorecard PDFs (1877–2006).

Links players to canonical Cricsheet IDs whenever available (seamlessly unifying
multi-era careers like Tendulkar, Ponting, Kallis, Warne, McGrath across
scorecard_only pre-2005 Tests and Cricsheet ball_by_ball Tests), deduplicates
against existing ball_by_ball matches by (start_date ± 1 day, teams), and loads
via vectorized DuckDB CSV staging.
"""

from __future__ import annotations

import csv
import tempfile
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import duckdb
from rapidfuzz import fuzz, process

from etl.base import SourcePriority, compute_match_fingerprint
from etl.enrichment import run_post_ingest_enrichment
from etl.entity_resolution.taxonomy import (
    country_to_continent,
    deterministic_id,
    infer_country_from_venue_text,
    normalize_name,
)
from etl.sources.charles_davis.davis_scorecard_parser import parse_davis_scorecard_pdf
from etl.sources.historical_scorecards.parser import overs_text_to_balls


@dataclass(slots=True)
class DavisIngestSummary:
    pdfs_scanned: int = 0
    matches_added: int = 0
    matches_skipped_duplicate: int = 0
    parse_failed: int = 0
    batting_rows: int = 0
    bowling_rows: int = 0


def bulk_ingest_davis_scorecard_dir(
    conn: duckdb.DuckDBPyConnection,
    pdf_dir: str | Path,
) -> DavisIngestSummary:
    """Parse and bulk-ingest all Charles Davis Test scorecard PDFs in pdf_dir."""
    summary = DavisIngestSummary()
    pdf_files = sorted(Path(pdf_dir).glob("*.pdf"))

    # Preload canonical lookup tables for O(1) resolution
    team_map: dict[str, tuple[str, str | None]] = {}
    for tid, tname, tshort, tcountry in conn.execute(
        "SELECT team_id, name, short_name, country FROM teams"
    ).fetchall():
        team_map[normalize_name(tname)] = (tid, tcountry)
        team_map[normalize_name(tshort)] = (tid, tcountry)
        team_map[normalize_name(tid)] = (tid, tcountry)

    # Player lookup: (norm_name, norm_country) -> player_id, plus unambiguous norm_name -> player_id
    # and country-scoped list of Cricsheet canonical names for high-confidence spelling variant matching
    player_by_name_country: dict[tuple[str, str], str] = {}
    player_by_name_all: dict[str, list[str]] = {}
    cricsheet_by_country: dict[str, list[tuple[str, str]]] = {}  # norm_country -> [(norm_name, pid)]
    for pid, name, uname, ctry, cs_id in conn.execute(
        "SELECT player_id, name, unique_name, country_primary, cricsheet_id FROM players"
    ).fetchall():
        nc = normalize_name(ctry) if ctry else ""
        for raw_n in (name, uname):
            if not raw_n:
                continue
            nn = normalize_name(raw_n)
            if not nn:
                continue
            player_by_name_all.setdefault(nn, [])
            if pid not in player_by_name_all[nn]:
                player_by_name_all[nn].append(pid)
            if nc:
                player_by_name_country[(nn, nc)] = pid
                if cs_id:
                    cricsheet_by_country.setdefault(nc, []).append((nn, pid))
    for raw_n, pid in conn.execute("SELECT raw_name, player_id FROM player_aliases").fetchall():
        nn = normalize_name(raw_n)
        if nn:
            player_by_name_all.setdefault(nn, [])
            if pid not in player_by_name_all[nn]:
                player_by_name_all[nn].append(pid)

    fuzzy_cache: dict[tuple[str, str], str | None] = {}

    venue_map: dict[str, tuple[str, str | None, str | None]] = {}
    for vid, vname, vcountry, vcont in conn.execute(
        "SELECT venue_id, name, country, continent FROM venues"
    ).fetchall():
        c_val = None if vcountry == "Unknown" else vcountry
        ct_val = None if vcont == "Unknown" else vcont
        venue_map[normalize_name(vname)] = (vid, c_val, ct_val)
    for raw_v, vid, vcountry, vcont in conn.execute(
        """
        SELECT va.raw_name, v.venue_id, v.country, v.continent
        FROM venue_aliases va JOIN venues v ON va.venue_id = v.venue_id
        """
    ).fetchall():
        c_val = None if vcountry == "Unknown" else vcountry
        ct_val = None if vcont == "Unknown" else vcont
        venue_map[normalize_name(raw_v)] = (vid, c_val, ct_val)

    # Existing Test matches keyed by (start_date, sorted_team_pair) so Cricsheet BBB Tests always win
    existing_test_keys: set[tuple[str, str, str]] = set()
    existing_fps: set[str] = set()
    existing_mids: set[str] = set()
    for mid, fp, fmt, sdt, t1, t2 in conn.execute(
        "SELECT match_id, match_fingerprint, format, start_date, team_1_id, team_2_id FROM matches"
    ).fetchall():
        existing_mids.add(mid)
        existing_fps.add(fp)
        if fmt == "TEST" and sdt is not None:
            ta, tb = sorted((t1, t2))
            for delta in (-1, 0, 1):
                existing_test_keys.add(((sdt + timedelta(days=delta)).isoformat(), ta, tb))

    new_teams: dict[str, tuple] = {}
    new_venues: dict[str, tuple] = {}
    new_players: dict[str, tuple] = {}
    new_series: dict[str, tuple] = {}

    matches_rows: list[tuple] = []
    squads_rows: list[tuple] = []
    innings_rows: list[tuple] = []
    batting_rows: list[tuple] = []
    bowling_rows: list[tuple] = []

    def _resolve_team(name: str) -> tuple[str, str | None]:
        nn = normalize_name(name)
        if nn in team_map:
            return team_map[nn]
        tid = deterministic_id("tm", "international", name)
        short = "".join(w[0] for w in nn.split()[:3]).upper() or nn[:3].upper()
        ctry = name if country_to_continent(name) != "Unknown" else None
        new_teams[tid] = (
            tid, name, short, "international", ctry, country_to_continent(ctry), name, None
        )
        team_map[nn] = (tid, ctry)
        return (tid, ctry)

    def _resolve_venue(raw_v: str, fallback_country: str | None) -> tuple[str, str | None, str | None]:
        nn = normalize_name(raw_v)
        if nn in venue_map:
            return venue_map[nn]
        # Try parenthesized stadium name e.g. "Melbourne (MCG)" -> "MCG" or "Melbourne"
        city, country = infer_country_from_venue_text(raw_v, None)
        if country == "Unknown" and fallback_country:
            country = fallback_country
        continent = country_to_continent(country)
        vid = deterministic_id("vn", raw_v, country)
        new_venues[vid] = (vid, raw_v, city, country, continent, None, None, None, raw_v, None, None)
        c_val = None if country == "Unknown" else country
        ct_val = None if continent == "Unknown" else continent
        venue_map[nn] = (vid, c_val, ct_val)
        return (vid, c_val, ct_val)

    def _resolve_player(raw_name: str, country_hint: str | None) -> str:
        nn = normalize_name(raw_name)
        nc = normalize_name(country_hint) if country_hint else ""
        if nc and (nn, nc) in player_by_name_country:
            return player_by_name_country[(nn, nc)]
        cands = player_by_name_all.get(nn)
        if cands and len(cands) == 1:
            return cands[0]

        # Tier 3.5: High-confidence spelling-variant fuzzy match within same country against
        # Cricsheet canonical players (e.g. 'Salim Malik' -> 'Saleem Malik', 'Javed Miandad', etc.)
        if nc and len(nn) >= 5 and " " in nn:
            cache_key = (nn, nc)
            if cache_key not in fuzzy_cache:
                pool = cricsheet_by_country.get(nc) or []
                matched_pid: str | None = None
                if pool:
                    names_only = [p[0] for p in pool]
                    top = process.extract(nn, names_only, scorer=fuzz.ratio, limit=2)
                    if top and top[0][1] >= 90.0:
                        runner_up = top[1][1] if len(top) > 1 else 0.0
                        if top[0][1] - runner_up >= 5.0 or (len(top) > 1 and pool[top[0][2]][1] == pool[top[1][2]][1]):
                            matched_pid = pool[top[0][2]][1]
                fuzzy_cache[cache_key] = matched_pid
            if fuzzy_cache[cache_key] is not None:
                return fuzzy_cache[cache_key]  # type: ignore[return-value]

        # Deterministic legacy player ID scoped by name + country
        pid = deterministic_id("cd", raw_name, country_hint or "")
        if pid not in new_players:
            new_players[pid] = (
                pid, raw_name, raw_name, None, "UNK", "UNK", "UNK", "UNK",
                country_hint, "male", None, None, None, None, f"cd_{pid}", None,
            )
            player_by_name_all.setdefault(nn, []).append(pid)
            if nc:
                player_by_name_country[(nn, nc)] = pid
        return pid

    for pdf_path in pdf_files:
        summary.pdfs_scanned += 1
        parsed = parse_davis_scorecard_pdf(pdf_path)
        if parsed is None:
            summary.parse_failed += 1
            continue

        t1_id, t1_ctry = _resolve_team(parsed.team_1)
        t2_id, t2_ctry = _resolve_team(parsed.team_2)
        ta, tb = sorted((t1_id, t2_id))
        if (parsed.start_date.isoformat(), ta, tb) in existing_test_keys:
            summary.matches_skipped_duplicate += 1
            continue

        venue_id, host_country, host_continent = _resolve_venue(parsed.venue_raw, t1_ctry)
        fp = compute_match_fingerprint(
            fmt="TEST",
            gender="male",
            start_date=parsed.start_date,
            team_1_id=t1_id,
            team_2_id=t2_id,
            venue_id=venue_id,
        )
        if fp in existing_fps:
            summary.matches_skipped_duplicate += 1
            continue

        match_id = (
            f"cd_test_{parsed.test_number}"
            if parsed.test_number is not None
            else f"cd_{parsed.source_match_id}"
        )
        if match_id in existing_mids:
            summary.matches_skipped_duplicate += 1
            continue

        existing_mids.add(match_id)
        existing_fps.add(fp)
        for delta in (-1, 0, 1):
            existing_test_keys.add(((parsed.start_date + timedelta(days=delta)).isoformat(), ta, tb))

        team_lookup = {
            normalize_name(parsed.team_1): (t1_id, parsed.team_1),
            normalize_name(parsed.team_2): (t2_id, parsed.team_2),
        }

        home_team_id: str | None = None
        is_neutral = False
        if host_country:
            hc_norm = normalize_name(host_country)
            homes = [
                tid
                for tid, c in ((t1_id, t1_ctry), (t2_id, t2_ctry))
                if c and normalize_name(c) == hc_norm
            ]
            if len(homes) == 1:
                home_team_id = homes[0]
            elif len(homes) == 0:
                is_neutral = True

        winner_id: str | None = None
        if parsed.winner and normalize_name(parsed.winner) in team_lookup:
            winner_id = team_lookup[normalize_name(parsed.winner)][0]
        toss_winner_id: str | None = None
        if parsed.toss_winner and normalize_name(parsed.toss_winner) in team_lookup:
            toss_winner_id = team_lookup[normalize_name(parsed.toss_winner)][0]

        series_name = f"{parsed.team_2} in {parsed.team_1} ({parsed.season})"
        series_id = deterministic_id("ser", series_name, parsed.season, "TEST", "male")
        new_series[series_id] = (
            series_id, series_name, series_name, parsed.season, "TEST", "male",
            parsed.start_date.isoformat(), parsed.end_date.isoformat(), host_country, False,
        )

        matches_rows.append(
            (
                match_id, fp, series_id, parsed.match_number_in_series,
                "TEST", "male", series_name,
                parsed.start_date.isoformat(), parsed.end_date.isoformat(),
                parsed.season, parsed.start_date.year, venue_id, host_country, host_continent,
                t1_id, t2_id, home_team_id, is_neutral, "day",
                parsed.balls_per_over, None, toss_winner_id, None,
                winner_id, parsed.result_type, parsed.win_by_runs, parsed.win_by_wickets,
                parsed.win_by_innings, False, False, None,
                "scorecard_only", "charles_davis_pdf", int(SourcePriority.HISTORICAL_SCORECARD),
                parsed.source_match_id, parsed.checksum,
            )
        )

        # Track squads per match
        squad_map: dict[str, list] = {}
        seen_inn_nums: set[int] = set()
        for inn in parsed.innings:
            if inn.innings_number in seen_inn_nums:
                continue
            seen_inn_nums.add(inn.innings_number)
            bat_norm = normalize_name(inn.batting_team)
            bat_tid, bat_tname = team_lookup.get(bat_norm, (t1_id, parsed.team_1))
            bowl_tid = t2_id if bat_tid == t1_id else t1_id
            bowl_tname = parsed.team_2 if bat_tid == t1_id else parsed.team_1

            legal_balls = overs_text_to_balls(inn.overs_text, parsed.balls_per_over)
            innings_rows.append(
                (
                    match_id, inn.innings_number, False, inn.team_innings_index,
                    bat_tid, bowl_tid, inn.total_runs, inn.total_wickets,
                    legal_balls, inn.overs_text, inn.declared, False, inn.all_out,
                    False, None, None, "scorecard_only",
                )
            )

            bat_han = (
                "neutral"
                if (is_neutral or home_team_id is None)
                else ("home" if home_team_id == bat_tid else "away")
            )
            bowl_han = (
                "neutral"
                if (is_neutral or home_team_id is None)
                else ("home" if home_team_id == bowl_tid else "away")
            )
            bat_res = (
                ("won" if winner_id == bat_tid else "lost")
                if parsed.result_type == "win"
                else (
                    "drawn"
                    if parsed.result_type == "draw"
                    else ("tied" if parsed.result_type == "tie" else "no_result")
                )
            )
            bowl_res = (
                ("won" if winner_id == bowl_tid else "lost")
                if parsed.result_type == "win"
                else (
                    "drawn"
                    if parsed.result_type == "draw"
                    else ("tied" if parsed.result_type == "tie" else "no_result")
                )
            )

            seen_bat_pids: set[str] = set()
            for pos, bl in enumerate(inn.batting, start=1):
                pid = _resolve_player(bl.player_name, bat_tname)
                if pid in seen_bat_pids:
                    continue
                seen_bat_pids.add(pid)
                if pid not in squad_map:
                    squad_map[pid] = [bat_tid, bowl_tid, pos, bl.is_captain, bl.is_wicketkeeper, bat_han, bat_res]
                else:
                    if bl.is_captain:
                        squad_map[pid][3] = True
                    if bl.is_wicketkeeper:
                        squad_map[pid][4] = True
                batting_rows.append(
                    (
                        match_id, inn.innings_number, bat_tid, bowl_tid, pid,
                        pos, bl.did_not_bat, bl.runs, bl.balls_faced, bl.minutes,
                        bl.fours, bl.sixes, None, bl.is_dismissed, bl.dismissal_kind,
                        None, None, None, None, "scorecard_only", "charles_davis_pdf",
                    )
                )

            seen_bowl_pids: set[str] = set()
            for bpos, bw in enumerate(inn.bowling, start=1):
                pid = _resolve_player(bw.player_name, bowl_tname)
                if pid in seen_bowl_pids:
                    continue
                seen_bowl_pids.add(pid)
                if pid not in squad_map:
                    squad_map[pid] = [bowl_tid, bat_tid, None, False, False, bowl_han, bowl_res]
                bowling_rows.append(
                    (
                        match_id, inn.innings_number, bowl_tid, bat_tid, pid,
                        bpos, False, bw.overs_text, bw.balls_bowled, bw.maidens,
                        bw.runs_conceded, bw.wickets, bw.wides, bw.noballs,
                        None, None, None, "scorecard_only", "charles_davis_pdf",
                    )
                )

        for pid, (tid, opp, order, is_c, is_w, han, tres) in squad_map.items():
            squads_rows.append(
                (match_id, tid, opp, pid, order, is_c, is_w, False, False, None, han, tres)
            )

        summary.matches_added += 1

    if not matches_rows:
        return summary

    # Bulk stage & commit in a single DuckDB transaction
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        conn.execute("BEGIN TRANSACTION")
        try:
            def _stage_insert(table: str, cols: list[str], rows: list[tuple], on_conflict: str = "") -> None:
                if not rows:
                    return
                f = tmp / f"{table}.csv"
                with f.open("w", encoding="utf-8", newline="") as fh:
                    w = csv.writer(fh)
                    w.writerow(cols)
                    for r in rows:
                        w.writerow(["" if v is None else v for v in r])
                col_s = ", ".join(cols)
                conn.execute(
                    f"INSERT INTO {table} ({col_s}) "
                    f"SELECT {col_s} FROM read_csv('{f.as_posix()}', "
                    f"header=true, nullstr='', all_varchar=false, sample_size=-1) {on_conflict}"
                )

            _stage_insert(
                "teams",
                ["team_id", "name", "short_name", "team_type", "country", "continent", "cricsheet_name", "cricinfo_id"],
                list(new_teams.values()),
                "ON CONFLICT (team_id) DO NOTHING",
            )
            _stage_insert(
                "venues",
                ["venue_id", "name", "city", "country", "continent", "latitude", "longitude", "elevation_m", "cricsheet_name", "cricinfo_id", "cricketarchive_id"],
                list(new_venues.values()),
                "ON CONFLICT (venue_id) DO NOTHING",
            )
            _stage_insert(
                "players",
                ["player_id", "name", "unique_name", "full_name", "batting_hand", "bowling_style", "bowling_category", "bowling_arm", "country_primary", "gender", "dob", "cricsheet_id", "cricinfo_id", "cricketarchive_id", "charles_davis_id", "metadata_json"],
                list(new_players.values()),
                "ON CONFLICT (player_id) DO NOTHING",
            )
            _stage_insert(
                "series",
                ["series_id", "name", "tournament_name", "season", "format", "gender", "start_date", "end_date", "host_country", "is_multilateral"],
                list(new_series.values()),
                "ON CONFLICT (series_id) DO NOTHING",
            )
            _stage_insert(
                "matches",
                [
                    "match_id", "match_fingerprint", "series_id", "match_number_in_series",
                    "format", "gender", "competition_name", "start_date", "end_date",
                    "season", "calendar_year", "venue_id", "host_country", "host_continent",
                    "team_1_id", "team_2_id", "home_team_id", "is_neutral_venue", "day_night",
                    "balls_per_over_default", "overs_limit", "toss_winner_id", "toss_decision",
                    "winner_id", "result_type", "win_by_runs", "win_by_wickets", "win_by_innings",
                    "is_dls", "is_super_over", "player_of_match_id",
                    "data_granularity", "primary_source", "source_priority",
                    "source_match_id", "source_checksum",
                ],
                matches_rows,
            )
            _stage_insert(
                "match_squads",
                [
                    "match_id", "team_id", "opposition_id", "player_id", "batting_order_xi",
                    "is_captain", "is_wicketkeeper", "is_debut_in_format", "is_final_in_format",
                    "player_format_match_seq", "home_away_neutral", "team_result",
                ],
                squads_rows,
            )
            _stage_insert(
                "innings",
                [
                    "match_id", "innings_number", "is_super_over", "team_innings_index",
                    "batting_team_id", "bowling_team_id", "total_runs", "total_wickets",
                    "legal_balls", "overs_bowled_text", "declared", "forfeited", "all_out",
                    "follow_on", "target_runs", "target_overs", "data_granularity",
                ],
                innings_rows,
            )
            _stage_insert(
                "innings_batting",
                [
                    "match_id", "innings_number", "team_id", "opposition_id", "player_id",
                    "batting_position", "did_not_bat", "runs", "balls_faced", "minutes_batted",
                    "fours", "sixes", "dots", "is_dismissed", "dismissal_kind",
                    "bowler_id", "fielder_id", "team_score_at_entry", "team_wickets_at_entry",
                    "data_granularity", "source_tag",
                ],
                batting_rows,
            )
            _stage_insert(
                "innings_bowling",
                [
                    "match_id", "innings_number", "team_id", "opposition_id", "player_id",
                    "bowling_position", "did_not_bowl", "overs_text", "balls_bowled", "maidens",
                    "runs_conceded", "wickets", "wides", "noballs", "dots",
                    "fours_conceded", "sixes_conceded", "data_granularity", "source_tag",
                ],
                bowling_rows,
            )

            # Refresh scorecard_only context_par_batting
            conn.execute("DELETE FROM context_par_batting WHERE phase = 'ALL' AND bowling_category = 'ALL'")
            conn.execute(
                """
                INSERT INTO context_par_batting (
                    match_id, innings_number, phase, bowling_category,
                    total_runs, total_balls, total_dismissals
                )
                SELECT
                    match_id, innings_number, 'ALL', 'ALL',
                    CAST(SUM(runs) AS INTEGER),
                    CAST(SUM(COALESCE(balls_faced, 0)) AS INTEGER),
                    CAST(SUM(CASE WHEN is_dismissed THEN 1 ELSE 0 END) AS INTEGER)
                FROM innings_batting
                WHERE data_granularity = 'scorecard_only' AND NOT did_not_bat
                GROUP BY match_id, innings_number
                """
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise

    summary.batting_rows = len(batting_rows)
    summary.bowling_rows = len(bowling_rows)
    run_post_ingest_enrichment(conn)
    return summary
