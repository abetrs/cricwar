-- ============================================================================
-- CricWAR DuckDB Analytical Schema — Migration 001 (Core Hybrid Model)
--
-- Note on referential integrity:
-- DuckDB implements UPDATE as delete+insert internally, which rejects parent
-- row updates (e.g. enriching player bowling_style or upgrading a match from
-- scorecard_only -> ball_by_ball) when child FOREIGN KEY constraints exist.
-- Referential integrity is strictly enforced in ETL DuckDBWriter transactions
-- and verified via backend.app.db.duckdb_client.verify_referential_integrity().
-- ============================================================================

CREATE TABLE IF NOT EXISTS schema_migrations (
    version         VARCHAR PRIMARY KEY,
    applied_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- ============================================================================
-- 1. ENTITY RESOLUTION LAYER (Anchored to Cricsheet Register)
-- ============================================================================

CREATE TABLE IF NOT EXISTS players (
    player_id           VARCHAR PRIMARY KEY,
    name                VARCHAR NOT NULL,
    unique_name         VARCHAR NOT NULL,
    full_name           VARCHAR,
    batting_hand        VARCHAR DEFAULT 'UNK' CHECK (batting_hand IN ('RHB', 'LHB', 'UNK')),
    bowling_style       VARCHAR DEFAULT 'UNK',
    bowling_category    VARCHAR DEFAULT 'UNK' CHECK (bowling_category IN ('pace', 'spin', 'UNK')),
    bowling_arm         VARCHAR DEFAULT 'UNK' CHECK (bowling_arm IN ('right', 'left', 'UNK')),
    country_primary     VARCHAR,
    gender              VARCHAR DEFAULT 'male' CHECK (gender IN ('male', 'female', 'UNK')),
    dob                 DATE,
    cricsheet_id        VARCHAR UNIQUE,
    cricinfo_id         BIGINT UNIQUE,
    cricketarchive_id   BIGINT UNIQUE,
    charles_davis_id    VARCHAR UNIQUE,
    metadata_json       JSON,
    updated_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS player_aliases (
    alias_id            VARCHAR PRIMARY KEY,
    player_id           VARCHAR NOT NULL,
    source              VARCHAR NOT NULL,
    raw_name            VARCHAR NOT NULL,
    normalized_name     VARCHAR NOT NULL,
    confidence          DOUBLE DEFAULT 1.0,
    verified            BOOLEAN DEFAULT FALSE,
    UNIQUE (source, raw_name)
);

CREATE TABLE IF NOT EXISTS venues (
    venue_id            VARCHAR PRIMARY KEY,
    name                VARCHAR NOT NULL,
    city                VARCHAR,
    country             VARCHAR NOT NULL,
    continent           VARCHAR NOT NULL,
    latitude            DOUBLE,
    longitude           DOUBLE,
    elevation_m         INTEGER,
    cricsheet_name      VARCHAR,
    cricinfo_id         BIGINT UNIQUE,
    cricketarchive_id   BIGINT UNIQUE,
    updated_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS venue_aliases (
    alias_id            VARCHAR PRIMARY KEY,
    venue_id            VARCHAR NOT NULL,
    source              VARCHAR NOT NULL,
    raw_name            VARCHAR NOT NULL,
    normalized_name     VARCHAR NOT NULL,
    UNIQUE (source, raw_name)
);

CREATE TABLE IF NOT EXISTS teams (
    team_id             VARCHAR PRIMARY KEY,
    name                VARCHAR NOT NULL,
    short_name          VARCHAR NOT NULL,
    team_type           VARCHAR NOT NULL CHECK (team_type IN ('international', 'franchise', 'domestic', 'xi')),
    country             VARCHAR,
    continent           VARCHAR,
    cricsheet_name      VARCHAR,
    cricinfo_id         BIGINT
);

-- ============================================================================
-- 2. SERIES, MATCHES & PLAYING XI LAYER
-- ============================================================================

CREATE TABLE IF NOT EXISTS series (
    series_id           VARCHAR PRIMARY KEY,
    name                VARCHAR NOT NULL,
    tournament_name     VARCHAR,
    season              VARCHAR NOT NULL,
    format              VARCHAR NOT NULL,
    gender              VARCHAR NOT NULL DEFAULT 'male',
    start_date          DATE,
    end_date            DATE,
    host_country        VARCHAR,
    is_multilateral     BOOLEAN DEFAULT FALSE
);

CREATE TABLE IF NOT EXISTS matches (
    match_id                VARCHAR PRIMARY KEY,
    match_fingerprint       VARCHAR NOT NULL UNIQUE,
    series_id               VARCHAR,
    match_number_in_series  INTEGER,
    format                  VARCHAR NOT NULL CHECK (format IN (
                                'TEST', 'ODI', 'T20I', 'FRANCHISE_T20', 'FC', 'LIST_A', 'OTHER_T20'
                            )),
    gender                  VARCHAR NOT NULL DEFAULT 'male' CHECK (gender IN ('male', 'female')),
    competition_name        VARCHAR,
    start_date              DATE NOT NULL,
    end_date                DATE,
    season                  VARCHAR NOT NULL,
    calendar_year           INTEGER NOT NULL,
    venue_id                VARCHAR,
    host_country            VARCHAR,
    host_continent          VARCHAR,
    team_1_id               VARCHAR NOT NULL,
    team_2_id               VARCHAR NOT NULL,
    home_team_id            VARCHAR,
    is_neutral_venue        BOOLEAN DEFAULT FALSE,
    day_night               VARCHAR DEFAULT 'day' CHECK (day_night IN ('day', 'day_night', 'night', 'UNK')),
    balls_per_over_default  INTEGER NOT NULL DEFAULT 6,
    overs_limit             INTEGER,
    toss_winner_id          VARCHAR,
    toss_decision           VARCHAR CHECK (toss_decision IS NULL OR toss_decision IN ('bat', 'field')),
    winner_id               VARCHAR,
    result_type             VARCHAR NOT NULL CHECK (result_type IN (
                                'win', 'draw', 'tie', 'no_result', 'abandoned', 'awarded'
                            )),
    win_by_runs             INTEGER,
    win_by_wickets          INTEGER,
    win_by_innings          BOOLEAN DEFAULT FALSE,
    is_dls                  BOOLEAN DEFAULT FALSE,
    is_super_over           BOOLEAN DEFAULT FALSE,
    player_of_match_id      VARCHAR,
    data_granularity        VARCHAR NOT NULL CHECK (data_granularity IN ('ball_by_ball', 'scorecard_only')),
    primary_source          VARCHAR NOT NULL,
    source_priority         INTEGER NOT NULL,
    source_match_id         VARCHAR NOT NULL,
    source_checksum         VARCHAR,
    ingested_at             TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS match_squads (
    match_id                    VARCHAR NOT NULL,
    team_id                     VARCHAR NOT NULL,
    opposition_id               VARCHAR NOT NULL,
    player_id                   VARCHAR NOT NULL,
    batting_order_xi            INTEGER,
    is_captain                  BOOLEAN DEFAULT FALSE,
    is_wicketkeeper             BOOLEAN DEFAULT FALSE,
    is_debut_in_format          BOOLEAN DEFAULT FALSE,
    is_final_in_format          BOOLEAN DEFAULT FALSE,
    player_format_match_seq     INTEGER,
    home_away_neutral           VARCHAR NOT NULL CHECK (home_away_neutral IN ('home', 'away', 'neutral')),
    team_result                 VARCHAR NOT NULL CHECK (team_result IN ('won', 'lost', 'drawn', 'tied', 'no_result')),
    PRIMARY KEY (match_id, player_id)
);

CREATE TABLE IF NOT EXISTS innings (
    match_id                VARCHAR NOT NULL,
    innings_number          INTEGER NOT NULL,
    is_super_over           BOOLEAN DEFAULT FALSE,
    team_innings_index      INTEGER NOT NULL,
    batting_team_id         VARCHAR NOT NULL,
    bowling_team_id         VARCHAR NOT NULL,
    total_runs              INTEGER NOT NULL,
    total_wickets           INTEGER NOT NULL,
    legal_balls             INTEGER,
    overs_bowled_text       VARCHAR,
    declared                BOOLEAN DEFAULT FALSE,
    forfeited               BOOLEAN DEFAULT FALSE,
    all_out                 BOOLEAN DEFAULT FALSE,
    follow_on               BOOLEAN DEFAULT FALSE,
    target_runs             INTEGER,
    target_overs            DOUBLE,
    data_granularity        VARCHAR NOT NULL CHECK (data_granularity IN ('ball_by_ball', 'scorecard_only')),
    PRIMARY KEY (match_id, innings_number)
);

-- ============================================================================
-- 3. UNIVERSAL SCORECARD LAYER (Populated for ALL Matches: 1877–Present)
-- ============================================================================

CREATE TABLE IF NOT EXISTS innings_batting (
    match_id                VARCHAR NOT NULL,
    innings_number          INTEGER NOT NULL,
    team_id                 VARCHAR NOT NULL,
    opposition_id           VARCHAR NOT NULL,
    player_id               VARCHAR NOT NULL,
    batting_position        INTEGER,
    did_not_bat             BOOLEAN DEFAULT FALSE,
    runs                    INTEGER DEFAULT 0,
    balls_faced             INTEGER,
    minutes_batted          INTEGER,
    fours                   INTEGER,
    sixes                   INTEGER,
    dots                    INTEGER,
    is_dismissed            BOOLEAN DEFAULT FALSE,
    dismissal_kind          VARCHAR,
    bowler_id               VARCHAR,
    fielder_id              VARCHAR,
    team_score_at_entry     INTEGER,
    team_wickets_at_entry   INTEGER,
    data_granularity        VARCHAR NOT NULL CHECK (data_granularity IN ('ball_by_ball', 'scorecard_only')),
    source_tag              VARCHAR NOT NULL,
    PRIMARY KEY (match_id, innings_number, player_id)
);

CREATE TABLE IF NOT EXISTS innings_bowling (
    match_id                VARCHAR NOT NULL,
    innings_number          INTEGER NOT NULL,
    team_id                 VARCHAR NOT NULL,
    opposition_id           VARCHAR NOT NULL,
    player_id               VARCHAR NOT NULL,
    bowling_position        INTEGER,
    did_not_bowl            BOOLEAN DEFAULT FALSE,
    overs_text              VARCHAR,
    balls_bowled            INTEGER,
    maidens                 INTEGER,
    runs_conceded           INTEGER DEFAULT 0,
    wickets                 INTEGER DEFAULT 0,
    wides                   INTEGER,
    noballs                 INTEGER,
    dots                    INTEGER,
    fours_conceded          INTEGER,
    sixes_conceded          INTEGER,
    data_granularity        VARCHAR NOT NULL CHECK (data_granularity IN ('ball_by_ball', 'scorecard_only')),
    source_tag              VARCHAR NOT NULL,
    PRIMARY KEY (match_id, innings_number, player_id)
);

CREATE TABLE IF NOT EXISTS innings_fielding (
    match_id                VARCHAR NOT NULL,
    innings_number          INTEGER NOT NULL,
    team_id                 VARCHAR NOT NULL,
    opposition_id           VARCHAR NOT NULL,
    player_id               VARCHAR NOT NULL,
    catches                 INTEGER DEFAULT 0,
    catches_wk              INTEGER DEFAULT 0,
    stumpings               INTEGER DEFAULT 0,
    run_outs_direct         INTEGER DEFAULT 0,
    run_outs_assist         INTEGER DEFAULT 0,
    data_granularity        VARCHAR NOT NULL CHECK (data_granularity IN ('ball_by_ball', 'scorecard_only')),
    PRIMARY KEY (match_id, innings_number, player_id)
);

-- ============================================================================
-- 4. GRANULAR BALL-BY-BALL LAYER (Modern Era + Reconstructed)
-- ============================================================================

CREATE TABLE IF NOT EXISTS deliveries (
    delivery_id                 BIGINT PRIMARY KEY,
    match_id                    VARCHAR NOT NULL,
    innings_number              INTEGER NOT NULL,
    is_super_over               BOOLEAN DEFAULT FALSE,
    over_number                 INTEGER NOT NULL,
    ball_in_over                INTEGER NOT NULL,
    legal_ball_in_innings       INTEGER,
    balls_per_over              INTEGER NOT NULL DEFAULT 6,
    batting_team_id             VARCHAR NOT NULL,
    bowling_team_id             VARCHAR NOT NULL,
    batter_id                   VARCHAR NOT NULL,
    non_striker_id              VARCHAR,
    bowler_id                   VARCHAR NOT NULL,
    runs_batter                 INTEGER NOT NULL DEFAULT 0,
    runs_extras                 INTEGER NOT NULL DEFAULT 0,
    runs_total                  INTEGER NOT NULL DEFAULT 0,
    extra_type                  VARCHAR DEFAULT 'none' CHECK (extra_type IN (
                                    'none', 'wide', 'noball', 'bye', 'legbye', 'penalty', 'multi'
                                )),
    wides                       INTEGER NOT NULL DEFAULT 0,
    noballs                     INTEGER NOT NULL DEFAULT 0,
    byes                        INTEGER NOT NULL DEFAULT 0,
    legbyes                     INTEGER NOT NULL DEFAULT 0,
    penalty                     INTEGER NOT NULL DEFAULT 0,
    is_legal_ball               BOOLEAN NOT NULL,
    is_batter_ball_faced        BOOLEAN NOT NULL,
    is_boundary_four            BOOLEAN NOT NULL DEFAULT FALSE,
    is_boundary_six             BOOLEAN NOT NULL DEFAULT FALSE,
    is_dot_ball_batter          BOOLEAN NOT NULL DEFAULT FALSE,
    is_dot_ball_bowler          BOOLEAN NOT NULL DEFAULT FALSE,
    is_wicket                   BOOLEAN NOT NULL DEFAULT FALSE,
    is_bowler_wicket            BOOLEAN NOT NULL DEFAULT FALSE,
    wicket_kind                 VARCHAR,
    player_out_id               VARCHAR,
    fielder_1_id                VARCHAR,
    fielder_2_id                VARCHAR,
    team_score_before           INTEGER,
    team_wickets_before         INTEGER,
    phase                       VARCHAR,
    source_tag                  VARCHAR NOT NULL,
    source_confidence           DOUBLE DEFAULT 1.0,
    -- Phase 7 Extension Columns (Hawk-Eye Tracking & Win-Prob / Expected Runs)
    pitch_x                     DOUBLE,
    pitch_y                     DOUBLE,
    release_speed               DOUBLE,
    deviation                   DOUBLE,
    swing                       DOUBLE,
    impact_x                    DOUBLE,
    impact_y                    DOUBLE,
    wagon_x                     DOUBLE,
    wagon_y                     DOUBLE,
    line_bucket                 VARCHAR,
    length_bucket               VARCHAR,
    control_flag                BOOLEAN,
    win_prob                    DOUBLE,
    expected_runs               DOUBLE
);

-- ============================================================================
-- 5. MATERIALIZED CONTEXT BASELINE TABLE (Phase 4 True Stats Acceleration)
-- ============================================================================

CREATE TABLE IF NOT EXISTS context_par_batting (
    match_id                VARCHAR NOT NULL,
    innings_number          INTEGER NOT NULL,
    phase                   VARCHAR NOT NULL DEFAULT 'ALL',
    bowling_category        VARCHAR NOT NULL DEFAULT 'ALL',
    total_runs              INTEGER NOT NULL,
    total_balls             INTEGER NOT NULL,
    total_dismissals        INTEGER NOT NULL,
    PRIMARY KEY (match_id, innings_number, phase, bowling_category)
);
