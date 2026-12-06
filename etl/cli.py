"""CricWAR ETL command-line interface."""

from __future__ import annotations

from pathlib import Path

import typer
from sqlalchemy import select

from backend.app.config import get_settings
from backend.app.db.duckdb_client import (
    apply_migrations,
    duckdb_session,
    get_table_counts,
    verify_referential_integrity,
)
from backend.app.db.metadata_db import (
    ETLReviewItem,
    create_metadata_engine,
    create_session_factory,
    init_metadata_db,
)
from etl.base import BaseIngestor
from etl.enrichment import run_post_ingest_enrichment
from etl.entity_resolution.register_loader import (
    load_people_csv,
    load_venues_csv,
    seed_standard_teams,
)
from etl.metrics.positional_builder import run_positional_metrics_pipeline
from etl.metrics.powerplay_tagger import run_powerplay_pipeline
from etl.metrics.true_metrics_builder import run_true_metrics_pipeline
from etl.sources.afghanistan_backfill.archive_ingestor import AfghanistanArchiveIngestor
from etl.sources.afghanistan_backfill.cricinfo_ingestor import AfghanistanCricinfoIngestor
from etl.sources.charles_davis.davis_bulk_ingestor import bulk_ingest_davis_scorecard_dir
from etl.sources.charles_davis.pdf_parser import CharlesDavisPDFIngestor
from etl.sources.cricsheet.parser import CricsheetIngestor
from etl.sources.historical_scorecards.parser import HistoricalScorecardIngestor
from etl.writer.bulk_writer import bulk_ingest_cricsheet_zips

app = typer.Typer(help="CricWAR ETL & database administration CLI.")


@app.command("init-db")
def init_db(
    duckdb_path: Path | None = typer.Option(None, help="Override DuckDB database path."),
    metadata_url: str | None = typer.Option(None, help="Override SQLAlchemy metadata DB URL."),
    seed_teams: bool = typer.Option(True, help="Seed standard international teams."),
) -> None:
    """Initialize DuckDB analytical schema and SQLite/Postgres metadata tables."""
    settings = get_settings()
    target_duckdb = duckdb_path or settings.duckdb_path
    target_meta = metadata_url or settings.metadata_db_url

    with duckdb_session(target_duckdb, read_only=False) as conn:
        applied = apply_migrations(conn)
        team_count = seed_standard_teams(conn) if seed_teams else 0

    engine = create_metadata_engine(target_meta)
    init_metadata_db(engine)
    engine.dispose()

    typer.echo(f"DuckDB initialized at {target_duckdb} (migrations applied: {applied or 'none'})")
    if seed_teams:
        typer.echo(f"Seeded {team_count} standard international teams.")
    typer.echo(f"Metadata DB initialized at {target_meta}")


@app.command("load-register")
def load_register(
    people_csv: Path | None = typer.Option(None, exists=True, help="Path to Cricsheet people.csv"),
    venues_csv: Path | None = typer.Option(None, exists=True, help="Path to canonical venues.csv"),
    duckdb_path: Path | None = typer.Option(None, help="Override DuckDB database path."),
) -> None:
    """Import Cricsheet people.csv and/or venues.csv into canonical entity tables."""
    if people_csv is None and venues_csv is None:
        raise typer.BadParameter("Provide at least one of --people-csv or --venues-csv.")

    settings = get_settings()
    target_duckdb = duckdb_path or settings.duckdb_path

    with duckdb_session(target_duckdb, read_only=False) as conn:
        apply_migrations(conn)
        if people_csv is not None:
            stats = load_people_csv(conn, people_csv)
            typer.echo(
                f"People loaded: {stats.entities_upserted} players, "
                f"{stats.aliases_upserted} aliases ({stats.rows_skipped} skipped)"
            )
        if venues_csv is not None:
            stats = load_venues_csv(conn, venues_csv)
            typer.echo(
                f"Venues loaded: {stats.entities_upserted} venues, "
                f"{stats.aliases_upserted} aliases ({stats.rows_skipped} skipped)"
            )


