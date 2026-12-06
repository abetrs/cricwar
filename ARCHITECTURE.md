# CricWAR — System Architecture

> **Status:** Design Specification (Pre-Implementation Review)  
> **Scope:** Phases 1–8 — Modular Cricket Analytics, Custom Metrics, Visual Exploration, Simulation & Tertiary Enrichment Platform

---

## 1. Architectural Overview & Design Principles

CricWAR is a local-first, high-performance cricket analytics and visualization platform designed to unify **150+ years of historical cricket scorecards (1877–present)** with **millions of granular ball-by-ball deliveries**, expose **ESPN Statsguru-grade dynamic filtering**, compute **context-adjusted custom metrics ("True Stats" & WAR)**, and render **Tableau-style multi-variable visualizations**.

### Core Design Principles
1. **OLAP/OLTP Separation:** All heavy analytical scans execute in **DuckDB** (vectorized columnar SQL over millions of deliveries in tens of milliseconds), while mutable operational state (saved views, review queues, ETL checkpoints, user formula drafts) lives in **SQLite** (upgradeable to PostgreSQL via SQLAlchemy).
2. **Single Canonical Entity Graph:** Every player, venue, team, and match resolves to a single canonical ID anchored to the **Cricsheet Register** (`people.csv` / `venues.csv`), augmented by cross-source foreign keys (`cricinfo_id`, `cricketarchive_id`, `charles_davis_id`) and alias tables.
3. **Hybrid Granularity Transparency:** Matches carry an explicit `data_granularity` (`'ball_by_ball'` | `'scorecard_only'`). All matches populate the universal scorecard layer (`innings_batting`, `innings_bowling`, `innings_fielding`). The query engine routes scorecard-level queries across all eras automatically and notifies the user whenever ball-level filters restrict scope to `ball_by_ball` matches.
4. **Zero-Interpolation Safe SQL Compilation:** Queries are represented as a typed Filter & Aggregation AST (Pydantic v2) compiled through an allowlisted SQL generator with strictly parameterized bindings.
5. **Grammar-of-Graphics Visualization:** Rather than rigid preset chart wrappers, the frontend maps arbitrary query output columns to visual channels (`x`, `y[]`, `color`, `shape`, `size`/`r`, `strokeWidth`, `fx`/`fy` facets, `tooltip[]`, `radarAxes[]`).

---

## 2. High-Level System Diagram

```mermaid
flowchart TB
    subgraph Sources["External & Local Data Sources"]
        S1["Source A: Cricsheet\n(JSON/CSV + people/venues)"]
        S2["Source B: Afghanistan Men's Backfill\n(Pre-Nov 2024 Archive + Cricinfo JSON)"]
        S3["Source C: Charles Davis PDFs\n(Legacy Ball-by-Ball)"]
        S4["Source D: Historical Scorecards\n(1877–Present Scorecard-Only)"]
    end

    subgraph ETL["ETL & Entity Resolution Layer (/etl)"]
        ER["Entity Resolver\n(Cricsheet Anchor + Fuzzy Aliases)"]
        ING["Modular Ingestors\n(BaseIngestor Interface)"]
        VAL["Reconciliation Validator\n(Totals, Wickets, Dedup Priority)"]
        RQ["Manual Review Queue\n(Ambiguities & PDF Anomalies)"]
    end

    subgraph Storage["Hybrid Storage Layer (/data)"]
        DDB[("DuckDB OLAP Store\ncricwar.duckdb\n+ Parquet Snapshots")]
        SQL[("SQLite / Postgres OLTP\nmetadata.sqlite\nViews, Queue, Jobs")]
    end

    subgraph Backend["FastAPI Analytical Engine (/backend)"]
        AST["Filter & Query AST\nCompiler"]
        FORM["Formula & True Stats\nDAG Compiler (/formulas)"]
        EXT["Extension Plugins\n(Hawk-Eye + Simulator)"]
        API["REST + JSON API\n(/api/v1/...)"]
    end

    subgraph Frontend["SvelteKit + Composable Dataviz (/frontend)"]
        AV["Analysis View\n(Filter Sidebar + Shelf + Canvas)"]
        PV["Player View\n(Scouting, Splits, Matchups, Radar)"]
        VIZ["Viz Engine\n(Observable Plot + D3 + ECharts + TanStack Table)"]
    end

    S1 & S2 & S3 & S4 --> ING
    ING --> ER --> VAL
    VAL -->|Valid| DDB
    VAL -->|Needs Review| RQ --> SQL
    DDB --> AST
    FORM --> AST
    SQL --> API
    AST --> API
    EXT --> API
    API <--> AV & PV
    AV & PV --> VIZ
```

---

## 3. Technology Stack

| Layer | Technology | Rationale |
| :--- | :--- | :--- |
| **OLAP Analytical Store** | **DuckDB** (+ Parquet export) | Sub-second vectorized aggregations, window functions, `FILTER (WHERE ...)`, zero server ops, near-zero storage overhead for nullable Hawk-Eye columns. |
| **OLTP Metadata Store** | **SQLite** via SQLAlchemy 2.0 (Postgres-compatible) | Stores saved views, ETL audit logs, PDF review queue, and user formula drafts without contending with DuckDB single-writer locks. |
| **Backend API** | **Python 3.12+, FastAPI, Pydantic v2, Uvicorn** | Strong runtime validation for complex Query ASTs, async HTTP endpoints, native Python ecosystem for ETL, DuckDB, and NumPy/SciPy simulation. |
| **PDF & Web ETL** | **PyMuPDF (`fitz`), `pdfplumber`, `httpx`, `rapidfuzz`** | Coordinate-accurate PDF table/text extraction for Charles Davis files; fast fuzzy matching for entity resolution; rate-limited async HTTP client. |
| **Frontend Framework** | **SvelteKit (Svelte 5 Runes) + TypeScript + Tailwind CSS v4** | Fine-grained reactivity for complex shelf/filter state without virtual DOM overhead; clean SSR/SPA routing. |
| **Charting & Tables** | **Observable Plot + D3.js + Apache ECharts + TanStack Table v8** | Observable Plot & D3 handle composable Grammar-of-Graphics encodings (facets, variable `strokeWidth` line segments, bubble `r`, pitch/wagon-wheel maps); ECharts powers interactive Radar/Spider charts & high-point-count Canvas/WebGL scatter; TanStack Table handles virtualized heatmap tables. |
| **Testing & Quality** | **pytest, Hypothesis, DuckDB in-memory fixtures, Vitest, Playwright** | Fast deterministic unit/integration tests for SQL compilation, formula accuracy, ETL parsers, and browser E2E chart rendering. |

---

## 4. Exact Repository Folder Tree

