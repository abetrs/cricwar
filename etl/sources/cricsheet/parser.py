"""Source A: Cricsheet JSON v1.1 parser and BaseIngestor implementation."""

from __future__ import annotations

import hashlib
import json
import zipfile
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any

from etl.base import (
    BOWLER_WICKET_KINDS,
    NON_DISMISSAL_WICKET_KINDS,
    BaseIngestor,
    DeliveryRecord,
    InningsRecord,
    MatchBundle,
    MatchRecord,
    SeriesRecord,
    SourcePriority,
    SquadRecord,
)
from etl.entity_resolution.resolver import EntityResolver
from etl.entity_resolution.taxonomy import (
    country_to_continent,
    deterministic_id,
    normalize_format,
    normalize_name,
)
from etl.sources.phase_classifier import classify_phase
from etl.validation.scorecard_rollup import format_overs_text

FRANCHISE_KEYWORDS: tuple[str, ...] = (
    "indian premier league",
    "big bash",
    "pakistan super league",
    "caribbean premier league",
    "sa20",
    "major league cricket",
    "international league t20",
    "the hundred",
    "lanka premier league",
    "bangladesh premier league",
    "vitality blast",
    "women's premier league",
    "super smash",
)


def _infer_format(info: dict[str, Any]) -> str:
    raw_type = str(info.get("match_type") or "").strip()
    team_type = str(info.get("team_type") or "").strip().lower()
    event_name = normalize_name(str((info.get("event") or {}).get("name") or ""))

    if raw_type.upper() == "T20":
        if team_type == "international":
            return "T20I"
        if any(kw in event_name for kw in FRANCHISE_KEYWORDS) or team_type == "club":
            return "FRANCHISE_T20"
        return "OTHER_T20"
    if raw_type.upper() == "IT20":
        return "T20I"
    return normalize_format(raw_type)


def _resolve_extra_type(
    wides: int, noballs: int, byes: int, legbyes: int, penalty: int
) -> str:
    active = [
        name
        for name, val in (
            ("wide", wides),
            ("noball", noballs),
            ("bye", byes),
            ("legbye", legbyes),
            ("penalty", penalty),
        )
        if val > 0
    ]
    if not active:
        return "none"
    if len(active) == 1:
        return active[0]
    return "multi"


def _parse_outcome(
    outcome: dict[str, Any],
    team_name_to_id: dict[str, str],
) -> tuple[str | None, str, int | None, int | None, bool, bool, bool]:
    """Return (winner_id, result_type, by_runs, by_wickets, by_innings, is_dls, is_super_over)."""
    winner_name = outcome.get("winner")
    eliminator = outcome.get("eliminator")
    result_raw = str(outcome.get("result") or "").strip().lower()
    method = str(outcome.get("method") or "").strip().upper()
    is_dls = method in {"D/L", "DLS", "VJD"}
    is_super_over = bool(eliminator)

    by = outcome.get("by") or {}
    win_by_runs = int(by["runs"]) if "runs" in by else None
    win_by_wickets = int(by["wickets"]) if "wickets" in by else None
    win_by_innings = bool(by.get("innings"))

    if winner_name and winner_name in team_name_to_id:
        return (
            team_name_to_id[winner_name],
            "win",
            win_by_runs,
            win_by_wickets,
            win_by_innings,
            is_dls,
            is_super_over,
        )
    if result_raw == "tie":
        winner_id = team_name_to_id.get(eliminator) if eliminator else None
        return (winner_id, "tie", None, None, False, is_dls, is_super_over)
    if result_raw == "draw":
        return (None, "draw", None, None, False, is_dls, False)
    if result_raw in {"no result", "no_result"}:
        return (None, "no_result", None, None, False, is_dls, False)
    if result_raw == "abandoned":
        return (None, "abandoned", None, None, False, is_dls, False)
    return (None, "no_result", None, None, False, is_dls, is_super_over)


