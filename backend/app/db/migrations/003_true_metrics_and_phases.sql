-- ============================================================================
-- CricWAR DuckDB Analytical Schema — Migration 003
-- Adds: Match Pitch Factors & Delivery-Level True Context Baselines
-- ============================================================================

CREATE TABLE IF NOT EXISTS match_pitch_factors (
    match_id            VARCHAR PRIMARY KEY,
    format              VARCHAR NOT NULL,
    gender              VARCHAR NOT NULL,
    calendar_year       INTEGER NOT NULL,
    match_balls         INTEGER NOT NULL,
    pitch_rpb_factor    DOUBLE NOT NULL DEFAULT 1.0,
    pitch_wkt_factor    DOUBLE NOT NULL DEFAULT 1.0,
    pitch_bdry_factor   DOUBLE NOT NULL DEFAULT 1.0,
    pitch_dot_factor    DOUBLE NOT NULL DEFAULT 1.0,
    pitch_rpi_factor    DOUBLE NOT NULL DEFAULT 1.0
);

CREATE TABLE IF NOT EXISTS true_context_baselines (
    format              VARCHAR NOT NULL,
    gender              VARCHAR NOT NULL,
    calendar_year       INTEGER NOT NULL,
    innings_bucket      INTEGER NOT NULL,
    bowler_cat          VARCHAR NOT NULL,
    phase_group         VARCHAR NOT NULL,
    window_balls        DOUBLE NOT NULL,
    mu_rpb              DOUBLE NOT NULL,
    mu_bowl_rpb         DOUBLE NOT NULL,
    mu_wkt_prob         DOUBLE NOT NULL,
    mu_bowl_wkt_prob    DOUBLE NOT NULL,
    mu_bdry_prob        DOUBLE NOT NULL,
    mu_dot_prob         DOUBLE NOT NULL,
    mu_bowl_dot_prob    DOUBLE NOT NULL,
    mu_phase_rpi        DOUBLE NOT NULL,
    mu_inn_rpi          DOUBLE NOT NULL,
    mod_rpb             DOUBLE NOT NULL,
    mod_bowl_rpb        DOUBLE NOT NULL,
    mod_wkt_prob        DOUBLE NOT NULL,
    mod_bowl_wkt_prob   DOUBLE NOT NULL,
    mod_bdry_prob       DOUBLE NOT NULL,
    mod_dot_prob        DOUBLE NOT NULL,
    mod_bowl_dot_prob   DOUBLE NOT NULL,
    mod_phase_rpi       DOUBLE NOT NULL,
    mod_inn_rpi         DOUBLE NOT NULL,
    PRIMARY KEY (format, gender, calendar_year, innings_bucket, bowler_cat, phase_group)
);
