"""Idempotent transactional DuckDB writer with source-precedence match upgrades."""

from __future__ import annotations

from typing import Literal

import duckdb

from etl.base import MatchBundle, compute_delivery_id

WriteOutcome = Literal["added", "updated", "upgraded", "skipped"]


class DuckDBWriter:
    """Writes canonical MatchBundle records into DuckDB with strict atomicity.

    Handles:
    - Match deduplication via `match_fingerprint`
    - Source-priority upgrades (e.g., `scorecard_only` -> `ball_by_ball`) while
      preserving the canonical `match_id`
    - Idempotent re-ingestion (skips unchanged checksums; atomically replaces on change)
    - Application-level referential integrity checks before commit
    - Incremental refresh of `context_par_batting` for the affected match
    """

    def __init__(self, conn: duckdb.DuckDBPyConnection) -> None:
        self.conn = conn

    def _check_referenced_entities(self, bundle: MatchBundle) -> None:
        """Verify teams, venue, and players exist before committing a match."""
        team_ids = {bundle.match.team_1_id, bundle.match.team_2_id}
        for tid in (bundle.match.home_team_id, bundle.match.toss_winner_id, bundle.match.winner_id):
            if tid:
                team_ids.add(tid)
        for inn in bundle.innings:
            team_ids.add(inn.batting_team_id)
            team_ids.add(inn.bowling_team_id)

        if team_ids:
            placeholders = ",".join("?" for _ in team_ids)
            found = {
                r[0]
                for r in self.conn.execute(
                    f"SELECT team_id FROM teams WHERE team_id IN ({placeholders})",
                    list(team_ids),
                ).fetchall()
            }
            missing = sorted(team_ids - found)
            if missing:
                raise ValueError(f"Unresolved team_id(s) referenced in MatchBundle: {missing}")

        if bundle.match.venue_id:
            row = self.conn.execute(
                "SELECT 1 FROM venues WHERE venue_id = ?", [bundle.match.venue_id]
            ).fetchone()
            if not row:
                raise ValueError(f"Unresolved venue_id referenced: {bundle.match.venue_id}")

        player_ids: set[str] = set()
        if bundle.match.player_of_match_id:
            player_ids.add(bundle.match.player_of_match_id)
        for s in bundle.squads:
            player_ids.add(s.player_id)
        for b in bundle.batting:
            player_ids.add(b.player_id)
            if b.bowler_id:
                player_ids.add(b.bowler_id)
            if b.fielder_id:
                player_ids.add(b.fielder_id)
        for bw in bundle.bowling:
            player_ids.add(bw.player_id)
        for fl in bundle.fielding:
            player_ids.add(fl.player_id)
        for d in bundle.deliveries:
            player_ids.add(d.batter_id)
            player_ids.add(d.bowler_id)
            if d.non_striker_id:
                player_ids.add(d.non_striker_id)
            if d.player_out_id:
                player_ids.add(d.player_out_id)
            if d.fielder_1_id:
                player_ids.add(d.fielder_1_id)
            if d.fielder_2_id:
                player_ids.add(d.fielder_2_id)

        if player_ids:
            placeholders = ",".join("?" for _ in player_ids)
            found = {
                r[0]
                for r in self.conn.execute(
                    f"SELECT player_id FROM players WHERE player_id IN ({placeholders})",
                    list(player_ids),
                ).fetchall()
            }
            missing = sorted(player_ids - found)
            if missing:
                raise ValueError(f"Unresolved player_id(s) referenced in MatchBundle: {missing}")

    def upsert_bundle(self, bundle: MatchBundle) -> tuple[WriteOutcome, str]:
        """Atomically insert, update, upgrade, or skip a MatchBundle."""
        self._check_referenced_entities(bundle)

        match = bundle.match
        fingerprint = match.resolved_fingerprint()

        existing = self.conn.execute(
            """
            SELECT match_id, source_priority, source_checksum, data_granularity
            FROM matches
            WHERE match_fingerprint = ?
            """,
            [fingerprint],
        ).fetchone()

        outcome: WriteOutcome
        canonical_match_id: str

        if existing is not None:
            ex_id, ex_priority, ex_checksum, ex_granularity = existing
            if match.source_priority > int(ex_priority):
                return ("skipped", str(ex_id))
            if (
                match.source_priority == int(ex_priority)
                and match.source_checksum is not None
                and ex_checksum == match.source_checksum
            ):
                return ("skipped", str(ex_id))

            canonical_match_id = str(ex_id)
            if (
                match.source_priority < int(ex_priority)
                or (ex_granularity == "scorecard_only" and match.data_granularity == "ball_by_ball")
            ):
                outcome = "upgraded"
            else:
                outcome = "updated"
        else:
            canonical_match_id = match.match_id
            outcome = "added"

        self.conn.execute("BEGIN TRANSACTION")
        try:
            # Upsert optional series record
            if bundle.series is not None:
                s = bundle.series
                self.conn.execute(
                    """
                    INSERT INTO series (
                        series_id, name, tournament_name, season, format,
                        gender, start_date, end_date, host_country, is_multilateral
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (series_id) DO UPDATE SET
                        name = EXCLUDED.name,
                        tournament_name = COALESCE(
                            EXCLUDED.tournament_name, series.tournament_name
                        ),
                        start_date = COALESCE(EXCLUDED.start_date, series.start_date),
                        end_date = COALESCE(EXCLUDED.end_date, series.end_date),
                        host_country = COALESCE(EXCLUDED.host_country, series.host_country)
                    """,
                    [
                        s.series_id,
                        s.name,
                        s.tournament_name,
                        s.season,
                        s.format,
                        s.gender,
                        s.start_date,
                        s.end_date,
                        s.host_country,
                        s.is_multilateral,
                    ],
                )

            # Clear previous child rows on update/upgrade
            if outcome in {"updated", "upgraded"}:
                for child_table in (
                    "context_par_batting",
                    "deliveries",
                    "innings_fielding",
                    "innings_bowling",
                    "innings_batting",
                    "innings",
                    "match_squads",
                    "matches",
                ):
                    self.conn.execute(
                        f'DELETE FROM "{child_table}" WHERE match_id = ?', [canonical_match_id]
                    )

            # Insert canonical match record
            self.conn.execute(
                """
                INSERT INTO matches (
                    match_id, match_fingerprint, series_id, match_number_in_series,
                    format, gender, competition_name, start_date, end_date,
                    season, calendar_year, venue_id, host_country, host_continent,
                    team_1_id, team_2_id, home_team_id, is_neutral_venue, day_night,
                    balls_per_over_default, overs_limit, toss_winner_id, toss_decision,
                    winner_id, result_type, win_by_runs, win_by_wickets, win_by_innings,
                    is_dls, is_super_over, player_of_match_id,
                    data_granularity, primary_source, source_priority,
                    source_match_id, source_checksum
                )
                VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                )
                """,
                [
                    canonical_match_id,
                    fingerprint,
                    match.series_id,
                    match.match_number_in_series,
                    match.format,
                    match.gender,
                    match.competition_name,
                    match.start_date,
                    match.end_date,
                    match.season,
                    match.resolved_year(),
                    match.venue_id,
                    match.host_country,
                    match.host_continent,
                    match.team_1_id,
                    match.team_2_id,
                    match.home_team_id,
                    match.is_neutral_venue,
                    match.day_night,
                    match.balls_per_over_default,
                    match.overs_limit,
                    match.toss_winner_id,
                    match.toss_decision,
                    match.winner_id,
                    match.result_type,
                    match.win_by_runs,
                    match.win_by_wickets,
                    match.win_by_innings,
                    match.is_dls,
                    match.is_super_over,
                    match.player_of_match_id,
                    match.data_granularity,
                    match.primary_source,
                    match.source_priority,
                    match.source_match_id,
                    match.source_checksum,
                ],
            )

            if bundle.squads:
                self.conn.executemany(
                    """
                    INSERT INTO match_squads (
                        match_id, team_id, opposition_id, player_id, batting_order_xi,
                        is_captain, is_wicketkeeper, is_debut_in_format, is_final_in_format,
                        player_format_match_seq, home_away_neutral, team_result
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            canonical_match_id,
                            sq.team_id,
                            sq.opposition_id,
                            sq.player_id,
                            sq.batting_order_xi,
                            sq.is_captain,
                            sq.is_wicketkeeper,
                            sq.is_debut_in_format,
                            sq.is_final_in_format,
                            sq.player_format_match_seq,
                            sq.home_away_neutral,
                            sq.team_result,
                        )
                        for sq in bundle.squads
                    ],
                )

            if bundle.innings:
                self.conn.executemany(
                    """
                    INSERT INTO innings (
                        match_id, innings_number, is_super_over, team_innings_index,
                        batting_team_id, bowling_team_id, total_runs, total_wickets,
                        legal_balls, overs_bowled_text, declared, forfeited, all_out,
                        follow_on, target_runs, target_overs, data_granularity
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            canonical_match_id,
                            inn.innings_number,
                            inn.is_super_over,
                            inn.team_innings_index,
                            inn.batting_team_id,
                            inn.bowling_team_id,
                            inn.total_runs,
                            inn.total_wickets,
                            inn.legal_balls,
                            inn.overs_bowled_text,
                            inn.declared,
                            inn.forfeited,
                            inn.all_out,
                            inn.follow_on,
                            inn.target_runs,
                            inn.target_overs,
                            inn.data_granularity,
                        )
                        for inn in bundle.innings
                    ],
                )

            if bundle.batting:
                self.conn.executemany(
                    """
                    INSERT INTO innings_batting (
                        match_id, innings_number, team_id, opposition_id, player_id,
                        batting_position, did_not_bat, runs, balls_faced, minutes_batted,
                        fours, sixes, dots, is_dismissed, dismissal_kind, bowler_id,
                        fielder_id, team_score_at_entry, team_wickets_at_entry,
                        data_granularity, source_tag
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            canonical_match_id,
                            b.innings_number,
                            b.team_id,
                            b.opposition_id,
                            b.player_id,
                            b.batting_position,
                            b.did_not_bat,
                            b.runs,
                            b.balls_faced,
                            b.minutes_batted,
                            b.fours,
                            b.sixes,
                            b.dots,
                            b.is_dismissed,
                            b.dismissal_kind,
                            b.bowler_id,
                            b.fielder_id,
                            b.team_score_at_entry,
                            b.team_wickets_at_entry,
                            b.data_granularity,
                            b.source_tag,
                        )
                        for b in bundle.batting
                    ],
                )

            if bundle.bowling:
                self.conn.executemany(
                    """
                    INSERT INTO innings_bowling (
                        match_id, innings_number, team_id, opposition_id, player_id,
                        bowling_position, did_not_bowl, overs_text, balls_bowled, maidens,
                        runs_conceded, wickets, wides, noballs, dots, fours_conceded,
                        sixes_conceded, data_granularity, source_tag
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            canonical_match_id,
                            bw.innings_number,
                            bw.team_id,
                            bw.opposition_id,
                            bw.player_id,
                            bw.bowling_position,
                            bw.did_not_bowl,
                            bw.overs_text,
                            bw.balls_bowled,
                            bw.maidens,
                            bw.runs_conceded,
                            bw.wickets,
                            bw.wides,
                            bw.noballs,
                            bw.dots,
                            bw.fours_conceded,
                            bw.sixes_conceded,
                            bw.data_granularity,
                            bw.source_tag,
                        )
                        for bw in bundle.bowling
                    ],
                )

            if bundle.fielding:
                self.conn.executemany(
                    """
                    INSERT INTO innings_fielding (
                        match_id, innings_number, team_id, opposition_id, player_id,
                        catches, catches_wk, stumpings, run_outs_direct, run_outs_assist,
                        data_granularity
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            canonical_match_id,
                            fl.innings_number,
                            fl.team_id,
                            fl.opposition_id,
                            fl.player_id,
                            fl.catches,
                            fl.catches_wk,
                            fl.stumpings,
                            fl.run_outs_direct,
                            fl.run_outs_assist,
                            fl.data_granularity,
                        )
                        for fl in bundle.fielding
                    ],
                )

            if bundle.deliveries:
                sorted_deliveries = sorted(
                    bundle.deliveries,
                    key=lambda d: (d.innings_number, d.over_number, d.ball_in_over),
                )
                self.conn.executemany(
                    """
                    INSERT INTO deliveries (
                        delivery_id, match_id, innings_number, is_super_over,
                        over_number, ball_in_over, legal_ball_in_innings, balls_per_over,
                        batting_team_id, bowling_team_id, batter_id, non_striker_id, bowler_id,
                        runs_batter, runs_extras, runs_total, extra_type,
                        wides, noballs, byes, legbyes, penalty,
                        is_legal_ball, is_batter_ball_faced,
                        is_boundary_four, is_boundary_six,
                        is_dot_ball_batter, is_dot_ball_bowler,
                        is_wicket, is_bowler_wicket, wicket_kind,
                        player_out_id, fielder_1_id, fielder_2_id,
                        team_score_before, team_wickets_before, phase,
                        source_tag, source_confidence,
                        pitch_x, pitch_y, release_speed, deviation, swing,
                        impact_x, impact_y, wagon_x, wagon_y,
                        line_bucket, length_bucket, control_flag, win_prob, expected_runs
                    )
                    VALUES (
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                    )
                    """,
                    [
                        (
                            compute_delivery_id(
                                canonical_match_id,
                                d.innings_number,
                                d.over_number,
                                d.ball_in_over,
                            ),
                            canonical_match_id,
                            d.innings_number,
                            d.is_super_over,
                            d.over_number,
                            d.ball_in_over,
                            d.legal_ball_in_innings,
                            d.balls_per_over,
                            d.batting_team_id,
                            d.bowling_team_id,
                            d.batter_id,
                            d.non_striker_id,
                            d.bowler_id,
                            d.runs_batter,
                            d.runs_extras,
                            d.runs_total,
                            d.extra_type,
                            d.wides,
                            d.noballs,
                            d.byes,
                            d.legbyes,
                            d.penalty,
                            d.is_legal_ball,
                            d.is_batter_ball_faced,
                            d.is_boundary_four,
                            d.is_boundary_six,
                            d.is_dot_ball_batter,
                            d.is_dot_ball_bowler,
                            d.is_wicket,
                            d.is_bowler_wicket,
                            d.wicket_kind,
                            d.player_out_id,
                            d.fielder_1_id,
                            d.fielder_2_id,
                            d.team_score_before,
                            d.team_wickets_before,
                            d.phase,
                            d.source_tag,
                            d.source_confidence,
                            d.pitch_x,
                            d.pitch_y,
                            d.release_speed,
                            d.deviation,
                            d.swing,
                            d.impact_x,
                            d.impact_y,
                            d.wagon_x,
                            d.wagon_y,
                            d.line_bucket,
                            d.length_bucket,
                            d.control_flag,
                            d.win_prob,
                            d.expected_runs,
                        )
                        for d in sorted_deliveries
                    ],
                )

            self._refresh_context_par(canonical_match_id, match.data_granularity)
            self.conn.execute("COMMIT")
        except Exception:
            self.conn.execute("ROLLBACK")
            raise

        return (outcome, canonical_match_id)

    def _refresh_context_par(self, match_id: str, data_granularity: str) -> None:
        """Rebuild match-level context_par_batting rows for Phase 4 True Stats."""
        self.conn.execute("DELETE FROM context_par_batting WHERE match_id = ?", [match_id])
        if data_granularity == "ball_by_ball":
            self.conn.execute(
                """
                INSERT INTO context_par_batting (
                    match_id, innings_number, phase, bowling_category,
                    total_runs, total_balls, total_dismissals
                )
                SELECT
                    d.match_id,
                    d.innings_number,
                    COALESCE(d.phase, 'ALL') AS phase,
                    COALESCE(p.bowling_category, 'UNK') AS bowling_category,
                    CAST(SUM(d.runs_batter) AS INTEGER) AS total_runs,
                    CAST(SUM(CASE WHEN d.is_batter_ball_faced THEN 1 ELSE 0 END) AS INTEGER)
                        AS total_balls,
                    CAST(SUM(
                        CASE
                            WHEN d.is_wicket
                             AND LOWER(COALESCE(d.wicket_kind, ''))
                                 NOT IN ('retired hurt', 'retired not out')
                            THEN 1 ELSE 0
                        END
                    ) AS INTEGER) AS total_dismissals
                FROM deliveries d
                LEFT JOIN players p ON d.bowler_id = p.player_id
                WHERE d.match_id = ? AND NOT d.is_super_over
                GROUP BY d.match_id, d.innings_number,
                         COALESCE(d.phase, 'ALL'), COALESCE(p.bowling_category, 'UNK')
                """,
                [match_id],
            )
        else:
            self.conn.execute(
                """
                INSERT INTO context_par_batting (
                    match_id, innings_number, phase, bowling_category,
                    total_runs, total_balls, total_dismissals
                )
                SELECT
                    match_id,
                    innings_number,
                    'ALL' AS phase,
                    'ALL' AS bowling_category,
                    CAST(SUM(runs) AS INTEGER) AS total_runs,
                    CAST(SUM(COALESCE(balls_faced, 0)) AS INTEGER) AS total_balls,
                    CAST(SUM(CASE WHEN is_dismissed THEN 1 ELSE 0 END) AS INTEGER)
                        AS total_dismissals
                FROM innings_batting
                WHERE match_id = ? AND NOT did_not_bat
                GROUP BY match_id, innings_number
                """,
                [match_id],
            )
