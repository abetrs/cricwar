"""DuckDB connection helper, migration runner, and analytical diagnostics."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import duckdb

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"

CORE_TABLES: tuple[str, ...] = (
    "players",
    "player_aliases",
    "venues",
    "venue_aliases",
    "teams",
    "series",
    "matches",
    "match_squads",
    "innings",
    "innings_batting",
    "innings_bowling",
    "innings_fielding",
    "deliveries",
    "context_par_batting",
    "innings_powerplays",
    "delivery_phases",
    "innings_bowling_roles",
    "innings_batting_positional_ctx",
    "innings_bowling_role_ctx",
    "match_pitch_factors",
    "true_context_baselines",
)


def connect_duckdb(db_path: str | Path, *, read_only: bool = False) -> duckdb.DuckDBPyConnection:
    """Open a DuckDB connection to a file path or ':memory:'."""
    path_str = str(db_path)
    if path_str != ":memory:" and not read_only:
        Path(path_str).parent.mkdir(parents=True, exist_ok=True)
    # DuckDB does not allow read_only=True on ':memory:' databases.
    effective_ro = read_only and path_str != ":memory:"
    return duckdb.connect(database=path_str, read_only=effective_ro)


@contextmanager
def duckdb_session(
    db_path: str | Path, *, read_only: bool = False
) -> Iterator[duckdb.DuckDBPyConnection]:
    """Context manager that opens and cleanly closes a DuckDB connection."""
    conn = connect_duckdb(db_path, read_only=read_only)
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def request_duckdb_session(request: Any) -> Iterator[duckdb.DuckDBPyConnection]:
    """Yield a thread-local cursor from the app's persistent read-only DuckDB pool."""
    ro_conn = getattr(request.app.state, "duckdb_ro_conn", None)
    if ro_conn is not None:
        cursor = ro_conn.cursor()
        try:
            yield cursor
        finally:
            cursor.close()
        return

    duckdb_path = request.app.state.settings.duckdb_path
    with duckdb_session(duckdb_path, read_only=True) as conn:
        yield conn


def apply_migrations(conn: duckdb.DuckDBPyConnection) -> list[str]:
    """Apply all pending SQL migration files in lexical order.

    Returns the list of newly applied migration version strings.
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version     VARCHAR PRIMARY KEY,
            applied_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    applied = {
        row[0] for row in conn.execute("SELECT version FROM schema_migrations").fetchall()
    }
    newly_applied: list[str] = []

    for sql_file in sorted(MIGRATIONS_DIR.glob("*.sql")):
        version = sql_file.stem
        if version in applied:
            continue
        sql_text = sql_file.read_text(encoding="utf-8")
        conn.execute("BEGIN TRANSACTION")
        try:
            conn.execute(sql_text)
            conn.execute("INSERT INTO schema_migrations (version) VALUES (?)", [version])
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        newly_applied.append(version)

    return newly_applied


def get_table_counts(conn: duckdb.DuckDBPyConnection) -> dict[str, int]:
    """Return row counts for all core analytical tables."""
    existing = {
        row[0]
        for row in conn.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'"
        ).fetchall()
    }
    counts: dict[str, int] = {}
    for table in CORE_TABLES:
        if table in existing:
            row = conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()
            counts[table] = int(row[0]) if row else 0
        else:
            counts[table] = -1
    return counts


def verify_referential_integrity(conn: duckdb.DuckDBPyConnection) -> list[str]:
    """Check logical foreign-key invariants across core tables.

    Returns a list of human-readable violation messages (empty when clean).
    """
    checks: list[tuple[str, str]] = [
        (
            "deliveries.match_id -> matches.match_id",
            "SELECT COUNT(*) FROM deliveries d LEFT JOIN matches m ON d.match_id = m.match_id "
            "WHERE m.match_id IS NULL",
        ),
        (
            "deliveries.batter_id -> players.player_id",
            "SELECT COUNT(*) FROM deliveries d LEFT JOIN players p ON d.batter_id = p.player_id "
            "WHERE p.player_id IS NULL",
        ),
        (
            "deliveries.bowler_id -> players.player_id",
            "SELECT COUNT(*) FROM deliveries d LEFT JOIN players p ON d.bowler_id = p.player_id "
            "WHERE p.player_id IS NULL",
        ),
        (
            "innings_batting.match_id -> matches.match_id",
            "SELECT COUNT(*) FROM innings_batting b LEFT JOIN matches m ON b.match_id = m.match_id "
            "WHERE m.match_id IS NULL",
        ),
        (
            "innings_batting.player_id -> players.player_id",
            "SELECT COUNT(*) FROM innings_batting b "
            "LEFT JOIN players p ON b.player_id = p.player_id "
            "WHERE p.player_id IS NULL",
        ),
        (
            "innings_bowling.player_id -> players.player_id",
            "SELECT COUNT(*) FROM innings_bowling b "
            "LEFT JOIN players p ON b.player_id = p.player_id "
            "WHERE p.player_id IS NULL",
        ),
        (
            "match_squads.match_id -> matches.match_id",
            "SELECT COUNT(*) FROM match_squads s LEFT JOIN matches m ON s.match_id = m.match_id "
            "WHERE m.match_id IS NULL",
        ),
        (
            "player_aliases.player_id -> players.player_id",
            "SELECT COUNT(*) FROM player_aliases a "
            "LEFT JOIN players p ON a.player_id = p.player_id "
            "WHERE p.player_id IS NULL",
        ),
        (
            "venue_aliases.venue_id -> venues.venue_id",
            "SELECT COUNT(*) FROM venue_aliases a LEFT JOIN venues v ON a.venue_id = v.venue_id "
            "WHERE v.venue_id IS NULL",
        ),
    ]
    violations: list[str] = []
    for label, sql in checks:
        row = conn.execute(sql).fetchone()
        count = int(row[0]) if row else 0
        if count > 0:
            violations.append(f"{label}: {count} orphan row(s)")
    return violations