```text
cricketproject/
├── ARCHITECTURE.md                     # This specification
├── IMPLEMENTATION_PLAN.md              # Phased build & verification plan
├── pyproject.toml                      # Python workspace config, deps, ruff, pytest
├── Makefile                            # Convenience targets (etl, dev-api, dev-ui, test)
├── .env.example                        # Local paths & optional Postgres DSN
├── data/                               # Git-ignored local data directory
│   ├── raw/                            # Cached downloads (cricsheet/, afg/, charles_davis/, scorecards/)
│   ├── parquet/                        # Optional partitioned Parquet exports
│   ├── cricwar.duckdb                  # Primary DuckDB analytical database
│   └── metadata.sqlite                 # Operational metadata & review queue DB
│
├── backend/
│   ├── app/
│   │   ├── main.py                     # FastAPI factory, CORS, lifespan, DuckDB read-pool
│   │   ├── config.py                   # Pydantic Settings
│   │   ├── db/
│   │   │   ├── duckdb_client.py        # Read-only pooled connection + hot-reload hook
│   │   │   ├── metadata_db.py          # SQLAlchemy engine & ORM models (views, queue, runs)
│   │   │   └── migrations/             # Versioned SQL DDL scripts (001_core.sql, ...)
│   │   ├── schemas/                    # Pydantic v2 request/response DTOs
│   │   │   ├── query.py                # FilterAST, QueryRequest, QueryResponse
│   │   │   ├── formulas.py             # FormulaSpec, MetricMetadata
│   │   │   ├── player.py               # PlayerProfile, Splits, Matchups, Trajectory
│   │   │   ├── views.py                # SavedViewCreate, SavedViewResponse
│   │   │   └── extensions.py           # HawkEyeQuery, SimulationRequest/Response
│   │   ├── query_engine/
│   │   │   ├── registry.py             # Allowlisted dimensions, columns & granularity rules
│   │   │   ├── ast_validator.py        # Validates AST, resolves table routing & scope
│   │   │   ├── sql_compiler.py         # Parameterized DuckDB SQL generator
│   │   │   ├── baseline_compiler.py    # Generates context-par CTEs for True Stats
│   │   │   └── executor.py             # Runs query, attaches coverage & timing metadata
│   │   ├── formula_engine/
│   │   │   ├── loader.py               # Loads & validates /formulas/*.yaml + plugins
│   │   │   ├── dag.py                  # Dependency graph, topological sort, cycle checks
│   │   │   ├── expression_parser.py    # Safe arithmetic/SQL expression compiler
│   │   │   └── plugin_runner.py        # Sandboxed hooks for model-based metrics (WAR)
│   │   ├── services/
│   │   │   ├── analysis_service.py     # Orchestrates QueryEngine + FormulaEngine
│   │   │   ├── player_service.py       # Deep-dive player scouting & peer percentiles
│   │   │   ├── metadata_service.py     # Autocomplete entities, filter options, saved views
│   │   │   └── review_service.py       # Manual review queue inspection & approval
│   │   ├── plugins/                    # Phase 7 extension interfaces
│   │   │   ├── base.py                 # SpatialTrackingProvider & SimulationEngine Protocols
│   │   │   ├── hawkeye/                # Pitch map, bee-hive, wagon-wheel & xR hooks
│   │   │   └── simulator/              # Markov-chain & Monte Carlo match/innings simulator
│   │   └── api/
│   │       └── v1/
│   │           ├── router.py           # Mounts all v1 routers
│   │           ├── query.py            # POST /query, POST /query/sql-preview
│   │           ├── metadata.py         # GET /entities/*, GET /dimensions, GET /metrics
│   │           ├── formulas.py         # GET/POST/VALIDATE /formulas
│   │           ├── players.py          # GET /players/{id}/profile, /matchups, /trajectory, /radar
│   │           ├── views.py            # CRUD /views
│   │           ├── review.py           # GET/POST /review-queue
│   │           └── extensions.py       # /hawkeye/*, /simulate/*
│   └── tests/
│       ├── conftest.py                 # In-memory DuckDB synthetic cricket fixtures
│       ├── unit/                       # AST compiler, formula DAG, entity resolution, simulator
│       └── integration/                # FastAPI TestClient end-to-end API tests
│
├── etl/
│   ├── cli.py                          # Click/Typer CLI (`cricwar-etl sync ...`)
│   ├── base.py                         # BaseIngestor ABC, MatchBundle DTO, SourcePriority
│   ├── entity_resolution/
│   │   ├── register_loader.py          # Cricsheet people.csv & venues.csv importer
│   │   ├── resolver.py                 # Exact ID -> Alias -> Normalized -> Fuzzy + Queue
│   │   └── taxonomy.py                 # Canonical bowling styles, formats, continents
│   ├── validation/
│   │   ├── reconciler.py               # Verifies delivery sums == innings & match totals
│   │   ├── scorecard_rollup.py         # Derives innings_batting/bowling/fielding from deliveries
│   │   └── deduplicator.py             # Match fingerprinting & source precedence upgrades
│   ├── writer/
│   │   └── duckdb_writer.py            # Transactional idempotent staging + upsert writer
│   ├── sources/
│   │   ├── cricsheet/                  # Source A: Downloader + JSON v1.1 parser
│   │   ├── afghanistan_backfill/       # Source B: Pre-Nov 2024 archive + Cricinfo JSON client
│   │   ├── charles_davis/              # Source C: PDF extractor + state machine + review emit
│   │   └── historical_scorecards/      # Source D: 1877+ scorecard-only scraper & parser
│   └── tests/
│       ├── fixtures/                   # Sample JSONs, mock commentary, synthetic PDF pages
│       └── test_*.py                   # Parser, resolver, reconciler, idempotency tests
│
├── formulas/                           # Declarative Metric & True Stats Registry
│   ├── standard_batting.yaml           # Runs, Avg, SR, 50s, 100s, Boundary %, Dot %
│   ├── standard_bowling.yaml           # Wickets, Avg, Econ, SR, 5w, Dot %, Maidens
│   ├── true_stats.yaml                 # True Average, True SR, True Econ, Venue/Era Par
│   ├── impact_war.yaml                 # Runs Above Replacement, Batting/Bowling WAR, Impact Index
│   └── plugins/                        # Optional Python plugins for multi-pass metrics
│       └── war_model.py
│
└── frontend/
    ├── package.json
    ├── svelte.config.js
    ├── vite.config.ts
    ├── tsconfig.json
    ├── src/
    │   ├── app.css                     # Tailwind CSS v4 + design tokens
    │   ├── lib/
    │   │   ├── api/                    # Typed OpenAPI/fetch client
    │   │   ├── stores/                 # Svelte 5 rune state (queryState, shelfState, theme)
    │   │   ├── types/                  # Shared TS types matching Pydantic schemas
    │   │   ├── components/
    │   │   │   ├── filters/            # Statsguru Filter Sidebar & condition pills
    │   │   │   ├── shelf/              # Drag-and-drop Variable Mapper (X, Y, Size, Width, Facet)
    │   │   │   ├── charts/
    │   │   │   │   ├── ChartCanvas.svelte      # Router dispatching to Plot/D3/ECharts/Table
    │   │   │   │   ├── PlotBarChart.svelte     # Grouped / Stacked / Horizontal bars
    │   │   │   │   ├── PlotLineChart.svelte    # Multi-series + variable strokeWidth segments
    │   │   │   │   ├── PlotScatterChart.svelte # Bubble size (r), shape, color, facets
    │   │   │   │   ├── EChartsRadar.svelte     # Multi-axis Spider/Radar with peer envelopes
    │   │   │   │   ├── DataTable.svelte        # TanStack Table + heatmap shading + CSV export
    │   │   │   │   ├── SpatialPitchMap.svelte  # Phase 7 Hawk-Eye pitch/wagon-wheel canvas
    │   │   │   │   └── TooltipCard.svelte      # Rich multi-metric unplotted hover card
    │   │   │   └── player/             # KPI cards, Split tables, Matchup matrix, Form chart
    │   └── routes/
    │       ├── +layout.svelte          # Top nav (Analysis, Players, Formulas, Simulator, Admin)
    │       ├── +page.svelte            # Analysis View (Tableau-Style Workspace)
    │       ├── players/
    │       │   ├── +page.svelte        # Player directory & search
    │       │   └── [id]/+page.svelte   # Player Deep-Dive Scouting Profile
    │       ├── formulas/+page.svelte   # Formula Explorer & Live Validator
    │       ├── simulator/+page.svelte  # Phase 7 Match/Innings Simulator UI
    │       └── admin/review/+page.svelte # ETL Review Queue UI (Charles Davis & Aliases)
    └── tests/
        ├── unit/                       # Shelf encoding & state serializer tests (Vitest)
        └── e2e/                        # Playwright browser verification specs
```