def parse_cricsheet_json(
    data: dict[str, Any],
    *,
    source_match_id: str,
    resolver: EntityResolver,
    source_name: str = "cricsheet",
    source_priority: SourcePriority = SourcePriority.CRICSHEET,
    raw_bytes: bytes | None = None,
) -> MatchBundle:
    """Parse a Cricsheet JSON v1.1 match dictionary into a canonical MatchBundle."""
    info = data.get("info") or {}
    dates_raw = info.get("dates") or []
    if not dates_raw:
        raise ValueError(f"Cricsheet match {source_match_id} missing info.dates")

    start_dt = date.fromisoformat(str(dates_raw[0])[:10])
    end_dt = date.fromisoformat(str(dates_raw[-1])[:10])
    fmt = _infer_format(info)
    gender = "female" if str(info.get("gender") or "male").lower() == "female" else "male"
    season = str(info.get("season") or start_dt.year)
    balls_per_over = int(info.get("balls_per_over") or 6)
    overs_limit = int(info["overs"]) if info.get("overs") is not None else None

    teams_raw = info.get("teams") or []
    if len(teams_raw) != 2:
        raise ValueError(f"Cricsheet match {source_match_id} must have 2 teams, got {teams_raw}")

    team_type = (
        "international"
        if str(info.get("team_type") or "").lower() == "international"
        else ("franchise" if fmt == "FRANCHISE_T20" else "domestic")
    )
    t1_res = resolver.resolve_team(teams_raw[0], team_type=team_type, auto_create=True)
    t2_res = resolver.resolve_team(teams_raw[1], team_type=team_type, auto_create=True)
    team_1_id = t1_res.entity_id or deterministic_id("tm", team_type, teams_raw[0])
    team_2_id = t2_res.entity_id or deterministic_id("tm", team_type, teams_raw[1])
    team_name_to_id = {teams_raw[0]: team_1_id, teams_raw[1]: team_2_id}

    # Venue & geography
    venue_raw = info.get("venue")
    city_raw = info.get("city")
    venue_id: str | None = None
    host_country: str | None = None
    host_continent: str | None = None
    if venue_raw:
        v_res = resolver.resolve_venue(
            str(venue_raw), source=source_name, city=city_raw, auto_create=True
        )
        venue_id = v_res.entity_id
        if venue_id:
            v_row = resolver.conn.execute(
                "SELECT country, continent FROM venues WHERE venue_id = ?", [venue_id]
            ).fetchone()
            if v_row:
                host_country = None if v_row[0] == "Unknown" else str(v_row[0])
                host_continent = None if v_row[1] == "Unknown" else str(v_row[1])

    # Home / Away / Neutral inference for international matches
    home_team_id: str | None = None
    is_neutral = False
    if host_country:
        hc_norm = normalize_name(host_country)
        team_countries: dict[str, str | None] = {}
        for tid in (team_1_id, team_2_id):
            t_row = resolver.conn.execute(
                "SELECT country FROM teams WHERE team_id = ?", [tid]
            ).fetchone()
            team_countries[tid] = str(t_row[0]) if t_row and t_row[0] else None
        matching_home = [
            tid for tid, c in team_countries.items() if c and normalize_name(c) == hc_norm
        ]
        if len(matching_home) == 1:
            home_team_id = matching_home[0]
        elif len(matching_home) == 0:
            is_neutral = True

    # Registry people mapping: raw name -> cricsheet_id
    registry_people: dict[str, str] = (info.get("registry") or {}).get("people") or {}
    player_id_cache: dict[str, str] = {}

    def _resolve_player_name(raw_player: str) -> str:
        if raw_player in player_id_cache:
            return player_id_cache[raw_player]
        cs_id = registry_people.get(raw_player)
        res = resolver.resolve_player(
            raw_player,
            source=source_name,
            cricsheet_id=cs_id,
            auto_create=True,
        )
        pid = res.entity_id or cs_id or deterministic_id("cw", raw_player)
        player_id_cache[raw_player] = pid
        return pid

    # Series / Event metadata
    event = info.get("event") or {}
    event_name = event.get("name")
    series_record: SeriesRecord | None = None
    series_id: str | None = None
    match_num: int | None = None
    if event_name:
        series_id = deterministic_id("ser", str(event_name), season, fmt, gender)
        series_record = SeriesRecord(
            series_id=series_id,
            name=str(event_name),
            tournament_name=str(event_name),
            season=season,
            format=fmt,
            gender=gender,
            start_date=start_dt,
            end_date=end_dt,
            host_country=host_country,
        )
        if event.get("match_number") is not None:
            try:
                match_num = int(event["match_number"])
            except (TypeError, ValueError):
                match_num = None

    # Toss & Outcome
    toss = info.get("toss") or {}
    toss_winner_id = team_name_to_id.get(toss.get("winner"))
    toss_dec_raw = str(toss.get("decision") or "").strip().lower()
    toss_decision = toss_dec_raw if toss_dec_raw in {"bat", "field"} else None

    (
        winner_id,
        result_type,
        win_by_runs,
        win_by_wickets,
        win_by_innings,
        is_dls,
        is_super_over,
    ) = _parse_outcome(info.get("outcome") or {}, team_name_to_id)

    pom_list = info.get("player_of_match") or []
    pom_id = _resolve_player_name(pom_list[0]) if pom_list else None

    checksum = hashlib.sha256(
        raw_bytes if raw_bytes is not None else json.dumps(data, sort_keys=True).encode("utf-8")
    ).hexdigest()
    canonical_match_id = f"cs_{source_match_id}"

    # Parse innings & deliveries
    innings_records: list[InningsRecord] = []
    delivery_records: list[DeliveryRecord] = []
    team_inn_counter: dict[str, int] = {team_1_id: 0, team_2_id: 0}
    raw_innings = data.get("innings") or []
    super_over_idx = 5

    for idx, inn_raw in enumerate(raw_innings, start=1):
        inn_is_so = bool(inn_raw.get("super_over", False))
        if inn_is_so:
            is_super_over = True
            inn_num = super_over_idx
            super_over_idx += 1
        else:
            inn_num = idx

        bat_team_name = str(inn_raw.get("team") or "")
        bat_team_id = team_name_to_id.get(bat_team_name)
        if bat_team_id is None:
            bat_team_id = resolver.resolve_team(
                bat_team_name, team_type=team_type, auto_create=True
            ).entity_id or team_1_id
        bowl_team_id = team_2_id if bat_team_id == team_1_id else team_1_id

        team_inn_counter[bat_team_id] = team_inn_counter.get(bat_team_id, 0) + 1
        team_inn_idx = 1 if inn_is_so else team_inn_counter[bat_team_id]

        running_score = 0
        running_wickets = 0
        legal_ball_count = 0

        for over_obj in inn_raw.get("overs") or []:
            over_num = int(over_obj["over"])
            for ball_seq, dlv in enumerate(over_obj.get("deliveries") or [], start=1):
                batter_id = _resolve_player_name(str(dlv["batter"]))
                bowler_id = _resolve_player_name(str(dlv["bowler"]))
                ns_raw = dlv.get("non_striker")
                non_striker_id = _resolve_player_name(str(ns_raw)) if ns_raw else None

                runs_obj = dlv.get("runs") or {}
                runs_batter = int(runs_obj.get("batter", 0))
                runs_extras = int(runs_obj.get("extras", 0))
                runs_total = int(runs_obj.get("total", runs_batter + runs_extras))
                non_boundary = bool(runs_obj.get("non_boundary", False))

                extras_obj = dlv.get("extras") or {}
                wides = int(extras_obj.get("wides", 0))
                noballs = int(extras_obj.get("noballs", 0))
                byes = int(extras_obj.get("byes", 0))
                legbyes = int(extras_obj.get("legbyes", 0))
                penalty = int(extras_obj.get("penalty", 0))

                # Reconcile edge-case Cricsheet extras where penalty isn't itemized
                comp_sum = wides + noballs + byes + legbyes + penalty
                if runs_extras > comp_sum:
                    penalty += runs_extras - comp_sum

                is_legal = wides == 0 and noballs == 0
                is_faced = wides == 0
                if is_legal:
                    legal_ball_count += 1

                bowler_runs = runs_batter + wides + noballs
                wickets_list = dlv.get("wickets") or []
                is_wicket = len(wickets_list) > 0
                wicket_kind: str | None = None
                player_out_id: str | None = None
                fielder_1_id: str | None = None
                fielder_2_id: str | None = None
                is_bowler_wicket = False

                if is_wicket:
                    w0 = wickets_list[0]
                    wicket_kind = str(w0.get("kind") or "").strip().lower() or None
                    if w0.get("player_out"):
                        player_out_id = _resolve_player_name(str(w0["player_out"]))
                    is_bowler_wicket = (wicket_kind or "") in BOWLER_WICKET_KINDS
                    fielders = w0.get("fielders") or []
                    resolved_fielders: list[str] = []
                    for f_obj in fielders[:2]:
                        f_name = f_obj.get("name") if isinstance(f_obj, dict) else str(f_obj)
                        if f_name:
                            resolved_fielders.append(_resolve_player_name(str(f_name)))
                    if len(resolved_fielders) >= 1:
                        fielder_1_id = resolved_fielders[0]
                    if len(resolved_fielders) >= 2:
                        fielder_2_id = resolved_fielders[1]

                delivery_records.append(
                    DeliveryRecord(
                        match_id=canonical_match_id,
                        innings_number=inn_num,
                        is_super_over=inn_is_so,
                        over_number=over_num,
                        ball_in_over=ball_seq,
                        legal_ball_in_innings=legal_ball_count if is_legal else None,
                        balls_per_over=balls_per_over,
                        batting_team_id=bat_team_id,
                        bowling_team_id=bowl_team_id,
                        batter_id=batter_id,
                        non_striker_id=non_striker_id,
                        bowler_id=bowler_id,
                        runs_batter=runs_batter,
                        runs_extras=runs_extras,
                        runs_total=runs_total,
                        extra_type=_resolve_extra_type(wides, noballs, byes, legbyes, penalty),
                        wides=wides,
                        noballs=noballs,
                        byes=byes,
                        legbyes=legbyes,
                        penalty=penalty,
                        is_legal_ball=is_legal,
                        is_batter_ball_faced=is_faced,
                        is_boundary_four=(runs_batter == 4 and not non_boundary),
                        is_boundary_six=(runs_batter == 6 and not non_boundary),
                        is_dot_ball_batter=(is_faced and runs_batter == 0),
                        is_dot_ball_bowler=(is_legal and bowler_runs == 0),
                        is_wicket=is_wicket,
                        is_bowler_wicket=is_bowler_wicket,
                        wicket_kind=wicket_kind,
                        player_out_id=player_out_id,
                        fielder_1_id=fielder_1_id,
                        fielder_2_id=fielder_2_id,
                        team_score_before=running_score,
                        team_wickets_before=running_wickets,
                        phase=classify_phase(fmt, over_num, is_super_over=inn_is_so),
                        source_tag=source_name,
                    )
                )

                running_score += runs_total
                if is_wicket and (wicket_kind or "") not in NON_DISMISSAL_WICKET_KINDS:
                    running_wickets += 1

        # Penalty runs recorded at innings level (rare Cricsheet extension)
        target_obj = inn_raw.get("target") or {}
        innings_records.append(
            InningsRecord(
                match_id=canonical_match_id,
                innings_number=inn_num,
                is_super_over=inn_is_so,
                team_innings_index=team_inn_idx,
                batting_team_id=bat_team_id,
                bowling_team_id=bowl_team_id,
                total_runs=running_score,
                total_wickets=running_wickets,
                legal_balls=legal_ball_count,
                overs_bowled_text=format_overs_text(legal_ball_count, balls_per_over),
                declared=bool(inn_raw.get("declared", False)),
                forfeited=bool(inn_raw.get("forfeited", False)),
                all_out=(running_wickets >= 10),
                target_runs=int(target_obj["runs"]) if target_obj.get("runs") is not None else None,
                target_overs=(
                    float(target_obj["overs"]) if target_obj.get("overs") is not None else None
                ),
                data_granularity="ball_by_ball",
            )
        )

    # Squad records (with team_result and home_away_neutral per team)
    squad_records: list[SquadRecord] = []
    players_by_team = info.get("players") or {}
    for team_name, player_names in players_by_team.items():
        tid = team_name_to_id.get(team_name)
        if not tid:
            continue
        opp_id = team_2_id if tid == team_1_id else team_1_id
        if is_neutral or home_team_id is None:
            han = "neutral"
        elif home_team_id == tid:
            han = "home"
        else:
            han = "away"

        if result_type == "win":
            t_res = "won" if winner_id == tid else "lost"
        elif result_type == "draw":
            t_res = "drawn"
        elif result_type == "tie":
            t_res = "tied"
        else:
            t_res = "no_result"

        for xi_pos, pname in enumerate(player_names, start=1):
            pid = _resolve_player_name(str(pname))
            squad_records.append(
                SquadRecord(
                    match_id=canonical_match_id,
                    team_id=tid,
                    opposition_id=opp_id,
                    player_id=pid,
                    batting_order_xi=xi_pos,
                    home_away_neutral=han,
                    team_result=t_res,
                )
            )

    match_record = MatchRecord(
        match_id=canonical_match_id,
        series_id=series_id,
        match_number_in_series=match_num,
        format=fmt,
        gender=gender,
        competition_name=str(event_name) if event_name else None,
        start_date=start_dt,
        end_date=end_dt,
        season=season,
        calendar_year=start_dt.year,
        venue_id=venue_id,
        host_country=host_country,
        host_continent=(
            host_continent or (country_to_continent(host_country) if host_country else None)
        ),
        team_1_id=team_1_id,
        team_2_id=team_2_id,
        home_team_id=home_team_id,
        is_neutral_venue=is_neutral,
        balls_per_over_default=balls_per_over,
        overs_limit=overs_limit,
        toss_winner_id=toss_winner_id,
        toss_decision=toss_decision,
        winner_id=winner_id,
        result_type=result_type,
        win_by_runs=win_by_runs,
        win_by_wickets=win_by_wickets,
        win_by_innings=win_by_innings,
        is_dls=is_dls,
        is_super_over=is_super_over,
        player_of_match_id=pom_id,
        data_granularity="ball_by_ball",
        primary_source=source_name,
        source_priority=int(source_priority),
        source_match_id=source_match_id,
        source_checksum=checksum,
    )

    return MatchBundle(
        match=match_record,
        series=series_record,
        squads=squad_records,
        innings=innings_records,
        deliveries=delivery_records,
    )


