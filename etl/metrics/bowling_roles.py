"""Automated per-innings tactical bowling role classification (Tests, ODIs, T20s)."""

from __future__ import annotations

import duckdb


def build_innings_bowling_roles(conn: duckdb.DuckDBPyConnection) -> int:
    """Classify every bowling spell in innings_bowling into a standardized tactical role.

    - Ball-by-ball matches use exact delivery over distributions and `delivery_phases`.
    - Scorecard-only historical matches (1877-2006 Tests) use `bowling_position`
      and `players.bowling_category` heuristics.
    """
    conn.execute("BEGIN TRANSACTION")
    try:
        conn.execute("DELETE FROM innings_bowling_roles")

        # 1. Delivery-based classification for all ball_by_ball bowling spells
        conn.execute(
            """
            INSERT INTO innings_bowling_roles (
                match_id, innings_number, player_id, format, bowling_role,
                role_confidence, first_over_bowled,
                pp_balls_bowled, middle_balls_bowled, death_balls_bowled,
                classification_method
            )
            WITH spell_dels AS (
                SELECT
                    d.match_id,
                    d.innings_number,
                    d.bowler_id AS player_id,
                    m.format,
                    COALESCE(p.bowling_category, 'UNK') AS bowl_cat,
                    MIN(d.over_number) AS first_over,
                    CAST(SUM(CASE WHEN d.is_legal_ball THEN 1 ELSE 0 END) AS INTEGER) AS tot_balls,
                    -- Test over buckets (0-indexed: 0..14 = overs 1-15, 15..34 = 16-35, 35..79 = 36-80, 80+ = 81+)
                    CAST(SUM(CASE WHEN d.is_legal_ball AND d.over_number < 15 THEN 1 ELSE 0 END) AS INTEGER) AS t_nb_balls,
                    CAST(SUM(CASE WHEN d.is_legal_ball AND d.over_number BETWEEN 15 AND 34 THEN 1 ELSE 0 END) AS INTEGER) AS t_fc_balls,
                    CAST(SUM(CASE WHEN d.is_legal_ball AND d.over_number >= 80 THEN 1 ELSE 0 END) AS INTEGER) AS t_2nb_balls,
                    -- White-ball phase buckets via delivery_phases
                    CAST(SUM(CASE WHEN d.is_legal_ball AND COALESCE(dp.is_any_powerplay, FALSE) THEN 1 ELSE 0 END) AS INTEGER) AS pp_balls,
                    CAST(SUM(CASE WHEN d.is_legal_ball AND COALESCE(dp.phase_group, d.phase) = 'middle' THEN 1 ELSE 0 END) AS INTEGER) AS mid_balls,
                    CAST(SUM(CASE WHEN d.is_legal_ball AND COALESCE(dp.phase_group, d.phase) = 'death' THEN 1 ELSE 0 END) AS INTEGER) AS death_balls
                FROM deliveries d
                JOIN matches m ON d.match_id = m.match_id
                LEFT JOIN delivery_phases dp ON d.delivery_id = dp.delivery_id
                LEFT JOIN players p ON d.bowler_id = p.player_id
                WHERE NOT d.is_super_over
                GROUP BY d.match_id, d.innings_number, d.bowler_id, m.format, COALESCE(p.bowling_category, 'UNK')
            ),
            inn_totals AS (
                SELECT
                    match_id,
                    innings_number,
                    SUM(pp_balls) AS team_pp_balls,
                    SUM(CASE WHEN bowl_cat = 'spin' THEN tot_balls ELSE 0 END) AS team_spin_balls
                FROM spell_dels
                GROUP BY match_id, innings_number
            ),
            ranked_spells AS (
                SELECT
                    s.*,
                    it.team_pp_balls,
                    it.team_spin_balls,
                    ROW_NUMBER() OVER (
                        PARTITION BY s.match_id, s.innings_number, (s.bowl_cat = 'spin')
                        ORDER BY s.tot_balls DESC, s.first_over ASC, s.player_id
                    ) AS spin_rank
                FROM spell_dels s
                JOIN inn_totals it
                  ON s.match_id = it.match_id AND s.innings_number = it.innings_number
            )
            SELECT
                match_id,
                innings_number,
                player_id,
                format,
                CASE
                    -- TEST / FIRST-CLASS ROLES
                    WHEN format IN ('TEST', 'FC') THEN
                        CASE
                            WHEN bowl_cat = 'spin' THEN
                                CASE
                                    WHEN spin_rank = 1 OR (CAST(tot_balls AS DOUBLE) / NULLIF(team_spin_balls, 0)) >= 0.45
                                    THEN 'test_primary_spinner'
                                    ELSE 'test_support_spinner'
                                END
                            WHEN first_over <= 4 OR (CAST(t_nb_balls AS DOUBLE) / NULLIF(tot_balls, 0)) >= 0.35
                                THEN 'test_new_ball'
                            WHEN first_over <= 25 AND (CAST(t_fc_balls AS DOUBLE) / NULLIF(tot_balls, 0)) >= 0.35
                                THEN 'test_first_change'
                            WHEN (CAST(t_2nb_balls AS DOUBLE) / NULLIF(tot_balls, 0)) >= 0.40
                                THEN 'test_second_new_ball'
                            ELSE 'test_old_ball_pace'
                        END
                    -- WHITE-BALL (ODI / T20I / FRANCHISE_T20 / LIST_A) ROLES
                    ELSE
                        CASE
                            WHEN (
                                (format IN ('ODI', 'LIST_A') AND death_balls >= 12)
                                OR (format NOT IN ('ODI', 'LIST_A') AND death_balls >= 10)
                            ) AND (CAST(death_balls AS DOUBLE) / NULLIF(tot_balls, 0)) >= 0.30
                                THEN 'wb_death_bowler'
                            WHEN (CAST(pp_balls AS DOUBLE) / NULLIF(tot_balls, 0)) >= 0.50
                                OR (
                                    pp_balls >= 12
                                    AND (CAST(pp_balls AS DOUBLE) / NULLIF(team_pp_balls, 0)) >= 0.40
                                )
                                THEN 'wb_powerplay_specialist'
                            WHEN bowl_cat = 'spin'
                                AND (CAST(mid_balls AS DOUBLE) / NULLIF(tot_balls, 0)) >= 0.50
                                THEN 'wb_middle_spin'
                            WHEN bowl_cat != 'spin'
                                AND (CAST(mid_balls AS DOUBLE) / NULLIF(tot_balls, 0)) >= 0.50
                                THEN 'wb_middle_pace'
                            ELSE 'wb_all_phase'
                        END
                END AS bowling_role,
                1.0 AS role_confidence,
                first_over,
                pp_balls,
                mid_balls,
                death_balls,
                'delivery_overs' AS classification_method
            FROM ranked_spells
            """
        )

        # 2. Scorecard-heuristic fallback for scorecard_only matches (1877-2006 Tests)
        conn.execute(
            """
            INSERT INTO innings_bowling_roles (
                match_id, innings_number, player_id, format, bowling_role,
                role_confidence, first_over_bowled,
                pp_balls_bowled, middle_balls_bowled, death_balls_bowled,
                classification_method
            )
            WITH sc_spells AS (
                SELECT
                    b.match_id,
                    b.innings_number,
                    b.player_id,
                    m.format,
                    COALESCE(p.bowling_category, 'UNK') AS bowl_cat,
                    COALESCE(b.bowling_position, 99) AS bpos,
                    COALESCE(b.balls_bowled, 0) AS balls_bw,
                    ROW_NUMBER() OVER (
                        PARTITION BY b.match_id, b.innings_number, (COALESCE(p.bowling_category, 'UNK') = 'spin')
                        ORDER BY COALESCE(b.balls_bowled, 0) DESC, COALESCE(b.bowling_position, 99) ASC
                    ) AS spin_rank
                FROM innings_bowling b
                JOIN matches m ON b.match_id = m.match_id
                LEFT JOIN players p ON b.player_id = p.player_id
                LEFT JOIN innings_bowling_roles existing
                  ON b.match_id = existing.match_id
                 AND b.innings_number = existing.innings_number
                 AND b.player_id = existing.player_id
                WHERE NOT b.did_not_bowl AND existing.player_id IS NULL
            )
            SELECT
                match_id,
                innings_number,
                player_id,
                format,
                CASE
                    WHEN format IN ('TEST', 'FC') THEN
                        CASE
                            WHEN bowl_cat = 'spin' THEN
                                CASE WHEN spin_rank = 1 THEN 'test_primary_spinner' ELSE 'test_support_spinner' END
                            WHEN bpos IN (1, 2) THEN 'test_new_ball'
                            WHEN bpos = 3 THEN 'test_first_change'
                            ELSE 'test_old_ball_pace'
                        END
                    ELSE
                        CASE
                            WHEN bpos IN (1, 2) THEN 'wb_powerplay_specialist'
                            WHEN bowl_cat = 'spin' THEN 'wb_middle_spin'
                            ELSE 'wb_all_phase'
                        END
                END AS bowling_role,
                0.75 AS role_confidence,
                NULL AS first_over_bowled,
                0, 0, 0,
                'scorecard_heuristic'
            FROM sc_spells
            """
        )

        cnt = conn.execute("SELECT COUNT(*) FROM innings_bowling_roles").fetchone()[0]
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise

    return int(cnt)
