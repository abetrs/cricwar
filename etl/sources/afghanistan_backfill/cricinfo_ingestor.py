"""Sub-adapter B2: Cached, rate-limited ESPNcricinfo ball-by-ball JSON backfill ingestor."""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Iterator, Sequence
from datetime import date
from pathlib import Path
from typing import Any

import httpx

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

CRICINFO_COMMENTARY_URL = (
    "https://hs-consumer-api.espncricinfo.com/v1/pages/match/comments"
    "?lang=en&seriesId={series_id}&matchId={match_id}&inningNumber={inning_number}"
    "&commentType=ALL&sortDirection=ASC"
)

_DISMISSAL_CODE_MAP: dict[str, str] = {
    "1": "caught",
    "2": "bowled",
    "3": "lbw",
    "4": "run out",
    "5": "stumped",
    "6": "hit wicket",
    "7": "handled the ball",
    "8": "hit the ball twice",
    "9": "obstructing the field",
    "10": "timed out",
    "11": "retired hurt",
    "12": "retired out",
}


def _resolve_extra_type(w: int, nb: int, b: int, lb: int, pen: int) -> str:
    active = [
        k
        for k, v in (("wide", w), ("noball", nb), ("bye", b), ("legbye", lb), ("penalty", pen))
        if v > 0
    ]
    if not active:
        return "none"
    return active[0] if len(active) == 1 else "multi"


def _normalize_dismissal(raw_kind: Any) -> str | None:
    if raw_kind is None:
        return None
    s = str(raw_kind).strip().lower()
    if not s:
        return None
    return _DISMISSAL_CODE_MAP.get(s, s)


