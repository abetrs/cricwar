"""Historical Powerplay & Phase Rules Engine (ODI, T20I, Franchise T20 & Test).

1. Extracts ground-truth `innings[].powerplays` blocks from cached Cricsheet JSON zips
   into `innings_powerplays`.
2. Populates `matches.cricinfo_match_id` and `matches.external_match_url`.
3. Materializes `delivery_phases` across all ball-by-ball deliveries using exact
   historical date-bounded ICC ODI/T20 fielding restriction regimes and Cricsheet
   explicit powerplay windows.
"""

from __future__ import annotations

import csv
import json
import tempfile
import zipfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import duckdb

# Authoritative ICC ODI Powerplay Regime Boundaries
ODI_PP_15_START = date(1992, 1, 1)
ODI_2005_START = date(2005, 7, 7)
ODI_2008_START = date(2008, 10, 1)
ODI_2012_START = date(2012, 10, 30)
ODI_2015_START = date(2015, 7, 5)


@dataclass(slots=True)
class PowerplayTagSummary:
    powerplay_blocks_loaded: int = 0
    deliveries_tagged: int = 0
    cricinfo_ids_populated: int = 0


def classify_odi_era_regime(match_date: date) -> str:
    """Return canonical ODI fielding-restriction era regime for a match date."""
    if match_date < ODI_PP_15_START:
        return "UNRESTRICTED_ERA"
    if match_date < ODI_2005_START:
        return "MANDATORY_PP_15"
    if match_date < ODI_2008_START:
        return "ODI_2005_2008"
    if match_date < ODI_2012_START:
        return "ODI_2008_2012"
    if match_date < ODI_2015_START:
        return "ODI_2012_2015"
    return "ODI_2015_PRESENT"


def backfill_cricinfo_match_urls(conn: duckdb.DuckDBPyConnection) -> int:
    """Populate matches.cricinfo_match_id and external_match_url for all matches."""
    conn.execute("BEGIN TRANSACTION")
    try:
        # Cricsheet source_match_id is the exact numeric ESPNcricinfo match ID
        conn.execute(
            """
            UPDATE matches
            SET
                cricinfo_match_id = TRY_CAST(source_match_id AS BIGINT),
                external_match_url = CASE
                    WHEN TRY_CAST(source_match_id AS BIGINT) IS NOT NULL
                    THEN 'https://www.espncricinfo.com/ci/engine/match/'
                         || source_match_id || '.html'
                    ELSE external_match_url
                END
            WHERE primary_source IN ('cricsheet', 'afg_backfill_archive', 'afg_backfill_cricinfo')
              AND TRY_CAST(source_match_id AS BIGINT) IS NOT NULL
            """
        )
        # Historical Charles Davis PDFs -> direct fallback to ESPNcricinfo scorecard search / archive
        conn.execute(
            """
            UPDATE matches
            SET external_match_url = COALESCE(
                external_match_url,
                'https://www.espncricinfo.com/search?q='
                || REPLACE(COALESCE(competition_name, format || ' ' || CAST(calendar_year AS VARCHAR)), ' ', '+')
                || '+' || CAST(start_date AS VARCHAR)
            )
            WHERE external_match_url IS NULL
            """
        )
        cnt = conn.execute(
            "SELECT COUNT(*) FROM matches WHERE cricinfo_match_id IS NOT NULL"
        ).fetchone()[0]
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return int(cnt)


def extract_cricsheet_powerplays(
    conn: duckdb.DuckDBPyConnection,
    zip_paths: list[Path],
) -> int:
    """Extract innings[].powerplays from cached Cricsheet zips into innings_powerplays."""
    existing_mids = {
        r[0]
        for r in conn.execute(
            "SELECT match_id FROM matches WHERE data_granularity = 'ball_by_ball'"
        ).fetchall()
    }
    rows: list[tuple] = []
    seen_keys: set[tuple[str, int, int]] = set()

    for zpath in zip_paths:
        if not zpath.exists():
            continue
        with zipfile.ZipFile(zpath, "r") as zf:
            for member in zf.namelist():
                if not member.lower().endswith(".json") or member.startswith("__"):
                    continue
                mid = f"cs_{Path(member).stem}"
                if mid not in existing_mids:
                    continue
                data = json.loads(zf.read(member).decode("utf-8"))
                so_idx = 5
                for idx_i, inn_raw in enumerate(data.get("innings") or [], start=1):
                    if inn_raw.get("super_over"):
                        inn_num = so_idx
                        so_idx += 1
                    else:
                        inn_num = idx_i
                    for pp_seq, pp in enumerate(inn_raw.get("powerplays") or [], start=1):
                        key = (mid, inn_num, pp_seq)
                        if key in seen_keys:
                            continue
                        seen_keys.add(key)
                        try:
                            f_ov = float(pp["from"])
                            t_ov = float(pp["to"])
                            raw_t = str(pp.get("type") or "mandatory").strip().lower()
                        except (KeyError, TypeError, ValueError):
                            continue
                        rows.append((mid, inn_num, pp_seq, f_ov, t_ov, raw_t))

    conn.execute("BEGIN TRANSACTION")
    try:
        conn.execute("DELETE FROM innings_powerplays")
        if rows:
            with tempfile.TemporaryDirectory() as tmpdir:
                f = Path(tmpdir) / "pp.csv"
                with f.open("w", encoding="utf-8", newline="") as fh:
                    w = csv.writer(fh)
                    w.writerow(
                        ["match_id", "innings_number", "pp_seq", "from_over", "to_over", "raw_type"]
                    )
                    w.writerows(rows)
                conn.execute(
                    f"""
                    INSERT INTO innings_powerplays (
                        match_id, innings_number, pp_seq, from_over, to_over, raw_type
                    )
                    SELECT
                        match_id,
                        CAST(innings_number AS INTEGER),
                        CAST(pp_seq AS INTEGER),
                        CAST(from_over AS DOUBLE),
                        CAST(to_over AS DOUBLE),
                        raw_type
                    FROM read_csv('{f.as_posix()}', header=true)
                    """
                )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise

    return len(rows)


