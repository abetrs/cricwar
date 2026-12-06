"""Source D: Historical Scorecard-Only Ingestor (JSON archives & HTML scorecards, 1877+)."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup

from etl.base import (
    BaseIngestor,
    InningsBattingRecord,
    InningsBowlingRecord,
    InningsFieldingRecord,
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

_OVERS_RE = re.compile(r"^(\d+)(?:\.(\d+))?$")


def overs_text_to_balls(overs_text: str | None, balls_per_over: int = 6) -> int | None:
    """Convert scorecard overs text (e.g. '24.3') into exact legal balls (supports 4/5/6/8 bpo)."""
    if not overs_text:
        return None
    m = _OVERS_RE.match(overs_text.strip())
    if not m:
        return None
    complete = int(m.group(1))
    rem = int(m.group(2)) if m.group(2) else 0
    return complete * balls_per_over + rem


def parse_dismissal_text(
    raw_text: str | None,
) -> tuple[bool, str | None, str | None, str | None]:
    """Parse classic scorecard dismissal strings (e.g., 'c Blackham b Shaw', 'lbw b Ulyett').

    Returns (is_dismissed, dismissal_kind, bowler_name, fielder_name).
    """
    if not raw_text:
        return (False, None, None, None)
    text = raw_text.strip()
    low = text.lower()
    if low in {"not out", "dnb", "did not bat", ""}:
        return (False, None, None, None)
    if "retired hurt" in low or "retired not out" in low:
        return (False, "retired hurt", None, None)
    if "retired out" in low:
        return (True, "retired out", None, None)

    # c & b Bowler
    m_cb = re.match(r"^c\s*&\s*b\s+(.+)$", text, re.IGNORECASE)
    if m_cb:
        b = m_cb.group(1).strip()
        return (True, "caught and bowled", b, b)

    # c Fielder b Bowler
    m_c = re.match(r"^c\s+(.+?)\s+b\s+(.+)$", text, re.IGNORECASE)
    if m_c:
        return (True, "caught", m_c.group(2).strip(), m_c.group(1).strip().lstrip("†"))

    # st Keeper b Bowler
    m_st = re.match(r"^st\s+(.+?)\s+b\s+(.+)$", text, re.IGNORECASE)
    if m_st:
        return (True, "stumped", m_st.group(2).strip(), m_st.group(1).strip().lstrip("†"))

    # lbw b Bowler
    m_lbw = re.match(r"^lbw\s+b\s+(.+)$", text, re.IGNORECASE)
    if m_lbw:
        return (True, "lbw", m_lbw.group(1).strip(), None)

    # hit wicket b Bowler
    m_hw = re.match(r"^hit\s+wicket\s+b\s+(.+)$", text, re.IGNORECASE)
    if m_hw:
        return (True, "hit wicket", m_hw.group(1).strip(), None)

    # b Bowler
    m_b = re.match(r"^b\s+(.+)$", text, re.IGNORECASE)
    if m_b:
        return (True, "bowled", m_b.group(1).strip(), None)

    # run out (Fielder)
    m_ro = re.match(r"^run\s+out(?:\s*\(([^)]+)\))?$", text, re.IGNORECASE)
    if m_ro:
        fld = m_ro.group(1).split("/")[0].strip() if m_ro.group(1) else None
        return (True, "run out", None, fld)

    return (True, low, None, None)


def _strip_role_markers(raw_name: str) -> tuple[str, bool, bool]:
    """Strip '(c)' and '†' markers from legacy scorecard names -> (clean_name, is_c, is_wk)."""
    is_cap = "(c)" in raw_name.lower() or "*" in raw_name
    is_wk = "†" in raw_name or "(wk)" in raw_name.lower()
    cleaned = re.sub(r"\((?:c|wk)\)|[†*]", "", raw_name, flags=re.IGNORECASE).strip()
    return (cleaned, is_cap, is_wk)


def parse_historical_scorecard_json(
    data: dict[str, Any],
    *,
    source_match_id: str,
    resolver: EntityResolver,
    raw_bytes: bytes | None = None,
) -> MatchBundle:
    """Parse a structured historical scorecard JSON document into a scorecard_only MatchBundle."""
    fmt = normalize_format(str(data.get("format", "TEST")))
    gender = "female" if str(data.get("gender", "male")).lower() == "female" else "male"
    start_dt = date.fromisoformat(str(data["start_date"])[:10])
    end_dt = date.fromisoformat(str(data["end_date"])[:10]) if data.get("end_date") else start_dt
    season = str(data.get("season") or start_dt.year)
    bpo = int(data.get("balls_per_over") or 6)

    t1_name = str(data["team_1"])
    t2_name = str(data["team_2"])
    t1_id = resolver.resolve_team(t1_name, auto_create=True).entity_id or deterministic_id(
        "tm", "international", t1_name
    )
    t2_id = resolver.resolve_team(t2_name, auto_create=True).entity_id or deterministic_id(
        "tm", "international", t2_name
    )
    team_map = {t1_name.lower(): t1_id, t2_name.lower(): t2_id}

    venue_obj = data.get("venue") or {}
    venue_id: str | None = None
    host_country: str | None = (
        venue_obj.get("country") if isinstance(venue_obj, dict) else data.get("host_country")
    )
    if isinstance(venue_obj, dict) and venue_obj.get("name"):
        venue_id = resolver.resolve_venue(
            str(venue_obj["name"]),
            source="historical_scorecard",
            city=venue_obj.get("city"),
            country=host_country,
            cricinfo_id=venue_obj.get("cricinfo_id"),
            auto_create=True,
        ).entity_id
    elif isinstance(venue_obj, str) and venue_obj:
        venue_id = resolver.resolve_venue(
            venue_obj, source="historical_scorecard", country=host_country, auto_create=True
        ).entity_id

    home_team_id: str | None = None
    is_neutral = False
    if host_country:
        hc_norm = normalize_name(host_country)
        homes = []
        for tid in (t1_id, t2_id):
            row = resolver.conn.execute(
                "SELECT country FROM teams WHERE team_id = ?", [tid]
            ).fetchone()
            if row and row[0] and normalize_name(str(row[0])) == hc_norm:
                homes.append(tid)
        if len(homes) == 1:
            home_team_id = homes[0]
        elif len(homes) == 0:
            is_neutral = True

    winner_id = team_map.get(str(data.get("winner") or "").lower())
    result_type = str(data.get("result_type") or ("win" if winner_id else "draw")).lower()

    canonical_match_id = f"hist_{source_match_id}"
    series_record: SeriesRecord | None = None
    series_id: str | None = None
    if data.get("series"):
        sname = str(data["series"])
        series_id = deterministic_id("ser", sname, season, fmt, gender)
        series_record = SeriesRecord(
            series_id=series_id,
            name=sname,
            tournament_name=sname,
            season=season,
            format=fmt,
            gender=gender,
            start_date=start_dt,
            end_date=end_dt,
            host_country=host_country,
        )

    def _resolve_p(
        name: str, country_hint: str | None = None, cricinfo_id: int | None = None
    ) -> str:
        res = resolver.resolve_player(
            name,
            source="historical_scorecard",
            cricinfo_id=cricinfo_id,
            country_hint=country_hint,
            auto_create=True,
        )
        return res.entity_id or deterministic_id("cw", name, country_hint or "")

    squad_by_key: dict[tuple[str, str], SquadRecord] = {}
    innings_records: list[InningsRecord] = []
    batting_records: list[InningsBattingRecord] = []
    bowling_records: list[InningsBowlingRecord] = []
    fielding_records: list[InningsFieldingRecord] = []
    team_inn_idx: dict[str, int] = {t1_id: 0, t2_id: 0}

    def _register_squad(tid: str, pid: str, is_cap: bool, is_wk: bool, order: int | None) -> None:
        key = (tid, pid)
        opp = t2_id if tid == t1_id else t1_id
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
        if key not in squad_by_key:
            squad_by_key[key] = SquadRecord(
                match_id=canonical_match_id,
                team_id=tid,
                opposition_id=opp,
                player_id=pid,
                batting_order_xi=order,
                is_captain=is_cap,
                is_wicketkeeper=is_wk,
                home_away_neutral=han,
                team_result=t_res,
            )
        else:
            sq = squad_by_key[key]
            if is_cap:
                sq.is_captain = True
            if is_wk:
                sq.is_wicketkeeper = True

    for idx, inn in enumerate(data.get("innings") or [], start=1):
        inn_num = int(inn.get("innings_number") or idx)
        bat_name = str(inn["batting_team"])
        bat_tid = team_map.get(bat_name.lower(), t1_id)
        bowl_tid = t2_id if bat_tid == t1_id else t1_id
        team_inn_idx[bat_tid] = team_inn_idx.get(bat_tid, 0) + 1
        inn_bpo = int(inn.get("balls_per_over") or bpo)
        overs_txt = inn.get("overs")
        legal_balls = (
            int(inn["legal_balls"])
            if inn.get("legal_balls") is not None
            else overs_text_to_balls(overs_txt, inn_bpo)
        )

        innings_records.append(
            InningsRecord(
                match_id=canonical_match_id,
                innings_number=inn_num,
                team_innings_index=team_inn_idx[bat_tid],
                batting_team_id=bat_tid,
                bowling_team_id=bowl_tid,
                total_runs=int(inn["total_runs"]),
                total_wickets=int(inn["total_wickets"]),
                legal_balls=legal_balls,
                overs_bowled_text=overs_txt,
                declared=bool(inn.get("declared", False)),
                forfeited=bool(inn.get("forfeited", False)),
                all_out=bool(inn.get("all_out", int(inn["total_wickets"]) >= 10)),
                follow_on=bool(inn.get("follow_on", False)),
                data_granularity="scorecard_only",
            )
        )

        fld_tally: dict[str, list[int]] = {}  # pid -> [catches, catches_wk, stumpings, ro_dir]
        for b_pos, brow in enumerate(inn.get("batting") or [], start=1):
            clean_name, is_c, is_wk = _strip_role_markers(str(brow["player"]))
            is_c = is_c or bool(brow.get("is_captain", False))
            is_wk = is_wk or bool(brow.get("is_wicketkeeper", False))
            pid = _resolve_p(clean_name, country_hint=bat_name, cricinfo_id=brow.get("cricinfo_id"))
            _register_squad(bat_tid, pid, is_c, is_wk, b_pos)

            dnb = bool(brow.get("did_not_bat", False))
            if "dismissal" in brow and not dnb:
                is_dis, d_kind, bwl_name, fld_name = parse_dismissal_text(brow.get("dismissal"))
            else:
                is_dis = bool(brow.get("is_dismissed", False))
                d_kind = brow.get("dismissal_kind")
                bwl_name = brow.get("bowler")
                fld_name = brow.get("fielder")

            bwl_id = _resolve_p(bwl_name) if bwl_name else None
            fld_id = _resolve_p(fld_name) if fld_name else None

            if fld_id and d_kind in {"caught", "caught and bowled", "stumped", "run out"}:
                arr = fld_tally.setdefault(fld_id, [0, 0, 0, 0])
                if d_kind in {"caught", "caught and bowled"}:
                    arr[0] += 1
                elif d_kind == "stumped":
                    arr[2] += 1
                elif d_kind == "run out":
                    arr[3] += 1

            batting_records.append(
                InningsBattingRecord(
                    match_id=canonical_match_id,
                    innings_number=inn_num,
                    team_id=bat_tid,
                    opposition_id=bowl_tid,
                    player_id=pid,
                    batting_position=None if dnb else b_pos,
                    did_not_bat=dnb,
                    runs=int(brow.get("runs", 0)),
                    balls_faced=brow.get("balls_faced"),
                    minutes_batted=brow.get("minutes"),
                    fours=brow.get("fours"),
                    sixes=brow.get("sixes"),
                    is_dismissed=is_dis,
                    dismissal_kind=d_kind,
                    bowler_id=bwl_id,
                    fielder_id=fld_id,
                    data_granularity="scorecard_only",
                    source_tag="historical_scorecard",
                )
            )

        for bw_pos, bwrow in enumerate(inn.get("bowling") or [], start=1):
            clean_name, is_c, is_wk = _strip_role_markers(str(bwrow["player"]))
            pid = _resolve_p(clean_name, cricinfo_id=bwrow.get("cricinfo_id"))
            _register_squad(bowl_tid, pid, is_c, is_wk, None)
            ov_txt = str(bwrow["overs"]) if bwrow.get("overs") is not None else None
            balls_bw = (
                int(bwrow["balls_bowled"])
                if bwrow.get("balls_bowled") is not None
                else overs_text_to_balls(ov_txt, inn_bpo)
            )
            bowling_records.append(
                InningsBowlingRecord(
                    match_id=canonical_match_id,
                    innings_number=inn_num,
                    team_id=bowl_tid,
                    opposition_id=bat_tid,
                    player_id=pid,
                    bowling_position=bw_pos,
                    overs_text=ov_txt,
                    balls_bowled=balls_bw,
                    maidens=bwrow.get("maidens"),
                    runs_conceded=int(bwrow.get("runs_conceded", bwrow.get("runs", 0))),
                    wickets=int(bwrow.get("wickets", 0)),
                    wides=bwrow.get("wides"),
                    noballs=bwrow.get("noballs"),
                    data_granularity="scorecard_only",
                    source_tag="historical_scorecard",
                )
            )

        for fid, (catches, catches_wk, stumpings, ro_dir) in sorted(fld_tally.items()):
            fielding_records.append(
                InningsFieldingRecord(
                    match_id=canonical_match_id,
                    innings_number=inn_num,
                    team_id=bowl_tid,
                    opposition_id=bat_tid,
                    player_id=fid,
                    catches=catches,
                    catches_wk=catches_wk,
                    stumpings=stumpings,
                    run_outs_direct=ro_dir,
                    data_granularity="scorecard_only",
                )
            )

    checksum = hashlib.sha256(
        raw_bytes if raw_bytes is not None else json.dumps(data, sort_keys=True).encode("utf-8")
    ).hexdigest()

    match_record = MatchRecord(
        match_id=canonical_match_id,
        series_id=series_id,
        match_number_in_series=data.get("match_number_in_series"),
        format=fmt,
        gender=gender,
        competition_name=data.get("series"),
        start_date=start_dt,
        end_date=end_dt,
        season=season,
        calendar_year=start_dt.year,
        venue_id=venue_id,
        host_country=host_country,
        host_continent=country_to_continent(host_country) if host_country else None,
        team_1_id=t1_id,
        team_2_id=t2_id,
        home_team_id=home_team_id,
        is_neutral_venue=is_neutral,
        day_night=str(data.get("day_night", "day")),
        balls_per_over_default=bpo,
        winner_id=winner_id,
        result_type=result_type,
        win_by_runs=data.get("win_by_runs"),
        win_by_wickets=data.get("win_by_wickets"),
        win_by_innings=bool(data.get("win_by_innings", False)),
        data_granularity="scorecard_only",
        primary_source="historical_scorecard",
        source_priority=int(SourcePriority.HISTORICAL_SCORECARD),
        source_match_id=source_match_id,
        source_checksum=checksum,
    )

    return MatchBundle(
        match=match_record,
        series=series_record,
        squads=list(squad_by_key.values()),
        innings=innings_records,
        batting=batting_records,
        bowling=bowling_records,
        fielding=fielding_records,
    )


def parse_html_scorecard(
    html: str,
    *,
    source_match_id: str,
    resolver: EntityResolver,
) -> MatchBundle:
    """Parse a semantic HTML scorecard page into a scorecard_only MatchBundle."""
    soup = BeautifulSoup(html, "html.parser")
    meta_el = soup.find(attrs={"data-cricwar-match": True}) or soup.find("article")
    if meta_el is None:
        raise ValueError(f"HTML scorecard {source_match_id} missing match container")

    payload: dict[str, Any] = {
        "format": meta_el.get("data-format", "TEST"),
        "start_date": meta_el["data-start-date"],
        "end_date": meta_el.get("data-end-date"),
        "season": meta_el.get("data-season"),
        "team_1": meta_el["data-team-1"],
        "team_2": meta_el["data-team-2"],
        "venue": {
            "name": meta_el.get("data-venue", ""),
            "city": meta_el.get("data-city"),
            "country": meta_el.get("data-country"),
        },
        "balls_per_over": int(meta_el.get("data-bpo", "6")),
        "winner": meta_el.get("data-winner"),
        "result_type": meta_el.get("data-result", "draw"),
        "series": meta_el.get("data-series"),
        "innings": [],
    }

    for inn_sec in soup.select("section[data-innings]"):
        inn_dict: dict[str, Any] = {
            "innings_number": int(inn_sec["data-innings"]),
            "batting_team": inn_sec["data-batting-team"],
            "total_runs": int(inn_sec["data-total-runs"]),
            "total_wickets": int(inn_sec["data-total-wickets"]),
            "overs": inn_sec.get("data-overs"),
            "batting": [],
            "bowling": [],
        }
        bat_table = inn_sec.select_one("table.batting tbody")
        if bat_table:
            for tr in bat_table.select("tr"):
                cells = [td.get_text(strip=True) for td in tr.select("td")]
                if len(cells) >= 3:
                    inn_dict["batting"].append(
                        {
                            "player": cells[0],
                            "dismissal": cells[1],
                            "runs": int(cells[2]) if cells[2].isdigit() else 0,
                            "balls_faced": (
                                int(cells[3]) if len(cells) > 3 and cells[3].isdigit() else None
                            ),
                            "fours": (
                                int(cells[4]) if len(cells) > 4 and cells[4].isdigit() else None
                            ),
                            "sixes": (
                                int(cells[5]) if len(cells) > 5 and cells[5].isdigit() else None
                            ),
                        }
                    )
        bowl_table = inn_sec.select_one("table.bowling tbody")
        if bowl_table:
            for tr in bowl_table.select("tr"):
                cells = [td.get_text(strip=True) for td in tr.select("td")]
                if len(cells) >= 5:
                    inn_dict["bowling"].append(
                        {
                            "player": cells[0],
                            "overs": cells[1],
                            "maidens": int(cells[2]) if cells[2].isdigit() else None,
                            "runs_conceded": int(cells[3]) if cells[3].isdigit() else 0,
                            "wickets": int(cells[4]) if cells[4].isdigit() else 0,
                        }
                    )
        payload["innings"].append(inn_dict)

    return parse_historical_scorecard_json(
        payload,
        source_match_id=source_match_id,
        resolver=resolver,
        raw_bytes=html.encode("utf-8"),
    )


class HistoricalScorecardIngestor(BaseIngestor):
    """Ingests historical scorecard-only JSON or HTML archives (1877–present)."""

    source_name = "historical_scorecard"
    source_priority = SourcePriority.HISTORICAL_SCORECARD

    def __init__(self, source_path: str | Path) -> None:
        self.source_path = Path(source_path)

    def iter_bundles(
        self,
        *,
        resolver: EntityResolver,
        limit: int | None = None,
    ) -> Iterator[MatchBundle]:
        if self.source_path.is_file():
            files = [self.source_path]
        elif self.source_path.is_dir():
            files = sorted(
                list(self.source_path.rglob("*.json")) + list(self.source_path.rglob("*.html"))
            )
        else:
            raise FileNotFoundError(f"Historical scorecard path not found: {self.source_path}")

        yielded = 0
        for fp in files:
            if limit is not None and yielded >= limit:
                break
            if fp.suffix.lower() == ".json":
                raw_bytes = fp.read_bytes()
                data = json.loads(raw_bytes.decode("utf-8"))
                if isinstance(data, list):
                    for i, item in enumerate(data):
                        if limit is not None and yielded >= limit:
                            break
                        yield parse_historical_scorecard_json(
                            item,
                            source_match_id=str(item.get("source_match_id") or f"{fp.stem}_{i}"),
                            resolver=resolver,
                        )
                        yielded += 1
                else:
                    yield parse_historical_scorecard_json(
                        data,
                        source_match_id=str(data.get("source_match_id") or fp.stem),
                        resolver=resolver,
                        raw_bytes=raw_bytes,
                    )
                    yielded += 1
            elif fp.suffix.lower() == ".html":
                html = fp.read_text(encoding="utf-8")
                yield parse_html_scorecard(html, source_match_id=fp.stem, resolver=resolver)
                yielded += 1
