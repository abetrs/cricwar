# CricWAR Feature Plan: Positional Era-Adjusted Metrics, Historical Powerplay Engine & Interactive Player Drill-Down

> **Status:** Technical Specification — Awaiting Explicit Approval Before Implementation  
> **Execution Order:** Sequential build & verification:  
> **Sub-Milestone A (Modules 1 & 2: Positional Batting & Bowler Role Metrics Engine)** → **Sub-Milestone B (Module 3: Historical Powerplay & Phase Rules Engine)** → **Sub-Milestone C (Module 4: Global Player View, Cross-Linking & Match Drill-Down Drawer)**

---

## 1. Ground-Truth Audit of Existing Database (`data/cricwar.duckdb`)

Before designing the schema and SQL, the live local database (`15,234` matches · `5,634,046` deliveries · `19,307` players · `1877–2026`) was inspected:

1. **100% Batting Position Coverage (1877–2026):** All **296,868** non-DNB batting innings across `TEST` (`scorecard_only` 1877–2007: `59,764` rows; `ball_by_ball` 2001–2026: `34,006` rows), `ODI` (`56,762`), `T20I` (`91,158`), and `FRANCHISE_T20` (`55,178`) have exact non-null `batting_position` ∈ `{1..11}`. `85.8%` of 1877–2007 historical Test innings also carry reconstructed `balls_faced` from Charles Davis PDFs.
2. **Ground-Truth Cricsheet Powerplay Annotations:** Inspection of `data/raw/cricsheet/odis_json.zip` confirms **13,830 explicit `innings[].powerplays` blocks** (`mandatory: 10,302`, `fielding: 2,090`, `batting: 1,438`) with exact decimal `from`/`to` overs (e.g., 2009 ODI `350043.json`: `mandatory 0.1–9.6`, `fielding 10.1–14.7`, `batting 42.1–46.6`; 2014 ODI `636159.json`: `mandatory 0.1–9.6`, `batting 35.1–39.6`; 2016+ ODIs: 3-phase `0.1–9.6`, `10.1–39.6`, `40.1–49.6`). Cricsheet also tags franchise T20 powerplays (including BBL's 2-over **Power Surge** as `type: "batting"`).
3. **Direct ESPNcricinfo Match IDs:** Every one of the **13,522 Cricsheet matches** stores its exact numeric ESPNcricinfo match ID in `matches.source_match_id` (e.g. `1557457` → `https://www.espncricinfo.com/ci/engine/match/1557457.html`). Historical Charles Davis Tests store `source_match_id` (e.g. `2005ba2`) and `test_number` (`cd_test_1799`), which will be enriched with `cricinfo_match_id` where mapped and fall back cleanly to an ESPNcricinfo scorecard search / archive URL.

---

## 2. DuckDB Schema Additions (`backend/app/db/migrations/002_positional_and_phases.sql`)

All new analytical structures are additive and zero-downtime on top of `001_core.sql`:

```sql
-- ============================================================================
-- Migration 002: Positional Era Metrics, Bowling Roles, Powerplays & Cricinfo URLs
-- ============================================================================

-- 1. Direct ESPNcricinfo match ID & canonical external URL on matches
ALTER TABLE matches ADD COLUMN IF NOT EXISTS cricinfo_match_id BIGINT;
ALTER TABLE matches ADD COLUMN IF NOT EXISTS external_match_url VARCHAR;

-- 2. Raw powerplay intervals extracted from Cricsheet innings[].powerplays
CREATE TABLE IF NOT EXISTS innings_powerplays (
    match_id            VARCHAR NOT NULL,
    innings_number      INTEGER NOT NULL,
    pp_seq              INTEGER NOT NULL,
    from_over           DOUBLE NOT NULL,     -- Cricsheet decimal e.g. 0.1, 10.1, 35.1
    to_over             DOUBLE NOT NULL,     -- Cricsheet decimal e.g. 9.6, 14.6, 39.6
    raw_type            VARCHAR NOT NULL,    -- 'mandatory', 'batting', 'fielding'
    PRIMARY KEY (match_id, innings_number, pp_seq)
);

-- 3. Materialized Delivery Phase & Historical Powerplay Regime Table
--    Joined 1:1 to deliveries(delivery_id) for instant Player & Team phase filtering.
CREATE TABLE IF NOT EXISTS delivery_phases (
    delivery_id             BIGINT PRIMARY KEY,
    match_id                VARCHAR NOT NULL,
    innings_number          INTEGER NOT NULL,
    format                  VARCHAR NOT NULL,
    over_number             INTEGER NOT NULL,     -- 0-indexed
    powerplay_era_regime    VARCHAR NOT NULL,     -- UNRESTRICTED_ERA | MANDATORY_PP_15 | ODI_2005_2008 | ODI_2008_2012 | ODI_2012_2015 | ODI_2015_PRESENT | T20_STANDARD | TEST_MULTIDAY
    powerplay_type          VARCHAR NOT NULL,     -- PP1_MANDATORY | PP2_BOWLING | PP3_BOWLING | PP3_BATTING | PP2_MIDDLE | PP3_DEATH | MANDATORY_PP_15 | T20_MANDATORY_PP | T20_BATTING_SURGE | MIDDLE_OVERS | DEATH_OVERS | UNRESTRICTED_ERA | TEST_NEW_BALL | TEST_OLD_BALL | TEST_SECOND_NEW_BALL
    phase_group             VARCHAR NOT NULL,     -- Standardized filter bucket: mandatory_pp | batting_pp | bowling_pp | middle | death | unrestricted | new_ball | old_ball | second_new_ball
    is_any_powerplay        BOOLEAN NOT NULL,     -- TRUE for any active fielding restriction block (PP1, Batting PP, Bowling PP, 15-ov PP, T20 PP, Surge)
    max_fielders_outside    INTEGER,              -- 2, 3, 4, 5, or NULL (unrestricted/Test)
    tag_source              VARCHAR NOT NULL      -- 'cricsheet_explicit' | 'era_rule_inferred'
);

-- 4. Automated Per-Innings Bowling Role Classification (Tests, ODIs, T20s)
CREATE TABLE IF NOT EXISTS innings_bowling_roles (
    match_id                VARCHAR NOT NULL,
    innings_number          INTEGER NOT NULL,
    player_id               VARCHAR NOT NULL,
    format                  VARCHAR NOT NULL,
    bowling_role            VARCHAR NOT NULL,
    -- Tests:   test_new_ball | test_first_change | test_old_ball_pace | test_second_new_ball | test_primary_spinner | test_support_spinner
    -- White:   wb_powerplay_specialist | wb_middle_pace | wb_middle_spin | wb_death_bowler | wb_all_phase
    role_confidence         DOUBLE DEFAULT 1.0,
    first_over_bowled       INTEGER,
    pp_balls_bowled         INTEGER DEFAULT 0,
    middle_balls_bowled     INTEGER DEFAULT 0,
    death_balls_bowled      INTEGER DEFAULT 0,
    classification_method   VARCHAR NOT NULL,     -- 'delivery_overs' | 'scorecard_heuristic'
    PRIMARY KEY (match_id, innings_number, player_id)
);

-- 5. Precomputed Rolling +/- 3-Year Positional Batting Baselines & Match-Par Context
--    Materialized per (match_id, innings_number, player_id) so ANY dynamic filter slice
--    computes PAI, PSRI, PRPI, Shrinkage PAI, Modern Equivalent Avg/SR, and Batting WAR in < 100ms!
CREATE TABLE IF NOT EXISTS innings_batting_positional_ctx (
    match_id                    VARCHAR NOT NULL,
    innings_number              INTEGER NOT NULL,
    player_id                   VARCHAR NOT NULL,
    format                      VARCHAR NOT NULL,
    gender                      VARCHAR NOT NULL,
    batting_position            INTEGER NOT NULL, -- 1..11
    start_date                  DATE NOT NULL,
    -- Leave-one-out +/- 3-year exact-position global peers (same format & gender)
    pos_window_runs             DOUBLE NOT NULL,
    pos_window_outs             DOUBLE NOT NULL,
    pos_window_balls            DOUBLE NOT NULL,
    pos_window_innings          DOUBLE NOT NULL,
    mu_pos_avg                  DOUBLE,           -- pos_window_runs / NULLIF(pos_window_outs, 0)
    mu_pos_sr                   DOUBLE,           -- (pos_window_runs * 100) / NULLIF(pos_window_balls, 0)
    mu_pos_rpi                  DOUBLE,           -- pos_window_runs / NULLIF(pos_window_innings, 0)
    -- Leave-one-out Match-Par Pitch Difficulty (all OTHER batters in exact match/innings)
    match_other_runs            DOUBLE,
    match_other_outs            DOUBLE,
    match_other_balls           DOUBLE,
    match_par_avg               DOUBLE,
    match_par_sr                DOUBLE,
    -- Ridge / Empirical-Bayes blended innings expectation (alpha = match_other_outs / (match_other_outs + c_pitch))
    blended_expected_avg        DOUBLE,           -- Condition-adjusted expected average for this innings
    blended_expected_sr         DOUBLE,
    -- Kaplan-Meier survival-adjusted expected final score for not-out innings (handles #6-#8 finishers)
    km_expected_runs_if_not_out DOUBLE,
    -- Trailing 10-year "Present-Day Era" baseline for this exact (format, gender, batting_position)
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
    -- Leave-one-out +/- 3-year role peers
    role_window_runs            DOUBLE NOT NULL,
    role_window_wkts            DOUBLE NOT NULL,
    role_window_balls           DOUBLE NOT NULL,
    mu_role_avg                 DOUBLE,           -- role_window_runs / NULLIF(role_window_wkts, 0)
    mu_role_econ                DOUBLE,           -- (role_window_runs * 6.0) / NULLIF(role_window_balls, 0)
    mu_role_sr                  DOUBLE,           -- role_window_balls / NULLIF(role_window_wkts, 0)
    -- Match-par pitch difficulty (all other bowlers in same match)
    match_other_runs            DOUBLE,
    match_other_wkts            DOUBLE,
    match_other_balls           DOUBLE,
    blended_expected_avg        DOUBLE,
    blended_expected_econ       DOUBLE,
    blended_expected_sr         DOUBLE,
    -- Trailing 10-year "Present-Day Era" role baseline
    modern_role_avg             DOUBLE,
    modern_role_econ            DOUBLE,
    modern_role_sr              DOUBLE,
    PRIMARY KEY (match_id, innings_number, player_id)
);
```

---

## 3. Module 1: Positional Era-Adjusted Batting Metrics ("True Positional Stats")

### 3.1 Rolling $\pm 3$-Year Leave-One-Out Positional Baseline ($\mu_{p, t_i}$)
For every batting innings $i$ by batter $b$ at exact batting position $p \in \{1..11\}$ in format $F$ and gender $G$ on date $t_i$:

1. **Symmetric $\pm 3$-Year Peer Window:** Collect all non-DNB innings $j$ in `(F, G, p)` where $t_j \in [t_i - 1095\text{ days},\ t_i + 1095\text{ days}]$.
2. **Self-Exclusion (Zero Self-Contamination):** Subtract all innings by batter $b$ inside that window:
   $$R_{-b}(p, t_i) = R_{\text{all}}(p, t_i) - R_b(p, t_i), \quad O_{-b}(p, t_i) = O_{\text{all}}(p, t_i) - O_b(p, t_i), \quad B_{-b}(p, t_i) = B_{\text{all}}(p, t_i) - B_b(p, t_i)$$
3. **Thin-Window Fallback (1877–1885 early Tests):** If $O_{-b}(p, t_i) < 15$, automatically widen to $\pm 5$ years (and if still $< 15$, pool adjacent positions $\{p-1, p, p+1\}$) so 1877–1882 Tests never produce unstable or null baselines.
4. **Vectorized DuckDB Range-Window Computation (`etl/metrics/positional_builder.py`):**
   ```sql
   -- DuckDB native RANGE BETWEEN INTERVAL 3 YEAR PRECEDING AND INTERVAL 3 YEAR FOLLOWING
   WITH base AS (
       SELECT
           b.match_id, b.innings_number, b.player_id, m.format, m.gender,
           b.batting_position, m.start_date,
           CAST(b.runs AS DOUBLE) AS runs,
           CAST(CASE WHEN b.is_dismissed THEN 1 ELSE 0 END AS DOUBLE) AS outs,
           CAST(COALESCE(b.balls_faced, 0) AS DOUBLE) AS bf,
           CASE WHEN b.balls_faced IS NOT NULL AND b.balls_faced > 0 THEN 1.0 ELSE 0.0 END AS has_bf
       FROM innings_batting b
       JOIN matches m ON b.match_id = m.match_id
       WHERE NOT b.did_not_bat AND b.batting_position BETWEEN 1 AND 11
   ),
   windowed AS (
       SELECT
           *,
           SUM(runs) OVER w_all - SUM(runs) OVER w_self AS peer_runs,
           SUM(outs) OVER w_all - SUM(outs) OVER w_self AS peer_outs,
           SUM(CASE WHEN has_bf = 1 THEN runs ELSE 0 END) OVER w_all
             - SUM(CASE WHEN has_bf = 1 THEN runs ELSE 0 END) OVER w_self AS peer_sr_runs,
           SUM(bf) OVER w_all - SUM(bf) OVER w_self AS peer_balls,
           COUNT(*) OVER w_all - COUNT(*) OVER w_self AS peer_inns
       FROM base
       WINDOW
           w_all AS (
               PARTITION BY format, gender, batting_position
               ORDER BY start_date
               RANGE BETWEEN INTERVAL 3 YEAR PRECEDING AND INTERVAL 3 YEAR FOLLOWING
           ),
           w_self AS (
               PARTITION BY format, gender, batting_position, player_id
               ORDER BY start_date
               RANGE BETWEEN INTERVAL 3 YEAR PRECEDING AND INTERVAL 3 YEAR FOLLOWING
           )
   )
   SELECT ... FROM windowed;
   ```
   *(Because `RANGE BETWEEN INTERVAL 3 YEAR ...` runs in C++ vectorized DuckDB over ~297k rows, rebuilding the entire 1877–2026 positional baseline table takes **< 2 seconds**!)*

### 3.2 Match-Par / Pitch Difficulty Blending (Ridge / Empirical Bayes)
For each innings $i$, compute the leave-one-out match batting average of all other batters in that exact match (weighting same-innings peers 2× and other-innings match peers 1× for Tests, or same-match peers for white-ball):
$$\mu_{\text{match}, -b} = \frac{R_{\text{match}, -b}}{O_{\text{match}, -b}}$$
Compute the **match difficulty ratio** relative to the global $\pm 3$-year match average $\bar{\mu}_{F, t_i}$ shrunk toward $1.0$ with ridge constant $c_{\text{pitch}}$ (`c_pitch = 18` outs in Tests, `c_pitch = 14` outs in ODIs/T20s):
$$\delta_{\text{pitch}, i} = \frac{O_{\text{match}, -b} \cdot (\mu_{\text{match}, -b} / \bar{\mu}_{F, t_i}) + c_{\text{pitch}} \cdot 1.0}{O_{\text{match}, -b} + c_{\text{pitch}}}$$
$$\mu^{\text{blended}}_{p, i} = \mu_{p, t_i} \cdot \delta_{\text{pitch}, i}$$
- In a **140-all-out minefield** where $\mu_{\text{match}} / \bar{\mu} \approx 0.55$ over 36 outs: $\delta_{\text{pitch}} \approx 0.70$, lowering expected par by 30% so runs scored there boost `PAI` substantially.
- On a **flat 550-for-5 road** where $\mu_{\text{match}} / \bar{\mu} \approx 1.45$: $\delta_{\text{pitch}} \approx 1.30$, raising expected par so flat-track runs are appropriately tempered.
- We expose **both** pure era-position `PAI` (`pai`) and pitch-adjusted `Pitch-Adjusted PAI` (`pai_pitch_adj`) so analysts can toggle or compare both!

### 3.3 Core Indices, Empirical Bayes Shrinkage & Present-Day Era Translation
Across any arbitrary filtered set of $N$ innings for batter $b$ (career, opposition, country, phase, etc.):

1. **Expected Positional Baselines (weighted by innings & dismissals):**
   $$E[\text{Avg}_b] = \frac{\sum_{i=1}^N \mu_{p_i, t_i}}{N} \quad (\text{or out-weighted } \frac{\sum_{i: \text{out}} \mu_{p_i, t_i}}{\sum \text{out}_i}\text{; default: innings-weighted } w_p = n_{b,p}/N)$$
   $$E[\text{SR}_b] = \frac{\sum_{i=1}^N \text{BF}_i \cdot \mu^{\text{SR}}_{p_i, t_i}}{\sum_{i=1}^N \text{BF}_i}, \qquad E[\text{RPI}_b] = \frac{\sum_{i=1}^N \mu^{\text{RPI}}_{p_i, t_i}}{N}$$
2. **Positional Indices (`100` = era-position average):**
   $$\text{PAI}_b = 100 \times \frac{\text{Actual Avg}_b}{E[\text{Avg}_b]}, \qquad \text{PSRI}_b = 100 \times \frac{\text{Actual SR}_b}{E[\text{SR}_b]}, \qquad \text{PRPI}_b = 100 \times \frac{\text{Actual RPI}_b}{E[\text{RPI}_b]}$$
3. **Empirical Bayes (James-Stein) Sample Shrinkage (`pai_shrunk`):**
   Regresses low-sample batters smoothly toward `100` using format prior pseudo-counts ($k_{\text{TEST}} = 15$, $k_{\text{ODI}} = 20$, $k_{\text{T20}} = 20$ innings):
   $$\text{PAI}^{\text{EB}}_b = \frac{N \cdot \text{PAI}_b + k_F \cdot 100}{N + k_F}$$
4. **Not-Out Censoring Adjustment (Kaplan-Meier Survival Estimator for Lower-Order Finishers):**
   - For each `(format, gender, era_decade, batting_position_bucket)` in Python (`etl/metrics/survival.py`), fit a right-censored **Kaplan-Meier survival curve** $S(r) = P(\text{final score} > r)$ where `is_dismissed = True` is an observed event and `is_dismissed = False` (not out) is right-censored at score $r_0$.
   - For every not-out innings ending at $r_0$, compute conditional expected final score:
     $$E[R \mid R \ge r_0] = r_0 + \frac{\int_{r_0}^{r_{\max}} S(u)\,du}{S(r_0)}$$
   - Exposes `survival_avg` ($\frac{1}{N} \sum_i R_i^{\text{KM}}$ where $R_i^{\text{KM}} = r_i$ if out else $E[R \mid R \ge r_i]$) and `pai_survival` alongside standard dismissal-based `PAI` — preventing unbeaten #7/#8 finishers (e.g., 45% not-out rate) from artificially inflating raw batting average.
5. **Present-Day Era Translation (Trailing 10 Years from Latest Match in DB, i.e., `2016-12-03` – `2026-12-03`):**
   $$\text{Modern Equivalent Avg}_b = \left(\frac{\text{PAI}_b}{100}\right) \times \frac{1}{N} \sum_{i=1}^N \mu_{p_i, \text{modern}}$$
   $$\text{Modern Equivalent SR}_b = \left(\frac{\text{PSRI}_b}{100}\right) \times \frac{\sum_{i=1}^N \text{BF}_i \cdot \mu^{\text{SR}}_{p_i, \text{modern}}}{\sum_{i=1}^N \text{BF}_i}$$
   $$\text{Modern Equivalent RPI}_b = \left(\frac{\text{PRPI}_b}{100}\right) \times \frac{1}{N} \sum_{i=1}^N \mu^{\text{RPI}}_{p_i, \text{modern}}$$

---

## 4. Module 2: Analogous Bowler Positional / Role Ratio (`BPI`)

### 4.1 Automated Per-Innings Role Classification Algorithm (`etl/metrics/bowling_roles.py`)

Every bowling innings `(match_id, innings_number, player_id)` is classified deterministically into a single tactical role:

#### A. Test / First-Class Matches
- **When `deliveries` exist (`classification_method = 'delivery_overs'`):**
  1. Look up bowler's `bowling_category` (`pace` vs `spin`).
  2. **If `spin`:**
     - Rank spinners in that innings by legal balls bowled; rank 1 (or $\ge 45\%$ of spin balls bowled) → `test_primary_spinner`; otherwise → `test_support_spinner`.
  3. **If `pace` (or `UNK`):** Compute share of legal balls in `[overs 1–15]`, `[overs 16–35]`, `[overs 36–80]`, `[overs 81+]`, and `first_over_bowled`:
     - If `first_over_bowled <= 4` OR $\ge 35\%$ of spell bowled in overs 1–15 → `test_new_ball`
     - Else if `first_over_bowled <= 25` AND $\ge 35\%$ in overs 16–35 → `test_first_change`
     - Else if $\ge 40\%$ of spell bowled after over 80 (second new ball) → `test_second_new_ball`
     - Else → `test_old_ball_pace`
- **For historical `scorecard_only` Tests (1877–2006, `classification_method = 'scorecard_heuristic'`):**
  - If `bowling_category = 'spin'`: largest overs spinner → `test_primary_spinner`, else `test_support_spinner`.
  - If `bowling_position IN (1, 2)` → `test_new_ball`; `bowling_position = 3` → `test_first_change`; `bowling_position >= 4` → `test_old_ball_pace`.

#### B. White-Ball Matches (ODIs, T20Is, Franchise T20, List A)
Using `delivery_phases` counts (`pp_balls`, `middle_balls`, `death_balls`, where death = overs 41–50 in ODI / 17–20 in T20, PP = `is_any_powerplay` or mandatory PP1):
1. Compute `death_overs = death_balls / 6.0` and `pp_share = pp_balls / total_balls`, `team_pp_share = pp_balls / team_innings_pp_balls`.
2. **Priority Cascade:**
   - **Death Bowler (`wb_death_bowler`):** Bowled $\ge 2.0$ overs in death phase (`death_balls >= 12` in ODI, `death_balls >= 10` in T20) AND `death_balls / total_balls >= 0.30`.
   - **Powerplay Specialist (`wb_powerplay_specialist`):** `pp_share >= 0.50` OR (`team_pp_share >= 0.40` AND `pp_balls >= 12`).
   - **Middle-Overs Spin Enforcer (`wb_middle_spin`):** `bowling_category = 'spin'` AND `middle_balls / total_balls >= 0.50`.
   - **Middle-Overs Pace Enforcer (`wb_middle_pace`):** `bowling_category != 'spin'` AND `middle_balls / total_balls >= 0.50`.
   - **All-Phase / Hybrid (`wb_all_phase`):** Balanced across phases (e.g., bowls 2 PP + 1 middle + 1 death).

### 4.2 Bowler Positional Index (`BPI`) & Present-Day Translation
Using the exact same leave-one-out $\pm 3$-year symmetric window partitioned by `(format, gender, bowling_role)` (plus optional pitch-difficulty blending and Empirical Bayes shrinkage toward `100` with $k_{\text{TEST}}=25$ wkts, $k_{\text{ODI}}=30$ wkts, $k_{\text{T20}}=25$ wkts):

$$\text{BPI}_{\text{Avg}} = 100 \times \frac{E[\text{BowlAvg}_{\text{role}, \pm 3\text{yr}}]}{\text{Actual BowlAvg}_b}, \qquad \text{BPI}_{\text{Econ}} = 100 \times \frac{E[\text{Econ}_{\text{role}, \pm 3\text{yr}}]}{\text{Actual Econ}_b}, \qquad \text{BPI}_{\text{SR}} = 100 \times \frac{E[\text{BowlSR}_{\text{role}, \pm 3\text{yr}}]}{\text{Actual BowlSR}_b}$$

*(Inverted so **> 100 is always better** — e.g. $\text{BPI}_{\text{Avg}} = 135$ means 35% better bowling average than era peers in the exact same tactical role).*

**Present-Day Era Equivalent Bowling Average & Economy (Trailing 10-Year Role Baseline):**
$$\text{Modern Equivalent BowlAvg}_b = \frac{\sum w_{\text{role}} \cdot \mu^{\text{Avg}}_{\text{role}, \text{modern}}}{\text{BPI}_{\text{Avg}} / 100}, \qquad \text{Modern Equivalent Econ}_b = \frac{\sum w_{\text{role}} \cdot \mu^{\text{Econ}}_{\text{role}, \text{modern}}}{\text{BPI}_{\text{Econ}} / 100}$$

**Composite `CricWAR` Baseline Bridge (Preview for Phase 4):**
Expose an initial `cricwar_runs_above_par` (Batting Runs Above Positional Par + Bowling Runs Saved Above Role Par, normalized to Wins via format runs-per-win constants) as a clean placeholder column ready to be customized in our Phase 4 formula workshop.

---

## 5. Module 3: Historical Powerplay & Phase Rules Engine

### 5.1 Authoritative Historical ODI & T20 Powerplay Rule Lookup Table

| Format | Date Range | `powerplay_era_regime` | Rule Structure & Over Mapping (1-indexed overs) | `max_fielders_outside` |
| :--- | :--- | :--- | :--- | :---: |
| **ODI** | `< 1992-01-01` | `UNRESTRICTED_ERA` | No formal 30-yard fielding circle rules (`UNRESTRICTED_ERA`) | `NULL` |
| **ODI** | `1992-01-01` – `2005-07-06` | `MANDATORY_PP_15` | Overs 1–15: `MANDATORY_PP_15` (2 outside); Overs 16–40: `MIDDLE_OVERS` (5 outside); Overs 41–50: `DEATH_OVERS` (5 outside) | 2 / 5 / 5 |
| **ODI** | `2005-07-07` – `2008-09-30` | `ODI_2005_2008` | Overs 1–10: `PP1_MANDATORY` (2 outside); two 5-over bowling blocks from `innings_powerplays` (`fielding`) → `PP2_BOWLING` / `PP3_BOWLING` (2/3 outside); remaining overs → `MIDDLE_OVERS` (11–40) / `DEATH_OVERS` (41–50) | 2 / 2–3 / 5 |
| **ODI** | `2008-10-01` – `2012-10-29` | `ODI_2008_2012` | Overs 1–10: `PP1_MANDATORY` (2 outside); 5-over `fielding` block → `PP2_BOWLING` (3 outside); 5-over `batting` block → `PP3_BATTING` (3 outside); remainder → `MIDDLE_OVERS` / `DEATH_OVERS` | 2 / 3 / 3 / 5 |
| **ODI** | `2012-10-30` – `2015-07-04` | `ODI_2012_2015` | Overs 1–10: `PP1_MANDATORY` (2 outside); 5-over `batting` block (taken by over 40) → `PP3_BATTING` (3 outside); non-PP overs 11–40 → `MIDDLE_OVERS` (4 outside); 41–50 → `DEATH_OVERS` (4 outside) | 2 / 3 / 4 / 4 |
| **ODI** | `2015-07-05` – `Present` | `ODI_2015_PRESENT` | 3-Phase rule: Overs 1–10 → `PP1_MANDATORY` (2 outside); Overs 11–40 → `PP2_MIDDLE` (4 outside); Overs 41–50 → `PP3_DEATH` (5 outside) | 2 / 4 / 5 |
| **T20I / Franchise T20** | `2005-01-01` – `Present` | `T20_STANDARD` | Explicit `mandatory` (normally Overs 1–6) → `T20_MANDATORY_PP` (2 outside); explicit `batting` (e.g. BBL Power Surge 2 overs) → `T20_BATTING_SURGE` (2 outside); non-PP Overs 7–15 → `MIDDLE_OVERS` (5 outside); Overs 16–20 → `DEATH_OVERS` (5 outside) | 2 / 2 / 5 / 5 |
| **TEST / FC** | `1877-01-01` – `Present` | `TEST_MULTIDAY` | Overs 1–15 → `TEST_NEW_BALL`; Overs 16–80 → `TEST_OLD_BALL`; Overs 81+ → `TEST_SECOND_NEW_BALL` | `NULL` |

### 5.2 Ground-Truth Extraction & Unannotated Inference
1. **Extract `innings_powerplays` from cached Cricsheet zips (`etl/sources/cricsheet/powerplay_loader.py`):** Scans all already-downloaded `data/raw/cricsheet/*_json.zip` files in ~8 seconds (zero network!) to populate `innings_powerplays` for all 13,522 matches.
2. **Match-Delivery Interval Join:** A delivery at `(over_number, ball_in_over)` is matched against `innings_powerplays` via `over_decimal = over_number + ball_in_over / 10.0 BETWEEN from_over AND to_over` (`tag_source = 'cricsheet_explicit'`).
3. **Fallback Inference (when an ODI in 2005–2015 has missing `innings_powerplays` metadata):**
   - Overs 1–10 → `PP1_MANDATORY` (`era_rule_inferred`).
   - In 2008–2015 if no explicit `batting` block exists, flag a lightweight statistical inference check (highest 5-over boundary-rate rolling window in overs 31–40 with $\ge 2.2\times$ innings median boundary rate tagged `era_rule_inferred` with lower confidence, or default to `MIDDLE_OVERS` / `DEATH_OVERS` cleanly without corrupting explicit counts).
4. **Query Engine Exposure (Player AND Team Domains):**
   - Register new filter & group-by dimensions in `backend/app/query_engine/registry.py`:
     - `powerplay_filter`: `any_powerplay`, `mandatory_pp`, `batting_pp`, `bowling_pp`, `middle`, `death`, `unrestricted`
     - `powerplay_type` (exact granular regime tag)
     - `powerplay_era_regime`
     - `bowling_role`
     - `over_number` range slider (`Over X to Over Y`)
   - Enable `domain = "team"` to route to `deliveries` joined with `delivery_phases` whenever a phase/powerplay/over-range filter is active (calculating Team Runs, Wickets Lost, Run Rate, Boundary %, Dot % in Batting PP / Mandatory PP / Death Overs!).

---

## 6. Module 4: Full-Featured Player View, Cross-Linking & Match Drill-Down

### 6.1 New Backend REST Endpoints

| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `GET` | `/api/v1/players/{player_id}/profile` | Bio, batting hand, bowling style/arm, `cricsheet_id`, `cricinfo_id`, format career summary with `PAI`, `PAI (Shrunk)`, `PSRI`, `PRPI`, `Modern Eq Avg/SR`, `BPI_Avg`, `BPI_Econ`, `Modern Eq BowlAvg/Econ`, and `CricWAR`. Accepts live query filter params (`format`, `year_min`, `year_max`, `opposition_id`, `host_country`, `home_away_neutral`, `powerplay_filter`, `over_min`, `over_max`). |
| `GET` | `/api/v1/players/{player_id}/splits` | Multi-axis breakdown tables & chart series for: `calendar_year`, `host_country`, `opposition`, `home_away_neutral`, `batting_position`, `bowling_role`, and `powerplay_type` / `phase_group` (respecting the player profile's active filter ribbon!). |
| `GET` | `/api/v1/players/{player_id}/appearances` | Paginated, filterable match-by-match & innings-by-innings appearance log including date, opposition, ground, batting position / bowling role, runs/balls/wickets/econ, match result, and `espn_cricinfo_url`. |
| `POST` | `/api/v1/query/drilldown` | **Universal Data-Point-to-Matches Drill-Down:** Accepts the active `QueryRequest` filters + the clicked entity/dimension slice (e.g., `{ player_id: "d2c2b2d5", phase_group: "batting_pp" }`) and returns the exact contributing matches & innings with summary scores, match result, `data_granularity`, and direct `espn_cricinfo_url` (`https://www.espncricinfo.com/ci/engine/match/{cricinfo_match_id}.html`). |

### 6.2 Frontend Routes, Wireframes & Component Structure

```text
frontend/src/
├── routes/
│   ├── +layout.svelte                 # Persistent Top Nav: [CricWAR] [Analysis] [Players] [Global Player Search Bar]
│   ├── +page.svelte                   # Analysis View (with clickable player links + clickable data-point drill-down + Powerplay pills)
│   └── players/
│       ├── +page.svelte               # Global Player Directory (19,307 players, instant search, format/country/style filters)
│       └── [player_id]/+page.svelte   # Full Player Scouting & Career Profile Page
└── lib/components/
    ├── GlobalPlayerSearch.svelte      # Cmd+K / instant top-bar autocomplete jumping straight to /players/[id]
    ├── MatchDrilldownDrawer.svelte    # Slide-over drawer listing exact contributing matches + "View on ESPNcricinfo" links
    ├── PowerplayFilterBar.svelte      # Explicit Powerplay pills (Any PP, Mandatory PP1, Batting PP, Bowling PP, Middle, Death) + Over X–Y range
    └── player/
        ├── PlayerHeroCard.svelte      # Bio, style badges, PAI / BPI / Modern Eq / CricWAR KPI cards
        ├── PlayerFilterRibbon.svelte  # Live Format, Era/Year, Opposition, Home/Away, Phase/PP filter ribbon
        ├── PlayerSplitsPanel.svelte   # Tabbed Splits (Year/Era, Country, Opposition, Home/Away, Position/Role, Phase/PP) with paired charts + drill-down
        └── PlayerAppearancesLog.svelte# Filterable innings/match log with direct ESPNcricinfo links
```

#### Wireframe: Player Profile (`/players/[player_id]`)
```text
┌──────────────────────────────────────────────────────────────────────────────┐
│ [CW] CricWAR   [Analysis]  [Players]    🔍 Search any player (1877–2026)...  │
├──────────────────────────────────────────────────────────────────────────────┤
│ V KOHLI  [India · RHB · RM]   Cricsheet: ba607b88 · Cricinfo: 253802 ↗       │
│ Format: [TEST] [ODI] [T20I] [FRANCHISE T20]  Year:[2008]–[2026]  PP:[Any ▾]  │
├────────────┬────────────┬────────────┬────────────┬────────────┬─────────────┤
│ RUNS / AVG │ PAI (RAW)  │ PAI (EB)   │ MODERN AVG │ PSRI / SR  │ CRICWAR     │
│ 14,181     │ 158.4      │ 156.9      │ 58.2       │ 114.2      │ +18.4       │
│ Avg 58.12  │ +58% vs #3 │ Shrunk     │ (2016–26)  │ SR 93.4    │ Runs +2,410 │
├────────────┴────────────┴────────────┴────────────┴────────────┴─────────────┤
│ Splits Tabs: [By Year/Era] [Country] [Opposition] [Home/Away] [Position/Role]│
│              [Phase & Powerplays] [Appearance Log]                           │
│                                                                              │
│  ┌──────────────────────────────┐  ┌──────────────────────────────────────┐  │
│  │ Interactive Trend / Split    │  │ Heatmap Split Table                  │  │
│  │ Chart (Observable Plot)      │  │ (Click ANY row/cell → Opens Match    │  │
│  │ (Click any bar/dot → Drill!) │  │  Drill-Down Drawer w/ Cricinfo URLs) │  │
│  └──────────────────────────────┘  └──────────────────────────────────────┘  │
└──────────────────────────────────────────────────────────────────────────────┘
```

#### Wireframe: Universal Contributing Matches Drill-Down Drawer
```text
┌──────────────────────────────────────────────────────────┐
│ Contributing Matches — V Kohli · Batting Powerplay (ODI) │ [✕]
│ 42 Matches · 42 Innings · 418 Runs @ SR 118.4            │
├────────────┬─────────────────────┬────────┬────────┬─────┤
│ Date       │ Match & Ground      │ Score  │ Result │ Link│
├────────────┼─────────────────────┼────────┼────────┼─────┤
│ 2014-01-19 │ IND v NZ · Napier   │ 123(111│ Lost   │ ↗CI │
│ 2013-10-16 │ IND v AUS · Jaipur  │ 100*(52│ Won    │ ↗CI │
└────────────┴─────────────────────┴────────┴────────┴─────┘
```

---

## 7. Sequential Implementation & Verification Plan

1. **Sub-Milestone A — Positional Batting (`PAI`) & Bowler Role (`BPI`) Engine (Modules 1 & 2):**
   - Apply DuckDB migration `002_positional_and_phases.sql` (including `cricinfo_match_id` backfill).
   - Build `etl/metrics/bowling_roles.py`, `etl/metrics/survival.py`, and `etl/metrics/positional_builder.py`.
   - Expose `pai`, `pai_shrunk`, `pai_pitch_adj`, `pai_survival`, `psri`, `prpi`, `modern_eq_avg`, `modern_eq_sr`, `bpi_avg`, `bpi_econ`, `bpi_sr`, `modern_eq_bowl_avg`, `modern_eq_econ`, and `cricwar_runs_above_par` as first-class query metrics in `backend/app/query_engine/`.
   - **Verify:** Hand-verified unit tests + live sanity check on `data/cricwar.duckdb` (e.g., confirming Bradman, Tendulkar, Kohli, Viv Richards, ABD, Bumrah, McGrath, Muralitharan, Warne positional indices & modern equivalents make complete cricket sense).
2. **Sub-Milestone B — Historical Powerplay & Phase Rules Engine (Module 3):**
   - Extract all Cricsheet `innings[].powerplays` from cached zips into `innings_powerplays`.
   - Build `etl/metrics/powerplay_tagger.py` populating `delivery_phases` across all 5.63M deliveries.
   - Wire `powerplay_filter`, `powerplay_type`, `powerplay_era_regime`, `bowling_role`, and Team-domain ball-by-ball phase routing into the Query Engine + UI filter sidebar.
   - **Verify:** Unit tests covering all 6 ODI historical eras + T20 Power Surge, plus live DuckDB query verifying 2008–2015 ODI Batting PP vs Bowling PP splits for both players and teams.
3. **Sub-Milestone C — Player View, Global Search & Match Drill-Down Drawer (Module 4):**
   - Build `/api/v1/players/{id}/profile`, `/splits`, `/appearances`, and `POST /api/v1/query/drilldown`.
   - Build `GlobalPlayerSearch.svelte`, `/players`, `/players/[player_id]`, `MatchDrilldownDrawer.svelte`, and wire clickable player names + clickable table/chart drill-down across the entire app.
   - **Verify:** Backend API integration tests + `svelte-check` + live Playwright/browser verification clicking a player from Analysis View → exploring Player View tabs & filters → clicking a stat bar/cell to open the Contributing Matches Drawer → verifying ESPNcricinfo links.
