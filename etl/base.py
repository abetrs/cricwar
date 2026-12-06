"""Canonical ETL DTOs, source precedence enum, and BaseIngestor interface."""

from __future__ import annotations

import hashlib
from abc import ABC, abstractmethod
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from enum import IntEnum
from typing import Literal

import duckdb
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.app.db.metadata_db import ETLRun, enqueue_review_item
from etl.entity_resolution.resolver import EntityResolver

BOWLER_WICKET_KINDS: frozenset[str] = frozenset(
    {
        "bowled",
        "caught",
        "caught and bowled",
        "lbw",
        "stumped",
        "hit wicket",
    }
)

NON_DISMISSAL_WICKET_KINDS: frozenset[str] = frozenset(
    {
        "retired hurt",
        "retired not out",
    }
)


class SourcePriority(IntEnum):
    """Source precedence hierarchy (lower number = higher authority)."""

    CRICSHEET = 1
    AFG_BACKFILL_ARCHIVE = 2
    AFG_BACKFILL_CRICINFO = 3
    CHARLES_DAVIS_PDF = 4
    HISTORICAL_SCORECARD = 5


def compute_match_fingerprint(
    *,
    fmt: str,
    gender: str,
    start_date: date,
    team_1_id: str,
    team_2_id: str,
    venue_id: str | None,
) -> str:
    """Deterministic cross-source match identity fingerprint."""
    t_a, t_b = sorted((team_1_id.lower(), team_2_id.lower()))
    raw = f"{fmt.upper()}|{gender.lower()}|{start_date.isoformat()}|{t_a}|{t_b}|{venue_id or 'unk'}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def compute_delivery_id(
    match_id: str, innings_number: int, over_number: int, ball_in_over: int
) -> int:
    """Deterministic positive signed 63-bit BIGINT delivery ID."""
    key = f"{match_id}|{innings_number}|{over_number}|{ball_in_over}"
    digest = hashlib.blake2b(key.encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, "big") & ((1 << 63) - 1)


class SeriesRecord(BaseModel):
    series_id: str
    name: str
    tournament_name: str | None = None
    season: str
    format: str
    gender: Literal["male", "female"] = "male"
    start_date: date | None = None
    end_date: date | None = None
    host_country: str | None = None
    is_multilateral: bool = False


class MatchRecord(BaseModel):
    match_id: str
    match_fingerprint: str | None = None
    series_id: str | None = None
    match_number_in_series: int | None = None
    format: Literal["TEST", "ODI", "T20I", "FRANCHISE_T20", "FC", "LIST_A", "OTHER_T20"]
    gender: Literal["male", "female"] = "male"
    competition_name: str | None = None
    start_date: date
    end_date: date | None = None
    season: str
    calendar_year: int | None = None
    venue_id: str | None = None
    host_country: str | None = None
    host_continent: str | None = None
    team_1_id: str
    team_2_id: str
    home_team_id: str | None = None
    is_neutral_venue: bool = False
    day_night: Literal["day", "day_night", "night", "UNK"] = "day"
    balls_per_over_default: int = 6
    overs_limit: int | None = None
    toss_winner_id: str | None = None
    toss_decision: Literal["bat", "field"] | None = None
    winner_id: str | None = None
    result_type: Literal["win", "draw", "tie", "no_result", "abandoned", "awarded"] = "win"
    win_by_runs: int | None = None
    win_by_wickets: int | None = None
    win_by_innings: bool = False
    is_dls: bool = False
    is_super_over: bool = False
    player_of_match_id: str | None = None
    data_granularity: Literal["ball_by_ball", "scorecard_only"]
    primary_source: str
    source_priority: int
    source_match_id: str
    source_checksum: str | None = None

    def resolved_fingerprint(self) -> str:
        return self.match_fingerprint or compute_match_fingerprint(
            fmt=self.format,
            gender=self.gender,
            start_date=self.start_date,
            team_1_id=self.team_1_id,
            team_2_id=self.team_2_id,
            venue_id=self.venue_id,
        )

    def resolved_year(self) -> int:
        return self.calendar_year if self.calendar_year is not None else self.start_date.year


class SquadRecord(BaseModel):
    match_id: str
    team_id: str
    opposition_id: str
    player_id: str
    batting_order_xi: int | None = None
    is_captain: bool = False
    is_wicketkeeper: bool = False
    is_debut_in_format: bool = False
    is_final_in_format: bool = False
    player_format_match_seq: int | None = None
    home_away_neutral: Literal["home", "away", "neutral"] = "neutral"
    team_result: Literal["won", "lost", "drawn", "tied", "no_result"] = "no_result"


