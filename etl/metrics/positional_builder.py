"""Vectorized DuckDB builder for Positional Era-Adjusted Batting (PAI) & Bowler Role (BPI) contexts.

Computes:
1. Leave-one-out symmetric +/- 3-year exact-position batting baselines (with +/- 5-year thin-era fallback)
2. Match-par pitch difficulty ridge blending (c_pitch = 18 outs in Tests, 14 in white-ball)
3. Kaplan-Meier survival-adjusted expected runs for not-out innings
4. Trailing 10-year "Present-Day Era" positional & role baselines
5. Analogous leave-one-out +/- 3-year tactical bowling role baselines
"""

from __future__ import annotations

import csv
import tempfile
from dataclasses import dataclass
from pathlib import Path

import duckdb

from etl.metrics.bowling_roles import build_innings_bowling_roles
from etl.metrics.survival import build_km_lookup_rows


@dataclass(slots=True)
class PositionalBuildSummary:
    bowling_roles_classified: int = 0
    batting_ctx_rows: int = 0
    bowling_ctx_rows: int = 0


def build_batting_positional_context(conn: duckdb.DuckDBPyConnection) -> int:
    """Materialize `innings_batting_positional_ctx` across all 1877-present batting innings."""
    km_rows = build_km_lookup_rows(conn)

    conn.execute("BEGIN TRANSACTION")
    try:
        # Stage KM survival curve lookup into a TEMP table via CSV
        conn.execute("DROP TABLE IF EXISTS _km_lookup")
        conn.execute(
            """
            CREATE TEMP TABLE _km_lookup (
                format VARCHAR,
                gender VARCHAR,
                pos_bucket VARCHAR,
                score_r0 INTEGER,
                km_expected DOUBLE
            )
            """
        )
        if km_rows:
            with tempfile.TemporaryDirectory() as tmpdir:
                f = Path(tmpdir) / "km.csv"
                with f.open("w", encoding="utf-8", newline="") as fh:
                    w = csv.writer(fh)
                    w.writerow(["format", "gender", "pos_bucket", "score_r0", "km_expected"])
                    w.writerows(km_rows)
                conn.execute(
                    f"""
                    INSERT INTO _km_lookup
                    SELECT
                        format, gender, pos_bucket,
                        CAST(score_r0 AS INTEGER),
                        CAST(km_expected AS DOUBLE)
                    FROM read_csv('{f.as_posix()}', header=true)
                    """
                )

        conn.execute("DELETE FROM innings_batting_positional_ctx")
        conn.execute(
            """
            INSERT INTO innings_batting_positional_ctx (
                match_id, innings_number, player_id, format, gender,
                batting_position, start_date,
                pos_window_runs, pos_window_outs, pos_window_balls, pos_window_innings,
                mu_pos_avg, mu_pos_sr, mu_pos_rpi,
                match_other_runs, match_other_outs, match_other_balls,
                match_par_avg, match_par_sr,
                pitch_difficulty_factor, blended_expected_avg, blended_expected_sr,
                km_expected_runs_if_not_out,
                modern_pos_avg, modern_pos_sr, modern_pos_rpi
            )
            WITH base AS (
                SELECT
                    b.match_id,
                    b.innings_number,
                    b.player_id,
                    m.format,
                    m.gender,
                    b.batting_position,
                    m.start_date,
                    b.runs AS raw_runs,
                    b.is_dismissed,
                    CAST(b.runs AS DOUBLE) AS runs,
                    CAST(CASE WHEN b.is_dismissed THEN 1 ELSE 0 END AS DOUBLE) AS outs,
                    CAST(COALESCE(b.balls_faced, 0) AS DOUBLE) AS bf,
                    CASE WHEN b.balls_faced IS NOT NULL AND b.balls_faced > 0 THEN 1.0 ELSE 0.0 END AS has_bf,
                    CASE
                        WHEN b.batting_position <= 2 THEN 'openers'
                        WHEN b.batting_position <= 5 THEN 'top_middle'
                        WHEN b.batting_position <= 8 THEN 'lower_middle'
                        ELSE 'tail'
                    END AS pos_bucket
                FROM innings_batting b
                JOIN matches m ON b.match_id = m.match_id
                WHERE NOT b.did_not_bat AND b.batting_position BETWEEN 1 AND 11
            ),
            -- Trailing 10-year "Present-Day Era" anchored to latest match date per format
            format_max_date AS (
                SELECT format, MAX(start_date) AS max_dt
                FROM base
                GROUP BY format
            ),
            modern_pos AS (
                SELECT
                    b.format,
                    b.gender,
                    b.batting_position,
                    SUM(b.runs) / NULLIF(SUM(b.outs), 0) AS modern_pos_avg,
                    (SUM(CASE WHEN b.has_bf = 1 THEN b.runs ELSE 0 END) * 100.0)
                        / NULLIF(SUM(b.bf), 0) AS modern_pos_sr,
                    SUM(b.runs) / NULLIF(COUNT(*), 0) AS modern_pos_rpi
                FROM base b
                JOIN format_max_date fm ON b.format = fm.format
                WHERE b.start_date >= (fm.max_dt - INTERVAL 10 YEAR)
                GROUP BY b.format, b.gender, b.batting_position
            ),
            -- Symmetric +/- 3yr (primary) & +/- 5yr (thin-era fallback) leave-one-out windows
            windowed AS (
                SELECT
                    b.*,
                    -- +/- 3 year exact position (excluding self)
                    SUM(runs) OVER w3_all - SUM(runs) OVER w3_self AS p3_runs,
                    SUM(outs) OVER w3_all - SUM(outs) OVER w3_self AS p3_outs,
                    SUM(CASE WHEN has_bf = 1 THEN runs ELSE 0 END) OVER w3_all
                        - SUM(CASE WHEN has_bf = 1 THEN runs ELSE 0 END) OVER w3_self AS p3_sr_runs,
                    SUM(bf) OVER w3_all - SUM(bf) OVER w3_self AS p3_balls,
                    CAST(COUNT(*) OVER w3_all - COUNT(*) OVER w3_self AS DOUBLE) AS p3_inns,
                    -- +/- 5 year fallback for early 1877-1885 era
                    SUM(runs) OVER w5_all - SUM(runs) OVER w5_self AS p5_runs,
                    SUM(outs) OVER w5_all - SUM(outs) OVER w5_self AS p5_outs,
                    SUM(CASE WHEN has_bf = 1 THEN runs ELSE 0 END) OVER w5_all
                        - SUM(CASE WHEN has_bf = 1 THEN runs ELSE 0 END) OVER w5_self AS p5_sr_runs,
                    SUM(bf) OVER w5_all - SUM(bf) OVER w5_self AS p5_balls,
                    CAST(COUNT(*) OVER w5_all - COUNT(*) OVER w5_self AS DOUBLE) AS p5_inns,
                    -- Global format +/- 3yr overall match average (denominator for pitch difficulty ratio)
                    SUM(runs) OVER w3_fmt / NULLIF(SUM(outs) OVER w3_fmt, 0) AS fmt_era_avg,
                    (SUM(CASE WHEN has_bf = 1 THEN runs ELSE 0 END) OVER w3_fmt * 100.0)
                        / NULLIF(SUM(bf) OVER w3_fmt, 0) AS fmt_era_sr,
                    -- Leave-one-out match peers (all OTHER batters in this exact match)
                    SUM(runs) OVER (PARTITION BY match_id) - SUM(runs) OVER (PARTITION BY match_id, player_id) AS m_other_runs,
                    SUM(outs) OVER (PARTITION BY match_id) - SUM(outs) OVER (PARTITION BY match_id, player_id) AS m_other_outs,
                    SUM(CASE WHEN has_bf = 1 THEN runs ELSE 0 END) OVER (PARTITION BY match_id)
                        - SUM(CASE WHEN has_bf = 1 THEN runs ELSE 0 END) OVER (PARTITION BY match_id, player_id) AS m_other_sr_runs,
                    SUM(bf) OVER (PARTITION BY match_id) - SUM(bf) OVER (PARTITION BY match_id, player_id) AS m_other_balls
                FROM base b
                WINDOW
                    w3_all AS (
                        PARTITION BY format, gender, batting_position
                        ORDER BY start_date
                        RANGE BETWEEN INTERVAL 3 YEAR PRECEDING AND INTERVAL 3 YEAR FOLLOWING
                    ),
                    w3_self AS (
                        PARTITION BY format, gender, batting_position, player_id
                        ORDER BY start_date
                        RANGE BETWEEN INTERVAL 3 YEAR PRECEDING AND INTERVAL 3 YEAR FOLLOWING
                    ),
                    w5_all AS (
                        PARTITION BY format, gender, batting_position
                        ORDER BY start_date
                        RANGE BETWEEN INTERVAL 5 YEAR PRECEDING AND INTERVAL 5 YEAR FOLLOWING
                    ),
                    w5_self AS (
                        PARTITION BY format, gender, batting_position, player_id
                        ORDER BY start_date
                        RANGE BETWEEN INTERVAL 5 YEAR PRECEDING AND INTERVAL 5 YEAR FOLLOWING
                    ),
                    w3_fmt AS (
                        PARTITION BY format, gender
                        ORDER BY start_date
                        RANGE BETWEEN INTERVAL 3 YEAR PRECEDING AND INTERVAL 3 YEAR FOLLOWING
                    )
            ),
            resolved AS (
                SELECT
                    w.*,
                    CASE WHEN w.p3_outs >= 15 THEN w.p3_runs ELSE w.p5_runs END AS eff_runs,
                    CASE WHEN w.p3_outs >= 15 THEN w.p3_outs ELSE w.p5_outs END AS eff_outs,
                    CASE WHEN w.p3_outs >= 15 THEN w.p3_sr_runs ELSE w.p5_sr_runs END AS eff_sr_runs,
                    CASE WHEN w.p3_outs >= 15 THEN w.p3_balls ELSE w.p5_balls END AS eff_balls,
                    CASE WHEN w.p3_outs >= 15 THEN w.p3_inns ELSE w.p5_inns END AS eff_inns,
                    CASE WHEN w.format IN ('TEST', 'FC') THEN 18.0 ELSE 14.0 END AS c_pitch
                FROM windowed w
            ),
            with_factors AS (
                SELECT
                    r.*,
                    COALESCE(r.eff_runs / NULLIF(r.eff_outs, 0), r.fmt_era_avg) AS mu_pos_avg,
                    COALESCE((r.eff_sr_runs * 100.0) / NULLIF(r.eff_balls, 0), r.fmt_era_sr) AS mu_pos_sr,
                    COALESCE(r.eff_runs / NULLIF(r.eff_inns, 0), r.fmt_era_avg) AS mu_pos_rpi,
                    r.m_other_runs / NULLIF(r.m_other_outs, 0) AS match_par_avg,
                    (r.m_other_sr_runs * 100.0) / NULLIF(r.m_other_balls, 0) AS match_par_sr,
                    -- Ridge-shrunk pitch difficulty multiplier (clamped to [0.55, 1.55] for outlier stability)
                    CASE
                        WHEN r.m_other_outs > 0 AND r.fmt_era_avg > 0 THEN
                            LEAST(
                                1.55,
                                GREATEST(
                                    0.55,
                                    (r.m_other_outs * ((r.m_other_runs / r.m_other_outs) / r.fmt_era_avg) + r.c_pitch)
                                    / (r.m_other_outs + r.c_pitch)
                                )
                            )
                        ELSE 1.0
                    END AS pitch_factor,
                    CASE
                        WHEN r.m_other_balls >= 60 AND r.fmt_era_sr > 0 THEN
                            LEAST(
                                1.45,
                                GREATEST(
                                    0.65,
                                    (r.m_other_balls * (((r.m_other_sr_runs * 100.0) / r.m_other_balls) / r.fmt_era_sr) + 300.0)
                                    / (r.m_other_balls + 300.0)
                                )
                            )
                        ELSE 1.0
                    END AS pitch_sr_factor
                FROM resolved r
            )
            SELECT
                wf.match_id,
                wf.innings_number,
                wf.player_id,
                wf.format,
                wf.gender,
                wf.batting_position,
                wf.start_date,
                wf.eff_runs,
                wf.eff_outs,
                wf.eff_balls,
                wf.eff_inns,
                wf.mu_pos_avg,
                wf.mu_pos_sr,
                wf.mu_pos_rpi,
                wf.m_other_runs,
                wf.m_other_outs,
                wf.m_other_balls,
                wf.match_par_avg,
                wf.match_par_sr,
                wf.pitch_factor,
                wf.mu_pos_avg * wf.pitch_factor AS blended_expected_avg,
                wf.mu_pos_sr * wf.pitch_sr_factor AS blended_expected_sr,
                CASE
                    WHEN wf.is_dismissed THEN wf.runs
                    ELSE COALESCE(km.km_expected, wf.runs)
                END AS km_expected_runs_if_not_out,
                COALESCE(mp.modern_pos_avg, wf.mu_pos_avg) AS modern_pos_avg,
                COALESCE(mp.modern_pos_sr, wf.mu_pos_sr) AS modern_pos_sr,
                COALESCE(mp.modern_pos_rpi, wf.mu_pos_rpi) AS modern_pos_rpi
            FROM with_factors wf
            LEFT JOIN modern_pos mp
              ON wf.format = mp.format
             AND wf.gender = mp.gender
             AND wf.batting_position = mp.batting_position
            LEFT JOIN _km_lookup km
              ON wf.format = km.format
             AND wf.gender = km.gender
             AND wf.pos_bucket = km.pos_bucket
             AND wf.raw_runs = km.score_r0
            """
        )
        conn.execute("DROP TABLE IF EXISTS _km_lookup")
        cnt = conn.execute("SELECT COUNT(*) FROM innings_batting_positional_ctx").fetchone()[0]
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return int(cnt)


