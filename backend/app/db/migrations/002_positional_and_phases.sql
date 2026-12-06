-- ============================================================================
-- CricWAR DuckDB Analytical Schema — Migration 002
-- Adds: ESPNcricinfo match IDs, Historical Powerplays & Delivery Phases,
--       Automated Bowling Roles, and Positional Era-Adjusted Context Tables
-- ============================================================================

-- 1. Direct ESPNcricinfo match ID & canonical external URL on matches
ALTER TABLE matches ADD COLUMN IF NOT EXISTS cricinfo_match_id BIGINT;
ALTER TABLE matches ADD COLUMN IF NOT EXISTS external_match_url VARCHAR;

-- 2. Raw powerplay intervals extracted from Cricsheet innings[].powerplays
CREATE TABLE IF NOT EXISTS innings_powerplays (
    match_id            VARCHAR NOT NULL,
    innings_number      INTEGER NOT NULL,
    pp_seq              INTEGER NOT NULL,
    from_over           DOUBLE NOT NULL,
    to_over             DOUBLE NOT NULL,
    raw_type            VARCHAR NOT NULL, -- 'mandatory', 'batting', 'fielding'
    PRIMARY KEY (match_id, innings_number, pp_seq)
);

-- 3. Materialized Delivery Phase & Historical Powerplay Regime Table
CREATE TABLE IF NOT EXISTS delivery_phases (
    delivery_id             BIGINT PRIMARY KEY,
    match_id                VARCHAR NOT NULL,
    innings_number          INTEGER NOT NULL,
    format                  VARCHAR NOT NULL,
    over_number             INTEGER NOT NULL,
    powerplay_era_regime    VARCHAR NOT NULL,
    powerplay_type          VARCHAR NOT NULL,
    phase_group             VARCHAR NOT NULL, -- mandatory_pp | batting_pp | bowling_pp | middle | death | unrestricted | new_ball | old_ball | second_new_ball | super_over
    is_any_powerplay        BOOLEAN NOT NULL,
    max_fielders_outside    INTEGER,
    tag_source              VARCHAR NOT NULL  -- 'cricsheet_explicit' | 'era_rule_inferred'
);

-- 4. Automated Per-Innings Bowling Role Classification
CREATE TABLE IF NOT EXISTS innings_bowling_roles (
    match_id                VARCHAR NOT NULL,
    innings_number          INTEGER NOT NULL,
    player_id               VARCHAR NOT NULL,
    format                  VARCHAR NOT NULL,
    bowling_role            VARCHAR NOT NULL,
    role_confidence         DOUBLE DEFAULT 1.0,
    first_over_bowled       INTEGER,
    pp_balls_bowled         INTEGER DEFAULT 0,
    middle_balls_bowled     INTEGER DEFAULT 0,
    death_balls_bowled      INTEGER DEFAULT 0,
    classification_method   VARCHAR NOT NULL, -- 'delivery_overs' | 'scorecard_heuristic'
    PRIMARY KEY (match_id, innings_number, player_id)
);

-- 5. Precomputed Rolling +/- 3-Year Positional Batting Baselines & Match-Par Context
CREATE TABLE IF NOT EXISTS innings_batting_positional_ctx (
    match_id                    VARCHAR NOT NULL,
    innings_number              INTEGER NOT NULL,
    player_id                   VARCHAR NOT NULL,
    format                      VARCHAR NOT NULL,
    gender                      VARCHAR NOT NULL,
    batting_position            INTEGER NOT NULL,
    start_date                  DATE NOT NULL,
    pos_window_runs             DOUBLE NOT NULL,
    pos_window_outs             DOUBLE NOT NULL,
    pos_window_balls            DOUBLE NOT NULL,
    pos_window_innings          DOUBLE NOT NULL,
    mu_pos_avg                  DOUBLE,
    mu_pos_sr                   DOUBLE,
    mu_pos_rpi                  DOUBLE,
    match_other_runs            DOUBLE,
    match_other_outs            DOUBLE,
    match_other_balls           DOUBLE,
    match_par_avg               DOUBLE,
    match_par_sr                DOUBLE,
    pitch_difficulty_factor     DOUBLE DEFAULT 1.0,
    blended_expected_avg        DOUBLE,
    blended_expected_sr         DOUBLE,
    km_expected_runs_if_not_out DOUBLE,
    modern_pos_avg              DOUBLE,
    modern_pos_sr               DOUBLE,
    modern_pos_rpi              DOUBLE,
    PRIMARY KEY (match_id, innings_number, player_id)
);

-- 6. Precomputed Rolling +/- 3-Year Bowler Role Baselines & Match-Par Context
CREATE TABLE IF NOT EXISTS innings_bowling_role_ctx (
    match_id                    VARCHAR NOT NULL,
    innings_number              INTEGER NOT NULL,
    player_id                   VARCHAR NOT NULL,
    format                      VARCHAR NOT NULL,
    gender                      VARCHAR NOT NULL,
    bowling_role                VARCHAR NOT NULL,
    start_date                  DATE NOT NULL,
    role_window_runs            DOUBLE NOT NULL,
    role_window_wkts            DOUBLE NOT NULL,
    role_window_balls           DOUBLE NOT NULL,
    mu_role_avg                 DOUBLE,
    mu_role_econ                DOUBLE,
    mu_role_sr                  DOUBLE,
    match_other_runs            DOUBLE,
    match_other_wkts            DOUBLE,
    match_other_balls           DOUBLE,
    pitch_difficulty_factor     DOUBLE DEFAULT 1.0,
    blended_expected_avg        DOUBLE,
    blended_expected_econ       DOUBLE,
    blended_expected_sr         DOUBLE,
    modern_role_avg             DOUBLE,
    modern_role_econ            DOUBLE,
    modern_role_sr              DOUBLE,
    PRIMARY KEY (match_id, innings_number, player_id)
);