---

## 5. Database DDL Schemas

### 5.1 DuckDB Analytical Schema (`backend/app/db/migrations/001_core.sql`)

```sql
-- ============================================================================
-- 1. ENTITY RESOLUTION LAYER (Anchored to Cricsheet Register)
-- ============================================================================

CREATE TABLE IF NOT EXISTS players (
    player_id           VARCHAR PRIMARY KEY,  -- Cricsheet 8-char hex ID or deterministic 'cw_<sha1_10>'
    name                VARCHAR NOT NULL,     -- Display name (e.g., "V Kohli")
    unique_name         VARCHAR NOT NULL,     -- Disambiguated name (e.g., "V Kohli")
    full_name           VARCHAR,              -- Full name (e.g., "Virat Kohli")
    batting_hand        VARCHAR DEFAULT 'UNK' CHECK (batting_hand IN ('RHB', 'LHB', 'UNK')),
    bowling_style       VARCHAR DEFAULT 'UNK',-- Canonical code: RF, RFM, RM, LF, LFM, OB, LB, SLA, LWS, UNK
    bowling_category    VARCHAR DEFAULT 'UNK' CHECK (bowling_category IN ('pace', 'spin', 'UNK')),
    bowling_arm         VARCHAR DEFAULT 'UNK' CHECK (bowling_arm IN ('right', 'left', 'UNK')),
    country_primary     VARCHAR,
    gender              VARCHAR DEFAULT 'male' CHECK (gender IN ('male', 'female', 'UNK')),
    dob                 DATE,
    -- Cross-source canonical keys
    cricsheet_id        VARCHAR UNIQUE,
    cricinfo_id         BIGINT UNIQUE,
    cricketarchive_id   BIGINT UNIQUE,
    charles_davis_id    VARCHAR UNIQUE,
    metadata_json       JSON,
    updated_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS player_aliases (
    alias_id            VARCHAR PRIMARY KEY,
    player_id           VARCHAR NOT NULL REFERENCES players(player_id),
    source              VARCHAR NOT NULL,     -- 'cricsheet', 'cricinfo', 'charles_davis', 'scorecard'
    raw_name            VARCHAR NOT NULL,
    normalized_name     VARCHAR NOT NULL,     -- Lowercased, stripped punctuation/initials normalized
    confidence          DOUBLE DEFAULT 1.0,
    verified            BOOLEAN DEFAULT FALSE,
    UNIQUE (source, raw_name)
);

CREATE TABLE IF NOT EXISTS venues (
    venue_id            VARCHAR PRIMARY KEY,  -- Canonical ID (Cricsheet venue key or 'vn_<sha1_10>')
    name                VARCHAR NOT NULL,
    city                VARCHAR,
    country             VARCHAR NOT NULL,
    continent           VARCHAR NOT NULL,     -- Asia, Europe, Oceania, Africa, Americas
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
    venue_id            VARCHAR NOT NULL REFERENCES venues(venue_id),
    source              VARCHAR NOT NULL,
    raw_name            VARCHAR NOT NULL,
    normalized_name     VARCHAR NOT NULL,
    UNIQUE (source, raw_name)
);

CREATE TABLE IF NOT EXISTS teams (
    team_id             VARCHAR PRIMARY KEY,  -- Slug e.g. 'ind', 'aus', 'afg', 'ipl_csk'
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
    tournament_name     VARCHAR,              -- e.g., "ICC Cricket World Cup", "IPL", "The Ashes"
    season              VARCHAR NOT NULL,     -- e.g., "1876/77", "2024/25"
    format              VARCHAR NOT NULL,
    gender              VARCHAR NOT NULL DEFAULT 'male',
    start_date          DATE,
    end_date            DATE,
    host_country        VARCHAR,
    is_multilateral     BOOLEAN DEFAULT FALSE
);

CREATE TABLE IF NOT EXISTS matches (
    match_id                VARCHAR PRIMARY KEY,  -- Canonical ID (deterministic fingerprint or Cricsheet ID)
    match_fingerprint       VARCHAR NOT NULL UNIQUE, -- sha1(format|gender|start_date|sorted_teams|venue_id)
    series_id               VARCHAR REFERENCES series(series_id),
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
    venue_id                VARCHAR REFERENCES venues(venue_id),
    host_country            VARCHAR,
    host_continent          VARCHAR,
    team_1_id               VARCHAR NOT NULL REFERENCES teams(team_id),
    team_2_id               VARCHAR NOT NULL REFERENCES teams(team_id),
    home_team_id            VARCHAR REFERENCES teams(team_id), -- NULL if neutral venue
    is_neutral_venue        BOOLEAN DEFAULT FALSE,
    day_night               VARCHAR DEFAULT 'day' CHECK (day_night IN ('day', 'day_night', 'night', 'UNK')),
    balls_per_over_default  INTEGER NOT NULL DEFAULT 6,        -- Handles historical 4/5/8-ball overs
    overs_limit             INTEGER,                           -- NULL for Tests/FC
    toss_winner_id          VARCHAR REFERENCES teams(team_id),
    toss_decision           VARCHAR CHECK (toss_decision IN ('bat', 'field', NULL)),
    winner_id               VARCHAR REFERENCES teams(team_id),
    result_type             VARCHAR NOT NULL CHECK (result_type IN (
                                'win', 'draw', 'tie', 'no_result', 'abandoned', 'awarded'
                            )),
    win_by_runs             INTEGER,
    win_by_wickets          INTEGER,
    win_by_innings          BOOLEAN DEFAULT FALSE,
    is_dls                  BOOLEAN DEFAULT FALSE,
    is_super_over           BOOLEAN DEFAULT FALSE,
    player_of_match_id      VARCHAR REFERENCES players(player_id),
    -- Hybrid granularity & provenance
    data_granularity        VARCHAR NOT NULL CHECK (data_granularity IN ('ball_by_ball', 'scorecard_only')),
    primary_source          VARCHAR NOT NULL, -- 'cricsheet', 'afg_backfill_archive', 'afg_backfill_cricinfo', 'charles_davis_pdf', 'historical_scorecard'
    source_priority         INTEGER NOT NULL, -- 1 (highest) to 5 (lowest)
    source_match_id         VARCHAR NOT NULL,
    source_checksum         VARCHAR,
    ingested_at             TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Enables Statsguru filters: Captain, Wicketkeeper, Debut, Final match, Home/Away/Neutral, Match Result per team
CREATE TABLE IF NOT EXISTS match_squads (
    match_id                    VARCHAR NOT NULL REFERENCES matches(match_id),
    team_id                     VARCHAR NOT NULL REFERENCES teams(team_id),
    opposition_id               VARCHAR NOT NULL REFERENCES teams(team_id),
    player_id                   VARCHAR NOT NULL REFERENCES players(player_id),
    batting_order_xi            INTEGER,
    is_captain                  BOOLEAN DEFAULT FALSE,
    is_wicketkeeper             BOOLEAN DEFAULT FALSE,
    is_debut_in_format          BOOLEAN DEFAULT FALSE,
    is_final_in_format          BOOLEAN DEFAULT FALSE,
    player_format_match_seq     INTEGER,      -- 1st, 2nd, ..., Nth match for player in this format
    home_away_neutral           VARCHAR NOT NULL CHECK (home_away_neutral IN ('home', 'away', 'neutral')),
    team_result                 VARCHAR NOT NULL CHECK (team_result IN ('won', 'lost', 'drawn', 'tied', 'no_result')),
    PRIMARY KEY (match_id, player_id)
);

CREATE TABLE IF NOT EXISTS innings (
    match_id                VARCHAR NOT NULL REFERENCES matches(match_id),
    innings_number          INTEGER NOT NULL, -- 1..4 (regular), 5..N (super overs)
    is_super_over           BOOLEAN DEFAULT FALSE,
    team_innings_index      INTEGER NOT NULL, -- 1 or 2 for this team in this match
    batting_team_id         VARCHAR NOT NULL REFERENCES teams(team_id),
    bowling_team_id         VARCHAR NOT NULL REFERENCES teams(team_id),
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
    match_id                VARCHAR NOT NULL REFERENCES matches(match_id),
    innings_number          INTEGER NOT NULL,
    team_id                 VARCHAR NOT NULL REFERENCES teams(team_id),
    opposition_id           VARCHAR NOT NULL REFERENCES teams(team_id),
    player_id               VARCHAR NOT NULL REFERENCES players(player_id),
    batting_position        INTEGER,
    did_not_bat             BOOLEAN DEFAULT FALSE,
    runs                    INTEGER DEFAULT 0,
    balls_faced             INTEGER,          -- Nullable for pre-ball-count historical scorecards
    minutes_batted          INTEGER,
    fours                   INTEGER,
    sixes                   INTEGER,
    dots                    INTEGER,
    is_dismissed            BOOLEAN DEFAULT FALSE,
    dismissal_kind          VARCHAR,          -- bowled, caught, lbw, run out, stumped, retired hurt, etc.
    bowler_id               VARCHAR REFERENCES players(player_id),
    fielder_id              VARCHAR REFERENCES players(player_id),
    team_score_at_entry     INTEGER,
    team_wickets_at_entry   INTEGER,
    data_granularity        VARCHAR NOT NULL,
    source_tag              VARCHAR NOT NULL,
    PRIMARY KEY (match_id, innings_number, player_id)
);

CREATE TABLE IF NOT EXISTS innings_bowling (
    match_id                VARCHAR NOT NULL REFERENCES matches(match_id),
    innings_number          INTEGER NOT NULL,
    team_id                 VARCHAR NOT NULL REFERENCES teams(team_id),
    opposition_id           VARCHAR NOT NULL REFERENCES teams(team_id),
    player_id               VARCHAR NOT NULL REFERENCES players(player_id),
    bowling_position        INTEGER,
    did_not_bowl            BOOLEAN DEFAULT FALSE,
    overs_text              VARCHAR,
    balls_bowled            INTEGER,          -- Exact legal balls (respects 4/5/6/8-ball overs)
    maidens                 INTEGER,
    runs_conceded           INTEGER DEFAULT 0,
    wickets                 INTEGER DEFAULT 0,
    wides                   INTEGER,
    noballs                 INTEGER,
    dots                    INTEGER,
    fours_conceded          INTEGER,
    sixes_conceded          INTEGER,
    data_granularity        VARCHAR NOT NULL,
    source_tag              VARCHAR NOT NULL,
    PRIMARY KEY (match_id, innings_number, player_id)
);

CREATE TABLE IF NOT EXISTS innings_fielding (
    match_id                VARCHAR NOT NULL REFERENCES matches(match_id),
    innings_number          INTEGER NOT NULL,
    team_id                 VARCHAR NOT NULL REFERENCES teams(team_id),
    opposition_id           VARCHAR NOT NULL REFERENCES teams(team_id),
    player_id               VARCHAR NOT NULL REFERENCES players(player_id),
    catches                 INTEGER DEFAULT 0,
    catches_wk              INTEGER DEFAULT 0,
    stumpings               INTEGER DEFAULT 0,
    run_outs_direct         INTEGER DEFAULT 0,
    run_outs_assist         INTEGER DEFAULT 0,
    data_granularity        VARCHAR NOT NULL,
    PRIMARY KEY (match_id, innings_number, player_id)
);

-- ============================================================================
-- 4. GRANULAR BALL-BY-BALL LAYER (Modern Era + Reconstructed)
-- ============================================================================

CREATE TABLE IF NOT EXISTS deliveries (
    delivery_id                 BIGINT PRIMARY KEY,
    match_id                    VARCHAR NOT NULL REFERENCES matches(match_id),
    innings_number              INTEGER NOT NULL,
    is_super_over               BOOLEAN DEFAULT FALSE,
    over_number                 INTEGER NOT NULL,  -- 0-indexed (0 = 1st over)
    ball_in_over                INTEGER NOT NULL,  -- 1-indexed sequence within over
    legal_ball_in_innings       INTEGER,           -- Cumulative legal balls (1..N)
    balls_per_over              INTEGER NOT NULL DEFAULT 6,
    batting_team_id             VARCHAR NOT NULL REFERENCES teams(team_id),
    bowling_team_id             VARCHAR NOT NULL REFERENCES teams(team_id),
    batter_id                   VARCHAR NOT NULL REFERENCES players(player_id),
    non_striker_id              VARCHAR REFERENCES players(player_id),
    bowler_id                   VARCHAR NOT NULL REFERENCES players(player_id),
    -- Runs & extras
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
    -- Precomputed flags for vectorized aggregation speed
    is_legal_ball               BOOLEAN NOT NULL,  -- wides = 0 AND noballs = 0
    is_batter_ball_faced        BOOLEAN NOT NULL,  -- wides = 0
    is_boundary_four            BOOLEAN NOT NULL DEFAULT FALSE,
    is_boundary_six             BOOLEAN NOT NULL DEFAULT FALSE,
    is_dot_ball_batter          BOOLEAN NOT NULL DEFAULT FALSE,
    is_dot_ball_bowler          BOOLEAN NOT NULL DEFAULT FALSE,
    -- Wicket details
    is_wicket                   BOOLEAN NOT NULL DEFAULT FALSE,
    is_bowler_wicket            BOOLEAN NOT NULL DEFAULT FALSE,
    wicket_kind                 VARCHAR,
    player_out_id               VARCHAR REFERENCES players(player_id),
    fielder_1_id                VARCHAR REFERENCES players(player_id),
    fielder_2_id                VARCHAR REFERENCES players(player_id),
    -- Live match state before delivery
    team_score_before           INTEGER,
    team_wickets_before         INTEGER,
    phase                       VARCHAR,           -- T20: powerplay/middle/death; ODI: pp1/middle/death; Test: new_ball/old_ball/post_80
    -- Provenance
    source_tag                  VARCHAR NOT NULL,
    source_confidence           DOUBLE DEFAULT 1.0,
    -- Phase 7 Extension Columns (Hawk-Eye Tracking & Simulation/Win-Prob)
    pitch_x                     DOUBLE,            -- Lateral pitch coordinate (meters from stump center)
    pitch_y                     DOUBLE,            -- Length from batter stumps (meters)
    release_speed               DOUBLE,            -- km/h
    deviation                   DOUBLE,            -- Post-bounce lateral deviation (degrees)
    swing                       DOUBLE,            -- Pre-bounce lateral air movement (degrees)
    impact_x                    DOUBLE,
    impact_y                    DOUBLE,
    wagon_x                     DOUBLE,            -- Field landing X (-1..1 normalized)
    wagon_y                     DOUBLE,            -- Field landing Y (-1..1 normalized)
    line_bucket                 VARCHAR,           -- wide_outside_off, outside_off, stumps, leg, wide_leg
    length_bucket               VARCHAR,           -- yorker, full, good, short_of_length, bouncer
    control_flag                BOOLEAN,           -- TRUE = controlled shot, FALSE = false shot/edge
    win_prob                    DOUBLE,            -- Pre-ball batting team win probability [0, 1]
    expected_runs               DOUBLE             -- Spatial/state expected runs model output
);

-- ============================================================================
-- 5. MATERIALIZED CONTEXT BASELINE VIEWS (Accelerated True Stats)
-- ============================================================================
-- Rebuilt incrementally or after ETL batches to make Phase 4 True Stats instant.

CREATE TABLE IF NOT EXISTS context_par_batting (
    match_id                VARCHAR NOT NULL,
    innings_number          INTEGER NOT NULL,
    phase                   VARCHAR,               -- NULL for scorecard-only matches
    bowling_category        VARCHAR,               -- pace/spin/NULL
    total_runs              INTEGER NOT NULL,
    total_balls             INTEGER NOT NULL,
    total_dismissals        INTEGER NOT NULL,
    PRIMARY KEY (match_id, innings_number, phase, bowling_category)
);
```

