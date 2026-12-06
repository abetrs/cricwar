"""Importers for Cricsheet Register (people.csv, venues.csv) and standard teams."""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from pathlib import Path

import duckdb

from etl.entity_resolution.taxonomy import (
    STANDARD_INTERNATIONAL_TEAMS,
    country_to_continent,
    deterministic_id,
    infer_country_from_venue_text,
    normalize_batting_hand,
    normalize_bowling_style,
    normalize_name,
)


@dataclass(slots=True)
class RegisterLoadStats:
    """Summary metrics returned by register loaders."""

    entities_upserted: int = 0
    aliases_upserted: int = 0
    rows_skipped: int = 0


def _parse_int(value: str | None) -> int | None:
    if value is None:
        return None
    stripped = value.strip()
    if not stripped:
        return None
    try:
        return int(stripped)
    except ValueError:
        return None


def _parse_float(value: str | None) -> float | None:
    if value is None:
        return None
    stripped = value.strip()
    if not stripped:
        return None
    try:
        return float(stripped)
    except ValueError:
        return None


def seed_standard_teams(conn: duckdb.DuckDBPyConnection) -> int:
    """Idempotently seed standard ICC international teams."""
    rows = [
        (team_id, name, short_name, "international", country, continent, name, None)
        for team_id, name, short_name, country, continent in STANDARD_INTERNATIONAL_TEAMS
    ]
    conn.executemany(
        """
        INSERT INTO teams (
            team_id, name, short_name, team_type, country, continent, cricsheet_name, cricinfo_id
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (team_id) DO UPDATE SET
            name = EXCLUDED.name,
            short_name = EXCLUDED.short_name,
            country = EXCLUDED.country,
            continent = EXCLUDED.continent,
            cricsheet_name = EXCLUDED.cricsheet_name
        """,
        rows,
    )
    return len(rows)