def parse_cricinfo_commentary_json(
    payload: dict[str, Any],
    *,
    source_match_id: str,
    resolver: EntityResolver,
    raw_bytes: bytes | None = None,
) -> MatchBundle:
    """Normalize an ESPNcricinfo match + ball-by-ball commentary JSON payload into MatchBundle."""
    match_meta = payload.get("match") or {}
    fmt = normalize_format(str(match_meta.get("format") or "ODI"))
    gender = "female" if str(match_meta.get("gender") or "male").lower() == "female" else "male"
    start_dt = date.fromisoformat(str(match_meta["startDate"])[:10])
    end_dt = (
        date.fromisoformat(str(match_meta["endDate"])[:10])
        if match_meta.get("endDate")
        else start_dt
    )
    season = str(match_meta.get("season") or start_dt.year)
    balls_per_over = int(match_meta.get("ballsPerOver") or 6)
    overs_limit = (
        int(match_meta["oversLimit"]) if match_meta.get("oversLimit") is not None else None
    )

    teams_raw = match_meta.get("teams") or []
    if len(teams_raw) != 2:
        raise ValueError(f"Cricinfo payload {source_match_id} requires exactly 2 teams")

    cricinfo_team_map: dict[str, str] = {}
    team_ids: list[str] = []
    for t_obj in teams_raw:
        t_name = str(t_obj["name"])
        t_res = resolver.resolve_team(t_name, team_type="international", auto_create=True)
        tid = t_res.entity_id or deterministic_id("tm", "international", t_name)
        team_ids.append(tid)
        cricinfo_team_map[t_name] = tid
        if t_obj.get("objectId") is not None:
            cricinfo_team_map[str(t_obj["objectId"])] = tid
    team_1_id, team_2_id = team_ids[0], team_ids[1]

    # Ground / Venue
    ground = match_meta.get("ground") or {}
    venue_id: str | None = None
    host_country: str | None = ground.get("country")
    host_continent: str | None = country_to_continent(host_country) if host_country else None
    if ground.get("name"):
        v_res = resolver.resolve_venue(
            str(ground["name"]),
            source="afg_backfill_cricinfo",
            city=ground.get("city"),
            country=host_country,
            cricinfo_id=int(ground["objectId"]) if ground.get("objectId") else None,
            auto_create=True,
        )
        venue_id = v_res.entity_id

    # Home/away/neutral
    home_team_id: str | None = None
    is_neutral = False
    if host_country:
        hc_norm = normalize_name(host_country)
        matches_home = []
        for tid in (team_1_id, team_2_id):
            row = resolver.conn.execute(
                "SELECT country FROM teams WHERE team_id = ?", [tid]
            ).fetchone()
            if row and row[0] and normalize_name(str(row[0])) == hc_norm:
                matches_home.append(tid)
        if len(matches_home) == 1:
            home_team_id = matches_home[0]
        elif len(matches_home) == 0:
            is_neutral = True

    # Build player lookup from squad definitions (supports cricinfo objectId resolution!)
    player_id_by_key: dict[str, str] = {}
    squad_records: list[SquadRecord] = []
    canonical_match_id = f"afg_ci_{source_match_id}"

    # Outcome & Toss
    toss = match_meta.get("toss") or {}
    toss_winner_id = cricinfo_team_map.get(str(toss.get("winnerObjectId") or toss.get("winner")))
    toss_dec_raw = str(toss.get("decision") or "").strip().lower()
    toss_decision = toss_dec_raw if toss_dec_raw in {"bat", "field"} else None

    winner_key = match_meta.get("winnerTeamObjectId") or match_meta.get("winner")
    winner_id = cricinfo_team_map.get(str(winner_key)) if winner_key is not None else None
    result_type = str(match_meta.get("resultType") or ("win" if winner_id else "no_result")).lower()
    if result_type not in {"win", "draw", "tie", "no_result", "abandoned", "awarded"}:
        result_type = "win" if winner_id else "no_result"

    for p_obj in payload.get("players") or []:
        p_name = str(p_obj["name"])
        ci_id = int(p_obj["objectId"]) if p_obj.get("objectId") is not None else None
        p_res = resolver.resolve_player(
            p_name,
            source="afg_backfill_cricinfo",
            cricinfo_id=ci_id,
            country_hint=p_obj.get("country"),
            auto_create=True,
        )
        pid = p_res.entity_id or deterministic_id("cw", p_name)
        player_id_by_key[p_name] = pid
        if ci_id is not None:
            player_id_by_key[str(ci_id)] = pid

        tid = cricinfo_team_map.get(str(p_obj.get("teamObjectId") or p_obj.get("team")))
        if tid:
            opp_id = team_2_id if tid == team_1_id else team_1_id
            han = (
                "neutral"
                if (is_neutral or home_team_id is None)
                else ("home" if home_team_id == tid else "away")
            )
            t_res = (
                ("won" if winner_id == tid else "lost")
                if result_type == "win"
                else (
                    "drawn"
                    if result_type == "draw"
                    else ("tied" if result_type == "tie" else "no_result")
                )
            )
            squad_records.append(
                SquadRecord(
                    match_id=canonical_match_id,
                    team_id=tid,
                    opposition_id=opp_id,
                    player_id=pid,
                    batting_order_xi=p_obj.get("battingOrder"),
                    is_captain=bool(p_obj.get("isCaptain", False)),
                    is_wicketkeeper=bool(p_obj.get("isKeeper", False)),
                    home_away_neutral=han,
                    team_result=t_res,
                )
            )

    def _get_pid(key: Any, fallback_name: str | None = None) -> str:
        if key is not None and str(key) in player_id_by_key:
            return player_id_by_key[str(key)]
        if fallback_name and fallback_name in player_id_by_key:
            return player_id_by_key[fallback_name]
        name = fallback_name or str(key)
        ci_val = int(key) if isinstance(key, int) else None
        res = resolver.resolve_player(
            name, source="afg_backfill_cricinfo", cricinfo_id=ci_val, auto_create=True
        )
        pid = res.entity_id or deterministic_id("cw", name)
        if key is not None:
            player_id_by_key[str(key)] = pid
        return pid

    # Series
    series_obj = match_meta.get("series") or {}
    series_record: SeriesRecord | None = None
    series_id: str | None = None
    if series_obj.get("name"):
        series_id = deterministic_id("ser", str(series_obj["name"]), season, fmt, gender)
        series_record = SeriesRecord(
            series_id=series_id,
            name=str(series_obj["name"]),
            tournament_name=str(series_obj["name"]),
            season=season,
            format=fmt,
            gender=gender,
            start_date=start_dt,
            end_date=end_dt,
            host_country=host_country,
        )

    innings_records: list[InningsRecord] = []
    delivery_records: list[DeliveryRecord] = []
    team_inn_cnt: dict[str, int] = {team_1_id: 0, team_2_id: 0}

    for idx, inn_obj in enumerate(payload.get("innings") or [], start=1):
        inn_num = int(inn_obj.get("inningNumber") or idx)
        is_so = bool(inn_obj.get("isSuperOver", False))
        bat_tid = cricinfo_team_map.get(
            str(inn_obj.get("battingTeamObjectId") or inn_obj.get("battingTeam"))
        )
        if not bat_tid:
            bat_tid = team_1_id
        bowl_tid = team_2_id if bat_tid == team_1_id else team_1_id
        team_inn_cnt[bat_tid] = team_inn_cnt.get(bat_tid, 0) + 1

        comments = inn_obj.get("comments") or inn_obj.get("deliveries") or []
        running_score = 0
        running_wkts = 0
        legal_balls = 0
        seq_in_over: dict[int, int] = {}

        for c in comments:
            # Cricinfo overNumber is typically 1-indexed (over 1 -> over_number 0)
            raw_over = int(c.get("overNumber", 1))
            zero_based = bool(c.get("overZeroIndexed", False))
            over_num = raw_over if zero_based else max(0, raw_over - 1)
            seq_in_over[over_num] = seq_in_over.get(over_num, 0) + 1
            ball_seq = seq_in_over[over_num]

            batter_id = _get_pid(c.get("batsmanPlayerId"), c.get("batsmanName"))
            bowler_id = _get_pid(c.get("bowlerPlayerId"), c.get("bowlerName"))
            ns_id = (
                _get_pid(c.get("nonStrikerPlayerId"), c.get("nonStrikerName"))
                if (c.get("nonStrikerPlayerId") or c.get("nonStrikerName"))
                else None
            )

            runs_bat = int(c.get("batsmanRuns", 0))
            wides = int(c.get("wides", 0))
            noballs = int(c.get("noballs", 0))
            byes = int(c.get("byes", 0))
            legbyes = int(c.get("legbyes", 0))
            penalty = int(c.get("penalties", 0))
            runs_ext = wides + noballs + byes + legbyes + penalty
            runs_tot = int(c.get("totalRuns", runs_bat + runs_ext))
            if runs_tot > runs_bat + runs_ext:
                extra_diff = runs_tot - (runs_bat + runs_ext)
                penalty += extra_diff
                runs_ext += extra_diff

            is_legal = wides == 0 and noballs == 0
            is_faced = wides == 0
            if is_legal:
                legal_balls += 1

            is_wkt = bool(c.get("isWicket", False))
            wkt_kind = _normalize_dismissal(c.get("dismissalType")) if is_wkt else None
            out_pid = (
                _get_pid(c.get("outPlayerId"), c.get("outPlayerName"))
                if (is_wkt and (c.get("outPlayerId") or c.get("outPlayerName")))
                else (batter_id if is_wkt else None)
            )
            f_ids = [
                _get_pid(fid)
                for fid in (c.get("fielderPlayerIds") or [])[:2]
                if fid is not None
            ]
            bowler_runs = runs_bat + wides + noballs

            delivery_records.append(
                DeliveryRecord(
                    match_id=canonical_match_id,
                    innings_number=inn_num,
                    is_super_over=is_so,
                    over_number=over_num,
                    ball_in_over=ball_seq,
                    legal_ball_in_innings=legal_balls if is_legal else None,
                    balls_per_over=balls_per_over,
                    batting_team_id=bat_tid,
                    bowling_team_id=bowl_tid,
                    batter_id=batter_id,
                    non_striker_id=ns_id,
                    bowler_id=bowler_id,
                    runs_batter=runs_bat,
                    runs_extras=runs_ext,
                    runs_total=runs_tot,
                    extra_type=_resolve_extra_type(wides, noballs, byes, legbyes, penalty),
                    wides=wides,
                    noballs=noballs,
                    byes=byes,
                    legbyes=legbyes,
                    penalty=penalty,
                    is_legal_ball=is_legal,
                    is_batter_ball_faced=is_faced,
                    is_boundary_four=bool(c.get("isFour", runs_bat == 4)),
                    is_boundary_six=bool(c.get("isSix", runs_bat == 6)),
                    is_dot_ball_batter=(is_faced and runs_bat == 0),
                    is_dot_ball_bowler=(is_legal and bowler_runs == 0),
                    is_wicket=is_wkt,
                    is_bowler_wicket=(is_wkt and (wkt_kind or "") in BOWLER_WICKET_KINDS),
                    wicket_kind=wkt_kind,
                    player_out_id=out_pid,
                    fielder_1_id=f_ids[0] if len(f_ids) >= 1 else None,
                    fielder_2_id=f_ids[1] if len(f_ids) >= 2 else None,
                    team_score_before=running_score,
                    team_wickets_before=running_wkts,
                    phase=classify_phase(fmt, over_num, is_super_over=is_so),
                    source_tag="afg_backfill_cricinfo",
                    # Optional tracking metadata when present in commentary JSON
                    release_speed=c.get("speedKph"),
                    line_bucket=c.get("pitchLine"),
                    length_bucket=c.get("pitchLength"),
                    wagon_x=c.get("wagonX"),
                    wagon_y=c.get("wagonY"),
                    control_flag=c.get("controlFlag"),
                )
            )

            running_score += runs_tot
            if is_wkt and (wkt_kind or "") not in NON_DISMISSAL_WICKET_KINDS:
                running_wkts += 1

        innings_records.append(
            InningsRecord(
                match_id=canonical_match_id,
                innings_number=inn_num,
                is_super_over=is_so,
                team_innings_index=1 if is_so else team_inn_cnt[bat_tid],
                batting_team_id=bat_tid,
                bowling_team_id=bowl_tid,
                total_runs=int(inn_obj.get("totalRuns", running_score)),
                total_wickets=int(inn_obj.get("totalWickets", running_wkts)),
                legal_balls=legal_balls,
                overs_bowled_text=format_overs_text(legal_balls, balls_per_over),
                declared=bool(inn_obj.get("declared", False)),
                forfeited=bool(inn_obj.get("forfeited", False)),
                all_out=(running_wkts >= 10),
                target_runs=inn_obj.get("targetRuns"),
                target_overs=inn_obj.get("targetOvers"),
                data_granularity="ball_by_ball",
            )
        )

    checksum = hashlib.sha256(
        raw_bytes if raw_bytes is not None else json.dumps(payload, sort_keys=True).encode("utf-8")
    ).hexdigest()

    match_record = MatchRecord(
        match_id=canonical_match_id,
        series_id=series_id,
        match_number_in_series=match_meta.get("matchNumber"),
        format=fmt,
        gender=gender,
        competition_name=series_obj.get("name"),
        start_date=start_dt,
        end_date=end_dt,
        season=season,
        calendar_year=start_dt.year,
        venue_id=venue_id,
        host_country=host_country,
        host_continent=host_continent,
        team_1_id=team_1_id,
        team_2_id=team_2_id,
        home_team_id=home_team_id,
        is_neutral_venue=is_neutral,
        day_night=str(match_meta.get("dayNight") or "day"),
        balls_per_over_default=balls_per_over,
        overs_limit=overs_limit,
        toss_winner_id=toss_winner_id,
        toss_decision=toss_decision,
        winner_id=winner_id,
        result_type=result_type,
        win_by_runs=match_meta.get("winByRuns"),
        win_by_wickets=match_meta.get("winByWickets"),
        win_by_innings=bool(match_meta.get("winByInnings", False)),
        is_dls=bool(match_meta.get("isDls", False)),
        is_super_over=bool(match_meta.get("isSuperOver", False)),
        data_granularity="ball_by_ball",
        primary_source="afg_backfill_cricinfo",
        source_priority=int(SourcePriority.AFG_BACKFILL_CRICINFO),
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


class AfghanistanCricinfoIngestor(BaseIngestor):
    """Ingests Afghanistan Men's matches from cached local JSON files or Cricinfo endpoints."""

    source_name = "afg_backfill_cricinfo"
    source_priority = SourcePriority.AFG_BACKFILL_CRICINFO

    def __init__(
        self,
        cache_dir: str | Path,
        *,
        match_specs: Sequence[tuple[int, int, int]] | None = None,
        min_delay_seconds: float = 1.0,
        client: httpx.Client | None = None,
    ) -> None:
        """Initialize with cache_dir and optional (series_id, match_id, num_innings) specs."""
        self.cache_dir = Path(cache_dir)
        self.match_specs = list(match_specs or [])
        self.min_delay_seconds = min_delay_seconds
        self._client = client

    def fetch_and_cache_commentary(
        self, series_id: int, match_id: int, num_innings: int = 2
    ) -> Path:
        """Politely fetch innings commentary JSON from Cricinfo and cache locally."""
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        cache_file = self.cache_dir / f"cricinfo_{match_id}.json"
        if cache_file.exists():
            return cache_file

        owns_client = self._client is None
        http = self._client or httpx.Client(
            timeout=30.0,
            headers={"User-Agent": "CricWAR-Analytics/0.1 (research; polite rate-limited)"},
        )
        innings_payloads: list[dict[str, Any]] = []
        try:
            for inn_num in range(1, num_innings + 1):
                url = CRICINFO_COMMENTARY_URL.format(
                    series_id=series_id, match_id=match_id, inning_number=inn_num
                )
                resp = http.get(url)
                resp.raise_for_status()
                body = resp.json()
                comments = body.get("comments") or []
                if comments:
                    innings_payloads.append({"inningNumber": inn_num, "comments": comments})
                if self.min_delay_seconds > 0:
                    time.sleep(self.min_delay_seconds)
        finally:
            if owns_client:
                http.close()

        combined = {
            "match": {"objectId": match_id, "seriesId": series_id},
            "innings": innings_payloads,
        }
        cache_file.write_text(json.dumps(combined, indent=2), encoding="utf-8")
        return cache_file

    def iter_bundles(
        self,
        *,
        resolver: EntityResolver,
        limit: int | None = None,
    ) -> Iterator[MatchBundle]:
        if self.match_specs:
            for series_id, match_id, num_inn in self.match_specs:
                self.fetch_and_cache_commentary(series_id, match_id, num_inn)

        if not self.cache_dir.exists():
            raise FileNotFoundError(f"Afghanistan Cricinfo cache dir not found: {self.cache_dir}")

        for idx, json_file in enumerate(sorted(self.cache_dir.glob("*.json"))):
            if limit is not None and idx >= limit:
                break
            raw_bytes = json_file.read_bytes()
            payload = json.loads(raw_bytes.decode("utf-8"))
            yield parse_cricinfo_commentary_json(
                payload,
                source_match_id=json_file.stem,
                resolver=resolver,
                raw_bytes=raw_bytes,
            )
