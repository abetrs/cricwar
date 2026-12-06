"""SQLAlchemy operational metadata store (SQLite by default, Postgres-compatible)."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Boolean, DateTime, Engine, Integer, String, Text, create_engine, func, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker


def _utcnow() -> datetime:
    return datetime.now(UTC)


class MetadataBase(DeclarativeBase):
    """Base declarative class for CricWAR OLTP metadata tables."""


class SavedView(MetadataBase):
    """Persisted Analysis View (Query AST + Visualization Shelf configuration)."""

    __tablename__ = "saved_views"

    view_id: Mapped[str] = mapped_column(
        String(64), primary_key=True, default=lambda: uuid.uuid4().hex
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    query_ast_json: Mapped[str] = mapped_column(Text, nullable=False)
    viz_config_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow
    )


class CustomFormula(MetadataBase):
    """User-defined or overridden metric formulas merged with /formulas/*.yaml."""

    __tablename__ = "custom_formulas"

    formula_id: Mapped[str] = mapped_column(
        String(64), primary_key=True, default=lambda: uuid.uuid4().hex
    )
    slug: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    yaml_source: Mapped[str] = mapped_column(Text, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow
    )


class ETLRun(MetadataBase):
    """Audit log and watermark record for each ETL ingestion execution."""

    __tablename__ = "etl_runs"

    run_id: Mapped[str] = mapped_column(
        String(64), primary_key=True, default=lambda: uuid.uuid4().hex
    )
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="running", nullable=False)
    matches_added: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    matches_updated: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    matches_skipped: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    queued_reviews: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error_log: Mapped[str | None] = mapped_column(Text, nullable=True)


class ETLReviewItem(MetadataBase):
    """Manual review queue for ambiguous entity matches & Charles Davis PDF anomalies."""

    __tablename__ = "etl_review_queue"

    review_id: Mapped[str] = mapped_column(
        String(64), primary_key=True, default=lambda: uuid.uuid4().hex
    )
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    issue_type: Mapped[str] = mapped_column(String(64), nullable=False)
    severity: Mapped[str] = mapped_column(String(32), default="warning", nullable=False)
    reference_key: Mapped[str] = mapped_column(String(256), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    resolution_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


def create_metadata_engine(db_url: str) -> Engine:
    """Create a SQLAlchemy engine for the operational metadata database."""
    if db_url.startswith("sqlite:///") and ":memory:" not in db_url:
        Path(db_url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
    connect_args = {"check_same_thread": False} if db_url.startswith("sqlite") else {}
    return create_engine(db_url, future=True, connect_args=connect_args)


def init_metadata_db(engine: Engine) -> None:
    """Create all operational metadata tables if they do not already exist."""
    MetadataBase.metadata.create_all(engine)


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Return a configured SQLAlchemy session factory."""
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)


def enqueue_review_item(
    session: Session,
    *,
    source: str,
    issue_type: str,
    reference_key: str,
    payload: dict[str, Any],
    severity: str = "warning",
) -> ETLReviewItem:
    """Insert a pending manual review item if an identical pending reference does not exist."""
    existing = session.execute(
        select(ETLReviewItem).where(
            ETLReviewItem.source == source,
            ETLReviewItem.issue_type == issue_type,
            ETLReviewItem.reference_key == reference_key,
            ETLReviewItem.status == "pending",
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing

    item = ETLReviewItem(
        source=source,
        issue_type=issue_type,
        severity=severity,
        reference_key=reference_key,
        payload_json=json.dumps(payload, sort_keys=True),
        status="pending",
    )
    session.add(item)
    session.flush()
    return item


def get_metadata_summary(session: Session) -> dict[str, Any]:
    """Return operational counts for health reporting."""
    pending_reviews = session.execute(
        select(func.count()).select_from(ETLReviewItem).where(ETLReviewItem.status == "pending")
    ).scalar_one()
    saved_views = session.execute(select(func.count()).select_from(SavedView)).scalar_one()
    latest_run = session.execute(
        select(ETLRun).order_by(ETLRun.started_at.desc()).limit(1)
    ).scalar_one_or_none()
    return {
        "saved_views": int(saved_views),
        "pending_reviews": int(pending_reviews),
        "latest_etl_run": (
            {
                "run_id": latest_run.run_id,
                "source": latest_run.source,
                "status": latest_run.status,
                "started_at": latest_run.started_at.isoformat() if latest_run.started_at else None,
                "finished_at": (
                    latest_run.finished_at.isoformat() if latest_run.finished_at else None
                ),
            }
            if latest_run
            else None
        ),
    }