class InningsRecord(BaseModel):
    match_id: str
    innings_number: int
    is_super_over: bool = False
    team_innings_index: int = 1
    batting_team_id: str
    bowling_team_id: str
    total_runs: int
    total_wickets: int
    legal_balls: int | None = None
    overs_bowled_text: str | None = None
    declared: bool = False
    forfeited: bool = False
    all_out: bool = False
    follow_on: bool = False
    target_runs: int | None = None
    target_overs: float | None = None
    data_granularity: Literal["ball_by_ball", "scorecard_only"]


class InningsBattingRecord(BaseModel):
    match_id: str
    innings_number: int
    team_id: str
    opposition_id: str
    player_id: str
    batting_position: int | None = None
    did_not_bat: bool = False
    runs: int = 0
    balls_faced: int | None = None
    minutes_batted: int | None = None
    fours: int | None = None
    sixes: int | None = None
    dots: int | None = None
    is_dismissed: bool = False
    dismissal_kind: str | None = None
    bowler_id: str | None = None
    fielder_id: str | None = None
    team_score_at_entry: int | None = None
    team_wickets_at_entry: int | None = None
    data_granularity: Literal["ball_by_ball", "scorecard_only"]
    source_tag: str


class InningsBowlingRecord(BaseModel):
    match_id: str
    innings_number: int
    team_id: str
    opposition_id: str
    player_id: str
    bowling_position: int | None = None
    did_not_bowl: bool = False
    overs_text: str | None = None
    balls_bowled: int | None = None
    maidens: int | None = None
    runs_conceded: int = 0
    wickets: int = 0
    wides: int | None = None
    noballs: int | None = None
    dots: int | None = None
    fours_conceded: int | None = None
    sixes_conceded: int | None = None
    data_granularity: Literal["ball_by_ball", "scorecard_only"]
    source_tag: str


class InningsFieldingRecord(BaseModel):
    match_id: str
    innings_number: int
    team_id: str
    opposition_id: str
    player_id: str
    catches: int = 0
    catches_wk: int = 0
    stumpings: int = 0
    run_outs_direct: int = 0
    run_outs_assist: int = 0
    data_granularity: Literal["ball_by_ball", "scorecard_only"]


class DeliveryRecord(BaseModel):
    delivery_id: int | None = None
    match_id: str
    innings_number: int
    is_super_over: bool = False
    over_number: int
    ball_in_over: int
    legal_ball_in_innings: int | None = None
    balls_per_over: int = 6
    batting_team_id: str
    bowling_team_id: str
    batter_id: str
    non_striker_id: str | None = None
    bowler_id: str
    runs_batter: int = 0
    runs_extras: int = 0
    runs_total: int = 0
    extra_type: Literal["none", "wide", "noball", "bye", "legbye", "penalty", "multi"] = "none"
    wides: int = 0
    noballs: int = 0
    byes: int = 0
    legbyes: int = 0
    penalty: int = 0
    is_legal_ball: bool = True
    is_batter_ball_faced: bool = True
    is_boundary_four: bool = False
    is_boundary_six: bool = False
    is_dot_ball_batter: bool = False
    is_dot_ball_bowler: bool = False
    is_wicket: bool = False
    is_bowler_wicket: bool = False
    wicket_kind: str | None = None
    player_out_id: str | None = None
    fielder_1_id: str | None = None
    fielder_2_id: str | None = None
    team_score_before: int | None = None
    team_wickets_before: int | None = None
    phase: str | None = None
    source_tag: str
    source_confidence: float = 1.0
    # Phase 7 Hawk-Eye & Simulation optional extension columns
    pitch_x: float | None = None
    pitch_y: float | None = None
    release_speed: float | None = None
    deviation: float | None = None
    swing: float | None = None
    impact_x: float | None = None
    impact_y: float | None = None
    wagon_x: float | None = None
    wagon_y: float | None = None
    line_bucket: str | None = None
    length_bucket: str | None = None
    control_flag: bool | None = None
    win_prob: float | None = None
    expected_runs: float | None = None

    def resolved_delivery_id(self) -> int:
        return (
            self.delivery_id
            if self.delivery_id is not None
            else compute_delivery_id(
                self.match_id, self.innings_number, self.over_number, self.ball_in_over
            )
        )