def load_people_csv(conn: duckdb.DuckDBPyConnection, csv_path: str | Path) -> RegisterLoadStats:
    """Import Cricsheet people.csv into players and seed cricsheet aliases.

    Supports both standard Cricsheet people.csv columns (identifier, name,
    unique_name, key_cricinfo, key_cricketarchive, ...) and optional CricWAR
    enrichment columns (full_name, batting_hand, bowling_style, country_primary,
    gender, dob, key_charles_davis).
    """
    path = Path(csv_path)
    stats = RegisterLoadStats()

    player_rows: list[tuple] = []
    alias_rows: list[tuple] = []
    seen_alias_keys: set[tuple[str, str]] = set()
    seen_cricinfo: set[int] = set()
    seen_cricketarchive: set[int] = set()

    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            identifier = (row.get("identifier") or "").strip()
            name = (row.get("name") or "").strip()
            unique_name = (row.get("unique_name") or name).strip()
            if not identifier or not name:
                stats.rows_skipped += 1
                continue

            cricinfo_id = _parse_int(row.get("key_cricinfo"))
            if cricinfo_id is not None:
                if cricinfo_id in seen_cricinfo:
                    cricinfo_id = None
                else:
                    seen_cricinfo.add(cricinfo_id)

            cricketarchive_id = _parse_int(row.get("key_cricketarchive"))
            if cricketarchive_id is not None:
                if cricketarchive_id in seen_cricketarchive:
                    cricketarchive_id = None
                else:
                    seen_cricketarchive.add(cricketarchive_id)

            charles_davis_id = (row.get("key_charles_davis") or "").strip() or None
            full_name = (row.get("full_name") or "").strip() or None
            batting_hand = normalize_batting_hand(row.get("batting_hand"))
            bowling_style, bowling_category, bowling_arm = normalize_bowling_style(
                row.get("bowling_style")
            )
            country_primary = (row.get("country_primary") or "").strip() or None
            raw_gender = (row.get("gender") or "UNK").strip().lower()
            gender = raw_gender if raw_gender in {"male", "female"} else "UNK"
            dob = (row.get("dob") or "").strip() or None

            # Preserve extra external keys (e.g., key_bcci, key_cricbuzz, key_nvplay) in JSON
            extra_keys = {
                k: v.strip()
                for k, v in row.items()
                if k
                and k.startswith("key_")
                and k not in {"key_cricinfo", "key_cricketarchive", "key_charles_davis"}
                and v
                and v.strip()
            }
            metadata_json = json.dumps(extra_keys, sort_keys=True) if extra_keys else None

            player_rows.append(
                (
                    identifier,
                    name,
                    unique_name,
                    full_name,
                    batting_hand,
                    bowling_style,
                    bowling_category,
                    bowling_arm,
                    country_primary,
                    gender,
                    dob,
                    identifier,
                    cricinfo_id,
                    cricketarchive_id,
                    charles_davis_id,
                    metadata_json,
                )
            )

            # Seed deterministic aliases for unique_name (always unique) and name (when unambiguous)
            for raw_alias in (unique_name, name):
                if not raw_alias:
                    continue
                aid = deterministic_id("pa", "cricsheet", raw_alias)
                key = ("cricsheet", raw_alias)
                if key not in seen_alias_keys and ("id", aid) not in seen_alias_keys:
                    seen_alias_keys.add(key)
                    seen_alias_keys.add(("id", aid))
                    alias_rows.append(
                        (
                            aid,
                            identifier,
                            "cricsheet",
                            raw_alias,
                            normalize_name(raw_alias),
                            1.0,
                            True,
                        )
                    )

    if player_rows:
        import tempfile

        conn.execute("BEGIN TRANSACTION")
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                p_csv = Path(tmpdir) / "players_stage.csv"
                with p_csv.open("w", encoding="utf-8", newline="") as fh:
                    w = csv.writer(fh)
                    w.writerow(
                        [
                            "player_id", "name", "unique_name", "full_name",
                            "batting_hand", "bowling_style", "bowling_category", "bowling_arm",
                            "country_primary", "gender", "dob",
                            "cricsheet_id", "cricinfo_id", "cricketarchive_id",
                            "charles_davis_id", "metadata_json",
                        ]
                    )
                    for r in player_rows:
                        w.writerow(["" if v is None else v for v in r])
                conn.execute(
                    f"""
                    CREATE TEMP TABLE _pl_stage AS
                    SELECT * FROM read_csv('{p_csv.as_posix()}', header=true, nullstr='', all_varchar=true)
                    """
                )
                conn.execute(
                    """
                    INSERT INTO players (
                        player_id, name, unique_name, full_name,
                        batting_hand, bowling_style, bowling_category, bowling_arm,
                        country_primary, gender, dob,
                        cricsheet_id, cricinfo_id, cricketarchive_id, charles_davis_id,
                        metadata_json
                    )
                    SELECT
                        player_id, name, unique_name, full_name,
                        batting_hand, bowling_style, bowling_category, bowling_arm,
                        country_primary, gender, TRY_CAST(dob AS DATE),
                        cricsheet_id, TRY_CAST(cricinfo_id AS BIGINT),
                        TRY_CAST(cricketarchive_id AS BIGINT), charles_davis_id,
                        TRY_CAST(metadata_json AS JSON)
                    FROM _pl_stage
                    ON CONFLICT (player_id) DO UPDATE SET
                        name = EXCLUDED.name,
                        unique_name = EXCLUDED.unique_name,
                        full_name = COALESCE(EXCLUDED.full_name, players.full_name),
                        batting_hand = CASE
                            WHEN EXCLUDED.batting_hand != 'UNK' THEN EXCLUDED.batting_hand
                            ELSE players.batting_hand
                        END,
                        bowling_style = CASE
                            WHEN EXCLUDED.bowling_style != 'UNK' THEN EXCLUDED.bowling_style
                            ELSE players.bowling_style
                        END,
                        bowling_category = CASE
                            WHEN EXCLUDED.bowling_category != 'UNK' THEN EXCLUDED.bowling_category
                            ELSE players.bowling_category
                        END,
                        bowling_arm = CASE
                            WHEN EXCLUDED.bowling_arm != 'UNK' THEN EXCLUDED.bowling_arm
                            ELSE players.bowling_arm
                        END,
                        country_primary = COALESCE(EXCLUDED.country_primary, players.country_primary),
                        gender = CASE
                            WHEN EXCLUDED.gender != 'UNK' THEN EXCLUDED.gender
                            ELSE players.gender
                        END,
                        dob = COALESCE(EXCLUDED.dob, players.dob),
                        cricinfo_id = COALESCE(EXCLUDED.cricinfo_id, players.cricinfo_id),
                        cricketarchive_id = COALESCE(
                            EXCLUDED.cricketarchive_id, players.cricketarchive_id
                        ),
                        charles_davis_id = COALESCE(
                            EXCLUDED.charles_davis_id, players.charles_davis_id
                        ),
                        metadata_json = COALESCE(EXCLUDED.metadata_json, players.metadata_json),
                        updated_at = now()
                    """
                )
                conn.execute("DROP TABLE _pl_stage")

                if alias_rows:
                    a_csv = Path(tmpdir) / "aliases_stage.csv"
                    with a_csv.open("w", encoding="utf-8", newline="") as fh:
                        w = csv.writer(fh)
                        w.writerow(
                            [
                                "alias_id", "player_id", "source", "raw_name",
                                "normalized_name", "confidence", "verified",
                            ]
                        )
                        for r in alias_rows:
                            w.writerow(r)
                    conn.execute(
                        f"""
                        INSERT INTO player_aliases (
                            alias_id, player_id, source, raw_name,
                            normalized_name, confidence, verified
                        )
                        SELECT
                            alias_id, player_id, source, raw_name, normalized_name,
                            CAST(confidence AS DOUBLE), CAST(verified AS BOOLEAN)
                        FROM read_csv('{a_csv.as_posix()}', header=true, nullstr='', all_varchar=true)
                        ON CONFLICT DO NOTHING
                        """
                    )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise

    stats.entities_upserted = len(player_rows)
    stats.aliases_upserted = len(alias_rows)
    return stats