> **Note on DuckDB Indexing & Physical Ordering:** DuckDB relies on zonemaps (min/max statistics per row group of 122,880 rows) rather than B-trees. During ETL batch commits, `deliveries` is physically sorted by `(format_derived / start_date, match_id, innings_number, over_number, ball_in_over)` and `innings_batting` / `innings_bowling` by `(match_id, innings_number)`, enabling zonemap pruning for date-range, format, and match queries.

### 5.2 SQLite / PostgreSQL Operational Metadata Schema (`metadata.sqlite`)

```sql
-- Saved Tableau-style Analysis Views
CREATE TABLE saved_views (
    view_id         TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    description     TEXT,
    query_ast_json  TEXT NOT NULL,    -- Serialized QueryRequest
    viz_config_json TEXT NOT NULL,    -- Chart type + Shelf encodings (x, y, size, strokeWidth, facets, radar)
    created_at      DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at      DATETIME DEFAULT CURRENT_TIMESTAMP
);

-- Custom User Formula Overrides / Drafts (merged with /formulas/*.yaml)
CREATE TABLE custom_formulas (
    formula_id      TEXT PRIMARY KEY,
    slug            TEXT UNIQUE NOT NULL,
    yaml_source     TEXT NOT NULL,
    enabled         BOOLEAN DEFAULT TRUE,
    updated_at      DATETIME DEFAULT CURRENT_TIMESTAMP
);

-- ETL Ingestion Audit & Watermarks
CREATE TABLE etl_runs (
    run_id          TEXT PRIMARY KEY,
    source          TEXT NOT NULL,
    started_at      DATETIME NOT NULL,
    finished_at     DATETIME,
    status          TEXT NOT NULL,    -- running, succeeded, failed, partial
    matches_added   INTEGER DEFAULT 0,
    matches_updated INTEGER DEFAULT 0,
    matches_skipped INTEGER DEFAULT 0,
    queued_reviews  INTEGER DEFAULT 0,
    error_log       TEXT
);

-- Manual Review Queue (Charles Davis PDFs & Ambiguous Entity Resolution)
CREATE TABLE etl_review_queue (
    review_id       TEXT PRIMARY KEY,
    source          TEXT NOT NULL,    -- 'charles_davis_pdf', 'entity_resolver', etc.
    issue_type      TEXT NOT NULL,    -- 'player_ambiguous', 'venue_ambiguous', 'innings_total_mismatch', 'parse_failure'
    severity        TEXT NOT NULL,    -- 'blocking', 'warning'
    reference_key   TEXT NOT NULL,    -- e.g., PDF filename + match/innings or raw player name
    payload_json    TEXT NOT NULL,    -- Raw snippet, candidates, discrepancy diff
    status          TEXT DEFAULT 'pending', -- pending, approved, resolved, rejected
    resolution_json TEXT,             -- Chosen canonical ID or manual corrected delivery rows
    created_at      DATETIME DEFAULT CURRENT_TIMESTAMP,
    resolved_at     DATETIME
);
```

