"""Coordinate-based PyMuPDF parser for Charles Davis Test Match Scorecard PDFs (1877–2020).

Parses the fixed-column scorecard PDFs hosted on sportstats.com.au/zArchive/
(e.g., 1876AE1.pdf, 1947ES1.pdf, 1990EA1.pdf), extracting exact match dates,
venues, toss, result, captain/wicketkeeper flags, batting (runs, minutes, 4s, 6s,
balls faced, dismissals), and bowling (overs, maidens, runs, wickets, nb, w).
"""

from __future__ import annotations

import contextlib
import hashlib
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

import pymupdf

from etl.entity_resolution.taxonomy import normalize_name
from etl.sources.historical_scorecards.parser import overs_text_to_balls, parse_dismissal_text

_DATE_RE = re.compile(r"\b(\d{1,2}-[A-Za-z]{3}-\d{4})\b")
_TEST_NUM_RE = re.compile(r"Test\s*:\s*(\d+)", re.IGNORECASE)
_HEADER_MATCH_RE = re.compile(
    r"^([A-Za-z\s]+?)\s+v\s+([A-Za-z\s]+?)\s+(\d{4}(?:/\d{2,4})?)\s+"
    r"(?:(\d+(?:st|nd|rd|th)|Only)\s+)?Test\s+(.+?)\.?\s*$",
    re.IGNORECASE,
)
_INNINGS_HDR_RE = re.compile(
    r"^([A-Za-z][A-Za-z\s]+?)\s+(1st|2nd)\s+Innings\b",
    re.IGNORECASE,
)
_CATCH_POS_RE = re.compile(r"\b(?:c-[a-z0-9?]+|cwk)\b", re.IGNORECASE)
_CAP_FLAG_RE = re.compile(r"(?:^|,)c\d*\b", re.IGNORECASE)
_WK_FLAG_RE = re.compile(r"(?:^|,)w\b", re.IGNORECASE)

_KNOWN_TEAMS = {
    "australia": "Australia",
    "england": "England",
    "south africa": "South Africa",
    "west indies": "West Indies",
    "new zealand": "New Zealand",
    "india": "India",
    "pakistan": "Pakistan",
    "sri lanka": "Sri Lanka",
    "zimbabwe": "Zimbabwe",
    "bangladesh": "Bangladesh",
    "ireland": "Ireland",
    "afghanistan": "Afghanistan",
    "icc world xi": "ICC World XI",
    "world xi": "ICC World XI",
}


@dataclass(slots=True)
class DavisBattingLine:
    player_name: str
    is_captain: bool = False
    is_wicketkeeper: bool = False
    dismissal_raw: str = ""
    is_dismissed: bool = False
    dismissal_kind: str | None = None
    bowler_name: str | None = None
    fielder_name: str | None = None
    runs: int = 0
    minutes: int | None = None
    fours: int | None = None
    sixes: int | None = None
    balls_faced: int | None = None
    did_not_bat: bool = False


@dataclass(slots=True)
class DavisBowlingLine:
    player_name: str
    overs_text: str | None = None
    balls_bowled: int | None = None
    maidens: int | None = None
    runs_conceded: int = 0
    wickets: int = 0
    noballs: int | None = None
    wides: int | None = None


@dataclass(slots=True)
class DavisInnings:
    innings_number: int
    batting_team: str
    team_innings_index: int
    total_runs: int = 0
    total_wickets: int = 0
    overs_text: str | None = None
    declared: bool = False
    all_out: bool = False
    batting: list[DavisBattingLine] = field(default_factory=list)
    bowling: list[DavisBowlingLine] = field(default_factory=list)


@dataclass(slots=True)
class DavisParsedMatch:
    source_match_id: str
    test_number: int | None
    team_1: str
    team_2: str
    season: str
    match_number_in_series: int | None
    venue_raw: str
    start_date: date
    end_date: date
    toss_winner: str | None
    winner: str | None
    result_type: str
    win_by_runs: int | None
    win_by_wickets: int | None
    win_by_innings: bool
    balls_per_over: int
    innings: list[DavisInnings]
    checksum: str


def _canonical_team(raw: str) -> str:
    norm = normalize_name(raw)
    return _KNOWN_TEAMS.get(norm, raw.strip().title())