def load_venues_csv(conn: duckdb.DuckDBPyConnection, csv_path: str | Path) -> RegisterLoadStats:
    """Import canonical venues.csv (supports both CricWAR schema & official Cricsheet venues.csv)."""
    path = Path(csv_path)
    stats = RegisterLoadStats()

    venue_rows: list[tuple] = []
    alias_rows: list[tuple] = []
    seen_alias_keys: set[tuple[str, str]] = set()
    seen_cricinfo: set[int] = set()

    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            name = (row.get("name") or "").strip()
            if not name:
                stats.rows_skipped += 1
                continue

            raw_city = (row.get("city") or "").strip() or None
            raw_country = (row.get("country") or "").strip()
            if not raw_country:
                inferred_city, inferred_country = infer_country_from_venue_text(name, raw_city)
                city = raw_city or inferred_city
                country = inferred_country
            else:
                city = raw_city
                country = raw_country

            venue_id = (
                (row.get("venue_id") or row.get("identifier") or "").strip()
                or deterministic_id("vn", name, city or "", country)
            )
            continent = (row.get("continent") or "").strip() or country_to_continent(country)
            latitude = _parse_float(row.get("latitude"))
            longitude = _parse_float(row.get("longitude"))
            elevation_m = _parse_int(row.get("elevation_m"))
            cricsheet_name = (row.get("cricsheet_name") or row.get("unique_name") or name).strip()
            cricinfo_id = _parse_int(row.get("cricinfo_id") or row.get("key_cricinfo"))
            if cricinfo_id is not None:
                if cricinfo_id in seen_cricinfo:
                    cricinfo_id = None
                else:
                    seen_cricinfo.add(cricinfo_id)
            cricketarchive_id = _parse_int(
                row.get("cricketarchive_id") or row.get("key_cricketarchive")
            )

            venue_rows.append(
                (
                    venue_id,
                    name,
                    city,
                    country,
                    continent,
                    latitude,
                    longitude,
                    elevation_m,
                    cricsheet_name,
                    cricinfo_id,
                    cricketarchive_id,
                )
            )

            raw_aliases = [name, cricsheet_name]
            if "," in name:
                raw_aliases.append(name.split(",", 1)[0].strip())
            if city and f", {city}" not in name:
                raw_aliases.append(f"{name}, {city}")
            extra_aliases = (row.get("aliases") or "").strip()
            if extra_aliases:
                raw_aliases.extend(a.strip() for a in extra_aliases.split("|") if a.strip())

            for raw_alias in raw_aliases:
                key = ("cricsheet", raw_alias)
                if raw_alias and key not in seen_alias_keys:
                    seen_alias_keys.add(key)
                    alias_rows.append(
                        (
                            deterministic_id("va", "cricsheet", raw_alias),
                            venue_id,
                            "cricsheet",
                            raw_alias,
                            normalize_name(raw_alias),
                        )
                    )

    if venue_rows:
        conn.execute("BEGIN TRANSACTION")
        try:
            conn.executemany(
                """
                INSERT INTO venues (
                    venue_id, name, city, country, continent,
                    latitude, longitude, elevation_m,
                    cricsheet_name, cricinfo_id, cricketarchive_id
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (venue_id) DO UPDATE SET
                    name = EXCLUDED.name,
                    city = COALESCE(EXCLUDED.city, venues.city),
                    country = EXCLUDED.country,
                    continent = EXCLUDED.continent,
                    latitude = COALESCE(EXCLUDED.latitude, venues.latitude),
                    longitude = COALESCE(EXCLUDED.longitude, venues.longitude),
                    elevation_m = COALESCE(EXCLUDED.elevation_m, venues.elevation_m),
                    cricsheet_name = COALESCE(EXCLUDED.cricsheet_name, venues.cricsheet_name),
                    cricinfo_id = COALESCE(EXCLUDED.cricinfo_id, venues.cricinfo_id),
                    cricketarchive_id = COALESCE(
                        EXCLUDED.cricketarchive_id, venues.cricketarchive_id
                    ),
                    updated_at = now()
                """,
                venue_rows,
            )
            if alias_rows:
                conn.executemany(
                    """
                    INSERT INTO venue_aliases (
                        alias_id, venue_id, source, raw_name, normalized_name
                    )
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT (source, raw_name) DO NOTHING
                    """,
                    alias_rows,
                )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise

    stats.entities_upserted = len(venue_rows)
    stats.aliases_upserted = len(alias_rows)
    return stats