class MatchBundle(BaseModel):
    """Self-contained canonical payload emitted by any source ingestor."""

    match: MatchRecord
    series: SeriesRecord | None = None
    squads: list[SquadRecord] = Field(default_factory=list)
    innings: list[InningsRecord] = Field(default_factory=list)
    deliveries: list[DeliveryRecord] = Field(default_factory=list)
    batting: list[InningsBattingRecord] = Field(default_factory=list)
    bowling: list[InningsBowlingRecord] = Field(default_factory=list)
    fielding: list[InningsFieldingRecord] = Field(default_factory=list)


@dataclass(slots=True)
class IngestReport:
    """Execution summary returned by BaseIngestor.run()."""

    source: str
    matches_added: int = 0
    matches_updated: int = 0
    matches_upgraded: int = 0
    matches_skipped: int = 0
    queued_reviews: int = 0
    errors: list[str] = field(default_factory=list)


class BaseIngestor(ABC):
    """Abstract base class for all CricWAR multi-source data ingestors."""

    source_name: str
    source_priority: SourcePriority

    @abstractmethod
    def iter_bundles(
        self,
        *,
        resolver: EntityResolver,
        limit: int | None = None,
    ) -> Iterator[MatchBundle]:
        """Yield canonical MatchBundle objects parsed from the underlying source."""

    def run(
        self,
        conn: duckdb.DuckDBPyConnection,
        metadata_session: Session | None = None,
        *,
        limit: int | None = None,
        strict: bool = False,
    ) -> IngestReport:
        """Execute end-to-end ingestion: parse -> rollup -> reconcile -> upsert -> audit."""
        from etl.validation.reconciler import MatchReconciler
        from etl.validation.scorecard_rollup import rollup_scorecards_from_deliveries
        from etl.writer.duckdb_writer import DuckDBWriter

        report = IngestReport(source=self.source_name)
        etl_run: ETLRun | None = None
        if metadata_session is not None:
            etl_run = ETLRun(source=self.source_name, status="running")
            metadata_session.add(etl_run)
            metadata_session.flush()

        resolver = EntityResolver(conn, metadata_session)
        writer = DuckDBWriter(conn)
        reconciler = MatchReconciler()

        try:
            for bundle in self.iter_bundles(resolver=resolver, limit=limit):
                # Auto-derive universal scorecard layer when ball-by-ball deliveries are present
                if (
                    bundle.match.data_granularity == "ball_by_ball"
                    and bundle.deliveries
                    and not (bundle.batting or bundle.bowling)
                ):
                    bat, bowl, fld = rollup_scorecards_from_deliveries(bundle)
                    bundle.batting = bat
                    bundle.bowling = bowl
                    bundle.fielding = fld

                check = reconciler.validate(bundle)
                if not check.is_valid:
                    msg = f"{bundle.match.source_match_id}: {'; '.join(check.errors)}"
                    report.errors.append(msg)
                    report.queued_reviews += 1
                    if metadata_session is not None:
                        enqueue_review_item(
                            metadata_session,
                            source=self.source_name,
                            issue_type="reconciliation_failure",
                            reference_key=f"{self.source_name}:{bundle.match.source_match_id}",
                            payload={
                                "match_id": bundle.match.match_id,
                                "source_match_id": bundle.match.source_match_id,
                                "errors": check.errors,
                                "warnings": check.warnings,
                            },
                            severity="blocking",
                        )
                    if strict:
                        raise ValueError(f"Reconciliation failed for {msg}")
                    continue

                outcome, _ = writer.upsert_bundle(bundle)
                if outcome == "added":
                    report.matches_added += 1
                elif outcome == "updated":
                    report.matches_updated += 1
                elif outcome == "upgraded":
                    report.matches_upgraded += 1
                else:
                    report.matches_skipped += 1

            if etl_run is not None and metadata_session is not None:
                etl_run.status = "partial" if report.errors else "succeeded"
                etl_run.matches_added = report.matches_added
                etl_run.matches_updated = report.matches_updated + report.matches_upgraded
                etl_run.matches_skipped = report.matches_skipped
                etl_run.queued_reviews = report.queued_reviews
                etl_run.error_log = "\n".join(report.errors) if report.errors else None
                etl_run.finished_at = datetime.now(UTC)
                metadata_session.commit()
        except Exception as exc:
            if etl_run is not None and metadata_session is not None:
                etl_run.status = "failed"
                etl_run.error_log = str(exc)
                etl_run.finished_at = datetime.now(UTC)
                metadata_session.commit()
            raise

        return report
