"""High-throughput batched DuckDB bulk ingestor for multi-million-row Cricsheet archives.

Uses DuckDB's native parallel CSV reader for staging tables, loading thousands of
matches and millions of ball-by-ball deliveries in seconds while preserving full
match_fingerprint deduplication, universal scorecard rollups, and referential integrity.
"""

from __future__ import annotations

import csv
import hashlib
import json
import tempfile
import zipfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import duckdb

from etl.base import (
    BOWLER_WICKET_KINDS,
    NON_DISMISSAL_WICKET_KINDS,
    SourcePriority,
    compute_delivery_id,
    compute_match_fingerprint,
)
from etl.enrichment import run_post_ingest_enrichment
from etl.entity_resolution.taxonomy import (
    country_to_continent,
    deterministic_id,
    infer_country_from_venue_text,
    normalize_name,
)
from etl.sources.cricsheet.parser import _infer_format, _parse_outcome, _resolve_extra_type
from etl.sources.phase_classifier import classify_phase
from etl.validation.scorecard_rollup import format_overs_text


@dataclass(slots=True)
class BulkIngestSummary:
    files_scanned: int = 0
    matches_added: int = 0
    matches_skipped: int = 0
    deliveries_loaded: int = 0
    errors: int = 0


def bulk_ingest_cricsheet_zips(
    conn: duckdb.DuckDBPyConnection,
    zip_paths: list[Path],
    *,
    batch_matches: int = 1000,
) -> BulkIngestSummary:
    """Bulk-ingest one or more Cricsheet JSON zip archives into DuckDB at maximum speed."""
    summary = BulkIngestSummary()

    # Pre-load canonical entity maps into memory for O(1) resolution
    known_players: set[str] = {
        r[0] for r in conn.execute("SELECT player_id FROM players").fetchall()
    }
    player_alias_map: dict[str, str] = {
        normalize_name(r[0]): r[1]
        for r in conn.execute("SELECT raw_name, player_id FROM player_aliases").fetchall()
    }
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

    team_map: dict[str, tuple[str, str | None]] = {}
    for tid, tname, tshort, tcountry in conn.execute(
        "SELECT team_id, name, short_name, country FROM teams"
    ).fetchall():
        team_map[normalize_name(tname)] = (tid, tcountry)
        team_map[normalize_name(tshort)] = (tid, tcountry)
        team_map[normalize_name(tid)] = (tid, tcountry)

    existing_fps: dict[str, tuple[str, int]] = {
        fp: (mid, int(prio))
        for fp, mid, prio in conn.execute(
            "SELECT match_fingerprint, match_id, source_priority FROM matches"
        ).fetchall()
    }

    new_players: dict[str, tuple] = {}
    new_venues: dict[str, tuple] = {}
    new_teams: dict[str, tuple] = {}
    new_series: dict[str, tuple] = {}

    matches_buf: list[tuple] = []
    squads_buf: list[tuple] = []
    innings_buf: list[tuple] = []
    deliveries_buf: list[tuple] = []
    seen_match_ids: set[str] = {
        r[0] for r in conn.execute("SELECT match_id FROM matches").fetchall()
    }

    def _resolve_team_fast(raw_name: str, team_type: str) -> tuple[str, str | None]:
        norm = normalize_name(raw_name)
        if norm in team_map:
            return team_map[norm]
        tid = deterministic_id("tm", team_type, raw_name)
        short = "".join(w[0] for w in norm.split()[:4]).upper() or norm[:3].upper()
        new_teams[tid] = (tid, raw_name.strip(), short, team_type, None, "Unknown", raw_name.strip(), None)
        team_map[norm] = (tid, None)
        return (tid, None)

    def _resolve_venue_fast(
        raw_venue: str | None, raw_city: str | None
    ) -> tuple[str | None, str | None, str | None]:
        if not raw_venue:
            return (None, None, None)
        norm_v = normalize_name(raw_venue)
        if norm_v in venue_map:
            return venue_map[norm_v]
        if "," in raw_venue:
            short_norm = normalize_name(raw_venue.split(",", 1)[0])
            if short_norm in venue_map:
                return venue_map[short_norm]
        city, country = infer_country_from_venue_text(raw_venue, raw_city)
        continent = country_to_continent(country)
        vid = deterministic_id("vn", raw_venue, city or "", country)
        new_venues[vid] = (vid, raw_venue, city, country, continent, None, None, None, raw_venue, None, None)
        c_val = None if country == "Unknown" else country
        ct_val = None if continent == "Unknown" else continent
        venue_map[norm_v] = (vid, c_val, ct_val)
        return (vid, c_val, ct_val)

    def _resolve_player_fast(raw_name: str, registry: dict[str, str]) -> str:
        cs_id = registry.get(raw_name)
        if cs_id:
            if cs_id not in known_players:
                known_players.add(cs_id)
                new_players[cs_id] = (
                    cs_id, raw_name, raw_name, None, "UNK", "UNK", "UNK", "UNK",
                    None, "UNK", None, cs_id, None, None, None, None,
                )
            return cs_id
        norm = normalize_name(raw_name)
        if norm in player_alias_map:
            return player_alias_map[norm]
        pid = deterministic_id("cw", raw_name)
        if pid not in known_players:
            known_players.add(pid)
            new_players[pid] = (
                pid, raw_name, raw_name, None, "UNK", "UNK", "UNK", "UNK",
                None, "UNK", None, None, None, None, None, None,
            )
        player_alias_map[norm] = pid
        return pid

    def _flush_batch() -> None:
        if not matches_buf:
            return
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            conn.execute("BEGIN TRANSACTION")
            try:
                if new_teams:
                    conn.executemany(
                        """
                        INSERT INTO teams (
                            team_id, name, short_name, team_type, country,
                            continent, cricsheet_name, cricinfo_id
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT (team_id) DO NOTHING
                        """,
                        list(new_teams.values()),
                    )
                    new_teams.clear()

                if new_venues:
                    conn.executemany(
                        """
                        INSERT INTO venues (
                            venue_id, name, city, country, continent, latitude, longitude,
                            elevation_m, cricsheet_name, cricinfo_id, cricketarchive_id
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT (venue_id) DO NOTHING
                        """,
                        list(new_venues.values()),
                    )
                    new_venues.clear()

                if new_players:
                    conn.executemany(
                        """
                        INSERT INTO players (
                            player_id, name, unique_name, full_name,
                            batting_hand, bowling_style, bowling_category, bowling_arm,
                            country_primary, gender, dob, cricsheet_id, cricinfo_id,
                            cricketarchive_id, charles_davis_id, metadata_json
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT (player_id) DO NOTHING
                        """,
                        list(new_players.values()),
                    )
                    new_players.clear()

                if new_series:
                    conn.executemany(
                        """
                        INSERT INTO series (
                            series_id, name, tournament_name, season, format,
                            gender, start_date, end_date, host_country, is_multilateral
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT (series_id) DO NOTHING
                        """,
                        list(new_series.values()),
                    )
                    new_series.clear()

                def _bulk_csv_insert(table: str, cols: list[str], rows: list[tuple]) -> None:
                    if not rows:
                        return
                    csv_file = tmp / f"{table}.csv"
                    with csv_file.open("w", encoding="utf-8", newline="") as fh:
                        w = csv.writer(fh)
                        w.writerow(cols)
                        for r in rows:
                            w.writerow(["" if v is None else v for v in r])
                    col_list = ", ".join(cols)
                    conn.execute(
                        f"INSERT INTO {table} ({col_list}) "
                        f"SELECT {col_list} FROM read_csv('{csv_file.as_posix()}', "
                        f"header=true, nullstr='', all_varchar=false, sample_size=-1)"
                    )

                _bulk_csv_insert(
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
                    matches_buf,
                )
                _bulk_csv_insert(
                    "match_squads",
                    [
                        "match_id", "team_id", "opposition_id", "player_id", "batting_order_xi",
                        "is_captain", "is_wicketkeeper", "is_debut_in_format", "is_final_in_format",
                        "player_format_match_seq", "home_away_neutral", "team_result",
                    ],
                    squads_buf,
                )
                _bulk_csv_insert(
                    "innings",
                    [
                        "match_id", "innings_number", "is_super_over", "team_innings_index",
                        "batting_team_id", "bowling_team_id", "total_runs", "total_wickets",
                        "legal_balls", "overs_bowled_text", "declared", "forfeited", "all_out",
                        "follow_on", "target_runs", "target_overs", "data_granularity",
                    ],
                    innings_buf,
                )
                _bulk_csv_insert(
                    "deliveries",
                    [
                        "delivery_id", "match_id", "innings_number", "is_super_over",
                        "over_number", "ball_in_over", "legal_ball_in_innings", "balls_per_over",
                        "batting_team_id", "bowling_team_id", "batter_id", "non_striker_id",
                        "bowler_id", "runs_batter", "runs_extras", "runs_total", "extra_type",
                        "wides", "noballs", "byes", "legbyes", "penalty",
                        "is_legal_ball", "is_batter_ball_faced",
                        "is_boundary_four", "is_boundary_six",
                        "is_dot_ball_batter", "is_dot_ball_bowler",
                        "is_wicket", "is_bowler_wicket", "wicket_kind",
                        "player_out_id", "fielder_1_id", "fielder_2_id",
                        "team_score_before", "team_wickets_before", "phase",
                        "source_tag", "source_confidence",
                    ],
                    deliveries_buf,
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

        summary.matches_added += len(matches_buf)
        summary.deliveries_loaded += len(deliveries_buf)
        matches_buf.clear()
        squads_buf.clear()
        innings_buf.clear()
        deliveries_buf.clear()

    for zpath in zip_paths:
        if not zpath.exists():
            continue
        with zipfile.ZipFile(zpath, "r") as zf:
            members = sorted(
                n for n in zf.namelist() if n.lower().endswith(".json") and not n.startswith("__")
            )
            for member in members:
                summary.files_scanned += 1
                try:
                    raw_bytes = zf.read(member)
                    data: dict[str, Any] = json.loads(raw_bytes.decode("utf-8"))
                    info = data.get("info") or {}
                    dates_raw = info.get("dates") or []
                    teams_raw = info.get("teams") or []
                    if not dates_raw or len(teams_raw) != 2:
                        summary.errors += 1
                        continue

                    start_dt = date.fromisoformat(str(dates_raw[0])[:10])
                    end_dt = date.fromisoformat(str(dates_raw[-1])[:10])
                    fmt = _infer_format(info)
                    gender = (
                        "female" if str(info.get("gender") or "male").lower() == "female" else "male"
                    )
                    season = str(info.get("season") or start_dt.year)
                    bpo = int(info.get("balls_per_over") or 6)
                    overs_limit = int(info["overs"]) if info.get("overs") is not None else None

                    team_type = (
                        "international"
                        if str(info.get("team_type") or "").lower() == "international"
                        else ("franchise" if fmt == "FRANCHISE_T20" else "domestic")
                    )
                    t1_id, t1_country = _resolve_team_fast(teams_raw[0], team_type)
                    t2_id, t2_country = _resolve_team_fast(teams_raw[1], team_type)
                    team_name_to_id = {teams_raw[0]: t1_id, teams_raw[1]: t2_id}

                    venue_id, host_country, host_continent = _resolve_venue_fast(
                        info.get("venue"), info.get("city")
                    )

                    fp = compute_match_fingerprint(
                        fmt=fmt,
                        gender=gender,
                        start_date=start_dt,
                        team_1_id=t1_id,
                        team_2_id=t2_id,
                        venue_id=venue_id,
                    )
                    if fp in existing_fps:
                        summary.matches_skipped += 1
                        continue

                    source_match_id = Path(member).stem
                    canonical_match_id = f"cs_{source_match_id}"
                    if canonical_match_id in seen_match_ids:
                        summary.matches_skipped += 1
                        continue
                    seen_match_ids.add(canonical_match_id)
                    existing_fps[fp] = (canonical_match_id, int(SourcePriority.CRICSHEET))

                    home_team_id: str | None = None
                    is_neutral = False
                    if host_country:
                        hc_norm = normalize_name(host_country)
                        homes = [
                            tid
                            for tid, c in ((t1_id, t1_country), (t2_id, t2_country))
                            if c and normalize_name(c) == hc_norm
                        ]
                        if len(homes) == 1:
                            home_team_id = homes[0]
                        elif len(homes) == 0:
                            is_neutral = True

                    registry: dict[str, str] = (info.get("registry") or {}).get("people") or {}
                    event = info.get("event") or {}
                    event_name = event.get("name")
                    series_id: str | None = None
                    match_num: int | None = None
                    if event_name:
                        series_id = deterministic_id("ser", str(event_name), season, fmt, gender)
                        new_series[series_id] = (
                            series_id, str(event_name), str(event_name), season, fmt,
                            gender, start_dt.isoformat(), end_dt.isoformat(), host_country, False,
                        )
                        if event.get("match_number") is not None:
                            try:
                                match_num = int(event["match_number"])
                            except (TypeError, ValueError):
                                match_num = None

                    toss = info.get("toss") or {}
                    toss_winner_id = team_name_to_id.get(toss.get("winner"))
                    toss_dec_raw = str(toss.get("decision") or "").strip().lower()
                    toss_decision = toss_dec_raw if toss_dec_raw in {"bat", "field"} else None
                    (
                        winner_id,
                        result_type,
                        win_by_runs,
                        win_by_wickets,
                        win_by_innings,
                        is_dls,
                        is_super_over,
                    ) = _parse_outcome(info.get("outcome") or {}, team_name_to_id)

                    pom_list = info.get("player_of_match") or []
                    pom_id = _resolve_player_fast(pom_list[0], registry) if pom_list else None
                    checksum = hashlib.sha256(raw_bytes).hexdigest()

                    # Deliveries & innings
                    team_inn_counter = {t1_id: 0, t2_id: 0}
                    so_idx = 5
                    local_dels: list[tuple] = []
                    local_inns: list[tuple] = []
                    seen_del_ids: set[int] = set()

                    for idx_i, inn_raw in enumerate(data.get("innings") or [], start=1):
                        inn_is_so = bool(inn_raw.get("super_over", False))
                        if inn_is_so:
                            is_super_over = True
                            inn_num = so_idx
                            so_idx += 1
                        else:
                            inn_num = idx_i

                        bat_tname = str(inn_raw.get("team") or "")
                        bat_tid = team_name_to_id.get(bat_tname) or _resolve_team_fast(
                            bat_tname, team_type
                        )[0]
                        bowl_tid = t2_id if bat_tid == t1_id else t1_id
                        team_inn_counter[bat_tid] = team_inn_counter.get(bat_tid, 0) + 1
                        t_inn_idx = 1 if inn_is_so else team_inn_counter[bat_tid]

                        r_score = 0
                        r_wkts = 0
                        l_balls = 0

                        for ov_obj in inn_raw.get("overs") or []:
                            ov_num = int(ov_obj["over"])
                            phase = classify_phase(fmt, ov_num, is_super_over=inn_is_so)
                            for b_seq, dlv in enumerate(ov_obj.get("deliveries") or [], start=1):
                                did = compute_delivery_id(canonical_match_id, inn_num, ov_num, b_seq)
                                if did in seen_del_ids:
                                    continue
                                seen_del_ids.add(did)

                                bat_id = _resolve_player_fast(str(dlv["batter"]), registry)
                                bowl_id = _resolve_player_fast(str(dlv["bowler"]), registry)
                                ns_raw = dlv.get("non_striker")
                                ns_id = _resolve_player_fast(str(ns_raw), registry) if ns_raw else None

                                runs_obj = dlv.get("runs") or {}
                                rb = int(runs_obj.get("batter", 0))
                                re_ = int(runs_obj.get("extras", 0))
                                rt = int(runs_obj.get("total", rb + re_))
                                non_b = bool(runs_obj.get("non_boundary", False))

                                ex = dlv.get("extras") or {}
                                w = int(ex.get("wides", 0))
                                nb = int(ex.get("noballs", 0))
                                by = int(ex.get("byes", 0))
                                lb = int(ex.get("legbyes", 0))
                                pen = int(ex.get("penalty", 0))
                                comp = w + nb + by + lb + pen
                                if re_ > comp:
                                    pen += re_ - comp

                                is_leg = w == 0 and nb == 0
                                is_fac = w == 0
                                if is_leg:
                                    l_balls += 1
                                bowl_runs = rb + w + nb

                                wkts = dlv.get("wickets") or []
                                is_w = len(wkts) > 0
                                wk_kind: str | None = None
                                p_out: str | None = None
                                f1: str | None = None
                                f2: str | None = None
                                is_bw = False
                                if is_w:
                                    w0 = wkts[0]
                                    wk_kind = str(w0.get("kind") or "").strip().lower() or None
                                    if w0.get("player_out"):
                                        p_out = _resolve_player_fast(str(w0["player_out"]), registry)
                                    is_bw = (wk_kind or "") in BOWLER_WICKET_KINDS
                                    flds = w0.get("fielders") or []
                                    f_res = []
                                    for fo in flds[:2]:
                                        fn = fo.get("name") if isinstance(fo, dict) else str(fo)
                                        if fn:
                                            f_res.append(_resolve_player_fast(str(fn), registry))
                                    if len(f_res) >= 1:
                                        f1 = f_res[0]
                                    if len(f_res) >= 2:
                                        f2 = f_res[1]

                                local_dels.append(
                                    (
                                        did, canonical_match_id, inn_num, inn_is_so,
                                        ov_num, b_seq, l_balls if is_leg else None, bpo,
                                        bat_tid, bowl_tid, bat_id, ns_id, bowl_id,
                                        rb, re_, rt, _resolve_extra_type(w, nb, by, lb, pen),
                                        w, nb, by, lb, pen,
                                        is_leg, is_fac,
                                        (rb == 4 and not non_b), (rb == 6 and not non_b),
                                        (is_fac and rb == 0), (is_leg and bowl_runs == 0),
                                        is_w, is_bw, wk_kind, p_out, f1, f2,
                                        r_score, r_wkts, phase, "cricsheet", 1.0,
                                    )
                                )
                                r_score += rt
                                if is_w and (wk_kind or "") not in NON_DISMISSAL_WICKET_KINDS:
                                    r_wkts += 1

                        tgt = inn_raw.get("target") or {}
                        local_inns.append(
                            (
                                canonical_match_id, inn_num, inn_is_so, t_inn_idx,
                                bat_tid, bowl_tid, r_score, r_wkts, l_balls,
                                format_overs_text(l_balls, bpo),
                                bool(inn_raw.get("declared", False)),
                                bool(inn_raw.get("forfeited", False)),
                                r_wkts >= 10, False,
                                int(tgt["runs"]) if tgt.get("runs") is not None else None,
                                float(tgt["overs"]) if tgt.get("overs") is not None else None,
                                "ball_by_ball",
                            )
                        )

                    # Squads (deduplicated per match_id, player_id)
                    seen_sq: set[str] = set()
                    for tname, pnames in (info.get("players") or {}).items():
                        tid = team_name_to_id.get(tname)
                        if not tid:
                            continue
                        opp = t2_id if tid == t1_id else t1_id
                        han = (
                            "neutral"
                            if (is_neutral or home_team_id is None)
                            else ("home" if home_team_id == tid else "away")
                        )
                        tres = (
                            ("won" if winner_id == tid else "lost")
                            if result_type == "win"
                            else (
                                "drawn"
                                if result_type == "draw"
                                else ("tied" if result_type == "tie" else "no_result")
                            )
                        )
                        for xi, pname in enumerate(pnames, start=1):
                            pid = _resolve_player_fast(str(pname), registry)
                            if pid in seen_sq:
                                continue
                            seen_sq.add(pid)
                            squads_buf.append(
                                (
                                    canonical_match_id, tid, opp, pid, xi,
                                    False, False, False, False, None, han, tres,
                                )
                            )

                    matches_buf.append(
                        (
                            canonical_match_id, fp, series_id, match_num,
                            fmt, gender, str(event_name) if event_name else None,
                            start_dt.isoformat(), end_dt.isoformat(),
                            season, start_dt.year, venue_id, host_country, host_continent,
                            t1_id, t2_id, home_team_id, is_neutral, "day",
                            bpo, overs_limit, toss_winner_id, toss_decision,
                            winner_id, result_type, win_by_runs, win_by_wickets, win_by_innings,
                            is_dls, is_super_over, pom_id,
                            "ball_by_ball", "cricsheet", int(SourcePriority.CRICSHEET),
                            source_match_id, checksum,
                        )
                    )
                    innings_buf.extend(local_inns)
                    deliveries_buf.extend(local_dels)

                    if len(matches_buf) >= batch_matches:
                        _flush_batch()
                except Exception:
                    summary.errors += 1

    _flush_batch()

    # Roll up universal scorecard tables (innings_batting, innings_bowling, innings_fielding)
    # and context_par_batting directly inside DuckDB in vectorized SQL (takes ~1-2 seconds!)
    rebuild_scorecards_from_deliveries_sql(conn)
    run_post_ingest_enrichment(conn)
    return summary


def rebuild_scorecards_from_deliveries_sql(conn: duckdb.DuckDBPyConnection) -> None:
    """Vectorized DuckDB rollup of universal scorecards & context_par for ball_by_ball matches."""
    conn.execute("BEGIN TRANSACTION")
    try:
        # Clear and rebuild ball_by_ball scorecard rows only (preserving scorecard_only matches!)
        conn.execute("DELETE FROM innings_batting WHERE data_granularity = 'ball_by_ball'")
        conn.execute("DELETE FROM innings_bowling WHERE data_granularity = 'ball_by_ball'")
        conn.execute("DELETE FROM innings_fielding WHERE data_granularity = 'ball_by_ball'")

        # 1. innings_batting (strikers + non-strikers who got run out without facing a ball)
        conn.execute(
            """
            INSERT INTO innings_batting (
                match_id, innings_number, team_id, opposition_id, player_id,
                batting_position, did_not_bat, runs, balls_faced, minutes_batted,
                fours, sixes, dots, is_dismissed, dismissal_kind, bowler_id, fielder_id,
                team_score_at_entry, team_wickets_at_entry, data_granularity, source_tag
            )
            WITH appeared AS (
                SELECT match_id, innings_number, batting_team_id AS team_id,
                       bowling_team_id AS opposition_id, batter_id AS player_id,
                       MIN(over_number * 100 + ball_in_over) AS first_seq,
                       MIN(team_score_before) AS entry_score,
                       MIN(team_wickets_before) AS entry_wkts,
                       ANY_VALUE(source_tag) AS source_tag
                FROM deliveries WHERE NOT is_super_over
                GROUP BY match_id, innings_number, batting_team_id, bowling_team_id, batter_id
                UNION
                SELECT match_id, innings_number, batting_team_id, bowling_team_id,
                       player_out_id AS player_id,
                       MIN(over_number * 100 + ball_in_over) AS first_seq,
                       MIN(team_score_before), MIN(team_wickets_before), ANY_VALUE(source_tag)
                FROM deliveries
                WHERE NOT is_super_over AND is_wicket AND player_out_id IS NOT NULL
                GROUP BY match_id, innings_number, batting_team_id, bowling_team_id, player_out_id
            ),
            dedup_appeared AS (
                SELECT match_id, innings_number, ANY_VALUE(team_id) AS team_id,
                       ANY_VALUE(opposition_id) AS opposition_id, player_id,
                       MIN(first_seq) AS first_seq,
                       MIN(entry_score) AS entry_score,
                       MIN(entry_wkts) AS entry_wkts,
                       ANY_VALUE(source_tag) AS source_tag
                FROM appeared
                GROUP BY match_id, innings_number, player_id
            ),
            bat_stats AS (
                SELECT match_id, innings_number, batter_id AS player_id,
                       CAST(SUM(runs_batter) AS INTEGER) AS runs,
                       CAST(SUM(CASE WHEN is_batter_ball_faced THEN 1 ELSE 0 END) AS INTEGER) AS bf,
                       CAST(SUM(CASE WHEN is_boundary_four THEN 1 ELSE 0 END) AS INTEGER) AS fours,
                       CAST(SUM(CASE WHEN is_boundary_six THEN 1 ELSE 0 END) AS INTEGER) AS sixes,
                       CAST(SUM(CASE WHEN is_dot_ball_batter THEN 1 ELSE 0 END) AS INTEGER) AS dots
                FROM deliveries WHERE NOT is_super_over
                GROUP BY match_id, innings_number, batter_id
            ),
            dismissals AS (
                SELECT match_id, innings_number, player_out_id AS player_id,
                       TRUE AS is_dismissed,
                       ANY_VALUE(wicket_kind) AS dismissal_kind,
                       ANY_VALUE(CASE WHEN is_bowler_wicket THEN bowler_id ELSE NULL END) AS bowler_id,
                       ANY_VALUE(fielder_1_id) AS fielder_id
                FROM deliveries
                WHERE NOT is_super_over
                  AND is_wicket
                  AND player_out_id IS NOT NULL
                  AND LOWER(COALESCE(wicket_kind, '')) NOT IN ('retired hurt', 'retired not out')
                GROUP BY match_id, innings_number, player_out_id
            )
            SELECT
                a.match_id, a.innings_number, a.team_id, a.opposition_id, a.player_id,
                CAST(ROW_NUMBER() OVER (
                    PARTITION BY a.match_id, a.innings_number ORDER BY a.first_seq, a.player_id
                ) AS INTEGER) AS batting_position,
                FALSE AS did_not_bat,
                COALESCE(bs.runs, 0),
                COALESCE(bs.bf, 0),
                NULL AS minutes_batted,
                COALESCE(bs.fours, 0),
                COALESCE(bs.sixes, 0),
                COALESCE(bs.dots, 0),
                COALESCE(dis.is_dismissed, FALSE),
                dis.dismissal_kind,
                dis.bowler_id,
                dis.fielder_id,
                a.entry_score,
                a.entry_wkts,
                'ball_by_ball',
                a.source_tag
            FROM dedup_appeared a
            LEFT JOIN bat_stats bs
              ON a.match_id = bs.match_id AND a.innings_number = bs.innings_number AND a.player_id = bs.player_id
            LEFT JOIN dismissals dis
              ON a.match_id = dis.match_id AND a.innings_number = dis.innings_number AND a.player_id = dis.player_id
            """
        )

        # 2. innings_bowling (including exact maidens!)
        conn.execute(
            """
            INSERT INTO innings_bowling (
                match_id, innings_number, team_id, opposition_id, player_id,
                bowling_position, did_not_bowl, overs_text, balls_bowled, maidens,
                runs_conceded, wickets, wides, noballs, dots, fours_conceded, sixes_conceded,
                data_granularity, source_tag
            )
            WITH over_rollup AS (
                SELECT match_id, innings_number, over_number,
                       COUNT(DISTINCT bowler_id) AS n_bowlers,
                       ANY_VALUE(bowler_id) AS bowler_id,
                       MAX(balls_per_over) AS bpo,
                       SUM(CASE WHEN is_legal_ball THEN 1 ELSE 0 END) AS legal_balls,
                       SUM(runs_batter + wides + noballs) AS bowler_runs
                FROM deliveries WHERE NOT is_super_over
                GROUP BY match_id, innings_number, over_number
            ),
            maidens_cte AS (
                SELECT match_id, innings_number, bowler_id,
                       CAST(COUNT(*) AS INTEGER) AS maidens
                FROM over_rollup
                WHERE n_bowlers = 1 AND legal_balls >= bpo AND bowler_runs = 0
                GROUP BY match_id, innings_number, bowler_id
            ),
            bowl_base AS (
                SELECT match_id, innings_number, bowling_team_id AS team_id,
                       batting_team_id AS opposition_id, bowler_id AS player_id,
                       MIN(over_number * 100 + ball_in_over) AS first_seq,
                       MAX(balls_per_over) AS bpo,
                       CAST(SUM(CASE WHEN is_legal_ball THEN 1 ELSE 0 END) AS INTEGER) AS balls_bowled,
                       CAST(SUM(runs_batter + wides + noballs) AS INTEGER) AS runs_conceded,
                       CAST(SUM(CASE WHEN is_bowler_wicket THEN 1 ELSE 0 END) AS INTEGER) AS wickets,
                       CAST(SUM(wides) AS INTEGER) AS wides,
                       CAST(SUM(noballs) AS INTEGER) AS noballs,
                       CAST(SUM(CASE WHEN is_dot_ball_bowler THEN 1 ELSE 0 END) AS INTEGER) AS dots,
                       CAST(SUM(CASE WHEN is_boundary_four THEN 1 ELSE 0 END) AS INTEGER) AS fours_c,
                       CAST(SUM(CASE WHEN is_boundary_six THEN 1 ELSE 0 END) AS INTEGER) AS sixes_c,
                       ANY_VALUE(source_tag) AS source_tag
                FROM deliveries WHERE NOT is_super_over
                GROUP BY match_id, innings_number, bowling_team_id, batting_team_id, bowler_id
            )
            SELECT
                bb.match_id, bb.innings_number, bb.team_id, bb.opposition_id, bb.player_id,
                CAST(ROW_NUMBER() OVER (
                    PARTITION BY bb.match_id, bb.innings_number ORDER BY bb.first_seq, bb.player_id
                ) AS INTEGER) AS bowling_position,
                FALSE AS did_not_bowl,
                CASE
                    WHEN (bb.balls_bowled % bb.bpo) = 0
                    THEN CAST(bb.balls_bowled // bb.bpo AS VARCHAR)
                    ELSE CAST(bb.balls_bowled // bb.bpo AS VARCHAR) || '.' || CAST(bb.balls_bowled % bb.bpo AS VARCHAR)
                END AS overs_text,
                bb.balls_bowled,
                COALESCE(md.maidens, 0) AS maidens,
                bb.runs_conceded, bb.wickets, bb.wides, bb.noballs,
                bb.dots, bb.fours_c, bb.sixes_c,
                'ball_by_ball', bb.source_tag
            FROM bowl_base bb
            LEFT JOIN maidens_cte md
              ON bb.match_id = md.match_id AND bb.innings_number = md.innings_number AND bb.player_id = md.bowler_id
            """
        )

        # 3. innings_fielding
        conn.execute(
            """
            INSERT INTO innings_fielding (
                match_id, innings_number, team_id, opposition_id, player_id,
                catches, catches_wk, stumpings, run_outs_direct, run_outs_assist, data_granularity
            )
            WITH f_events AS (
                SELECT match_id, innings_number, bowling_team_id AS team_id,
                       batting_team_id AS opposition_id,
                       CASE WHEN wicket_kind = 'caught and bowled' THEN bowler_id ELSE fielder_1_id END AS player_id,
                       CASE WHEN wicket_kind IN ('caught', 'caught and bowled') THEN 1 ELSE 0 END AS catches,
                       CASE WHEN wicket_kind = 'stumped' THEN 1 ELSE 0 END AS stumpings,
                       CASE WHEN wicket_kind = 'run out' AND fielder_2_id IS NULL THEN 1 ELSE 0 END AS ro_dir,
                       CASE WHEN wicket_kind = 'run out' AND fielder_2_id IS NOT NULL THEN 1 ELSE 0 END AS ro_ast
                FROM deliveries
                WHERE NOT is_super_over AND is_wicket
                  AND (wicket_kind = 'caught and bowled' OR fielder_1_id IS NOT NULL)
            )
            SELECT match_id, innings_number, ANY_VALUE(team_id), ANY_VALUE(opposition_id), player_id,
                   CAST(SUM(catches) AS INTEGER), 0, CAST(SUM(stumpings) AS INTEGER),
                   CAST(SUM(ro_dir) AS INTEGER), CAST(SUM(ro_ast) AS INTEGER), 'ball_by_ball'
            FROM f_events
            WHERE player_id IS NOT NULL
            GROUP BY match_id, innings_number, player_id
            """
        )

        # 4. context_par_batting (all matches)
        conn.execute("DELETE FROM context_par_batting")
        conn.execute(
            """
            INSERT INTO context_par_batting (
                match_id, innings_number, phase, bowling_category,
                total_runs, total_balls, total_dismissals
            )
            SELECT
                d.match_id,
                d.innings_number,
                COALESCE(d.phase, 'ALL'),
                COALESCE(p.bowling_category, 'UNK'),
                CAST(SUM(d.runs_batter) AS INTEGER),
                CAST(SUM(CASE WHEN d.is_batter_ball_faced THEN 1 ELSE 0 END) AS INTEGER),
                CAST(SUM(
                    CASE WHEN d.is_wicket
                          AND LOWER(COALESCE(d.wicket_kind, '')) NOT IN ('retired hurt', 'retired not out')
                         THEN 1 ELSE 0 END
                ) AS INTEGER)
            FROM deliveries d
            LEFT JOIN players p ON d.bowler_id = p.player_id
            WHERE NOT d.is_super_over
            GROUP BY d.match_id, d.innings_number, COALESCE(d.phase, 'ALL'), COALESCE(p.bowling_category, 'UNK')
            """
        )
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