def load_names_csv(conn: duckdb.DuckDBPyConnection, csv_path: str | Path) -> int:
    """Import Cricsheet names.csv alternate player names into player_aliases."""
    path = Path(csv_path)
    existing_players = {r[0] for r in conn.execute("SELECT player_id FROM players").fetchall()}
    rows: list[tuple] = []
    seen: set[tuple[str, str]] = set()
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            pid = (row.get("identifier") or "").strip()
            raw_name = (row.get("name") or "").strip()
            if not pid or not raw_name or pid not in existing_players:
                continue
            aid = deterministic_id("pa", "cricsheet_names", raw_name)
            key = ("cricsheet_names", raw_name)
            if key in seen or ("id", aid) in seen:
                continue
            seen.add(key)
            seen.add(("id", aid))
            rows.append(
                (
                    aid,
                    pid,
                    "cricsheet_names",
                    raw_name,
                    normalize_name(raw_name),
                    1.0,
                    True,
                )
            )
    if rows:
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            n_csv = Path(tmpdir) / "names_stage.csv"
            with n_csv.open("w", encoding="utf-8", newline="") as fh:
                w = csv.writer(fh)
                w.writerow(
                    ["alias_id", "player_id", "source", "raw_name", "normalized_name", "confidence", "verified"]
                )
                w.writerows(rows)
            conn.execute(
                f"""
                INSERT INTO player_aliases (
                    alias_id, player_id, source, raw_name, normalized_name, confidence, verified
                )
                SELECT
                    alias_id, player_id, source, raw_name, normalized_name,
                    CAST(confidence AS DOUBLE), CAST(verified AS BOOLEAN)
                FROM read_csv('{n_csv.as_posix()}', header=true, nullstr='', all_varchar=true)
                ON CONFLICT DO NOTHING
                """
            )
    return len(rows)