def build_bowling_role_context(conn: duckdb.DuckDBPyConnection) -> int:
    """Materialize `innings_bowling_role_ctx` across all classified bowling spells."""
    conn.execute("BEGIN TRANSACTION")
    try:
        conn.execute("DELETE FROM innings_bowling_role_ctx")
        conn.execute(
            """
            INSERT INTO innings_bowling_role_ctx (
                match_id, innings_number, player_id, format, gender,
                bowling_role, start_date,
                role_window_runs, role_window_wkts, role_window_balls,
                mu_role_avg, mu_role_econ, mu_role_sr,
                match_other_runs, match_other_wkts, match_other_balls,
                pitch_difficulty_factor,
                blended_expected_avg, blended_expected_econ, blended_expected_sr,
                modern_role_avg, modern_role_econ, modern_role_sr
            )
            WITH base AS (
                SELECT
                    b.match_id,
                    b.innings_number,
                    b.player_id,
                    m.format,
                    m.gender,
                    r.bowling_role,
                    m.start_date,
                    CAST(b.runs_conceded AS DOUBLE) AS runs,
                    CAST(b.wickets AS DOUBLE) AS wkts,
                    CAST(COALESCE(b.balls_bowled, 0) AS DOUBLE) AS balls
                FROM innings_bowling b
                JOIN matches m ON b.match_id = m.match_id
                JOIN innings_bowling_roles r
                  ON b.match_id = r.match_id
                 AND b.innings_number = r.innings_number
                 AND b.player_id = r.player_id
                WHERE NOT b.did_not_bowl AND COALESCE(b.balls_bowled, 0) > 0
            ),
            format_max_date AS (
                SELECT format, MAX(start_date) AS max_dt
                FROM base
                GROUP BY format
            ),
            modern_role AS (
                SELECT
                    b.format,
                    b.gender,
                    b.bowling_role,
                    SUM(b.runs) / NULLIF(SUM(b.wkts), 0) AS modern_role_avg,
                    (SUM(b.runs) * 6.0) / NULLIF(SUM(b.balls), 0) AS modern_role_econ,
                    SUM(b.balls) / NULLIF(SUM(b.wkts), 0) AS modern_role_sr
                FROM base b
                JOIN format_max_date fm ON b.format = fm.format
                WHERE b.start_date >= (fm.max_dt - INTERVAL 10 YEAR)
                GROUP BY b.format, b.gender, b.bowling_role
            ),
            windowed AS (
                SELECT
                    b.*,
                    SUM(runs) OVER w3_all - SUM(runs) OVER w3_self AS r3_runs,
                    SUM(wkts) OVER w3_all - SUM(wkts) OVER w3_self AS r3_wkts,
                    SUM(balls) OVER w3_all - SUM(balls) OVER w3_self AS r3_balls,
                    SUM(runs) OVER w5_all - SUM(runs) OVER w5_self AS r5_runs,
                    SUM(wkts) OVER w5_all - SUM(wkts) OVER w5_self AS r5_wkts,
                    SUM(balls) OVER w5_all - SUM(balls) OVER w5_self AS r5_balls,
                    SUM(runs) OVER w3_fmt / NULLIF(SUM(wkts) OVER w3_fmt, 0) AS fmt_era_avg,
                    (SUM(runs) OVER w3_fmt * 6.0) / NULLIF(SUM(balls) OVER w3_fmt, 0) AS fmt_era_econ,
                    SUM(balls) OVER w3_fmt / NULLIF(SUM(wkts) OVER w3_fmt, 0) AS fmt_era_sr,
                    SUM(runs) OVER (PARTITION BY match_id) - SUM(runs) OVER (PARTITION BY match_id, player_id) AS m_other_runs,
                    SUM(wkts) OVER (PARTITION BY match_id) - SUM(wkts) OVER (PARTITION BY match_id, player_id) AS m_other_wkts,
                    SUM(balls) OVER (PARTITION BY match_id) - SUM(balls) OVER (PARTITION BY match_id, player_id) AS m_other_balls
                FROM base b
                WINDOW
                    w3_all AS (
                        PARTITION BY format, gender, bowling_role
                        ORDER BY start_date
                        RANGE BETWEEN INTERVAL 3 YEAR PRECEDING AND INTERVAL 3 YEAR FOLLOWING
                    ),
                    w3_self AS (
                        PARTITION BY format, gender, bowling_role, player_id
                        ORDER BY start_date
                        RANGE BETWEEN INTERVAL 3 YEAR PRECEDING AND INTERVAL 3 YEAR FOLLOWING
                    ),
                    w5_all AS (
                        PARTITION BY format, gender, bowling_role
                        ORDER BY start_date
                        RANGE BETWEEN INTERVAL 5 YEAR PRECEDING AND INTERVAL 5 YEAR FOLLOWING
                    ),
                    w5_self AS (
                        PARTITION BY format, gender, bowling_role, player_id
                        ORDER BY start_date
                        RANGE BETWEEN INTERVAL 5 YEAR PRECEDING AND INTERVAL 5 YEAR FOLLOWING
                    ),
                    w3_fmt AS (
                        PARTITION BY format, gender
                        ORDER BY start_date
                        RANGE BETWEEN INTERVAL 3 YEAR PRECEDING AND INTERVAL 3 YEAR FOLLOWING
                    )
            ),
            resolved AS (
                SELECT
                    w.*,
                    CASE WHEN w.r3_wkts >= 15 THEN w.r3_runs ELSE w.r5_runs END AS eff_runs,
                    CASE WHEN w.r3_wkts >= 15 THEN w.r3_wkts ELSE w.r5_wkts END AS eff_wkts,
                    CASE WHEN w.r3_wkts >= 15 THEN w.r3_balls ELSE w.r5_balls END AS eff_balls,
                    CASE WHEN w.format IN ('TEST', 'FC') THEN 18.0 ELSE 14.0 END AS c_pitch
                FROM windowed w
            ),
            with_factors AS (
                SELECT
                    r.*,
                    COALESCE(r.eff_runs / NULLIF(r.eff_wkts, 0), r.fmt_era_avg) AS mu_role_avg,
                    COALESCE((r.eff_runs * 6.0) / NULLIF(r.eff_balls, 0), r.fmt_era_econ) AS mu_role_econ,
                    COALESCE(r.eff_balls / NULLIF(r.eff_wkts, 0), r.fmt_era_sr) AS mu_role_sr,
                    CASE
                        WHEN r.m_other_wkts > 0 AND r.fmt_era_avg > 0 THEN
                            LEAST(
                                1.55,
                                GREATEST(
                                    0.55,
                                    (r.m_other_wkts * ((r.m_other_runs / r.m_other_wkts) / r.fmt_era_avg) + r.c_pitch)
                                    / (r.m_other_wkts + r.c_pitch)
                                )
                            )
                        ELSE 1.0
                    END AS pitch_avg_factor,
                    CASE
                        WHEN r.m_other_balls >= 60 AND r.fmt_era_econ > 0 THEN
                            LEAST(
                                1.45,
                                GREATEST(
                                    0.65,
                                    (r.m_other_balls * (((r.m_other_runs * 6.0) / r.m_other_balls) / r.fmt_era_econ) + 300.0)
                                    / (r.m_other_balls + 300.0)
                                )
                            )
                        ELSE 1.0
                    END AS pitch_econ_factor
                FROM resolved r
            )
            SELECT
                wf.match_id,
                wf.innings_number,
                wf.player_id,
                wf.format,
                wf.gender,
                wf.bowling_role,
                wf.start_date,
                wf.eff_runs,
                wf.eff_wkts,
                wf.eff_balls,
                wf.mu_role_avg,
                wf.mu_role_econ,
                wf.mu_role_sr,
                wf.m_other_runs,
                wf.m_other_wkts,
                wf.m_other_balls,
                wf.pitch_avg_factor,
                wf.mu_role_avg * wf.pitch_avg_factor AS blended_expected_avg,
                wf.mu_role_econ * wf.pitch_econ_factor AS blended_expected_econ,
                wf.mu_role_sr * wf.pitch_avg_factor AS blended_expected_sr,
                COALESCE(mr.modern_role_avg, wf.mu_role_avg) AS modern_role_avg,
                COALESCE(mr.modern_role_econ, wf.mu_role_econ) AS modern_role_econ,
                COALESCE(mr.modern_role_sr, wf.mu_role_sr) AS modern_role_sr
            FROM with_factors wf
            LEFT JOIN modern_role mr
              ON wf.format = mr.format
             AND wf.gender = mr.gender
             AND wf.bowling_role = mr.bowling_role
            """
        )
        cnt = conn.execute("SELECT COUNT(*) FROM innings_bowling_role_ctx").fetchone()[0]
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return int(cnt)


def run_positional_metrics_pipeline(conn: duckdb.DuckDBPyConnection) -> PositionalBuildSummary:
    """Execute full Modules 1 & 2 pipeline: Bowling Roles -> Batting Context -> Bowling Context."""
    roles = build_innings_bowling_roles(conn)
    bat_ctx = build_batting_positional_context(conn)
    bowl_ctx = build_bowling_role_context(conn)
    return PositionalBuildSummary(
        bowling_roles_classified=roles,
        batting_ctx_rows=bat_ctx,
        bowling_ctx_rows=bowl_ctx,
    )
