"""4-tier canonical EntityResolver for players, venues, and teams."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import duckdb
from rapidfuzz import fuzz, process
from sqlalchemy.orm import Session

from backend.app.db.metadata_db import enqueue_review_item
from etl.entity_resolution.taxonomy import (
    country_to_continent,
    deterministic_id,
    normalize_name,
)


@dataclass(slots=True)
class ResolutionResult:
    """Outcome of resolving a raw entity string/ID to a canonical entity."""

    entity_id: str | None
    confidence: float
    match_tier: str  # external_key | alias | normalized | fuzzy | created | ambiguous | unresolved
    created_alias: bool = False
    queued_for_review: bool = False
    candidates: list[dict[str, Any]] = field(default_factory=list)


class EntityResolver:
    """Resolves players, venues, and teams against DuckDB canonical tables.

    Cascade order:
      1. Exact external key (cricsheet_id / cricinfo_id / cricketarchive_id / charles_davis_id)
      2. Exact (source, raw_name) alias match
      3. Context-scoped exact normalized name match
      4. Fuzzy token-sort match via rapidfuzz (>= auto_threshold & unambiguous margin)
      5. Queue to SQLite etl_review_queue (or auto-create when explicitly allowed)
    """

    def __init__(
        self,
        conn: duckdb.DuckDBPyConnection,
        metadata_session: Session | None = None,
        *,
        fuzzy_auto_threshold: float = 92.0,
        fuzzy_review_threshold: float = 80.0,
        fuzzy_min_margin: float = 8.0,
    ) -> None:
        self.conn = conn
        self.metadata_session = metadata_session
        self.fuzzy_auto_threshold = fuzzy_auto_threshold
        self.fuzzy_review_threshold = fuzzy_review_threshold
        self.fuzzy_min_margin = fuzzy_min_margin
        self._player_cache: list[tuple[str, str, str | None]] | None = None
        self._venue_cache: list[tuple[str, str, str]] | None = None

    def invalidate_caches(self) -> None:
        """Clear in-memory fuzzy search caches after bulk inserts."""
        self._player_cache = None
        self._venue_cache = None

    def _get_player_candidates(self) -> list[tuple[str, str, str | None]]:
        if self._player_cache is None:
            rows = self.conn.execute(
                """
                SELECT player_id, name, unique_name, full_name, country_primary
                FROM players
                """
            ).fetchall()
            cache: list[tuple[str, str, str | None]] = []
            for player_id, name, unique_name, full_name, country in rows:
                seen_norms: set[str] = set()
                for candidate_name in (unique_name, name, full_name):
                    if not candidate_name:
                        continue
                    norm = normalize_name(candidate_name)
                    if norm and norm not in seen_norms:
                        seen_norms.add(norm)
                        cache.append((player_id, norm, country))
            self._player_cache = cache
        return self._player_cache

    def _get_venue_candidates(self) -> list[tuple[str, str, str]]:
        if self._venue_cache is None:
            rows = self.conn.execute(
                "SELECT venue_id, name, city, country FROM venues"
            ).fetchall()
            cache: list[tuple[str, str, str]] = []
            for venue_id, name, city, country in rows:
                cache.append((venue_id, normalize_name(name), country))
                if city:
                    cache.append((venue_id, normalize_name(f"{name} {city}"), country))
            self._venue_cache = cache
        return self._venue_cache

    def _record_player_alias(
        self,
        player_id: str,
        source: str,
        raw_name: str,
        *,
        confidence: float,
        verified: bool,
    ) -> bool:
        alias_id = deterministic_id("pa", source, raw_name)
        self.conn.execute(
            """
            INSERT INTO player_aliases (
                alias_id, player_id, source, raw_name, normalized_name, confidence, verified
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (source, raw_name) DO NOTHING
            """,
            [alias_id, player_id, source, raw_name, normalize_name(raw_name), confidence, verified],
        )
        return True

    def _record_venue_alias(self, venue_id: str, source: str, raw_name: str) -> bool:
        alias_id = deterministic_id("va", source, raw_name)
        self.conn.execute(
            """
            INSERT INTO venue_aliases (alias_id, venue_id, source, raw_name, normalized_name)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (source, raw_name) DO NOTHING
            """,
            [alias_id, venue_id, source, raw_name, normalize_name(raw_name)],
        )
        return True

    def _enqueue(
        self,
        *,
        source: str,
        issue_type: str,
        reference_key: str,
        payload: dict[str, Any],
        severity: str = "warning",
    ) -> bool:
        if self.metadata_session is None:
            return False
        enqueue_review_item(
            self.metadata_session,
            source=source,
            issue_type=issue_type,
            reference_key=reference_key,
            payload=payload,
            severity=severity,
        )
        return True

    def resolve_player(
        self,
        raw_name: str,
        source: str,
        *,
        cricsheet_id: str | None = None,
        cricinfo_id: int | None = None,
        cricketarchive_id: int | None = None,
        charles_davis_id: str | None = None,
        country_hint: str | None = None,
        auto_create: bool = False,
    ) -> ResolutionResult:
        """Resolve a player reference using the 4-tier entity resolution cascade."""
        # Tier 1: Exact external keys
        for col, val in (
            ("cricsheet_id", cricsheet_id),
            ("cricinfo_id", cricinfo_id),
            ("cricketarchive_id", cricketarchive_id),
            ("charles_davis_id", charles_davis_id),
        ):
            if val is None:
                continue
            row = self.conn.execute(
                f"SELECT player_id FROM players WHERE {col} = ?", [val]
            ).fetchone()
            if row:
                pid = str(row[0])
                created = False
                if raw_name:
                    created = self._record_player_alias(
                        pid, source, raw_name, confidence=1.0, verified=True
                    )
                return ResolutionResult(pid, 1.0, "external_key", created_alias=created)

        # Tier 2: Exact (source, raw_name) alias match
        if raw_name:
            row = self.conn.execute(
                """
                SELECT player_id, confidence FROM player_aliases
                WHERE source = ? AND raw_name = ?
                """,
                [source, raw_name],
            ).fetchone()
            if row:
                return ResolutionResult(str(row[0]), float(row[1]), "alias")

        norm = normalize_name(raw_name)
        if not norm:
            return ResolutionResult(None, 0.0, "unresolved")

        # Tier 3: Exact normalized match (optionally disambiguated by country_hint)
        candidates = self._get_player_candidates()
        exact_ids: dict[str, str | None] = {}
        for pid, cand_norm, country in candidates:
            if cand_norm == norm:
                exact_ids[pid] = country

        if len(exact_ids) > 1 and country_hint:
            hint_norm = normalize_name(country_hint)
            narrowed = {
                pid: c
                for pid, c in exact_ids.items()
                if c and normalize_name(c) == hint_norm
            }
            if len(narrowed) == 1:
                exact_ids = narrowed

        if len(exact_ids) == 1:
            pid = next(iter(exact_ids))
            created = self._record_player_alias(
                pid, source, raw_name, confidence=0.99, verified=True
            )
            return ResolutionResult(pid, 0.99, "normalized", created_alias=created)

        if len(exact_ids) > 1:
            cand_list = [{"player_id": pid, "country": c} for pid, c in exact_ids.items()]
            queued = self._enqueue(
                source=source,
                issue_type="player_ambiguous",
                reference_key=f"{source}:{raw_name}",
                payload={
                    "raw_name": raw_name,
                    "country_hint": country_hint,
                    "candidates": cand_list,
                },
                severity="blocking",
            )
            return ResolutionResult(
                None, 0.0, "ambiguous", queued_for_review=queued, candidates=cand_list
            )

        # Tier 4: Fuzzy match via rapidfuzz token_sort_ratio
        pool = candidates
        if country_hint:
            hint_norm = normalize_name(country_hint)
            scoped = [c for c in candidates if c[2] and normalize_name(c[2]) == hint_norm]
            if scoped:
                pool = scoped

        if pool:
            choices = [c[1] for c in pool]
            matches = process.extract(norm, choices, scorer=fuzz.token_sort_ratio, limit=5)
            # Collapse multiple name variants for the same player_id to their best score
            best_by_player: dict[str, tuple[float, str]] = {}
            for matched_norm, score, idx in matches:
                pid = pool[idx][0]
                if pid not in best_by_player or score > best_by_player[pid][0]:
                    best_by_player[pid] = (float(score), matched_norm)

            ranked = sorted(best_by_player.items(), key=lambda kv: kv[1][0], reverse=True)
            if ranked:
                top_pid, (top_score, _) = ranked[0]
                runner_up_score = ranked[1][1][0] if len(ranked) > 1 else 0.0
                margin = top_score - runner_up_score

                if top_score >= self.fuzzy_auto_threshold and margin >= self.fuzzy_min_margin:
                    conf = round(top_score / 100.0, 4)
                    created = self._record_player_alias(
                        top_pid, source, raw_name, confidence=conf, verified=False
                    )
                    return ResolutionResult(top_pid, conf, "fuzzy", created_alias=created)

                if top_score >= self.fuzzy_review_threshold:
                    cand_list = [
                        {"player_id": pid, "score": round(sc, 2), "matched_norm": m_norm}
                        for pid, (sc, m_norm) in ranked[:5]
                    ]
                    queued = self._enqueue(
                        source=source,
                        issue_type="player_ambiguous",
                        reference_key=f"{source}:{raw_name}",
                        payload={
                            "raw_name": raw_name,
                            "country_hint": country_hint,
                            "candidates": cand_list,
                        },
                        severity="warning",
                    )
                    if not auto_create:
                        return ResolutionResult(
                            None,
                            round(top_score / 100.0, 4),
                            "ambiguous",
                            queued_for_review=queued,
                            candidates=cand_list,
                        )
                    # When auto_create=True (e.g., distinct siblings like C Bannerman vs
                    # AC Bannerman), create a distinct provisional record while keeping the
                    # warning queued for optional human merge.

        # Tier 5: Auto-create or queue unresolved
        if auto_create:
            new_id = cricsheet_id or deterministic_id("cw", raw_name, country_hint or "")
            self.conn.execute(
                """
                INSERT INTO players (
                    player_id, name, unique_name, country_primary,
                    cricsheet_id, cricinfo_id, cricketarchive_id, charles_davis_id
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (player_id) DO NOTHING
                """,
                [
                    new_id,
                    raw_name,
                    raw_name,
                    country_hint,
                    cricsheet_id,
                    cricinfo_id,
                    cricketarchive_id,
                    charles_davis_id,
                ],
            )
            self._record_player_alias(new_id, source, raw_name, confidence=1.0, verified=False)
            self.invalidate_caches()
            return ResolutionResult(new_id, 1.0, "created", created_alias=True)

        queued = self._enqueue(
            source=source,
            issue_type="player_unresolved",
            reference_key=f"{source}:{raw_name}",
            payload={"raw_name": raw_name, "country_hint": country_hint},
            severity="blocking",
        )
        return ResolutionResult(None, 0.0, "unresolved", queued_for_review=queued)

    def resolve_venue(
        self,
        raw_name: str,
        source: str,
        *,
        city: str | None = None,
        country: str | None = None,
        cricinfo_id: int | None = None,
        cricketarchive_id: int | None = None,
        auto_create: bool = False,
    ) -> ResolutionResult:
        """Resolve a venue reference via external key -> alias -> normalized -> fuzzy."""
        for col, val in (("cricinfo_id", cricinfo_id), ("cricketarchive_id", cricketarchive_id)):
            if val is None:
                continue
            row = self.conn.execute(
                f"SELECT venue_id FROM venues WHERE {col} = ?", [val]
            ).fetchone()
            if row:
                vid = str(row[0])
                created = self._record_venue_alias(vid, source, raw_name) if raw_name else False
                return ResolutionResult(vid, 1.0, "external_key", created_alias=created)

        if raw_name:
            row = self.conn.execute(
                "SELECT venue_id FROM venue_aliases WHERE source = ? AND raw_name = ?",
                [source, raw_name],
            ).fetchone()
            if row:
                return ResolutionResult(str(row[0]), 1.0, "alias")

        norm = normalize_name(raw_name)
        if not norm:
            return ResolutionResult(None, 0.0, "unresolved")

        candidates = self._get_venue_candidates()
        exact = {vid for vid, cand_norm, _ in candidates if cand_norm == norm}
        if len(exact) == 1:
            vid = next(iter(exact))
            self._record_venue_alias(vid, source, raw_name)
            return ResolutionResult(vid, 0.99, "normalized", created_alias=True)

        if candidates:
            choices = [c[1] for c in candidates]
            matches = process.extract(norm, choices, scorer=fuzz.token_sort_ratio, limit=5)
            best_by_venue: dict[str, tuple[float, str]] = {}
            for matched_norm, score, idx in matches:
                vid = candidates[idx][0]
                if vid not in best_by_venue or score > best_by_venue[vid][0]:
                    best_by_venue[vid] = (float(score), matched_norm)

            ranked = sorted(best_by_venue.items(), key=lambda kv: kv[1][0], reverse=True)
            if ranked:
                top_vid, (top_score, _) = ranked[0]
                runner_up = ranked[1][1][0] if len(ranked) > 1 else 0.0
                if top_score >= self.fuzzy_auto_threshold and (
                    top_score - runner_up >= self.fuzzy_min_margin
                ):
                    self._record_venue_alias(top_vid, source, raw_name)
                    return ResolutionResult(
                        top_vid, round(top_score / 100.0, 4), "fuzzy", created_alias=True
                    )
                if top_score >= self.fuzzy_review_threshold:
                    cand_list = [
                        {"venue_id": vid, "score": round(sc, 2), "matched_norm": m_norm}
                        for vid, (sc, m_norm) in ranked[:5]
                    ]
                    queued = self._enqueue(
                        source=source,
                        issue_type="venue_ambiguous",
                        reference_key=f"{source}:{raw_name}",
                        payload={"raw_name": raw_name, "city": city, "candidates": cand_list},
                        severity="warning",
                    )
                    return ResolutionResult(
                        None,
                        round(top_score / 100.0, 4),
                        "ambiguous",
                        queued_for_review=queued,
                        candidates=cand_list,
                    )

        if auto_create:
            eff_country = country or "Unknown"
            new_vid = deterministic_id("vn", raw_name, city or "", eff_country)
            self.conn.execute(
                """
                INSERT INTO venues (
                    venue_id, name, city, country, continent,
                    cricsheet_name, cricinfo_id, cricketarchive_id
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (venue_id) DO NOTHING
                """,
                [
                    new_vid,
                    raw_name,
                    city,
                    eff_country,
                    country_to_continent(eff_country),
                    raw_name,
                    cricinfo_id,
                    cricketarchive_id,
                ],
            )
            self._record_venue_alias(new_vid, source, raw_name)
            self.invalidate_caches()
            return ResolutionResult(new_vid, 1.0, "created", created_alias=True)

        queued = self._enqueue(
            source=source,
            issue_type="venue_unresolved",
            reference_key=f"{source}:{raw_name}",
            payload={"raw_name": raw_name, "city": city, "country": country},
            severity="blocking",
        )
        return ResolutionResult(None, 0.0, "unresolved", queued_for_review=queued)

    def resolve_team(
        self,
        raw_name: str,
        *,
        team_type: str = "international",
        country: str | None = None,
        auto_create: bool = True,
    ) -> ResolutionResult:
        """Resolve a team name to canonical team_id, auto-creating franchise/domestic teams."""
        norm = normalize_name(raw_name)
        rows = self.conn.execute(
            "SELECT team_id, name, short_name, cricsheet_name FROM teams"
        ).fetchall()
        for team_id, name, short_name, cricsheet_name in rows:
            if norm in {
                normalize_name(team_id),
                normalize_name(name),
                normalize_name(short_name),
                normalize_name(cricsheet_name or ""),
            }:
                return ResolutionResult(str(team_id), 1.0, "normalized")

        if not auto_create:
            return ResolutionResult(None, 0.0, "unresolved")

        slug = deterministic_id("tm", team_type, raw_name)
        short = "".join(word[0] for word in norm.split()[:4]).upper() or norm[:3].upper()
        self.conn.execute(
            """
            INSERT INTO teams (
                team_id, name, short_name, team_type, country, continent, cricsheet_name
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (team_id) DO NOTHING
            """,
            [
                slug,
                raw_name.strip(),
                short,
                team_type,
                country,
                country_to_continent(country),
                raw_name.strip(),
            ],
        )
        return ResolutionResult(slug, 1.0, "created")