def _safe_int(tok: str | None) -> int | None:
    if not tok:
        return None
    s = tok.strip().replace(",", "")
    if s in {"", "-", "–", "*"}:
        return None
    if s.isdigit():
        return int(s)
    return None


def _parse_pair(tok: str | None) -> tuple[int | None, int | None]:
    """Parse '18,-' or '3,1' or '-,-' into (a, b)."""
    if not tok or "," not in tok:
        return (None, None)
    a_s, b_s = tok.split(",", 1)
    a = 0 if a_s.strip() in {"-", "–"} else _safe_int(a_s)
    b = 0 if b_s.strip() in {"-", "–"} else _safe_int(b_s)
    return (a, b)


def _infer_test_bpo(year: int, host_country_hint: str) -> int:
    if year <= 1888:
        return 4
    if year <= 1899:
        return 5
    hc = host_country_hint.lower()
    if 1939 <= year <= 1979 and any(k in hc for k in ("australia", "new zealand", "south africa")):
        return 8
    return 6


def _group_words_into_rows(words: list[tuple], y_tol: float = 4.2) -> list[tuple[float, list[tuple[float, str]]]]:
    """Cluster PyMuPDF word tuples into sorted visual rows by y-coordinate."""
    if not words:
        return []
    sorted_w = sorted(words, key=lambda w: (w[1], w[0]))
    rows: list[tuple[float, list[tuple[float, str]]]] = []
    cur_y = sorted_w[0][1]
    cur_items: list[tuple[float, str]] = [(sorted_w[0][0], sorted_w[0][4])]
    for w in sorted_w[1:]:
        if abs(w[1] - cur_y) <= y_tol:
            cur_items.append((w[0], w[4]))
        else:
            rows.append((cur_y, sorted(cur_items, key=lambda it: it[0])))
            cur_y = w[1]
            cur_items = [(w[0], w[4])]
    rows.append((cur_y, sorted(cur_items, key=lambda it: it[0])))
    return rows


def _clean_davis_dismissal(raw: str) -> str:
    """Normalize Charles Davis's catching codes ('c-sl', 'c-2s', 'cwk') for standard dismissal parser."""
    if not raw:
        return ""
    cleaned = _CATCH_POS_RE.sub("c", raw)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _parse_result_line(
    line: str, team_1: str, team_2: str
) -> tuple[str | None, str, int | None, int | None, bool]:
    low = line.lower()
    if "drawn" in low or "draw" in low:
        return (None, "draw", None, None, False)
    if "tied" in low or "tie" in low:
        return (None, "tie", None, None, False)
    if "abandoned" in low:
        return (None, "abandoned", None, None, False)
    if "no result" in low:
        return (None, "no_result", None, None, False)

    winner: str | None = None
    for t in (team_1, team_2):
        if low.startswith(t.lower()):
            winner = t
            break
    if winner is None:
        m_w = re.match(r"^([A-Za-z\s]+?)\s+won\b", line, re.IGNORECASE)
        if m_w:
            winner = _canonical_team(m_w.group(1))

    win_by_innings = "innings" in low
    m_runs = re.search(r"(\d+)\s+runs?", low)
    m_wkts = re.search(r"(\d+)\s+wickets?", low)
    by_runs = int(m_runs.group(1)) if m_runs else None
    by_wkts = int(m_wkts.group(1)) if m_wkts else None
    return (winner, "win" if winner else "draw", by_runs, by_wkts, win_by_innings)