@app.command("sync")
def sync_source(
    source: str = typer.Option(
        ...,
        help="Source: cricsheet|afg_archive|afg_cricinfo|charles_davis|historical_scorecard",
    ),
    path: Path = typer.Option(
        ..., exists=True, help="Local path (file, directory, or zip archive)."
    ),
    limit: int | None = typer.Option(None, help="Maximum matches to ingest."),
    enrich: bool = typer.Option(True, help="Run post-ingest debut/final enrichment after sync."),
    duckdb_path: Path | None = typer.Option(None, help="Override DuckDB database path."),
    metadata_url: str | None = typer.Option(None, help="Override metadata DB URL."),
) -> None:
    """Ingest matches from one of Sources A–D into DuckDB."""
    settings = get_settings()
    target_duckdb = duckdb_path or settings.duckdb_path
    target_meta = metadata_url or settings.metadata_db_url

    ingestor_map: dict[str, BaseIngestor] = {
        "cricsheet": CricsheetIngestor(path),
        "afg_archive": AfghanistanArchiveIngestor(path),
        "afg_cricinfo": AfghanistanCricinfoIngestor(path),
        "charles_davis": CharlesDavisPDFIngestor(path),
        "historical_scorecard": HistoricalScorecardIngestor(path),
    }
    key = source.strip().lower()
    if key not in ingestor_map:
        raise typer.BadParameter(f"Unknown source {source!r}. Valid: {', '.join(ingestor_map)}")

    engine = create_metadata_engine(target_meta)
    init_metadata_db(engine)
    session_factory = create_session_factory(engine)

    try:
        with duckdb_session(target_duckdb, read_only=False) as conn, session_factory() as session:
            apply_migrations(conn)
            report = ingestor_map[key].run(conn, session, limit=limit)
            enrich_stats = run_post_ingest_enrichment(conn) if enrich else None
    finally:
        engine.dispose()

    typer.echo(
        f"[{report.source}] added={report.matches_added} updated={report.matches_updated} "
        f"upgraded={report.matches_upgraded} skipped={report.matches_skipped} "
        f"queued_reviews={report.queued_reviews}"
    )
    if enrich_stats is not None:
        typer.echo(
            f"Enrichment complete: {enrich_stats.squad_rows_updated} squad rows sequenced, "
            f"{enrich_stats.context_par_rows} context par slices."
        )


@app.command("bulk-sync")
def bulk_sync(
    source: str = typer.Option(..., help="Bulk source: cricsheet_zips | charles_davis_scorecards"),
    path: Path = typer.Option(..., exists=True, help="Directory of Cricsheet zips or Davis PDFs."),
    duckdb_path: Path | None = typer.Option(None, help="Override DuckDB database path."),
) -> None:
    """High-throughput vectorized DuckDB bulk sync for thousands of matches."""
    settings = get_settings()
    target_duckdb = duckdb_path or settings.duckdb_path
    with duckdb_session(target_duckdb, read_only=False) as conn:
        apply_migrations(conn)
        if source == "cricsheet_zips":
            zips = sorted(path.glob("*.zip")) if path.is_dir() else [path]
            summary = bulk_ingest_cricsheet_zips(conn, zips)
            typer.echo(f"Bulk Cricsheet sync complete: {summary}")
        elif source == "charles_davis_scorecards":
            summary = bulk_ingest_davis_scorecard_dir(conn, path)
            typer.echo(f"Bulk Charles Davis sync complete: {summary}")
        else:
            raise typer.BadParameter(f"Unsupported bulk source: {source!r}")


