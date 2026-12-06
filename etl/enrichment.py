"""Post-ingestion analytical enrichment jobs (debut/final flags & sequence numbers)."""

from __future__ import annotations

from dataclasses import dataclass

import duckdb


@dataclass(slots=True)
class EnrichmentStats:
    """Counts updated during post-ingest enrichment."""

    squad_rows_updated: int = 0
    context_par_rows: int = 0


def run_post_ingest_enrichment(conn: duckdb.DuckDBPyConnection) -> EnrichmentStats:
    """Recompute player_format_match_seq, is_debut_in_format, and is_final_in_format.

    Uses DuckDB window functions across all ingested matches (both ball_by_ball
    and scorecard_only) ordered chronologically by (start_date, match_id).
    """
    conn.execute("BEGIN TRANSACTION")
    try:
        conn.execute(
            """
            CREATE TEMP TABLE _tmp_squad_seq AS
            SELECT
                s.match_id,
                s.player_id,
                CAST(
                    ROW_NUMBER() OVER (
                        PARTITION BY s.player_id, m.format
                        ORDER BY m.start_date, m.match_id
                    ) AS INTEGER
                ) AS seq_num,
                CAST(
                    COUNT(*) OVER (PARTITION BY s.player_id, m.format) AS INTEGER
                ) AS total_in_fmt
            FROM match_squads s
            JOIN matches m ON s.match_id = m.match_id
            """
        )

        conn.execute(
            """
            UPDATE match_squads
            SET
                player_format_match_seq = t.seq_num,
                is_debut_in_format = (t.seq_num = 1),
                is_final_in_format = (t.seq_num = t.total_in_fmt)
            FROM _tmp_squad_seq t
            WHERE match_squads.match_id = t.match_id
              AND match_squads.player_id = t.player_id
            """
        )
        updated_cnt = conn.execute("SELECT COUNT(*) FROM _tmp_squad_seq").fetchone()[0]
        conn.execute("DROP TABLE _tmp_squad_seq")
        par_cnt = conn.execute("SELECT COUNT(*) FROM context_par_batting").fetchone()[0]
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise

    return EnrichmentStats(
        squad_rows_updated=int(updated_cnt),
        context_par_rows=int(par_cnt),
    )