def parse_davis_scorecard_pdf(pdf_path: str | Path) -> DavisParsedMatch | None:
    """Parse a real Charles Davis Test Match scorecard PDF into a DavisParsedMatch."""
    path = Path(pdf_path)
    raw_bytes = path.read_bytes()
    checksum = hashlib.sha256(raw_bytes).hexdigest()

    try:
        doc = pymupdf.open(path)
    except Exception:
        return None

    try:
        all_rows: list[tuple[int, float, list[tuple[float, str]]]] = []
        full_text_parts: list[str] = []
        for p_idx, page in enumerate(doc):
            full_text_parts.append(page.get_text("text") or "")
            for y, items in _group_words_into_rows(page.get_text("words")):
                all_rows.append((p_idx, y, items))
    finally:
        doc.close()

    if not all_rows:
        return None

    full_text = "\n".join(full_text_parts)

    # 1. Extract Match Header from top rows of page 0
    team_1 = ""
    team_2 = ""
    season = ""
    match_num: int | None = None
    venue_raw = ""
    test_num: int | None = None

    m_tnum = _TEST_NUM_RE.search(full_text)
    if m_tnum:
        test_num = int(m_tnum.group(1))

    result_line = ""
    toss_winner: str | None = None
    found_dates: list[date] = []

    for p_idx, y, items in all_rows[:25]:
        if p_idx != 0:
            break
        left_text = " ".join(w for x, w in items if x < 410).strip()
        right_text = " ".join(w for x, w in items if x >= 410).strip()
        row_text = " ".join(w for _, w in items)

        if not team_1:
            m_hdr = _HEADER_MATCH_RE.match(left_text)
            if m_hdr:
                team_1 = _canonical_team(m_hdr.group(1))
                team_2 = _canonical_team(m_hdr.group(2))
                season = m_hdr.group(3).strip()
                ord_str = (m_hdr.group(4) or "Only").lower()
                match_num = 1 if ord_str == "only" else int(re.sub(r"\D+", "", ord_str))
                venue_raw = m_hdr.group(5).strip().rstrip(".")
                continue

        if team_1 and not result_line and y < 75 and left_text:
            result_line = left_text

        if "toss:" in right_text.lower():
            m_toss = re.search(r"Toss\s*:\s*([A-Za-z\s]+)", right_text, re.IGNORECASE)
            if m_toss:
                toss_winner = _canonical_team(m_toss.group(1).strip())

        for d_str in _DATE_RE.findall(row_text):
            with contextlib.suppress(ValueError):
                found_dates.append(datetime.strptime(d_str, "%d-%b-%Y").date())

    if not team_1 or not team_2:
        return None

    # Fallback date from season if explicit DD-Mon-YYYY wasn't printed
    if found_dates:
        start_dt = min(found_dates)
        end_dt = max(found_dates)
    else:
        yr_m = re.search(r"(\d{4})", season)
        if not yr_m:
            return None
        yr = int(yr_m.group(1))
        start_dt = date(yr, 1, 1)
        end_dt = start_dt

    winner, result_type, win_by_runs, win_by_wickets, win_by_innings = _parse_result_line(
        result_line, team_1, team_2
    )
    bpo = _infer_test_bpo(start_dt.year, f"{team_1} {venue_raw}")

    # 2. Parse Innings Blocks
    innings_list: list[DavisInnings] = []
    cur_inn: DavisInnings | None = None
    inn_counter = 0
    team_inn_seen: dict[str, int] = {}

    # Dynamic x-boundaries (updated on every innings header row!)
    x_runs = 223.0
    x_mins = 240.0
    x_46 = 253.0
    x_bf = 276.0
    x_ov = 488.0
    x_m = 505.0
    x_br = 525.0
    x_bw = 534.0
    x_nbw = 544.0

    # Buffer for multi-line Test#/flag rows (occasionally flag sits 3pt above player name)
    pending_flags: str = ""
    batting_closed = False

    for _p_idx, _y, items in all_rows:
        left_band = " ".join(w for x, w in items if 37 <= x < 215).strip()
        m_ihdr = _INNINGS_HDR_RE.match(left_band)
        if m_ihdr:
            inn_counter += 1
            bat_team = _canonical_team(m_ihdr.group(1))
            t_idx = 1 if m_ihdr.group(2) == "1st" else 2
            team_inn_seen[bat_team] = team_inn_seen.get(bat_team, 0) + 1
            cur_inn = DavisInnings(
                innings_number=inn_counter,
                batting_team=bat_team,
                team_innings_index=t_idx,
            )
            innings_list.append(cur_inn)
            pending_flags = ""
            batting_closed = False
            for x, w in items:
                if 205 <= x <= 238 and w == "R":
                    x_runs = x
                elif 232 <= x <= 255 and w == "M":
                    x_mins = x
                elif 248 <= x <= 275 and w in {"4,6", "4s,6s"}:
                    x_46 = x
                elif 268 <= x <= 295 and w == "BF":
                    x_bf = x
                elif 475 <= x <= 502 and w == "Ov":
                    x_ov = x
                elif 498 <= x <= 518 and w == "M":
                    x_m = x
                elif 515 <= x <= 533 and w == "R":
                    x_br = x
                elif 528 <= x <= 544 and w == "W":
                    x_bw = x
                elif 538 <= x <= 562 and "nb" in w.lower():
                    x_nbw = x
            continue

        if cur_inn is None:
            continue

        # --- LEFT SIDE: BATTING & TOTALS ---
        flag_tok = " ".join(w for x, w in items if x < 37.0).strip()
        name_tok = " ".join(w for x, w in items if 37.0 <= x < 113.5).strip()
        dis_tok = " ".join(w for x, w in items if 113.5 <= x < x_runs - 10).strip()

        # Numeric tokens in batting stats zone (x_runs - 10 .. 293)
        bat_nums = [(x, w) for x, w in items if (x_runs - 10) <= x < 293]

        if flag_tok and not name_tok:
            pending_flags = flag_tok
        elif name_tok:
            low_name = name_tok.lower()
            if low_name.startswith("extras"):
                pending_flags = ""
            elif low_name.startswith("total"):
                pending_flags = ""
                batting_closed = True
                # Extract total runs from runs column
                for x, w in bat_nums:
                    if abs(x - x_runs) <= 14:
                        val = _safe_int(w)
                        if val is not None:
                            cur_inn.total_runs = val
                            break
                low_dis = dis_tok.lower()
                m_ov = re.search(r"(\d+(?:\.\d+)?)\s*overs?", low_dis)
                if m_ov:
                    cur_inn.overs_text = m_ov.group(1)
                if "all out" in low_dis:
                    cur_inn.all_out = True
                    cur_inn.total_wickets = 10
                else:
                    if "dec" in low_dis:
                        cur_inn.declared = True
                    m_wk = re.search(r"(\d+)\s*wkts?", low_dis)
                    if m_wk:
                        cur_inn.total_wickets = int(m_wk.group(1))
                    else:
                        cur_inn.total_wickets = sum(
                            1 for b in cur_inn.batting if b.is_dismissed
                        )
            elif low_name.startswith("did not bat") or low_name.startswith("absent"):
                pending_flags = ""
            elif (
                not batting_closed
                and not low_name.startswith("test")
                and not low_name.startswith("d ")
                and not low_name.startswith("back to")
                and not low_name.startswith("catching ")
                and not low_name.startswith("last test")
            ):
                combined_flags = f"{pending_flags},{flag_tok}".strip(",")
                pending_flags = ""
                is_cap = bool(_CAP_FLAG_RE.search(combined_flags))
                is_wk = bool(_WK_FLAG_RE.search(combined_flags))

                runs_val: int | None = None
                mins_val: int | None = None
                fours_val: int | None = None
                sixes_val: int | None = None
                bf_val: int | None = None

                for x, w in bat_nums:
                    if "," in w and abs(x - x_46) <= 14:
                        fours_val, sixes_val = _parse_pair(w)
                    elif abs(x - x_runs) <= 10 and runs_val is None:
                        runs_val = _safe_int(w)
                    elif abs(x - x_mins) <= 10 and mins_val is None:
                        mins_val = _safe_int(w)
                    elif abs(x - x_bf) <= 12 and bf_val is None:
                        bf_val = _safe_int(w)

                if runs_val is not None or dis_tok:
                    cleaned_dis = _clean_davis_dismissal(dis_tok)
                    is_dis, d_kind, bwl_name, fld_name = parse_dismissal_text(cleaned_dis)
                    cur_inn.batting.append(
                        DavisBattingLine(
                            player_name=name_tok,
                            is_captain=is_cap,
                            is_wicketkeeper=is_wk,
                            dismissal_raw=dis_tok,
                            is_dismissed=is_dis,
                            dismissal_kind=d_kind,
                            bowler_name=bwl_name,
                            fielder_name=fld_name,
                            runs=runs_val or 0,
                            minutes=mins_val,
                            fours=fours_val,
                            sixes=sixes_val,
                            balls_faced=bf_val,
                        )
                    )

        # --- RIGHT SIDE: BOWLING ---
        bowl_name = " ".join(w for x, w in items if 405.0 <= x < x_ov - 10).strip()
        if (
            bowl_name
            and not bowl_name.lower().startswith("balls/hr")
            and not bowl_name.lower().startswith("ret")
            and not re.match(r"^\d", bowl_name)
        ):
            bowl_nums = [(x, w) for x, w in items if (x_ov - 10) <= x <= 585]
            ov_s: str | None = None
            m_v: int | None = None
            r_v: int | None = None
            w_v: int | None = None
            nb_v: int | None = None
            wd_v: int | None = None

            for x, w in bowl_nums:
                if "," in w and abs(x - x_nbw) <= 14:
                    nb_v, wd_v = _parse_pair(w)
                elif abs(x - x_ov) <= 10 and ov_s is None and re.match(r"^\d+(?:\.\d+)?$", w):
                    ov_s = w
                elif abs(x - x_m) <= 8 and m_v is None:
                    m_v = _safe_int(w)
                elif abs(x - x_br) <= 8 and r_v is None:
                    r_v = _safe_int(w)
                elif abs(x - x_bw) <= 8 and w_v is None:
                    w_v = _safe_int(w)

            if ov_s is not None and r_v is not None and w_v is not None:
                # Adjust bpo if overs decimal has .6 or .7 (proving 8-ball overs!)
                eff_bpo = bpo
                if "." in ov_s and int(ov_s.split(".")[1]) >= 6:
                    eff_bpo = 8
                cur_inn.bowling.append(
                    DavisBowlingLine(
                        player_name=bowl_name,
                        overs_text=ov_s,
                        balls_bowled=overs_text_to_balls(ov_s, eff_bpo),
                        maidens=m_v,
                        runs_conceded=r_v,
                        wickets=w_v,
                        noballs=nb_v,
                        wides=wd_v,
                    )
                )

    # Finalize innings totals and resolve bare 2nd-innings surnames (e.g., "Bradman" -> "DG Bradman")
    # using full initialed names printed in the same match for that team.
    valid_innings: list[DavisInnings] = []
    team_surname_map: dict[tuple[str, str], set[str]] = {}
    for inn in innings_list:
        if not inn.batting and not inn.bowling:
            continue
        if inn.total_runs == 0 and inn.batting:
            inn.total_runs = sum(b.runs for b in inn.batting)
        if inn.total_wickets == 0:
            inn.total_wickets = sum(1 for b in inn.batting if b.is_dismissed)
        valid_innings.append(inn)

        bat_t = normalize_name(inn.batting_team)
        bowl_t = normalize_name(team_2 if bat_t == normalize_name(team_1) else team_1)
        for bl in inn.batting:
            parts = bl.player_name.strip().split()
            if len(parts) >= 2:
                team_surname_map.setdefault((bat_t, parts[-1].lower()), set()).add(bl.player_name)
        for bw in inn.bowling:
            parts = bw.player_name.strip().split()
            if len(parts) >= 2:
                team_surname_map.setdefault((bowl_t, parts[-1].lower()), set()).add(bw.player_name)

    for inn in valid_innings:
        bat_t = normalize_name(inn.batting_team)
        bowl_t = normalize_name(team_2 if bat_t == normalize_name(team_1) else team_1)
        for bl in inn.batting:
            parts = bl.player_name.strip().split()
            if len(parts) == 1:
                cands = team_surname_map.get((bat_t, parts[0].lower()))
                if cands and len(cands) == 1:
                    bl.player_name = next(iter(cands))
        for bw in inn.bowling:
            parts = bw.player_name.strip().split()
            if len(parts) == 1:
                cands = team_surname_map.get((bowl_t, parts[0].lower()))
                if cands and len(cands) == 1:
                    bw.player_name = next(iter(cands))

    if not valid_innings:
        return None

    return DavisParsedMatch(
        source_match_id=path.stem,
        test_number=test_num,
        team_1=team_1,
        team_2=team_2,
        season=season,
        match_number_in_series=match_num,
        venue_raw=venue_raw,
        start_date=start_dt,
        end_date=end_dt,
        toss_winner=toss_winner,
        winner=winner,
        result_type=result_type,
        win_by_runs=win_by_runs,
        win_by_wickets=win_by_wickets,
        win_by_innings=win_by_innings,
        balls_per_over=bpo,
        innings=valid_innings,
        checksum=checksum,
    )