def load_venue_names_csv(conn: duckdb.DuckDBPyConnection, csv_path: str | Path) -> int:
    """Import Cricsheet venue_names.csv alternate venue names into venue_aliases."""
    path = Path(csv_path)
    existing_venues = {r[0] for r in conn.execute("SELECT venue_id FROM venues").fetchall()}
    rows: list[tuple] = []
    seen: set[tuple[str, str]] = set()
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            vid = (row.get("identifier") or "").strip()
            raw_name = (row.get("name") or "").strip()
            if not vid or not raw_name or vid not in existing_venues:
                continue
            aid = deterministic_id("va", "cricsheet_venues", raw_name)
            key = ("cricsheet_venues", raw_name)
            if key in seen or ("id", aid) in seen:
                continue
            seen.add(key)
            seen.add(("id", aid))
            rows.append(
                (
                    aid,
                    vid,
                    "cricsheet_venues",
                    raw_name,
                    normalize_name(raw_name),
                )
            )
    if rows:
        conn.executemany(
            """
            INSERT INTO venue_aliases (alias_id, venue_id, source, raw_name, normalized_name)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT DO NOTHING
            """,
            rows,
        )
    return len(rows)


def load_player_meta_csv(conn: duckdb.DuckDBPyConnection, csv_path: str | Path) -> int:
    """Enrich players table with batting_hand, bowling_style/category/arm, country, full_name, dob."""
    path = Path(csv_path)
    existing_players = {r[0] for r in conn.execute("SELECT player_id FROM players").fetchall()}
    updates: list[tuple] = []
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            pid = (row.get("cricsheet_id") or "").strip()
            if not pid or pid not in existing_players:
                continue
            full_name = (row.get("full_name") or "").strip()
            if full_name == "NA":
                full_name = ""
            country = (row.get("country") or "").strip()
            if country == "NA":
                country = ""
            dob_raw = (row.get("dob") or "").strip()
            dob = dob_raw if (dob_raw and dob_raw != "NA" and len(dob_raw) == 10) else None
            bat_raw = (row.get("batting_style") or "").strip()
            bowl_raw = (row.get("bowling_style") or "").strip()
            bat_hand = normalize_batting_hand(None if bat_raw == "NA" else bat_raw)
            bowl_style, bowl_cat, bowl_arm = normalize_bowling_style(
                None if bowl_raw == "NA" else bowl_raw
            )
            updates.append(
                (
                    full_name or None,
                    bat_hand,
                    bowl_style,
                    bowl_cat,
                    bowl_arm,
                    country or None,
                    dob,
                    pid,
                )
            )

    if updates:
        import tempfile

        conn.execute("BEGIN TRANSACTION")
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                tmp_csv = Path(tmpdir) / "player_meta_stage.csv"
                with tmp_csv.open("w", encoding="utf-8", newline="") as fh:
                    w = csv.writer(fh)
                    w.writerow(
                        [
                            "full_name",
                            "batting_hand",
                            "bowling_style",
                            "bowling_category",
                            "bowling_arm",
                            "country_primary",
                            "dob",
                            "player_id",
                        ]
                    )
                    for fn, bh, bs, bc, ba, ctry, dob, pid in updates:
                        w.writerow(
                            [fn or "", bh, bs, bc, ba, ctry or "", dob or "", pid]
                        )
                conn.execute(
                    f"""
                    CREATE TEMP TABLE _pm_stage AS
                    SELECT * FROM read_csv('{tmp_csv.as_posix()}', header=true, nullstr='', all_varchar=true)
                    """
                )
                conn.execute(
                    """
                    UPDATE players
                    SET
                        full_name = COALESCE(s.full_name, players.full_name),
                        batting_hand = CASE
                            WHEN s.batting_hand != 'UNK' THEN s.batting_hand
                            ELSE players.batting_hand
                        END,
                        bowling_style = CASE
                            WHEN s.bowling_style != 'UNK' THEN s.bowling_style
                            ELSE players.bowling_style
                        END,
                        bowling_category = CASE
                            WHEN s.bowling_category != 'UNK' THEN s.bowling_category
                            ELSE players.bowling_category
                        END,
                        bowling_arm = CASE
                            WHEN s.bowling_arm != 'UNK' THEN s.bowling_arm
                            ELSE players.bowling_arm
                        END,
                        country_primary = COALESCE(s.country_primary, players.country_primary),
                        dob = COALESCE(TRY_CAST(s.dob AS DATE), players.dob),
                        updated_at = now()
                    FROM _pm_stage s
                    WHERE players.player_id = s.player_id
                    """
                )
                conn.execute("DROP TABLE _pm_stage")
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    return len(updates)
