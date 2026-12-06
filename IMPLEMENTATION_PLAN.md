# CricWAR — Phased Implementation Plan

> **Workflow Rule:** Strictly gated, one phase per user approval. Before executing any phase, a concise phase task checklist will be presented, implemented with full automated tests, verified in terminal/browser, and paused for sign-off before proceeding to the next phase.

---

## Phase Dependency Overview

```mermaid
flowchart LR
    P1["Phase 1\nSchema, Entity Resolution\n& ETL Framework"]
    P2["Phase 2\nMulti-Source Scrapers\n& Parsers (A–D)"]
    P3["Phase 3\nStatsguru Query &\nFilter Engine"]
    P4["Phase 4\nCustom Metrics &\nTrue Stats Engine"]
    P5["Phase 5\nAnalysis View\n(Tableau Visual Builder)"]
    P6["Phase 6\nPlayer View\n(Scouting Profile)"]
    P7["Phase 7\nHawk-Eye & Match\nSimulator Extensions"]
    P8["Phase 8\nTertiary Features\n(Quick Views, Audits & Bio AI)"]

    P1 --> P2 --> P3 --> P4 --> P5 --> P6 --> P7 --> P8
```

---

## Phase 1: Database Schema, Entity Resolution & Ingestion Framework

### Objectives
Establish the repository scaffold, versioned DuckDB & SQLite schemas, Cricsheet Register entity anchor (`people.csv` & `venues.csv`), and the idempotent `BaseIngestor` + reconciliation framework.

### Concrete Deliverables
1. **Repository & Tooling Setup:**
   - Initialize `/backend`, `/etl`, `/frontend`, `/formulas`, `/data`, `pyproject.toml`, `Makefile`, and `.env.example`.
   - Configure `ruff`, `pytest`, and FastAPI app skeleton with `GET /api/v1/health`.
2. **Database Schemas & Migrations:**
   - Implement `backend/app/db/migrations/001_core.sql` (DuckDB: `players`, `player_aliases`, `venues`, `venue_aliases`, `teams`, `series`, `matches`, `match_squads`, `innings`, `innings_batting`, `innings_bowling`, `innings_fielding`, `deliveries`, `context_par_batting`).
   - Implement `backend/app/db/metadata_db.py` (SQLAlchemy models for `saved_views`, `custom_formulas`, `etl_runs`, `etl_review_queue`).
   - Implement DuckDB read-only connection manager + migration runner CLI.
3. **Entity Resolution Engine (`/etl/entity_resolution`):**
   - Importer for Cricsheet `people.csv` and canonical `venues.csv` (with continent & country normalization).
   - 4-tier `EntityResolver` (Exact external key → Alias table → Scoped normalized match → `rapidfuzz` fuzzy match with review queue emission).
   - Canonical taxonomy mappings (`batting_hand`, `bowling_style` → `bowling_category` / `bowling_arm`, match formats).
4. **Modular ETL Core (`/etl/base.py`, `/etl/validation`, `/etl/writer`):**
   - `BaseIngestor` abstract base class & Pydantic `MatchBundle` DTO.
   - `ScorecardRollup` utility that deterministically computes `innings_batting`, `innings_bowling`, and `innings_fielding` from `deliveries` (handling retired hurt, wides/no-balls, bowler wickets, 4/5/6/8-ball overs).
   - `MatchReconciler` asserting delivery sums == innings totals & wicket counts.
   - `DuckDBWriter` with transactional idempotent upserts, match fingerprinting, and source-priority upgrades (`scorecard_only` → `ball_by_ball`).

### Verification & Exit Criteria
- `pytest` passes all unit tests on in-memory DuckDB: schema creation, `people.csv`/`venues.csv` import, fuzzy alias resolution & review-queue emission, scorecard rollup edge cases (8-ball over, retired hurt, run-out non-bowler wicket, super over), and idempotent re-ingestion + source upgrade tests.
- `GET /api/v1/health` returns `200 OK` with verified table counts.

---

## Phase 2: Multi-Source Data Scrapers & Parsers