@app.command("enrich")
def enrich_db(
    duckdb_path: Path | None = typer.Option(None, help="Override DuckDB database path."),
) -> None:
    """Recompute debut/final match flags and format match sequence numbers."""
    settings = get_settings()
    target_duckdb = duckdb_path or settings.duckdb_path
    with duckdb_session(target_duckdb, read_only=False) as conn:
        stats = run_post_ingest_enrichment(conn)
    typer.echo(
        f"Enriched {stats.squad_rows_updated} squad rows "
        f"({stats.context_par_rows} context par rows)."
    )


@app.command("build-metrics")
def build_metrics(
    cricsheet_dir: Path | None = typer.Option(
        Path("data/raw/cricsheet"),
        help="Directory containing cached Cricsheet *_json.zip archives for powerplay extraction.",
    ),
    duckdb_path: Path | None = typer.Option(None, help="Override DuckDB database path."),
) -> None:
    """Apply migrations and materialize powerplays, bowling roles, and positional metrics."""
    settings = get_settings()
    target_duckdb = duckdb_path or settings.duckdb_path
    with duckdb_session(target_duckdb, read_only=False) as conn:
        applied = apply_migrations(conn)
        if applied:
            typer.echo(f"Applied migrations: {', '.join(applied)}")
        zip_dir = cricsheet_dir if (cricsheet_dir and cricsheet_dir.exists()) else None
        pp_stats = run_powerplay_pipeline(conn, zip_dir)
        typer.echo(
            f"Powerplay pipeline: cricinfo_ids={pp_stats.cricinfo_ids_populated}, "
            f"powerplay_blocks={pp_stats.powerplay_blocks_loaded}, "
            f"delivery_phases={pp_stats.deliveries_tagged}"
        )
        pos_stats = run_positional_metrics_pipeline(conn)
        typer.echo(
            f"Positional pipeline: bowling_roles={pos_stats.bowling_roles_classified}, "
            f"batting_ctx={pos_stats.batting_ctx_rows}, "
            f"bowling_ctx={pos_stats.bowling_ctx_rows}"
        )
        true_stats = run_true_metrics_pipeline(conn)
        typer.echo(
            f"True metrics pipeline: match_pitch_factors={true_stats.match_pitch_rows}, "
            f"true_baseline_cells={true_stats.true_baseline_cells}"
        )


@app.command("review-list")
def review_list(
    status: str = typer.Option("pending", help="Filter by status (pending/resolved/rejected)."),
    metadata_url: str | None = typer.Option(None, help="Override metadata DB URL."),
) -> None:
    """List items in the manual ETL review queue."""
    settings = get_settings()
    target_meta = metadata_url or settings.metadata_db_url
    engine = create_metadata_engine(target_meta)
    init_metadata_db(engine)
    session_factory = create_session_factory(engine)
    try:
        with session_factory() as session:
            items = (
                session.execute(
                    select(ETLReviewItem)
                    .where(ETLReviewItem.status == status)
                    .order_by(ETLReviewItem.created_at.desc())
                )
                .scalars()
                .all()
            )
            if not items:
                typer.echo(f"No {status} review items.")
                return
            for it in items:
                typer.echo(
                    f"  {it.review_id[:8]} | {it.source:<22} "
                    f"| {it.issue_type:<24} | {it.reference_key}"
                )
    finally:
        engine.dispose()


@app.command("verify")
def verify_db(
    duckdb_path: Path | None = typer.Option(None, help="Override DuckDB database path."),
) -> None:
    """Check core table counts and referential integrity across DuckDB."""
    settings = get_settings()
    target_duckdb = duckdb_path or settings.duckdb_path

    with duckdb_session(target_duckdb, read_only=True) as conn:
        counts = get_table_counts(conn)
        violations = verify_referential_integrity(conn)

    for table, cnt in counts.items():
        typer.echo(f"  {table:<22} {cnt}")
    if violations:
        typer.secho("Referential integrity violations found:", fg=typer.colors.RED)
        for v in violations:
            typer.secho(f"  - {v}", fg=typer.colors.RED)
        raise typer.Exit(code=1)
    typer.secho("Referential integrity: OK", fg=typer.colors.GREEN)
