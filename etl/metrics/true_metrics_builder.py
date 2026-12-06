"""Vectorized DuckDB builder for Match Pitch Factors & Delivery-Level True Baselines."""

from __future__ import annotations

from dataclasses import dataclass

import duckdb


@dataclass(slots=True)
class TrueMetricsBuildSummary:
    match_pitch_rows: int = 0
    true_baseline_cells: int = 0


def build_match_pitch_factors(conn: duckdb.DuckDBPyConnection) -> int:
    """Compute per-match ridge-shrunk scoring/wicket/boundary/dot pitch multipliers."""
    conn.execute("BEGIN TRANSACTION")
    try:
        conn.execute("DELETE FROM match_pitch_factors")
        conn.execute(
            """
            INSERT INTO match_pitch_factors (
                match_id, format, gender, calendar_year, match_balls,
                pitch_rpb_factor, pitch_wkt_factor, pitch_bdry_factor,
                pitch_dot_factor, pitch_rpi_factor
            )
            WITH m_stats AS (
                SELECT
                    d.match_id,
                    m.format,
                    m.gender,
                    m.calendar_year,
                    CAST(SUM(CASE WHEN d.is_batter_ball_faced THEN 1 ELSE 0 END) AS DOUBLE) AS bf,
                    CAST(SUM(CASE WHEN d.is_legal_ball THEN 1 ELSE 0 END) AS DOUBLE) AS legal_balls,
                    CAST(COALESCE(SUM(d.runs_batter), 0) AS DOUBLE) AS runs_bat,
                    CAST(SUM(CASE WHEN d.is_wicket AND d.player_out_id = d.batter_id
                        AND LOWER(COALESCE(d.wicket_kind, '')) NOT IN ('retired hurt', 'retired not out')
                        THEN 1 ELSE 0 END) AS DOUBLE) AS dis,
                    CAST(SUM(CASE WHEN d.is_boundary_four OR d.is_boundary_six THEN 1 ELSE 0 END) AS DOUBLE) AS bdry,
                    CAST(SUM(CASE WHEN d.is_dot_ball_batter THEN 1 ELSE 0 END) AS DOUBLE) AS dots
                FROM deliveries d
                JOIN matches m ON d.match_id = m.match_id
                WHERE NOT d.is_super_over
                GROUP BY d.match_id, m.format, m.gender, m.calendar_year
            ),
            windowed AS (
                SELECT
                    ms.*,
                    SUM(runs_bat) OVER w3 / NULLIF(SUM(bf) OVER w3, 0) AS era_rpb,
                    SUM(dis) OVER w3 / NULLIF(SUM(bf) OVER w3, 0) AS era_wkt,
                    SUM(bdry) OVER w3 / NULLIF(SUM(bf) OVER w3, 0) AS era_bdry,
                    SUM(dots) OVER w3 / NULLIF(SUM(bf) OVER w3, 0) AS era_dot,
                    SUM(runs_bat) OVER w3 / NULLIF(SUM(dis) OVER w3, 0) AS era_avg
                FROM m_stats ms
                WINDOW w3 AS (
                    PARTITION BY format, gender
                    ORDER BY calendar_year
                    RANGE BETWEEN 3 PRECEDING AND 3 FOLLOWING
                )
            )
            SELECT
                match_id,
                format,
                gender,
                calendar_year,
                CAST(bf AS INTEGER) AS match_balls,
                CASE
                    WHEN bf >= 30 AND era_rpb > 0 THEN
                        LEAST(1.45, GREATEST(0.65, ((bf * ((runs_bat / bf) / era_rpb)) + 300.0) / (bf + 300.0)))
                    ELSE 1.0
                END AS pitch_rpb_factor,
                CASE
                    WHEN bf >= 30 AND era_wkt > 0 THEN
                        LEAST(1.45, GREATEST(0.65, ((bf * ((dis / bf) / era_wkt)) + 300.0) / (bf + 300.0)))
                    ELSE 1.0
                END AS pitch_wkt_factor,
                CASE
                    WHEN bf >= 30 AND era_bdry > 0 THEN
                        LEAST(1.45, GREATEST(0.65, ((bf * ((bdry / bf) / era_bdry)) + 300.0) / (bf + 300.0)))
                    ELSE 1.0
                END AS pitch_bdry_factor,
                CASE
                    WHEN bf >= 30 AND era_dot > 0 THEN
                        LEAST(1.45, GREATEST(0.65, ((bf * ((dots / bf) / era_dot)) + 300.0) / (bf + 300.0)))
                    ELSE 1.0
                END AS pitch_dot_factor,
                CASE
                    WHEN dis >= 4 AND era_avg > 0 THEN
                        LEAST(1.55, GREATEST(0.55, ((dis * ((runs_bat / dis) / era_avg)) + 16.0) / (dis + 16.0)))
                    ELSE 1.0
                END AS pitch_rpi_factor
            FROM windowed
            """
        )
        cnt = conn.execute("SELECT COUNT(*) FROM match_pitch_factors").fetchone()[0]
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return int(cnt)