class CricsheetIngestor(BaseIngestor):
    """Ingests Cricsheet JSON v1.1 matches from a local directory or zip archive."""

    source_name = "cricsheet"
    source_priority = SourcePriority.CRICSHEET

    def __init__(self, source_path: str | Path) -> None:
        self.source_path = Path(source_path)

    def iter_bundles(
        self,
        *,
        resolver: EntityResolver,
        limit: int | None = None,
    ) -> Iterator[MatchBundle]:
        yielded = 0
        if self.source_path.is_file() and self.source_path.suffix.lower() == ".zip":
            with zipfile.ZipFile(self.source_path, "r") as zf:
                json_names = sorted(
                    n
                    for n in zf.namelist()
                    if n.lower().endswith(".json") and not n.startswith("__")
                )
                for member in json_names:
                    if limit is not None and yielded >= limit:
                        break
                    raw_bytes = zf.read(member)
                    data = json.loads(raw_bytes.decode("utf-8"))
                    yield parse_cricsheet_json(
                        data,
                        source_match_id=Path(member).stem,
                        resolver=resolver,
                        source_name=self.source_name,
                        source_priority=self.source_priority,
                        raw_bytes=raw_bytes,
                    )
                    yielded += 1
        elif self.source_path.is_dir():
            for json_file in sorted(self.source_path.rglob("*.json")):
                if limit is not None and yielded >= limit:
                    break
                raw_bytes = json_file.read_bytes()
                data = json.loads(raw_bytes.decode("utf-8"))
                yield parse_cricsheet_json(
                    data,
                    source_match_id=json_file.stem,
                    resolver=resolver,
                    source_name=self.source_name,
                    source_priority=self.source_priority,
                    raw_bytes=raw_bytes,
                )
                yielded += 1
        elif self.source_path.is_file() and self.source_path.suffix.lower() == ".json":
            raw_bytes = self.source_path.read_bytes()
            data = json.loads(raw_bytes.decode("utf-8"))
            yield parse_cricsheet_json(
                data,
                source_match_id=self.source_path.stem,
                resolver=resolver,
                source_name=self.source_name,
                source_priority=self.source_priority,
                raw_bytes=raw_bytes,
            )
        else:
            raise FileNotFoundError(f"Cricsheet path not found or unsupported: {self.source_path}")
