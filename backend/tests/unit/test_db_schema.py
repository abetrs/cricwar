"""Unit tests for DuckDB DDL migrations, referential checks, and SQLite metadata models."""

from __future__ import annotations

import duckdb
from sqlalchemy.orm import Session

from backend.app.db.duckdb_client import (
    CORE_TABLES,
    apply_migrations,
    get_table_counts,
    verify_referential_integrity,
)
from backend.app.db.metadata_db import enqueue_review_item, get_metadata_summary


def test_migrations_create_all_core_tables_and_are_idempotent(
    duckdb_conn: duckdb.DuckDBPyConnection,
) -> None:
    counts = get_table_counts(duckdb_conn)
    assert set(counts.keys()) == set(CORE_TABLES)
    assert all(v >= 0 for v in counts.values())
    assert counts["teams"] >= 20  # Standard international teams seeded

    # Re-applying migrations must be a no-op
    newly_applied = apply_migrations(duckdb_conn)
    assert newly_applied == []


def test_deliveries_has_hawkeye_and_simulation_extension_columns(
    duckdb_conn: duckdb.DuckDBPyConnection,
) -> None:
    cols = {
        row[0]
        for row in duckdb_conn.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'deliveries'"
        ).fetchall()
    }
    expected_extensions = {
        "pitch_x",
        "pitch_y",
        "release_speed",
        "deviation",
        "swing",
        "impact_x",
        "impact_y",
        "wagon_x",
        "wagon_y",
        "line_bucket",
        "length_bucket",
        "control_flag",
        "win_prob",
        "expected_runs",
    }
    assert expected_extensions.issubset(cols)


def test_referential_integrity_detects_orphans(duckdb_conn: duckdb.DuckDBPyConnection) -> None:
    assert verify_referential_integrity(duckdb_conn) == []

    # Deliberately insert an orphan alias referencing a nonexistent player_id
    duckdb_conn.execute(
        """
        INSERT INTO player_aliases (
            alias_id, player_id, source, raw_name, normalized_name, confidence, verified
        )
        VALUES ('pa_orphan', 'missing_player', 'cricsheet', 'Ghost Player', 'ghost player', 1.0, FALSE)
        """
    )
    violations = verify_referential_integrity(duckdb_conn)
    assert any("player_aliases.player_id" in v for v in violations)


def test_review_queue_deduplicates_pending_items(metadata_session: Session) -> None:
    first = enqueue_review_item(
        metadata_session,
        source="charles_davis_pdf",
        issue_type="innings_total_mismatch",
        reference_key="cd_1975_m1_inn1",
        payload={"expected": 291, "actual": 290},
        severity="blocking",
    )
    second = enqueue_review_item(
        metadata_session,
        source="charles_davis_pdf",
        issue_type="innings_total_mismatch",
        reference_key="cd_1975_m1_inn1",
        payload={"expected": 291, "actual": 290},
        severity="blocking",
    )
    metadata_session.commit()

    assert first.review_id == second.review_id
    summary = get_metadata_summary(metadata_session)
    assert summary["pending_reviews"] == 1
    assert summary["saved_views"] == 0