### Objectives
Implement all four data source ingestors on top of `BaseIngestor` so CricWAR ingests comprehensive modern ball-by-ball data, Afghanistan men's backfills, Charles Davis legacy PDFs, and 1877+ historical scorecards with zero duplicates.

### Concrete Deliverables
1. **Source A — Cricsheet Ingestor (`/etl/sources/cricsheet`):**
   - Automated downloader & archive extractor for Cricsheet JSON v1.1 bundles (Tests, ODIs, T20Is, IPL, BBL, PSL, CPL, SA20, Hundred, etc.) with local cache and incremental checksum tracking.
   - Parser mapping Cricsheet JSON into `MatchBundle`, computing `phase` tags, `match_squads` (debut/final match flags, home/away/neutral, captain/keeper where available), and rolling up universal scorecards.
2. **Source B — Afghanistan Men's Backfill Ingestor (`/etl/sources/afghanistan_backfill`):**
   - Sub-adapter B1: Ingests pre-Nov 2024 Cricsheet archives for Afghanistan men's matches if provided locally.
   - Sub-adapter B2: Polite, rate-limited, locally cached client & parser for ESPNcricinfo ball-by-ball commentary JSON endpoints covering post-Nov 2024 and any omitted Afghanistan men's Tests/ODIs/T20Is, normalizing directly to `MatchBundle` and verifying reconciliation totals.
3. **Source C — Charles Davis PDF Pipeline (`/etl/sources/charles_davis`):**
   - Layout-aware PDF extractor using `pymupdf` (`fitz`) + `pdfplumber`.
   - Custom regex + finite state machine (FSM) parser reconstructing over-by-over deliveries, batter/bowler pairs, extras, and wickets from Charles Davis textual/tabular layouts.
   - Automatic routing of unparsed blocks or reconciliation mismatches to SQLite `etl_review_queue` + CLI/API commands to inspect, patch, and promote reviewed matches.
4. **Source D — Historical Scorecards Ingestor (`/etl/sources/historical_scorecards`):**
   - Scraper/parser for historical Test (1877+), ODI (1971+), and T20I (2005+) scorecards not covered by ball-by-ball sources.
   - Populates `matches` (`data_granularity = 'scorecard_only'`, `source_priority = 5`), `match_squads`, `innings`, `innings_batting`, `innings_bowling`, and `innings_fielding`.
   - Automatically skips matches already covered by higher-priority ball-by-ball sources via `match_fingerprint`.
5. **Post-Ingestion Enrichment Job:**
   - Computes `player_format_match_seq`, `is_debut_in_format`, `is_final_in_format`, and refreshes `context_par_batting`.

### Verification & Exit Criteria
- Automated parser test suites using realistic sample fixtures for all four sources (Cricsheet JSON, mock Afghanistan commentary JSON, synthetic Charles Davis PDF fixture including a deliberate mismatch to verify `etl_review_queue` routing, and 1877 historical scorecard fixture).
- End-to-end CLI smoke sync (`cricwar-etl sync --source cricsheet --limit 50` etc.) demonstrating zero duplicate matches, clean reconciliation, and verified row counts across both `ball_by_ball` and `scorecard_only` granularities.

---

## Phase 3: Statsguru-Grade Dynamic Query & Filter Engine

### Objectives
Build the composable Filter AST, allowlisted DuckDB SQL compiler, automatic granularity router, and FastAPI query & metadata endpoints supporting every ESPN Statsguru dimension.