---

## 6. Multi-Source ETL & Entity Resolution Architecture (Phases 1–2)

### 6.1 Source Precedence & Idempotent Upgrade Policy

| Priority | Source Key | Coverage | Granularity |
| :---: | :--- | :--- | :--- |
| **1 (Highest)** | `cricsheet` | Tests, ODIs, T20Is, major franchise leagues (IPL, BBL, PSL, CPL, Hundred, SA20, etc.) | `ball_by_ball` |
| **2** | `afg_backfill_archive` | Pre-Nov 2024 Cricsheet archives for Afghanistan Men's internationals | `ball_by_ball` |
| **3** | `afg_backfill_cricinfo` | Post-Nov 2024 & omitted Afghanistan Men's internationals via structured commentary JSON endpoints | `ball_by_ball` |
| **4** | `charles_davis_pdf` | Legacy historical ball-by-ball records (e.g., pre-Cricsheet Tests/ODIs) via PDF extraction | `ball_by_ball` |
| **5 (Baseline)** | `historical_scorecard` | All Test (1877+), ODI (1971+), T20I (2005+) matches missing ball-by-ball data | `scorecard_only` |

**Deduplication & Upgrade Algorithm:**
1. Every ingestor emits a canonical `MatchBundle` containing `MatchRecord`, `SquadRecords[]`, `InningsRecords[]`, optional `DeliveryRecords[]`, and `ScorecardRecords` (or auto-rolled-up from deliveries).
2. A deterministic `match_fingerprint = sha1(format | gender | start_date | min(team_a, team_b) | max(team_a, team_b) | venue_id)` identifies the physical match across all sources.
3. On upsert:
   - If fingerprint does not exist → insert new `match_id`.
   - If fingerprint exists and `incoming.source_priority < existing.source_priority` (higher quality, e.g., `ball_by_ball` replacing `scorecard_only`) → atomically upgrade match, preserving the canonical `match_id` so saved links/bookmarks never break.
   - If `incoming.source_priority == existing.source_priority` and `checksum` changed → re-ingest idempotently inside a DuckDB transaction.
   - If `incoming.source_priority > existing.source_priority` → skip without overwriting.

