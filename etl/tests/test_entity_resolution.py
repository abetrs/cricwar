"""Unit tests for cricket taxonomy, Cricsheet register loaders, and 4-tier EntityResolver."""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.db.metadata_db import ETLReviewItem
from etl.entity_resolution.register_loader import load_people_csv, load_venues_csv
from etl.entity_resolution.resolver import EntityResolver
from etl.entity_resolution.taxonomy import (
    country_to_continent,
    normalize_batting_hand,
    normalize_bowling_style,
    normalize_format,
    normalize_name,
)


def _write_sample_people(path: Path) -> Path:
    path.write_text(
        "\n".join(
            [
                "identifier,name,unique_name,full_name,key_cricinfo,key_cricketarchive,batting_hand,bowling_style,country_primary,gender",
                "ba607b88,V Kohli,V Kohli,Virat Kohli,253802,91224,Right-hand bat,Right-arm medium,India,male",
                "462411b3,JJ Bumrah,JJ Bumrah,Jasprit Bumrah,625383,1093561,Right-hand bat,Right-arm fast,India,male",
                "b8d490fd,Rashid Khan,Rashid Khan,Rashid Khan Arman,793463,1388101,Right-hand bat,Legbreak googly,Afghanistan,male",
                "aa111111,M Sharma,M Sharma (IND),Mohit Sharma,537119,,Right-hand bat,Right-arm medium-fast,India,male",
                "bb222222,M Sharma,M Sharma (ENG),Mark Sharma,999991,,Left-hand bat,Slow left-arm orthodox,England,male",
            ]
        ),
        encoding="utf-8",
    )
    return path


def _write_sample_venues(path: Path) -> Path:
    path.write_text(
        "\n".join(
            [
                "venue_id,name,city,country,cricinfo_id,aliases",
                "vn_mcg,Melbourne Cricket Ground,Melbourne,Australia,56441,MCG|Melbourne Cricket Ground (MCG)",
                "vn_lords,Lord's,London,England,57129,Lords|Lord's Cricket Ground",
            ]
        ),
        encoding="utf-8",
    )
    return path


def test_taxonomy_normalizers() -> None:
    assert normalize_name("Muttiah Muralitharan's XI!") == "muttiah muralitharan s xi"
    assert normalize_batting_hand("Left-hand bat") == "LHB"
    assert normalize_batting_hand("RHB") == "RHB"
    assert normalize_bowling_style("Slow left-arm orthodox") == ("SLA", "spin", "left")
    assert normalize_bowling_style("Right-arm fast-medium") == ("RFM", "pace", "right")
    assert normalize_bowling_style("Legbreak googly") == ("LB", "spin", "right")
    assert normalize_format("IT20") == "T20I"
    assert normalize_format("IPL") == "FRANCHISE_T20"
    assert country_to_continent("Afghanistan") == "Asia"
    assert country_to_continent("Barbados") == "Americas"
    with pytest.raises(ValueError):
        normalize_format("baseketball")


def test_register_loaders_are_idempotent_and_preserve_enrichment(
    duckdb_conn: duckdb.DuckDBPyConnection, tmp_path: Path
) -> None:
    people_csv = _write_sample_people(tmp_path / "people.csv")
    venues_csv = _write_sample_venues(tmp_path / "venues.csv")

    p_stats = load_people_csv(duckdb_conn, people_csv)
    v_stats = load_venues_csv(duckdb_conn, venues_csv)
    assert p_stats.entities_upserted == 5
    assert v_stats.entities_upserted == 2

    # Re-load a bare Cricsheet people.csv without bowling_style -> existing enrichment preserved!
    bare_csv = tmp_path / "people_bare.csv"
    bare_csv.write_text(
        "identifier,name,unique_name,key_cricinfo\n"
        "b8d490fd,Rashid Khan,Rashid Khan,793463\n",
        encoding="utf-8",
    )
    load_people_csv(duckdb_conn, bare_csv)

    row = duckdb_conn.execute(
        "SELECT bowling_style, bowling_category, cricinfo_id FROM players WHERE player_id = 'b8d490fd'"
    ).fetchone()
    assert row == ("LB", "spin", 793463)

    venue_row = duckdb_conn.execute(
        "SELECT continent, city FROM venues WHERE venue_id = 'vn_mcg'"
    ).fetchone()
    assert venue_row == ("Oceania", "Melbourne")


def test_entity_resolver_four_tier_cascade_and_review_queue(
    duckdb_conn: duckdb.DuckDBPyConnection, metadata_session: Session, tmp_path: Path
) -> None:
    load_people_csv(duckdb_conn, _write_sample_people(tmp_path / "people.csv"))
    load_venues_csv(duckdb_conn, _write_sample_venues(tmp_path / "venues.csv"))
    resolver = EntityResolver(duckdb_conn, metadata_session)

    # Tier 1: Exact external key (cricinfo_id) -> also creates alias for new source
    res1 = resolver.resolve_player("Kohli, V.", source="charles_davis", cricinfo_id=253802)
    assert res1.entity_id == "ba607b88"
    assert res1.match_tier == "external_key"
    assert res1.created_alias is True

    # Tier 2: Subsequent lookup hits alias directly without needing external key
    res2 = resolver.resolve_player("Kohli, V.", source="charles_davis")
    assert res2.entity_id == "ba607b88"
    assert res2.match_tier == "alias"

    # Tier 3: Exact normalized match + country disambiguation for homonyms ("M Sharma")
    res3 = resolver.resolve_player("M. Sharma", source="scorecard", country_hint="India")
    assert res3.entity_id == "aa111111"
    assert res3.match_tier == "normalized"

    # Tier 3 Ambiguous without country_hint -> queued for manual review!
    res_amb = resolver.resolve_player("M Sharma", source="historical_scorecard")
    assert res_amb.entity_id is None
    assert res_amb.match_tier == "ambiguous"
    assert res_amb.queued_for_review is True

    # Tier 4: High-confidence fuzzy match auto-links (minor typo in full name)
    res4 = resolver.resolve_player("Jasprit Bumrahh", source="cricinfo")
    assert res4.entity_id == "462411b3"
    assert res4.match_tier == "fuzzy"
    assert res4.confidence >= 0.92

    # Venue resolution via alias & fuzzy
    v1 = resolver.resolve_venue("MCG", source="cricsheet")
    assert v1.entity_id == "vn_mcg"
    assert v1.match_tier == "alias"

    v2 = resolver.resolve_venue("Melbourne Cricket Grnd", source="charles_davis")
    assert v2.entity_id == "vn_mcg"
    assert v2.match_tier == "fuzzy"

    # Auto-create legacy 1877 player not in Cricsheet register
    res_legacy = resolver.resolve_player(
        "C Bannerman", source="historical_scorecard", country_hint="Australia", auto_create=True
    )
    assert res_legacy.entity_id is not None
    assert res_legacy.entity_id.startswith("cw_")
    assert res_legacy.match_tier == "created"

    # Confirm ambiguous review item exists in SQLite
    items = metadata_session.execute(select(ETLReviewItem)).scalars().all()
    assert len(items) == 1
    assert items[0].issue_type == "player_ambiguous"