### Concrete Deliverables
1. **Dimension & Field Registry (`/backend/app/query_engine/registry.py`):**
   - Exhaustive catalog covering Entities (Player, Team, Opposition, Captain, Keeper, Debut/Final), Geography (Host Country, Continent, Venue, Home/Away/Neutral, Day/Night), Temporal (Date range, Season, Year, Series, Tournament, Match # in series), Match Context (Format, Result, Toss, Innings 1–4, Score/Wicket state, Match aggregate thresholds), and Ball-by-Ball (Phase, Over range, Bowler category/arm/style, Batter hand, Line/Length, Speed).
2. **AST Validator & Granularity Router (`/backend/app/query_engine/ast_validator.py`):**
   - Validates nested `AND`/`OR`/`NOT` filter trees, operators (`eq`, `neq`, `in`, `not_in`, `between`, `gt`, `gte`, `lt`, `lte`, `is_null`), `group_by` dimensions, `having` cutoffs, and `sort` clauses.
   - Automatically selects scorecard layer vs `deliveries` layer and populates `granularity_scope` + `scorecard_only_excluded` metadata.
3. **Parameterized DuckDB SQL Compiler (`/backend/app/query_engine/sql_compiler.py`):**
   - Emits clean, readable, strictly parameterized DuckDB SQL (zero raw user string interpolation).
   - Supports all Statsguru view modes: Aggregated by Player/Team/Opposition/Ground/Country/Year/Series/Phase/Style, plus Match-by-Match and Innings-by-Innings lists.
4. **API Endpoints:**
   - `POST /api/v1/query`
   - `POST /api/v1/query/sql-preview`
   - `GET /api/v1/metadata/dimensions`
   - `GET /api/v1/metadata/entities/search`

### Verification & Exit Criteria
- Golden dataset test suite verifying every Statsguru filter category (e.g., *"Away Tests as Captain in 4th innings when team won"*, *"T20I Death Overs vs Left-Arm Orthodox"*, *"1877–1950 Test batting averages combining scorecard-only & ball-by-ball"*).
- Hypothesis fuzz tests confirming SQL injection payloads are rejected or safely parameterized.
- Benchmark test verifying sub-second query execution (< 250ms) on 1M+ synthetic delivery rows.

---

## Phase 4: Custom Metrics & "True Stats" Formula Engine

### Objectives
Create the declarative metric & formula registry (`/formulas/*.yaml` + optional Python plugins) with context-baseline subqueries ("True Average", "True Strike Rate", "WAR", etc.) integrated as first-class fields in the Query Engine.

### Concrete Deliverables
1. **Declarative Formula Loader & DAG (`/backend/app/formula_engine/`):**
   - Parses `/formulas/*.yaml` + user overrides from SQLite `custom_formulas`.
   - Builds metric dependency DAG with cycle detection and topological compilation order.
   - Restricted arithmetic/SQL expression parser ensuring safe compilation.
2. **Context-Baseline CTE Compiler (`/backend/app/query_engine/baseline_compiler.py`):**
   - Generates DuckDB leave-one-out (`exclude_self: true`) context-par CTEs (e.g., match-innings-phase-bowling_category par with configurable hierarchical fallbacks to venue-era par).
   - Weights baseline expectations by balls faced / innings so composite multi-match True Stats are mathematically unbiased.
3. **Built-In Formula Packs (`/formulas/`):**
   - `standard_batting.yaml`: Matches, Innings, Not Outs, Runs, HS, Average, Balls Faced, Strike Rate, 50s, 100s, Fours, Sixes, Boundary %, Dot %, Balls/Dismissal, Balls/Boundary.
   - `standard_bowling.yaml`: Overs, Maidens, Runs, Wickets, Average, Economy, Strike Rate, 4w, 5w, Dot %, Boundary Conceded %.
   - `true_stats.yaml`: Expected Average, **True Average**, Expected SR, **True Strike Rate**, Expected Economy, **True Economy**, Era-Adjusted Runs.
   - `impact_war.yaml` + `plugins/war_model.py`: Runs Above Replacement (RAR), **Batting WAR**, **Bowling WAR**, **Impact Index**, and **Control %** (auto-enabled when tracking data exists).
4. **API Endpoints:**
   - `GET /api/v1/metrics`
   - `POST /api/v1/formulas/validate`
   - `POST /api/v1/formulas`

### Verification & Exit Criteria
- Hand-calculated unit tests proving exact equality for leave-one-out `true_average`, `true_strike_rate`, `true_economy`, and `batting_war` on synthetic multi-innings matches (confirming zero self-contamination).
- DAG tests confirming cycle detection, dependency resolution, and rejection of unsafe expressions.
- Integration tests querying `true_strike_rate` and `batting_war` inside `POST /api/v1/query` with `HAVING` filters and sorting.

---

## Phase 5: Analysis View — Tableau-Style Visual Builder

### Objectives
Build the SvelteKit + Tailwind CSS interactive analytics workspace featuring the Statsguru Filter Sidebar, Drag-and-Drop / Pill-Based Variable Mapper ("Data Shelf"), composable multi-variable charting canvas, heatmap Data Table, and Saved Views persistence.

### Concrete Deliverables
1. **Frontend App Shell & State Management (`/frontend`):**
   - SvelteKit (Svelte 5) + TypeScript + Tailwind CSS v4 with clean analytical typography, dark/light theme support, and responsive workspace layout.
   - Decoupled reactive `queryState` and `shelfState` with URL hash serialization and Saved Views CRUD (`/api/v1/views`).
2. **Statsguru Filter Sidebar:**
   - Categorized accordion groups (Entities, Geography, Temporal, Match Context, Ball-by-Ball, Qualification Cutoffs).
   - Typeahead entity multi-selects, date/year pickers, active filter chips, and live **Granularity Coverage Banner** displaying included vs excluded scorecard-only matches.
3. **Data Shelf (Drag-and-Drop / Pill Variable Mapper):**
   - Interactive pill slots for: `Group By`, `X Axis`, `Y Axis (multi)`, `Color`, `Shape`, `Bubble Size (r)`, `Line Thickness (strokeWidth)`, `Facet Row (fy)`, `Facet Column (fx)`, `Tooltip Metrics (unlimited)`, and `Radar Axes`.
   - Instant chart re-encoding on shelf drag/drop without unnecessary backend re-queries when the required fields are already loaded.
4. **Composable Visualization Canvas:**
   - **Data Table (`TanStack Table v8`):** Virtualized, multi-sort, sticky entity column, per-metric conditional heatmap shading, CSV/JSON export.
   - **Bar Charts (`Observable Plot`):** Grouped, stacked, horizontal, faceted, sorted.
   - **Multi-Series Line Charts (`Observable Plot + D3`):** Multi-series, dual-Y axis, and **variable `strokeWidth` channel** rendered via segmented paths with legend key.
   - **Scatter / Bubble Plots (`Observable Plot + D3` / `ECharts` Canvas fallback for >10k points):** X/Y, Color, Shape, **Bubble Size (`r`)**, quadrant reference lines (e.g., True Avg = 0, True SR = 0), and small multiples (`fx`/`fy`).
   - **Multi-Axis Spider / Radar Charts (`Apache ECharts`):** 3–12 metrics normalized to percentile or raw range with interactive legend & peer overlays.
   - **Rich Hover Tooltips (`TooltipCard.svelte`):** Displays all plotted + arbitrary unplotted `tooltip[]` fields with formatted deltas.
5. **Formula Explorer (`/formulas`) & Review Queue (`/admin/review`):**
   - Lightweight pages to inspect/validate custom YAML formulas and approve/resolve ETL review queue entries.

### Verification & Exit Criteria
- Vitest unit tests verifying shelf-to-chart spec mapping (including variable `strokeWidth`, bubble `r`, faceting, and radar axis scaling).
- Playwright E2E tests in live browser verifying: applying Statsguru filters, switching between all 5 visualization modes (Table, Bar, Line with strokeWidth, Scatter with bubble size, Spider/Radar), verifying tooltip rendering, saving/reloading a View, and exporting CSV.

---

## Phase 6: Player View — Deep-Dive Scouting & Career Profile

### Objectives
Build the dedicated `/players/[id]` scouting workspace delivering career KPIs, format & phase splits, matchup matrices, rolling career form trajectories, and interactive role-peer spider charts.

### Concrete Deliverables
1. **Backend Player Scouting Service (`/backend/app/services/player_service.py` & `/api/v1/players/*`):**
   - `GET /api/v1/players/{id}/profile`: Bio, handedness/bowling style, career KPIs (Standard + True Stats + WAR), format breakdown.
   - `GET /api/v1/players/{id}/splits`: Phase-by-phase (Powerplay/Middle/Death or Test Ball-Age), vs Bowling Styles/Pace/Spin, Home/Away/Neutral, Innings 1–4, Opposition splits.
   - `GET /api/v1/players/{id}/matchups`: Top head-to-head bowler/batter matchups sorted by balls, dismissals, SR, or True SR.
   - `GET /api/v1/players/{id}/trajectory`: Configurable rolling window (10/20/50 innings) career form series for Average, Strike Rate, True Avg, True SR, and cumulative WAR.
   - `GET /api/v1/players/{id}/radar`: Multi-axis percentile ranks against qualified role peers (e.g., T20 middle-order batters, Test pace bowlers in the same era) with multi-player overlay support.
2. **Frontend Player Directory (`/players`) & Profile (`/players/[id]`):**
   - Fast searchable player directory with quick format/country/role filters.
   - Global filter ribbon on the profile page synchronously updating all cards, splits, matchups, trajectories, and radar plots.
   - Clickable "Open in Analysis View" deep-links from any split or matchup card to explore further in the Tableau builder.

### Verification & Exit Criteria
- Backend integration tests validating all 5 player endpoints, rolling window math, and peer percentile ranking edge cases (minimum qualification cutoffs, single-format players, pre-ball-by-ball 19th-century players gracefully hiding ball-only panels with a clear badge).
- Playwright E2E test navigating from Player Directory → Player Profile, toggling format/phase filters, comparing two players on the Radar chart, and opening a split in Analysis View.

---

## Phase 7: Future-Ready Extensions (Hawk-Eye & Match Simulator Hooks)

### Objectives
Scaffold clean, documented plugin interfaces and working reference implementations for spatial Hawk-Eye tracking visualizations and Monte Carlo / Markov-chain match & innings simulations powered by CricWAR's historical DuckDB distributions.

### Concrete Deliverables
1. **Hawk-Eye / Spatial Tracking Extension (`/backend/app/plugins/hawkeye`):**
   - `SpatialTrackingProvider` Protocol + reference synthetic/CSV tracking ingestor populating `pitch_x`, `pitch_y`, `release_speed`, `deviation`, `swing`, `wagon_x`, `wagon_y`, `line_bucket`, `length_bucket`, `control_flag`, `expected_runs`.
   - `GET /api/v1/extensions/hawkeye/pitch-map` endpoint returning pitch length/line grid densities, bee-hive coordinates, and wagon-wheel radial sector aggregates.
   - Frontend `SpatialPitchMap.svelte` & `WagonWheel.svelte` components registered as composable marks in the Analysis & Player Views.
2. **Match & Innings Simulator Extension (`/backend/app/plugins/simulator`):**
   - `SimulationEngine` Protocol + DuckDB empirical transition-distribution extractor with hierarchical Bayesian shrinkage (matchup → bowling style/phase → venue/era prior).
   - Vectorized NumPy **Monte Carlo Innings/Match Simulator** (10,000+ iterations in < 1s) + exact **Markov-Chain Expected Score / Win Probability** solver.
   - `POST /api/v1/extensions/simulate/innings` endpoint & interactive `/simulator` frontend page displaying score distribution histograms, win-probability curves, and lineup counterfactuals.

### Verification & Exit Criteria
- Unit tests verifying spatial coordinate binning (`line_bucket`/`length_bucket`), Bayesian shrinkage convergence, probability simplex invariants ($\sum p_i = 1$), deterministic seeded Monte Carlo reproducibility, and Markov-chain conservation checks.
- End-to-end API & Playwright browser verification rendering a pitch map / wagon wheel from sample tracking data and running an interactive innings simulation on `/simulator`.

---

## Phase 8: Tertiary Features Phase (Customizable Quick Views, Deep Metadata Audits & Player Bio Summarizer)

### Objectives
Polish the platform's workflow ergonomics, close remaining historical metadata gaps (match-level wicketkeepers and universal player bowling styles), and enrich Player Profiles with cached Wikipedia/ESPNcricinfo portraits and intelligent biographical summaries.

### Concrete Deliverables
1. **Customizable Quick Views:**
   - Persist user-created Quick View presets in SQLite (`saved_views` / `is_quick_view` + `display_order`), capturing the full Query AST, selected metrics, sort order, chart mode, and Data Shelf encodings.
   - REST CRUD & reorder endpoints (`GET/POST/PUT/DELETE /api/v1/views`, `POST /api/v1/views/reorder`).
   - Frontend Quick Views bar + management popover allowing users to **save current query as a Quick View**, rename, edit, reorder, pin/unpin, delete, or restore defaults.
2. **Comprehensive Match-Level Wicketkeeper Audit (`is_wicketkeeper`):**
   - Multi-signal historical & modern audit job populating `match_squads.is_wicketkeeper` accurately across all formats (1877–present):
     - Direct wicketkeeper markers from Charles Davis PDFs (`,w`, `cwk`) and scorecard `†` markers.
     - Ball-by-ball stumping credits (`wicket_kind = 'stumped'`), caught-behind / multi-catch keeper inference, and cross-referenced known designated wicketkeeper roles per team/match.
     - Review-queue logging for ambiguous multi-keeper / substitute-keeper matches.
   - Ensures filtering by **"As Wicketkeeper"** vs **"Not Wicketkeeper"** (`is_wicketkeeper = true | false`) works reliably across all eras and formats.
3. **Complete Player Bowling Style Audit:**
   - Systematic audit & enrichment pipeline targeting every player in `players` (eliminating `UNK` values for `bowling_style`, `bowling_category`, `bowling_arm`, and `batting_hand` across both historical Charles Davis players and remaining unenriched Cricsheet players).
   - Cross-references external registers (`cricinfo_id`, Wikipedia infoboxes, historical player directories) and validates against canonical taxonomy (`RF`, `RFM`, `RM`, `LF`, `LFM`, `OB`, `LB`, `SLA`, `LWS`) with manual review overrides stored in SQLite.
4. **Intelligent Player Profile Bio Summarizer & Portrait Fetcher:**
   - Backend enrichment service (`/backend/app/services/player_bio_service.py` + `GET /api/v1/players/{id}/bio`) that:
     - Looks up and caches a player's Wikipedia article (and/or ESPNcricinfo profile bio if available) along with their freely licensed Wikipedia/Wikimedia Commons portrait image + attribution metadata (persisted in SQLite/local cache with TTL).
     - Generates a concise, structured analytical/biographical summary card highlighting playing role, career arc, notable achievements, and playing style.
     - Gracefully falls back to a clean initials avatar and bio-unavailable state when no external article or image exists.
   - Integrated directly into the `/players/[id]` Player View hero header.

### Verification & Exit Criteria
- Quick Views CRUD & reorder API tests + Playwright browser verification creating, reordering, reloading, and deleting custom Quick Views.
- Wicketkeeper audit verification asserting high-confidence `is_wicketkeeper` coverage across sampled Tests, ODIs, T20Is, and IPL matches, and confirming `is_wicketkeeper = true` queries return accurate keeper batting/dismissal splits.
- Bowling style audit report verifying dramatic reduction of `bowling_style = 'UNK'` across active bowlers in DuckDB (`balls_bowled > 0`).
- Unit & integration tests (with mocked Wikipedia/Cricinfo fixtures + live smoke test) verifying portrait caching, attribution, summarization output, and graceful fallback for obscure/historical players.

---

## Cross-Phase Definition of Done

Every phase is considered **Done** only when:
1. All code is modular, typed (Python type annotations + TypeScript strict mode), and lint-clean (`ruff` / `svelte-check`).
2. Unit and integration tests cover new logic and edge cases, with 100% pass rate in terminal.
3. UI phases (5–8) are visually and functionally verified in the browser.
4. No changes leak scope into future unapproved phases.
5. User explicitly reviews verification output and approves advancement to the next phase.