### 6.2 Entity Resolution Pipeline
1. **Bootstrap:** Ingest Cricsheet `people.csv` (mapping `identifier`, `key_cricinfo`, `key_cricketarchive`, `name`, `unique_name`) and canonical `venues.csv` into `players`, `venues`, and alias tables.
2. **Resolution Cascade (Deterministic → Fuzzy → Review):**
   - **Tier 1 (Exact External Key):** Match `cricsheet_id`, `cricinfo_id`, or `cricketarchive_id`.
   - **Tier 2 (Exact Alias):** Match `(source, raw_name)` in `player_aliases` / `venue_aliases`.
   - **Tier 3 (Context-Scoped Normalized Match):** Match normalized name + `(team_id, active_year_window ± 15y)`.
   - **Tier 4 (Fuzzy Match via `rapidfuzz`):** Token-sort ratio ≥ 92% within team/era window → auto-link with `verified=FALSE` if unambiguous gap > 8% over runner-up; otherwise emit to `etl_review_queue` (`player_ambiguous`) for one-click admin confirmation.

### 6.3 Reconciliation Assertions
Before any `ball_by_ball` match commits to DuckDB:
- `SUM(runs_batter + runs_extras) == innings.total_runs` (tolerance 0; mismatches routed to `etl_review_queue` for Charles Davis PDFs).
- `COUNT(is_wicket AND wicket_kind != 'retired hurt') == innings.total_wickets`.
- Individual batter runs and bowler wickets derived from `deliveries` match summary lines when available.

---

## 7. Statsguru-Grade Dynamic Query & Filter Engine (Phase 3)

### 7.1 Composable Filter AST
Queries arrive as a structured JSON AST supporting nested `AND` / `OR` / `NOT` groups and typed filter predicates across every Statsguru dimension:

- **Entities:** `player_id`, `batter_id`, `bowler_id`, `team_id`, `opposition_id`, `is_captain`, `is_wicketkeeper`, `is_debut_in_format`, `is_final_in_format`.
- **Geography & Conditions:** `host_country`, `host_continent`, `venue_id`, `home_away_neutral` (`home`/`away`/`neutral`), `day_night`.
- **Temporal:** `start_date` range, `season`, `calendar_year`, `series_id`, `tournament_name`, `match_number_in_series`.
- **Match Context:** `format`, `gender`, `team_result` (`won`/`lost`/`drawn`/`tied`/`no_result`), `toss_winner`, `toss_decision`, `innings_number` (1/2/3/4), `team_innings_index`, `team_score_range`, `team_wickets_range`, `match_aggregate_runs` / `match_aggregate_wickets`.
- **Ball-by-Ball Granular (triggers `deliveries` table routing):** `phase` (`powerplay`, `middle`, `death`, `new_ball`, `old_ball`), `over_number` range, `bowler_category` (`pace`/`spin`), `bowler_arm` (`left`/`right`), `bowling_style` (e.g., `SLA`, `LB`, `RF`), `batter_hand` (`RHB`/`LHB`), `line_bucket`, `length_bucket`, `release_speed` range.
- **Post-Aggregation (`HAVING`) Cutoffs:** Min/max `innings_batted`, `balls_faced`, `runs`, `overs_bowled`, `wickets`, `matches`, or any custom metric.
- **Group By / View Modes:** `player`, `team`, `opposition`, `venue`, `host_country`, `calendar_year`, `season`, `series`, `format`, `phase`, `bowling_style`, `innings_number`, `match` (match-by-match list), `innings` (innings-by-innings list), or multi-dimensional combinations (e.g., `["player", "phase"]` for faceting).

### 7.2 Automatic Granularity Routing
```mermaid
flowchart LR
    Q["Incoming QueryRequest"] --> CHECK{"Any ball-level filter\nor delivery-only metric?"}
    CHECK -->|No| SC["Route to Scorecard Layer\n(innings_batting / innings_bowling\n+ matches + match_squads)"]
    CHECK -->|Yes| DEL["Route to Deliveries Layer\n(deliveries + matches\n+ match_squads + players)"]
    SC --> META1["coverage: all_eras\n(ball_by_ball + scorecard_only)"]
    DEL --> META2["coverage: ball_by_ball_only\n(reports excluded legacy match count)"]
```

---

## 8. Custom Metrics & "True Stats" Formula Engine (Phase 4)

Metrics are defined declaratively in `/formulas/*.yaml` and loaded into a validated DAG at startup (with live reload/validation endpoint).

### 8.1 Example Declarative Formula Specification (`formulas/true_stats.yaml`)