def build_true_context_baselines(conn: duckdb.DuckDBPyConnection) -> int:
    """Materialize rolling +/-3yr & trailing 10yr Modern baselines per context cell."""
    conn.execute("BEGIN TRANSACTION")
    try:
        conn.execute("DELETE FROM true_context_baselines")
        conn.execute(
            """
            INSERT INTO true_context_baselines (
                format, gender, calendar_year, innings_bucket, bowler_cat, phase_group,
                window_balls,
                mu_rpb, mu_bowl_rpb, mu_wkt_prob, mu_bowl_wkt_prob,
                mu_bdry_prob, mu_dot_prob, mu_bowl_dot_prob,
                mu_phase_rpi, mu_inn_rpi,
                mod_rpb, mod_bowl_rpb, mod_wkt_prob, mod_bowl_wkt_prob,
                mod_bdry_prob, mod_dot_prob, mod_bowl_dot_prob,
                mod_phase_rpi, mod_inn_rpi
            )
            WITH cell_year AS (
                SELECT
                    m.format,
                    m.gender,
                    m.calendar_year,
                    LEAST(d.innings_number, 4) AS innings_bucket,
                    COALESCE(bowl_p.bowling_category, 'unknown') AS bowler_cat,
                    dp.phase_group,
                    CAST(SUM(CASE WHEN d.is_batter_ball_faced THEN 1 ELSE 0 END) AS DOUBLE) AS bf,
                    CAST(SUM(CASE WHEN d.is_legal_ball THEN 1 ELSE 0 END) AS DOUBLE) AS legal,
                    CAST(COALESCE(SUM(d.runs_batter), 0) AS DOUBLE) AS runs_bat,
                    CAST(COALESCE(SUM(d.runs_batter + d.wides + d.noballs), 0) AS DOUBLE) AS runs_conc,
                    CAST(SUM(CASE WHEN d.is_wicket AND d.player_out_id = d.batter_id
                        AND LOWER(COALESCE(d.wicket_kind, '')) NOT IN ('retired hurt', 'retired not out')
                        THEN 1 ELSE 0 END) AS DOUBLE) AS bat_dis,
                    CAST(SUM(CASE WHEN d.is_bowler_wicket THEN 1 ELSE 0 END) AS DOUBLE) AS bowl_wkts,
                    CAST(SUM(CASE WHEN d.is_boundary_four OR d.is_boundary_six THEN 1 ELSE 0 END) AS DOUBLE) AS bdry,
                    CAST(SUM(CASE WHEN d.is_dot_ball_batter THEN 1 ELSE 0 END) AS DOUBLE) AS dots_bat,
                    CAST(SUM(CASE WHEN d.is_dot_ball_bowler THEN 1 ELSE 0 END) AS DOUBLE) AS dots_bowl,
                    CAST(COUNT(DISTINCT d.match_id || ':' || CAST(d.innings_number AS VARCHAR) || ':' || d.batter_id) AS DOUBLE) AS phase_apps
                FROM deliveries d
                JOIN matches m ON d.match_id = m.match_id
                JOIN delivery_phases dp ON d.delivery_id = dp.delivery_id
                LEFT JOIN players bowl_p ON d.bowler_id = bowl_p.player_id
                WHERE NOT d.is_super_over
                GROUP BY
                    m.format, m.gender, m.calendar_year,
                    LEAST(d.innings_number, 4),
                    COALESCE(bowl_p.bowling_category, 'unknown'),
                    dp.phase_group
            ),
            -- Full batting innings RPI by (format, gender, year, innings_bucket)
            inn_year AS (
                SELECT
                    m.format,
                    m.gender,
                    m.calendar_year,
                    LEAST(b.innings_number, 4) AS innings_bucket,
                    CAST(COALESCE(SUM(b.runs), 0) AS DOUBLE) AS inn_runs,
                    CAST(COUNT(*) AS DOUBLE) AS inn_cnt
                FROM innings_batting b
                JOIN matches m ON b.match_id = m.match_id
                WHERE NOT b.did_not_bat
                GROUP BY m.format, m.gender, m.calendar_year, LEAST(b.innings_number, 4)
            ),
            inn_windowed AS (
                SELECT
                    format,
                    gender,
                    calendar_year,
                    innings_bucket,
                    COALESCE(
                        SUM(inn_runs) OVER w3_inn / NULLIF(SUM(inn_cnt) OVER w3_inn, 0),
                        22.0
                    ) AS w_inn_rpi
                FROM inn_year
                WINDOW w3_inn AS (
                    PARTITION BY format, gender, innings_bucket
                    ORDER BY calendar_year
                    RANGE BETWEEN 3 PRECEDING AND 3 FOLLOWING
                )
            ),
            -- Distinct (format, gender, year, phase_group) aggregation for thin-cell fallback
            phase_year AS (
                SELECT
                    format, gender, calendar_year, phase_group,
                    SUM(bf) AS p_bf, SUM(legal) AS p_legal,
                    SUM(runs_bat) AS p_runs_bat, SUM(runs_conc) AS p_runs_conc,
                    SUM(bat_dis) AS p_bat_dis, SUM(bowl_wkts) AS p_bowl_wkts,
                    SUM(bdry) AS p_bdry, SUM(dots_bat) AS p_dots_bat,
                    SUM(dots_bowl) AS p_dots_bowl, SUM(phase_apps) AS p_apps
                FROM cell_year
                GROUP BY format, gender, calendar_year, phase_group
            ),
            phase_windowed AS (
                SELECT
                    format, gender, calendar_year, phase_group,
                    SUM(p_bf) OVER wp AS pw_bf,
                    SUM(p_legal) OVER wp AS pw_legal,
                    SUM(p_runs_bat) OVER wp AS pw_runs_bat,
                    SUM(p_runs_conc) OVER wp AS pw_runs_conc,
                    SUM(p_bat_dis) OVER wp AS pw_bat_dis,
                    SUM(p_bowl_wkts) OVER wp AS pw_bowl_wkts,
                    SUM(p_bdry) OVER wp AS pw_bdry,
                    SUM(p_dots_bat) OVER wp AS pw_dots_bat,
                    SUM(p_dots_bowl) OVER wp AS pw_dots_bowl,
                    SUM(p_apps) OVER wp AS pw_apps
                FROM phase_year
                WINDOW wp AS (
                    PARTITION BY format, gender, phase_group
                    ORDER BY calendar_year
                    RANGE BETWEEN 3 PRECEDING AND 3 FOLLOWING
                )
            ),
            fmt_year AS (
                SELECT
                    format, gender, calendar_year,
                    SUM(bf) AS f_bf, SUM(legal) AS f_legal,
                    SUM(runs_bat) AS f_runs_bat, SUM(runs_conc) AS f_runs_conc,
                    SUM(bat_dis) AS f_bat_dis, SUM(bowl_wkts) AS f_bowl_wkts,
                    SUM(bdry) AS f_bdry, SUM(dots_bat) AS f_dots_bat,
                    SUM(dots_bowl) AS f_dots_bowl, SUM(phase_apps) AS f_apps
                FROM cell_year
                GROUP BY format, gender, calendar_year
            ),
            fmt_windowed AS (
                SELECT
                    format, gender, calendar_year,
                    SUM(f_bf) OVER wf AS fw_bf,
                    SUM(f_legal) OVER wf AS fw_legal,
                    SUM(f_runs_bat) OVER wf AS fw_runs_bat,
                    SUM(f_runs_conc) OVER wf AS fw_runs_conc,
                    SUM(f_bat_dis) OVER wf AS fw_bat_dis,
                    SUM(f_bowl_wkts) OVER wf AS fw_bowl_wkts,
                    SUM(f_bdry) OVER wf AS fw_bdry,
                    SUM(f_dots_bat) OVER wf AS fw_dots_bat,
                    SUM(f_dots_bowl) OVER wf AS fw_dots_bowl,
                    SUM(f_apps) OVER wf AS fw_apps
                FROM fmt_year
                WINDOW wf AS (
                    PARTITION BY format, gender
                    ORDER BY calendar_year
                    RANGE BETWEEN 3 PRECEDING AND 3 FOLLOWING
                )
            ),
            fmt_max AS (
                SELECT format, MAX(calendar_year) AS max_yr
                FROM cell_year
                GROUP BY format
            ),
            modern_cells AS (
                SELECT
                    cy.format, cy.gender, cy.innings_bucket, cy.bowler_cat, cy.phase_group,
                    SUM(cy.runs_bat) / NULLIF(SUM(cy.bf), 0) AS mod_rpb,
                    SUM(cy.runs_conc) / NULLIF(SUM(cy.legal), 0) AS mod_bowl_rpb,
                    SUM(cy.bat_dis) / NULLIF(SUM(cy.bf), 0) AS mod_wkt_prob,
                    SUM(cy.bowl_wkts) / NULLIF(SUM(cy.legal), 0) AS mod_bowl_wkt_prob,
                    SUM(cy.bdry) / NULLIF(SUM(cy.bf), 0) AS mod_bdry_prob,
                    SUM(cy.dots_bat) / NULLIF(SUM(cy.bf), 0) AS mod_dot_prob,
                    SUM(cy.dots_bowl) / NULLIF(SUM(cy.legal), 0) AS mod_bowl_dot_prob,
                    SUM(cy.runs_bat) / NULLIF(SUM(cy.phase_apps), 0) AS mod_phase_rpi
                FROM cell_year cy
                JOIN fmt_max fm ON cy.format = fm.format
                WHERE cy.calendar_year >= (fm.max_yr - 10)
                GROUP BY cy.format, cy.gender, cy.innings_bucket, cy.bowler_cat, cy.phase_group
            ),
            modern_phase AS (
                SELECT
                    cy.format, cy.gender, cy.phase_group,
                    SUM(cy.runs_bat) / NULLIF(SUM(cy.bf), 0) AS mp_rpb,
                    SUM(cy.runs_conc) / NULLIF(SUM(cy.legal), 0) AS mp_bowl_rpb,
                    SUM(cy.bat_dis) / NULLIF(SUM(cy.bf), 0) AS mp_wkt_prob,
                    SUM(cy.bowl_wkts) / NULLIF(SUM(cy.legal), 0) AS mp_bowl_wkt_prob,
                    SUM(cy.bdry) / NULLIF(SUM(cy.bf), 0) AS mp_bdry_prob,
                    SUM(cy.dots_bat) / NULLIF(SUM(cy.bf), 0) AS mp_dot_prob,
                    SUM(cy.dots_bowl) / NULLIF(SUM(cy.legal), 0) AS mp_bowl_dot_prob,
                    SUM(cy.runs_bat) / NULLIF(SUM(cy.phase_apps), 0) AS mp_phase_rpi
                FROM cell_year cy
                JOIN fmt_max fm ON cy.format = fm.format
                WHERE cy.calendar_year >= (fm.max_yr - 10)
                GROUP BY cy.format, cy.gender, cy.phase_group
            ),
            modern_inn AS (
                SELECT
                    iy.format, iy.gender, iy.innings_bucket,
                    SUM(iy.inn_runs) / NULLIF(SUM(iy.inn_cnt), 0) AS mod_inn_rpi
                FROM inn_year iy
                JOIN fmt_max fm ON iy.format = fm.format
                WHERE iy.calendar_year >= (fm.max_yr - 10)
                GROUP BY iy.format, iy.gender, iy.innings_bucket
            ),
            cell_windowed AS (
                SELECT
                    cy.*,
                    SUM(bf) OVER wc AS w_bf,
                    SUM(legal) OVER wc AS w_legal,
                    SUM(runs_bat) OVER wc AS w_runs_bat,
                    SUM(runs_conc) OVER wc AS w_runs_conc,
                    SUM(bat_dis) OVER wc AS w_bat_dis,
                    SUM(bowl_wkts) OVER wc AS w_bowl_wkts,
                    SUM(bdry) OVER wc AS w_bdry,
                    SUM(dots_bat) OVER wc AS w_dots_bat,
                    SUM(dots_bowl) OVER wc AS w_dots_bowl,
                    SUM(phase_apps) OVER wc AS w_apps
                FROM cell_year cy
                WINDOW wc AS (
                    PARTITION BY format, gender, innings_bucket, bowler_cat, phase_group
                    ORDER BY calendar_year
                    RANGE BETWEEN 3 PRECEDING AND 3 FOLLOWING
                )
            ),
            resolved AS (
                SELECT
                    cw.format,
                    cw.gender,
                    cw.calendar_year,
                    cw.innings_bucket,
                    cw.bowler_cat,
                    cw.phase_group,
                    cw.w_bf AS window_balls,
                    -- Hierarchical fallback: exact cell (>=120 balls) -> phase window -> format window
                    COALESCE(
                        CASE WHEN cw.w_bf >= 120 THEN cw.w_runs_bat / NULLIF(cw.w_bf, 0) END,
                        pw.pw_runs_bat / NULLIF(pw.pw_bf, 0),
                        fw.fw_runs_bat / NULLIF(fw.fw_bf, 0),
                        1.0
                    ) AS mu_rpb,
                    COALESCE(
                        CASE WHEN cw.w_legal >= 120 THEN cw.w_runs_conc / NULLIF(cw.w_legal, 0) END,
                        pw.pw_runs_conc / NULLIF(pw.pw_legal, 0),
                        fw.fw_runs_conc / NULLIF(fw.fw_legal, 0),
                        1.0
                    ) AS mu_bowl_rpb,
                    COALESCE(
                        CASE WHEN cw.w_bf >= 120 AND cw.w_bat_dis > 0 THEN cw.w_bat_dis / NULLIF(cw.w_bf, 0) END,
                        pw.pw_bat_dis / NULLIF(pw.pw_bf, 0),
                        fw.fw_bat_dis / NULLIF(fw.fw_bf, 0),
                        0.03
                    ) AS mu_wkt_prob,
                    COALESCE(
                        CASE WHEN cw.w_legal >= 120 AND cw.w_bowl_wkts > 0 THEN cw.w_bowl_wkts / NULLIF(cw.w_legal, 0) END,
                        pw.pw_bowl_wkts / NULLIF(pw.pw_legal, 0),
                        fw.fw_bowl_wkts / NULLIF(fw.fw_legal, 0),
                        0.03
                    ) AS mu_bowl_wkt_prob,
                    COALESCE(
                        CASE WHEN cw.w_bf >= 120 AND cw.w_bdry > 0 THEN cw.w_bdry / NULLIF(cw.w_bf, 0) END,
                        pw.pw_bdry / NULLIF(pw.pw_bf, 0),
                        fw.fw_bdry / NULLIF(fw.fw_bf, 0),
                        0.10
                    ) AS mu_bdry_prob,
                    COALESCE(
                        CASE WHEN cw.w_bf >= 120 AND cw.w_dots_bat > 0 THEN cw.w_dots_bat / NULLIF(cw.w_bf, 0) END,
                        pw.pw_dots_bat / NULLIF(pw.pw_bf, 0),
                        fw.fw_dots_bat / NULLIF(fw.fw_bf, 0),
                        0.45
                    ) AS mu_dot_prob,
                    COALESCE(
                        CASE WHEN cw.w_legal >= 120 AND cw.w_dots_bowl > 0 THEN cw.w_dots_bowl / NULLIF(cw.w_legal, 0) END,
                        pw.pw_dots_bowl / NULLIF(pw.pw_legal, 0),
                        fw.fw_dots_bowl / NULLIF(fw.fw_legal, 0),
                        0.45
                    ) AS mu_bowl_dot_prob,
                    COALESCE(
                        CASE WHEN cw.w_bf >= 120 THEN cw.w_runs_bat / NULLIF(cw.w_apps, 0) END,
                        pw.pw_runs_bat / NULLIF(pw.pw_apps, 0),
                        fw.fw_runs_bat / NULLIF(fw.fw_apps, 0),
                        12.0
                    ) AS mu_phase_rpi,
                    COALESCE(iw.w_inn_rpi, 24.0) AS mu_inn_rpi,
                    mc.mod_rpb AS mc_rpb,
                    mc.mod_bowl_rpb AS mc_bowl_rpb,
                    mc.mod_wkt_prob AS mc_wkt_prob,
                    mc.mod_bowl_wkt_prob AS mc_bowl_wkt_prob,
                    mc.mod_bdry_prob AS mc_bdry_prob,
                    mc.mod_dot_prob AS mc_dot_prob,
                    mc.mod_bowl_dot_prob AS mc_bowl_dot_prob,
                    mc.mod_phase_rpi AS mc_phase_rpi,
                    mp.mp_rpb, mp.mp_bowl_rpb, mp.mp_wkt_prob, mp.mp_bowl_wkt_prob,
                    mp.mp_bdry_prob, mp.mp_dot_prob, mp.mp_bowl_dot_prob, mp.mp_phase_rpi,
                    mi.mod_inn_rpi AS mi_inn_rpi
                FROM cell_windowed cw
                LEFT JOIN phase_windowed pw
                  ON cw.format = pw.format AND cw.gender = pw.gender
                 AND cw.calendar_year = pw.calendar_year AND cw.phase_group = pw.phase_group
                LEFT JOIN fmt_windowed fw
                  ON cw.format = fw.format AND cw.gender = fw.gender
                 AND cw.calendar_year = fw.calendar_year
                LEFT JOIN inn_windowed iw
                  ON cw.format = iw.format AND cw.gender = iw.gender
                 AND cw.calendar_year = iw.calendar_year AND cw.innings_bucket = iw.innings_bucket
                LEFT JOIN modern_cells mc
                  ON cw.format = mc.format AND cw.gender = mc.gender
                 AND cw.innings_bucket = mc.innings_bucket AND cw.bowler_cat = mc.bowler_cat
                 AND cw.phase_group = mc.phase_group
                LEFT JOIN modern_phase mp
                  ON cw.format = mp.format AND cw.gender = mp.gender AND cw.phase_group = mp.phase_group
                LEFT JOIN modern_inn mi
                  ON cw.format = mi.format AND cw.gender = mi.gender AND cw.innings_bucket = mi.innings_bucket
            )
            SELECT
                format, gender, calendar_year, innings_bucket, bowler_cat, phase_group,
                window_balls,
                mu_rpb, mu_bowl_rpb, mu_wkt_prob, mu_bowl_wkt_prob,
                mu_bdry_prob, mu_dot_prob, mu_bowl_dot_prob,
                mu_phase_rpi, mu_inn_rpi,
                COALESCE(NULLIF(mc_rpb, 0), NULLIF(mp_rpb, 0), mu_rpb) AS mod_rpb,
                COALESCE(NULLIF(mc_bowl_rpb, 0), NULLIF(mp_bowl_rpb, 0), mu_bowl_rpb) AS mod_bowl_rpb,
                COALESCE(NULLIF(mc_wkt_prob, 0), NULLIF(mp_wkt_prob, 0), mu_wkt_prob) AS mod_wkt_prob,
                COALESCE(NULLIF(mc_bowl_wkt_prob, 0), NULLIF(mp_bowl_wkt_prob, 0), mu_bowl_wkt_prob) AS mod_bowl_wkt_prob,
                COALESCE(NULLIF(mc_bdry_prob, 0), NULLIF(mp_bdry_prob, 0), mu_bdry_prob) AS mod_bdry_prob,
                COALESCE(NULLIF(mc_dot_prob, 0), NULLIF(mp_dot_prob, 0), mu_dot_prob) AS mod_dot_prob,
                COALESCE(NULLIF(mc_bowl_dot_prob, 0), NULLIF(mp_bowl_dot_prob, 0), mu_bowl_dot_prob) AS mod_bowl_dot_prob,
                COALESCE(NULLIF(mc_phase_rpi, 0), NULLIF(mp_phase_rpi, 0), mu_phase_rpi) AS mod_phase_rpi,
                COALESCE(NULLIF(mi_inn_rpi, 0), mu_inn_rpi) AS mod_inn_rpi
            FROM resolved
            """
        )
        cnt = conn.execute("SELECT COUNT(*) FROM true_context_baselines").fetchone()[0]
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return int(cnt)


def run_true_metrics_pipeline(conn: duckdb.DuckDBPyConnection) -> TrueMetricsBuildSummary:
    """Execute delivery-level True metrics pipeline: match pitch factors -> true context baselines."""
    mpf_cnt = build_match_pitch_factors(conn)
    tcb_cnt = build_true_context_baselines(conn)
    return TrueMetricsBuildSummary(
        match_pitch_rows=mpf_cnt,
        true_baseline_cells=tcb_cnt,
    )