def build_delivery_phases(conn: duckdb.DuckDBPyConnection) -> int:
    """Materialize `delivery_phases` across all deliveries using exact ICC historical rules + Cricsheet powerplays."""
    conn.execute("BEGIN TRANSACTION")
    try:
        conn.execute("DELETE FROM delivery_phases")
        conn.execute(
            """
            INSERT INTO delivery_phases (
                delivery_id, match_id, innings_number, format, over_number,
                powerplay_era_regime, powerplay_type, phase_group,
                is_any_powerplay, max_fielders_outside, tag_source
            )
            WITH ranked_pp AS (
                SELECT
                    match_id,
                    innings_number,
                    pp_seq,
                    from_over,
                    to_over,
                    raw_type,
                    ROW_NUMBER() OVER (
                        PARTITION BY match_id, innings_number, raw_type
                        ORDER BY from_over, pp_seq
                    ) AS type_seq
                FROM innings_powerplays
            ),
            del_with_pp AS (
                SELECT
                    d.delivery_id,
                    d.match_id,
                    d.innings_number,
                    d.is_super_over,
                    m.format,
                    m.start_date,
                    d.over_number,
                    (CAST(d.over_number AS DOUBLE) + CAST(d.ball_in_over AS DOUBLE) / 10.0) AS over_dec,
                    -- Pick the most specific matching powerplay block if any overlaps
                    FIRST(pp.raw_type ORDER BY (pp.to_over - pp.from_over) ASC, pp.pp_seq ASC) AS pp_raw_type,
                    FIRST(pp.type_seq ORDER BY (pp.to_over - pp.from_over) ASC, pp.pp_seq ASC) AS pp_type_seq,
                    FIRST(pp.from_over ORDER BY (pp.to_over - pp.from_over) ASC, pp.pp_seq ASC) AS pp_from
                FROM deliveries d
                JOIN matches m ON d.match_id = m.match_id
                LEFT JOIN ranked_pp pp
                  ON d.match_id = pp.match_id
                 AND d.innings_number = pp.innings_number
                 AND (CAST(d.over_number AS DOUBLE) + CAST(d.ball_in_over AS DOUBLE) / 10.0)
                     BETWEEN pp.from_over AND pp.to_over
                GROUP BY
                    d.delivery_id, d.match_id, d.innings_number, d.is_super_over,
                    m.format, m.start_date, d.over_number, d.ball_in_over
            ),
            classified AS (
                SELECT
                    delivery_id,
                    match_id,
                    innings_number,
                    format,
                    over_number,
                    -- 1. Era Regime
                    CASE
                        WHEN format IN ('TEST', 'FC') THEN 'TEST_MULTIDAY'
                        WHEN format IN ('T20I', 'FRANCHISE_T20', 'OTHER_T20') THEN 'T20_STANDARD'
                        WHEN start_date < DATE '1992-01-01' THEN 'UNRESTRICTED_ERA'
                        WHEN start_date < DATE '2005-07-07' THEN 'MANDATORY_PP_15'
                        WHEN start_date < DATE '2008-10-01' THEN 'ODI_2005_2008'
                        WHEN start_date < DATE '2012-10-30' THEN 'ODI_2008_2012'
                        WHEN start_date < DATE '2015-07-05' THEN 'ODI_2012_2015'
                        ELSE 'ODI_2015_PRESENT'
                    END AS era_regime,
                    is_super_over,
                    pp_raw_type,
                    pp_type_seq,
                    pp_from
                FROM del_with_pp
            )
            SELECT
                delivery_id,
                match_id,
                innings_number,
                format,
                over_number,
                era_regime AS powerplay_era_regime,
                -- 2. Granular Powerplay Type
                CASE
                    WHEN is_super_over THEN 'SUPER_OVER'
                    -- Tests / First-Class (5-bucket ball age: New 1-15, First Change 16-35, Old 36-60, Worn 61-80, 2nd New 81+)
                    WHEN era_regime = 'TEST_MULTIDAY' THEN
                        CASE
                            WHEN over_number < 15 THEN 'TEST_NEW_BALL'
                            WHEN over_number < 35 THEN 'TEST_FIRST_CHANGE'
                            WHEN over_number < 60 THEN 'TEST_OLD_BALL'
                            WHEN over_number < 80 THEN 'TEST_WORN_BALL'
                            ELSE 'TEST_SECOND_NEW_BALL'
                        END
                    -- T20s (includes BBL Power Surge tagged as 'batting')
                    WHEN era_regime = 'T20_STANDARD' THEN
                        CASE
                            WHEN pp_raw_type = 'batting' THEN 'T20_BATTING_SURGE'
                            WHEN pp_raw_type = 'mandatory' OR over_number < 6 THEN 'T20_MANDATORY_PP'
                            WHEN over_number < 15 THEN 'MIDDLE_OVERS'
                            ELSE 'DEATH_OVERS'
                        END
                    -- Pre-1992 ODIs
                    WHEN era_regime = 'UNRESTRICTED_ERA' THEN 'UNRESTRICTED_ERA'
                    -- 1992-2005 ODIs (15-over mandatory PP)
                    WHEN era_regime = 'MANDATORY_PP_15' THEN
                        CASE
                            WHEN over_number < 15 THEN 'MANDATORY_PP_15'
                            WHEN over_number < 40 THEN 'MIDDLE_OVERS'
                            ELSE 'DEATH_OVERS'
                        END
                    -- July 2005 - Sept 2008 (PP1 + two 5-over Bowling PPs)
                    WHEN era_regime = 'ODI_2005_2008' THEN
                        CASE
                            WHEN pp_raw_type = 'fielding' AND pp_type_seq >= 2 THEN 'PP3_BOWLING'
                            WHEN pp_raw_type = 'fielding' THEN 'PP2_BOWLING'
                            WHEN pp_raw_type = 'batting' THEN 'PP3_BATTING'
                            WHEN pp_raw_type = 'mandatory' OR over_number < 10 THEN 'PP1_MANDATORY'
                            WHEN over_number < 40 THEN 'MIDDLE_OVERS'
                            ELSE 'DEATH_OVERS'
                        END
                    -- Oct 2008 - July 2015 (PP1 + optional Bowling PP + Batting PP)
                    WHEN era_regime IN ('ODI_2008_2012', 'ODI_2012_2015') THEN
                        CASE
                            WHEN pp_raw_type = 'batting' THEN 'PP3_BATTING'
                            WHEN pp_raw_type = 'fielding' THEN 'PP2_BOWLING'
                            WHEN pp_raw_type = 'mandatory' OR over_number < 10 THEN 'PP1_MANDATORY'
                            WHEN over_number < 40 THEN 'MIDDLE_OVERS'
                            ELSE 'DEATH_OVERS'
                        END
                    -- July 2015 - Present (3-Phase ODI rule: PP1 1-10 [2], PP2 11-40 [4], PP3 41-50 [5])
                    ELSE
                        CASE
                            WHEN over_number < 10 THEN 'PP1_MANDATORY'
                            WHEN over_number < 40 THEN 'PP2_MIDDLE'
                            ELSE 'PP3_DEATH'
                        END
                END AS powerplay_type,
                -- 3. Standardized Filter Bucket (phase_group)
                CASE
                    WHEN is_super_over THEN 'super_over'
                    WHEN era_regime = 'TEST_MULTIDAY' THEN
                        CASE
                            WHEN over_number < 15 THEN 'new_ball'
                            WHEN over_number < 35 THEN 'first_change'
                            WHEN over_number < 60 THEN 'old_ball'
                            WHEN over_number < 80 THEN 'worn_ball'
                            ELSE 'second_new_ball'
                        END
                    WHEN era_regime = 'T20_STANDARD' THEN
                        CASE
                            WHEN pp_raw_type = 'batting' THEN 'batting_pp'
                            WHEN pp_raw_type = 'mandatory' OR over_number < 6 THEN 'mandatory_pp'
                            WHEN over_number < 15 THEN 'middle'
                            ELSE 'death'
                        END
                    WHEN era_regime = 'UNRESTRICTED_ERA' THEN 'unrestricted'
                    WHEN era_regime = 'MANDATORY_PP_15' THEN
                        CASE
                            WHEN over_number < 15 THEN 'mandatory_pp'
                            WHEN over_number < 40 THEN 'middle'
                            ELSE 'death'
                        END
                    WHEN era_regime IN ('ODI_2005_2008', 'ODI_2008_2012', 'ODI_2012_2015') THEN
                        CASE
                            WHEN pp_raw_type = 'batting' THEN 'batting_pp'
                            WHEN pp_raw_type = 'fielding' THEN 'bowling_pp'
                            WHEN pp_raw_type = 'mandatory' OR over_number < 10 THEN 'mandatory_pp'
                            WHEN over_number < 40 THEN 'middle'
                            ELSE 'death'
                        END
                    ELSE -- ODI_2015_PRESENT
                        CASE
                            WHEN over_number < 10 THEN 'mandatory_pp'
                            WHEN over_number < 40 THEN 'middle'
                            ELSE 'death'
                        END
                END AS phase_group,
                -- 4. is_any_powerplay (TRUE for active tight fielding restrictions: PP1, Batting PP, Bowling PP, 15-ov PP, T20 PP, Surge)
                COALESCE(
                    CASE
                        WHEN is_super_over OR era_regime IN ('TEST_MULTIDAY', 'UNRESTRICTED_ERA') THEN FALSE
                        WHEN era_regime = 'T20_STANDARD' THEN (COALESCE(pp_raw_type, '') IN ('mandatory', 'batting') OR over_number < 6)
                        WHEN era_regime = 'MANDATORY_PP_15' THEN (over_number < 15)
                        WHEN era_regime IN ('ODI_2005_2008', 'ODI_2008_2012', 'ODI_2012_2015') THEN
                            (COALESCE(pp_raw_type, '') IN ('mandatory', 'batting', 'fielding') OR over_number < 10)
                        ELSE (over_number < 10) -- ODI_2015_PRESENT: PP1 is the tight 2-outside powerplay
                    END,
                    FALSE
                ) AS is_any_powerplay,
                -- 5. Max fielders allowed outside 30-yard circle
                CASE
                    WHEN is_super_over OR era_regime IN ('TEST_MULTIDAY', 'UNRESTRICTED_ERA') THEN NULL
                    WHEN era_regime = 'T20_STANDARD' THEN
                        CASE WHEN (pp_raw_type IN ('mandatory', 'batting') OR over_number < 6) THEN 2 ELSE 5 END
                    WHEN era_regime = 'MANDATORY_PP_15' THEN
                        CASE WHEN over_number < 15 THEN 2 ELSE 5 END
                    WHEN era_regime = 'ODI_2005_2008' THEN
                        CASE WHEN (pp_raw_type = 'mandatory' OR over_number < 10) THEN 2
                             WHEN pp_raw_type = 'fielding' THEN 3
                             ELSE 5 END
                    WHEN era_regime = 'ODI_2008_2012' THEN
                        CASE WHEN (pp_raw_type = 'mandatory' OR over_number < 10) THEN 2
                             WHEN pp_raw_type IN ('fielding', 'batting') THEN 3
                             ELSE 5 END
                    WHEN era_regime = 'ODI_2012_2015' THEN
                        CASE WHEN (pp_raw_type = 'mandatory' OR over_number < 10) THEN 2
                             WHEN pp_raw_type = 'batting' THEN 3
                             ELSE 4 END
                    ELSE -- ODI_2015_PRESENT
                        CASE WHEN over_number < 10 THEN 2
                             WHEN over_number < 40 THEN 4
                             ELSE 5 END
                END AS max_fielders_outside,
                -- 6. Provenance tag
                CASE WHEN pp_raw_type IS NOT NULL THEN 'cricsheet_explicit' ELSE 'era_rule_inferred' END AS tag_source
            FROM classified
            """
        )
        cnt = conn.execute("SELECT COUNT(*) FROM delivery_phases").fetchone()[0]
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return int(cnt)


def run_powerplay_pipeline(
    conn: duckdb.DuckDBPyConnection,
    cricsheet_zip_dir: Path | None = None,
) -> PowerplayTagSummary:
    """Run full Module 3 pipeline: Cricinfo match URLs -> innings_powerplays -> delivery_phases."""
    ci_cnt = backfill_cricinfo_match_urls(conn)
    pp_cnt = 0
    if cricsheet_zip_dir is not None and cricsheet_zip_dir.exists():
        zips = sorted(cricsheet_zip_dir.glob("*_json.zip"))
        pp_cnt = extract_cricsheet_powerplays(conn, zips)
    del_cnt = build_delivery_phases(conn)
    return PowerplayTagSummary(
        powerplay_blocks_loaded=pp_cnt,
        deliveries_tagged=del_cnt,
        cricinfo_ids_populated=ci_cnt,
    )