```yaml
metrics:
  - slug: batting_average
    label: "Batting Average"
    domain: batting
    granularity: scorecard
    format: "0.00"
    higher_is_better: true
    expression: "SUM(runs) / NULLIF(SUM(CASE WHEN is_dismissed THEN 1 ELSE 0 END), 0)"

  - slug: strike_rate
    label: "Strike Rate"
    domain: batting
    granularity: scorecard
    format: "0.00"
    higher_is_better: true
    expression: "(SUM(runs) * 100.0) / NULLIF(SUM(balls_faced), 0)"

  - slug: expected_strike_rate
    label: "Expected SR (Match/Phase/Style Par)"
    domain: batting
    granularity: ball_by_ball
    format: "0.00"
    baseline:
      match_on: [match_id, innings_number, phase, bowler_bowling_category]
      exclude_self: true
      fallback_hierarchy:
        - [match_id, innings_number, phase]
        - [venue_id, calendar_year_window_3y, format, phase]
      weight_by: balls_faced
      aggregate_expr: "(SUM(baseline_runs) * 100.0) / NULLIF(SUM(baseline_balls), 0)"

  - slug: true_strike_rate
    label: "True Strike Rate (+/- vs Par)"
    domain: batting
    granularity: ball_by_ball
    format: "+0.00"
    higher_is_better: true
    depends_on: [strike_rate, expected_strike_rate]
    expression: "strike_rate - expected_strike_rate"

  - slug: true_average
    label: "True Average (+/- vs Par)"
    domain: batting
    granularity: ball_by_ball
    format: "+0.00"
    higher_is_better: true
    depends_on: [batting_average, expected_batting_average]
    expression: "batting_average - expected_batting_average"

  - slug: batting_war
    label: "Batting WAR (Era/Venue Adjusted)"
    domain: batting
    granularity: ball_by_ball
    format: "0.00"
    higher_is_better: true
    plugin: "formulas.plugins.war_model:compute_batting_war"
```

### 8.2 Compilation Flow
1. **Expression Safety:** Expressions are parsed via a restricted AST grammar allowing only allowlisted column/metric tokens, SQL aggregate primitives (`SUM`, `AVG`, `COUNT`, `MIN`, `MAX`, `NULLIF`, `COALESCE`, `CASE`), and arithmetic operators.
2. **Baseline CTE Generation:** Any requested metric with a `baseline` block triggers `baseline_compiler.py`, which builds a DuckDB CTE computing the exact leave-one-out (`exclude_self: true`) par using `SUM(...) OVER (PARTITION BY ...) - player_contribution`, weighted by each batter's balls faced/innings in each context slice.
3. **First-Class Integration:** Compiled metrics appear automatically in `/api/v1/metrics`, the Query AST (`metrics`, `having`, `sort`), the Analysis View shelf, and the Player View cards/radars.

---

## 9. REST API Contracts (`/api/v1`)

All endpoints return JSON with strict Pydantic v2 schemas and standard error envelopes `{ "error": { "code", "message", "details" } }`.

### 9.1 Core Analytical Query — `POST /api/v1/query`

**Request:**
```json
{
  "domain": "batting",
  "group_by": ["player", "phase"],
  "metrics": [
    "matches", "innings", "runs", "batting_average", "strike_rate",
    "true_average", "true_strike_rate", "boundary_pct", "batting_war"
  ],
  "filters": {
    "op": "AND",
    "conditions": [
      { "field": "format", "operator": "in", "value": ["T20I", "FRANCHISE_T20"] },
      { "field": "calendar_year", "operator": "between", "value": [2020, 2026] },
      { "field": "bowler_category", "operator": "eq", "value": "spin" }
    ]
  },
  "having": [
    { "metric": "balls_faced", "operator": "gte", "value": 150 }
  ],
  "sort": [
    { "field": "true_strike_rate", "direction": "desc" }
  ],
  "limit": 500,
  "offset": 0,
  "include_sql_debug": false
}
```

**Response:**
```json
{
  "columns": [
    { "key": "player_id", "label": "Player ID", "type": "id", "role": "dimension" },
    { "key": "player_name", "label": "Player", "type": "string", "role": "dimension" },
    { "key": "phase", "label": "Phase", "type": "string", "role": "dimension" },
    { "key": "true_strike_rate", "label": "True Strike Rate", "type": "number", "role": "metric", "format": "+0.00", "higher_is_better": true }
  ],
  "rows": [
    { "player_id": "ba607b88", "player_name": "SA Yadav", "phase": "middle", "runs": 1420, "strike_rate": 164.2, "true_strike_rate": 31.8, "batting_war": 4.72 }
  ],
  "meta": {
    "total_rows": 142,
    "returned_rows": 142,
    "execution_ms": 38.4,
    "granularity_scope": "ball_by_ball_only",
    "matches_included": 3412,
    "scorecard_only_excluded": 0,
    "granularity_notice": "Filtered by bowler_category (ball-by-ball only)."
  }
}
```

### 9.2 Complete Endpoint Catalog

| Method | Path | Purpose | Phase |
| :--- | :--- | :--- | :---: |
| `GET` | `/api/v1/health` | DuckDB & SQLite readiness + table row counts + latest ETL timestamp | 1 |
| `POST` | `/api/v1/query` | Execute dynamic Statsguru-grade analytical query | 3 |
| `POST` | `/api/v1/query/sql-preview` | Dry-run compile AST to parameterized SQL without executing | 3 |
| `GET` | `/api/v1/metadata/dimensions` | Full catalog of filterable/groupable dimensions & enum options | 3 |
| `GET` | `/api/v1/metadata/entities/search` | Fast typeahead search for players, teams, venues, series (`?type=player&q=kohli`) | 3 |
| `GET` | `/api/v1/metrics` | List all standard, True Stats, and custom plugin metrics | 4 |
| `POST` | `/api/v1/formulas/validate` | Dry-run validate a YAML metric definition & inspect DAG dependencies | 4 |
| `POST` | `/api/v1/formulas` | Save/update custom formula definition and hot-reload registry | 4 |
| `GET/POST/PUT/DELETE` | `/api/v1/views` | Persist and share Analysis View configurations (Query AST + Shelf encodings) | 5 |
| `GET` | `/api/v1/players/{player_id}/profile` | Career KPIs (Standard + True Stats + WAR), bio, format splits | 6 |
| `GET` | `/api/v1/players/{player_id}/splits` | Phase, bowling-style, home/away, innings, and opposition splits | 6 |
| `GET` | `/api/v1/players/{player_id}/matchups` | Head-to-head batter-vs-bowler matrix (filterable by format/era) | 6 |
| `GET` | `/api/v1/players/{player_id}/trajectory` | Rolling window career form series (e.g., 10/20/50 innings rolling Avg/SR/True SR) | 6 |
| `GET` | `/api/v1/players/{player_id}/radar` | Multi-axis percentile comparison vs qualified role peers | 6 |
| `GET/POST` | `/api/v1/review-queue` | Inspect and resolve Charles Davis PDF & fuzzy entity ambiguities | 2/5 |
| `GET` | `/api/v1/extensions/hawkeye/pitch-map` | Spatial pitch/wagon-wheel aggregates for a player/filter slice | 7 |
| `POST` | `/api/v1/extensions/simulate/innings` | Run N Monte Carlo / Markov-chain innings or match simulations | 7 |
| `POST` | `/api/v1/views/reorder` | Reorder pinned customizable Quick Views | 8 |
| `GET` | `/api/v1/players/{player_id}/bio` | Cached Wikipedia/ESPNcricinfo summary bio + Wikimedia portrait URL | 8 |

---

## 10. Frontend & Composable Visualization Engine (Phases 5–6)

### 10.1 Analysis View — Tableau-Style Visual Builder
The Analysis View maintains two cleanly decoupled reactive states:
1. **`queryState`:** Maps directly to `POST /api/v1/query` (domain, filters, group_by, metrics, having, sort).
2. **`shelfState`:** Maps query output columns to visual encoding channels without requiring a new backend query when swapping visual encodings:

| Visual Channel | Supported Chart Types | Encoding Behavior |
| :--- | :--- | :--- |
| **`x`** | Bar, Line, Scatter | Continuous linear/log/time scale or ordinal band scale |
| **`y[]` (Multi-Y)** | Bar, Line, Scatter | Multiple metrics plotted as grouped/stacked bars, multi-series lines, or dual left/right Y axes |
| **`color`** | All | Categorical palette (dimensions/series) or sequential/diverging ramp (metrics) |
| **`shape`** | Scatter, Line markers | Categorical symbol encoding (`circle`, `square`, `triangle`, `diamond`, `cross`) |
| **`size` (`r`)** | Scatter / Bubble | Continuous area-scaled bubble radius (`sqrt` scale) with legend bubbles |
| **`strokeWidth`** | Line | Variable line thickness driven by a secondary metric (e.g., sample size/balls faced or WAR) rendered via segmented D3/Plot stroke paths |
| **`facetRow` (`fy`) & `facetCol` (`fx`)** | Bar, Line, Scatter | Small multiples grid (e.g., facet by `phase` × `bowling_category`) |
| **`tooltip[]`** | All | Unlimited additional unplotted metrics displayed in a structured hover card |
| **`radarAxes[]`** | Spider / Radar | 3–12 metrics normalized to 0–100 peer percentiles (or raw min-max) with overlapping entity polygons |

### 10.2 Data Table Mode
Built with **TanStack Table v8**:
- Virtualized rows for smooth scrolling over 10,000+ rows.
- Multi-column sorting, column pinning (entity name sticky left), numeric alignment.
- **Conditional Heatmap Shading:** Per-metric diverging/sequential background tint respecting `higher_is_better`.
- One-click export to CSV, JSON, and PNG/SVG chart downloads.

### 10.3 Player View (`/players/[id]`)
- **Persistent Context Bar:** Format switcher, Date/Era filter, Opposition, Home/Away, Phase filter — updates all panels synchronously.
- **Hero KPI Strip:** Standard Stats alongside **True Average**, **True Strike Rate**, and **WAR** with percentile badges.
- **Interactive Modules:** Format & Phase Split Heatmaps, Matchup Matrix (clickable cells drill into ball-by-ball breakdown), Rolling Form Trajectory (configurable window size + career-average reference line), and **Role-Peer Spider/Radar** (compare up to 4 players or role-average benchmark simultaneously).

---

## 11. Future-Ready Extension Interfaces (Phase 7)

### 11.1 Hawk-Eye / Spatial Tracking Hook (`SpatialTrackingProvider`)
- **Storage:** Already baked into nullable columns on `deliveries` (`pitch_x`, `pitch_y`, `release_speed`, `deviation`, `swing`, `impact_x`, `impact_y`, `wagon_x`, `wagon_y`, `line_bucket`, `length_bucket`, `control_flag`, `expected_runs`).
- **Backend Interface:** Python `Protocol` accepting external tracking feeds (CSV/JSON/Parquet), joining deliveries via `(match_id, innings_number, over_number, ball_in_over)`, classifying `line_bucket`/`length_bucket`, and updating tracking columns in batch.
- **Frontend Marks:** Reusable `SpatialPitchMap.svelte` (2D pitch KDE heatmap + bee-hive stump impact overlay) and `WagonWheel.svelte` (radial field zone breakdown) consuming `/api/v1/extensions/hawkeye/pitch-map`.

### 11.2 Match & Innings Simulator Hook (`SimulationEngine`)
- **Distribution Extractor:** Queries DuckDB to compute empirical outcome probability vectors $P(\text{outcome} \in \{0, 1, 2, 3, 4, 6, W, \text{wide}, \text{nb}\} \mid \text{format}, \text{venue}, \text{phase}, \text{wickets}, \text{batter}, \text{bowler\_style})$ with hierarchical Bayesian shrinkage toward era/venue/phase priors when individual matchup sample sizes are small.
- **Engine Modes:**
  1. **Markov-Chain Analytical Solver:** Exact expected score and win-probability matrix over `(balls_remaining, wickets_remaining, runs_needed)` states.
  2. **Monte Carlo Ball-by-Ball Simulator:** Vectorized NumPy simulation of $N = 10{,}000$ innings/matches supporting custom lineups, bowling rotations, and counterfactual comparisons.

---

## 12. Tertiary Features Architecture (Phase 8)

1. **Customizable Quick Views:** Extends SQLite `saved_views` with `is_quick_view` and `display_order` so users can save, edit, reorder, and delete custom presets directly from the Analysis View toolbar.
2. **Match-Level Wicketkeeper Audit:** Multi-signal offline audit job populating `match_squads.is_wicketkeeper` across all 1877–present matches (combining Charles Davis `,w`/`cwk` tags, scorecard `†` markers, stumping credits, and keeper catch inference) to make the `is_wicketkeeper` filter reliable across every format and era.
3. **Universal Bowling Style Audit:** Comprehensive enrichment pipeline resolving `UNK` entries in `players.bowling_style` / `bowling_category` / `bowling_arm` across both modern Cricsheet and legacy Charles Davis players via external cricket registers and Wikipedia infobox parsing.
4. **Intelligent Player Bio Summarizer & Portrait Cache:** Fetches and caches Wikipedia (and/or ESPNcricinfo) biography text plus Wikimedia Commons portrait URLs (with attribution) in SQLite, generating concise scouting summaries for the Player Profile header with graceful fallback when unavailable.

---

## 13. Testing & Quality Strategy

| Test Tier | Tools | Scope & Invariants Verified |
| :--- | :--- | :--- |
| **Unit Tests (Backend/ETL)** | `pytest`, `Hypothesis` | Entity resolution cascade, bowling-style taxonomy, PDF state-machine parsing, reconciliation assertions, Filter AST validation, SQL parameterization (injection fuzzing), Formula DAG cycle detection & math accuracy. |
| **Analytical Correctness Tests** | `pytest` + Golden DuckDB Fixtures | Hand-verified synthetic Test/ODI/T20I + legacy scorecard-only fixtures verifying: exact averages/SRs, 8-ball over calculations, retired hurt vs retired out handling, bowler vs non-bowler wickets, leave-one-out True Stats baselines, and hybrid granularity routing. |
| **API Integration Tests** | `pytest` + FastAPI `TestClient` | Contract validation for every `/api/v1/*` endpoint, pagination, `HAVING` thresholds, error codes, and DuckDB read-only isolation. |
| **Frontend Unit & Component Tests** | `Vitest` + Testing Library | Shelf-to-Plot/ECharts spec mapping (including variable `strokeWidth`, bubble `size`, facets, radar normalization) and URL/saved-view serialization. |
| **End-to-End Browser Tests** | `Playwright` | Full flows: applying Statsguru filters, dragging metrics to shelves, rendering each chart type, inspecting tooltips, exporting CSV, and navigating to Player View profiles. |
