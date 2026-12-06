"""Source C: Layout-aware PDF extractor and FSM parser for Charles Davis legacy records."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import pdfplumber
import pymupdf

from etl.base import (
    BOWLER_WICKET_KINDS,
    NON_DISMISSAL_WICKET_KINDS,
    BaseIngestor,
    DeliveryRecord,
    InningsRecord,
    MatchBundle,
    MatchRecord,
    SourcePriority,
)
from etl.entity_resolution.resolver import EntityResolver
from etl.entity_resolution.taxonomy import (
    country_to_continent,
    deterministic_id,
    normalize_format,
)
from etl.sources.phase_classifier import classify_phase
from etl.validation.scorecard_rollup import format_overs_text

_MATCH_RE = re.compile(r"^MATCH\s*:\s*(.+?)\s+(?:v|vs\.?)\s+(.+?)\s*$", re.IGNORECASE)
_KV_RE = re.compile(r"^([A-Z_ ]+?)\s*:\s*(.+?)\s*$")
_INNINGS_RE = re.compile(
    r"^INNINGS\s+(\d+)\s*:\s*(.+?)(?:\s+TOTAL\s*:\s*(\d+)\s*/\s*(\d+))?\s*$",
    re.IGNORECASE,
)
_BATTERS_RE = re.compile(r"^BATTERS\s*:\s*(.+?)\s*,\s*(.+?)\s*$", re.IGNORECASE)
_NEXT_BATTER_RE = re.compile(r"^IN\s*:\s*(.+?)\s*$", re.IGNORECASE)
_OVER_RE = re.compile(
    r"^Over\s+(\d+)\s*\(([^)]+)\)\s*:\s*(.+?)\s*$",
    re.IGNORECASE,
)
_WICKET_TOKEN_RE = re.compile(r"^W(?:\(([^)]+)\))?$", re.IGNORECASE)
_NB_RUNS_RE = re.compile(r"^(\d*)nb(?:\+(\d+))?$", re.IGNORECASE)
_WIDE_RE = re.compile(r"^(\d*)wd$", re.IGNORECASE)
_BYE_RE = re.compile(r"^(\d+)b$", re.IGNORECASE)
_LEGBYE_RE = re.compile(r"^(\d+)lb$", re.IGNORECASE)


@dataclass(slots=True)
class ParsedBallToken:
    runs_batter: int = 0
    wides: int = 0
    noballs: int = 0
    byes: int = 0
    legbyes: int = 0
    is_wicket: bool = False
    wicket_kind: str | None = None
    fielder_name: str | None = None
    next_batter_hint: str | None = None


@dataclass
class PDFParseOutcome:
    bundle: MatchBundle | None
    parse_errors: list[str] = field(default_factory=list)
    raw_excerpt: str = ""


def extract_pdf_lines(pdf_path: str | Path) -> list[str]:
    """Extract ordered text lines from a PDF using PyMuPDF with pdfplumber fallback."""
    path = Path(pdf_path)
    lines: list[str] = []
    try:
        with pymupdf.open(path) as doc:
            for page in doc:
                text = page.get_text("text") or ""
                for ln in text.splitlines():
                    stripped = ln.strip()
                    if stripped:
                        lines.append(stripped)
    except Exception:
        lines = []

    if lines:
        return lines

    # Fallback to pdfplumber for complex tabular layouts
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            text = page.extract_text() or ""
            for ln in text.splitlines():
                stripped = ln.strip()
                if stripped:
                    lines.append(stripped)
    return lines


def _parse_wicket_detail(detail: str | None) -> tuple[str, str | None]:
    if not detail:
        return ("bowled", None)
    clean = detail.strip()
    low = clean.lower()
    if low in {"b", "bowled"}:
        return ("bowled", None)
    if low == "lbw":
        return ("lbw", None)
    if low in {"rh", "retired hurt"}:
        return ("retired hurt", None)
    if low in {"hw", "hit wicket"}:
        return ("hit wicket", None)
    if low.startswith("c "):
        return ("caught", clean[2:].strip())
    if low.startswith("st "):
        return ("stumped", clean[3:].strip())
    if low.startswith("ro "):
        return ("run out", clean[3:].strip())
    if low == "c&b":
        return ("caught and bowled", None)
    return (low, None)


def parse_ball_token(token: str) -> ParsedBallToken | None:
    """Parse a compact Charles Davis ball notation token into structured scoring values."""
    tok = token.strip()
    if not tok:
        return None
    if tok in {".", "0"}:
        return ParsedBallToken()
    if tok.isdigit():
        return ParsedBallToken(runs_batter=int(tok))

    m_w = _WICKET_TOKEN_RE.match(tok)
    if m_w:
        kind, fielder = _parse_wicket_detail(m_w.group(1))
        return ParsedBallToken(is_wicket=True, wicket_kind=kind, fielder_name=fielder)

    m_wd = _WIDE_RE.match(tok)
    if m_wd:
        w = int(m_wd.group(1)) if m_wd.group(1) else 1
        return ParsedBallToken(wides=w)

    m_nb = _NB_RUNS_RE.match(tok)
    if m_nb:
        nb = int(m_nb.group(1)) if m_nb.group(1) else 1
        bat = int(m_nb.group(2)) if m_nb.group(2) else 0
        return ParsedBallToken(runs_batter=bat, noballs=nb)

    m_lb = _LEGBYE_RE.match(tok)
    if m_lb:
        return ParsedBallToken(legbyes=int(m_lb.group(1)))

    m_b = _BYE_RE.match(tok)
    if m_b:
        return ParsedBallToken(byes=int(m_b.group(1)))

    return None


def _split_over_tokens(token_str: str) -> list[str]:
    """Split over ball tokens while keeping parenthesized wicket details intact."""
    tokens: list[str] = []
    buf: list[str] = []
    depth = 0
    for ch in token_str:
        if ch == "(":
            depth += 1
            buf.append(ch)
        elif ch == ")":
            depth = max(0, depth - 1)
            buf.append(ch)
        elif ch.isspace() and depth == 0:
            if buf:
                tokens.append("".join(buf))
                buf = []
        else:
            buf.append(ch)
    if buf:
        tokens.append("".join(buf))
    return tokens


def parse_charles_davis_lines(
    lines: list[str],
    *,
    source_match_id: str,
    resolver: EntityResolver,
    checksum: str | None = None,
) -> PDFParseOutcome:
    """State-machine parser reconstructing a MatchBundle from Charles Davis text lines."""
    parse_errors: list[str] = []
    header: dict[str, str] = {}
    team_1_name: str | None = None
    team_2_name: str | None = None

    # Innings tracking
    raw_innings: list[dict] = []
    current_inn: dict | None = None
    state = "HEADER"

    for line_no, line in enumerate(lines, start=1):
        m_match = _MATCH_RE.match(line)
        if m_match:
            team_1_name = m_match.group(1).strip()
            team_2_name = m_match.group(2).strip()
            continue

        m_inn = _INNINGS_RE.match(line)
        if m_inn:
            state = "INNINGS"
            current_inn = {
                "innings_number": int(m_inn.group(1)),
                "batting_team": m_inn.group(2).strip(),
                "declared_runs": int(m_inn.group(3)) if m_inn.group(3) else None,
                "declared_wickets": int(m_inn.group(4)) if m_inn.group(4) else None,
                "openers": None,
                "incoming_batters": [],
                "overs": [],
            }
            raw_innings.append(current_inn)
            continue

        if state == "HEADER":
            m_kv = _KV_RE.match(line)
            if m_kv:
                header[m_kv.group(1).strip().upper().replace(" ", "_")] = m_kv.group(2).strip()
            continue

        # In INNINGS state
        assert current_inn is not None
        m_bat = _BATTERS_RE.match(line)
        if m_bat:
            current_inn["openers"] = (m_bat.group(1).strip(), m_bat.group(2).strip())
            continue

        m_next = _NEXT_BATTER_RE.match(line)
        if m_next:
            current_inn["incoming_batters"].append(m_next.group(1).strip())
            continue

        m_ov = _OVER_RE.match(line)
        if m_ov:
            ov_num_1idx = int(m_ov.group(1))
            bowler_name = m_ov.group(2).strip()
            tokens = _split_over_tokens(m_ov.group(3))
            current_inn["overs"].append((ov_num_1idx, bowler_name, tokens, line_no))
            continue

        parse_errors.append(f"Line {line_no}: unrecognized syntax: {line!r}")

    if not team_1_name or not team_2_name or "DATE" not in header:
        parse_errors.append("Missing required header fields (MATCH and DATE)")
        return PDFParseOutcome(
            bundle=None,
            parse_errors=parse_errors,
            raw_excerpt="\n".join(lines[:15]),
        )

    fmt = normalize_format(header.get("FORMAT", "TEST"))
    start_dt = date.fromisoformat(header["DATE"][:10])
    season = header.get("SEASON", str(start_dt.year))
    bpo = int(header.get("BALLS_PER_OVER", "6"))

    t1_id = resolver.resolve_team(team_1_name, auto_create=True).entity_id or deterministic_id(
        "tm", "international", team_1_name
    )
    t2_id = resolver.resolve_team(team_2_name, auto_create=True).entity_id or deterministic_id(
        "tm", "international", team_2_name
    )
    team_lookup = {team_1_name.lower(): t1_id, team_2_name.lower(): t2_id}

    venue_id: str | None = None
    host_country: str | None = header.get("COUNTRY")
    if "VENUE" in header:
        v_parts = [p.strip() for p in header["VENUE"].split(",")]
        v_name = v_parts[0]
        v_country = host_country or (v_parts[-1] if len(v_parts) > 1 else None)
        host_country = v_country
        venue_id = resolver.resolve_venue(
            v_name, source="charles_davis_pdf", country=v_country, auto_create=True
        ).entity_id

    canonical_match_id = f"cd_{source_match_id}"
    innings_records: list[InningsRecord] = []
    delivery_records: list[DeliveryRecord] = []
    team_inn_count: dict[str, int] = {t1_id: 0, t2_id: 0}

    def _resolve_p(name: str) -> str:
        res = resolver.resolve_player(name, source="charles_davis_pdf", auto_create=True)
        return res.entity_id or deterministic_id("cw", name)

    for inn in raw_innings:
        inn_num = inn["innings_number"]
        bat_tid = team_lookup.get(inn["batting_team"].lower(), t1_id)
        bowl_tid = t2_id if bat_tid == t1_id else t1_id
        team_inn_count[bat_tid] = team_inn_count.get(bat_tid, 0) + 1

        striker_name, non_striker_name = inn["openers"] or ("Unknown Batter 1", "Unknown Batter 2")
        striker_id = _resolve_p(striker_name)
        non_striker_id = _resolve_p(non_striker_name)
        incoming_queue = list(inn["incoming_batters"])

        running_score = 0
        running_wkts = 0
        legal_balls = 0

        for ov_1idx, bowler_name, tokens, line_no in inn["overs"]:
            over_0idx = max(0, ov_1idx - 1)
            bowler_id = _resolve_p(bowler_name)
            for ball_seq, tok in enumerate(tokens, start=1):
                parsed = parse_ball_token(tok)
                if parsed is None:
                    parse_errors.append(
                        f"Line {line_no} (Over {ov_1idx}): invalid ball token {tok!r}"
                    )
                    continue

                runs_ext = parsed.wides + parsed.noballs + parsed.byes + parsed.legbyes
                runs_tot = parsed.runs_batter + runs_ext
                is_legal = parsed.wides == 0 and parsed.noballs == 0
                is_faced = parsed.wides == 0
                if is_legal:
                    legal_balls += 1

                active_extras = [
                    name
                    for name, val in (
                        ("wide", parsed.wides),
                        ("noball", parsed.noballs),
                        ("bye", parsed.byes),
                        ("legbye", parsed.legbyes),
                    )
                    if val > 0
                ]
                extra_type = (
                    "none"
                    if not active_extras
                    else (active_extras[0] if len(active_extras) == 1 else "multi")
                )
                fielder_1_id = _resolve_p(parsed.fielder_name) if parsed.fielder_name else None
                wkt_kind = parsed.wicket_kind
                is_bw_wkt = bool(
                    parsed.is_wicket and (wkt_kind or "") in BOWLER_WICKET_KINDS
                )
                bowler_runs = parsed.runs_batter + parsed.wides + parsed.noballs

                delivery_records.append(
                    DeliveryRecord(
                        match_id=canonical_match_id,
                        innings_number=inn_num,
                        over_number=over_0idx,
                        ball_in_over=ball_seq,
                        legal_ball_in_innings=legal_balls if is_legal else None,
                        balls_per_over=bpo,
                        batting_team_id=bat_tid,
                        bowling_team_id=bowl_tid,
                        batter_id=striker_id,
                        non_striker_id=non_striker_id,
                        bowler_id=bowler_id,
                        runs_batter=parsed.runs_batter,
                        runs_extras=runs_ext,
                        runs_total=runs_tot,
                        extra_type=extra_type,
                        wides=parsed.wides,
                        noballs=parsed.noballs,
                        byes=parsed.byes,
                        legbyes=parsed.legbyes,
                        is_legal_ball=is_legal,
                        is_batter_ball_faced=is_faced,
                        is_boundary_four=(parsed.runs_batter == 4),
                        is_boundary_six=(parsed.runs_batter == 6),
                        is_dot_ball_batter=(is_faced and parsed.runs_batter == 0),
                        is_dot_ball_bowler=(is_legal and bowler_runs == 0),
                        is_wicket=parsed.is_wicket,
                        is_bowler_wicket=is_bw_wkt,
                        wicket_kind=wkt_kind,
                        player_out_id=striker_id if parsed.is_wicket else None,
                        fielder_1_id=fielder_1_id,
                        team_score_before=running_score,
                        team_wickets_before=running_wkts,
                        phase=classify_phase(fmt, over_0idx),
                        source_tag="charles_davis_pdf",
                        source_confidence=0.95,
                    )
                )

                running_score += runs_tot
                if parsed.is_wicket:
                    if (wkt_kind or "") not in NON_DISMISSAL_WICKET_KINDS:
                        running_wkts += 1
                    if incoming_queue:
                        striker_id = _resolve_p(incoming_queue.pop(0))
                else:
                    # Rotate strike on odd physical runs (batter + byes + legbyes)
                    physical_runs = parsed.runs_batter + parsed.byes + parsed.legbyes
                    if physical_runs % 2 == 1:
                        striker_id, non_striker_id = non_striker_id, striker_id

            # Rotate strike at end of over
            striker_id, non_striker_id = non_striker_id, striker_id

        declared_runs = inn["declared_runs"] if inn["declared_runs"] is not None else running_score
        declared_wkts = (
            inn["declared_wickets"] if inn["declared_wickets"] is not None else running_wkts
        )
        innings_records.append(
            InningsRecord(
                match_id=canonical_match_id,
                innings_number=inn_num,
                team_innings_index=team_inn_count[bat_tid],
                batting_team_id=bat_tid,
                bowling_team_id=bowl_tid,
                total_runs=declared_runs,
                total_wickets=declared_wkts,
                legal_balls=legal_balls,
                overs_bowled_text=format_overs_text(legal_balls, bpo),
                all_out=(declared_wkts >= 10),
                data_granularity="ball_by_ball",
            )
        )

    if parse_errors:
        return PDFParseOutcome(
            bundle=None,
            parse_errors=parse_errors,
            raw_excerpt="\n".join(lines[:20]),
        )

    result_raw = header.get("RESULT", "draw").lower()
    result_type = (
        result_raw
        if result_raw in {"win", "draw", "tie", "no_result", "abandoned", "awarded"}
        else "draw"
    )
    winner_id = team_lookup.get(header.get("WINNER", "").lower())
    if winner_id:
        result_type = "win"

    match_record = MatchRecord(
        match_id=canonical_match_id,
        format=fmt,
        gender="male",
        start_date=start_dt,
        season=season,
        calendar_year=start_dt.year,
        venue_id=venue_id,
        host_country=host_country,
        host_continent=country_to_continent(host_country) if host_country else None,
        team_1_id=t1_id,
        team_2_id=t2_id,
        balls_per_over_default=bpo,
        winner_id=winner_id,
        result_type=result_type,
        data_granularity="ball_by_ball",
        primary_source="charles_davis_pdf",
        source_priority=int(SourcePriority.CHARLES_DAVIS_PDF),
        source_match_id=source_match_id,
        source_checksum=checksum
        or hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest(),
    )

    return PDFParseOutcome(
        bundle=MatchBundle(
            match=match_record,
            innings=innings_records,
            deliveries=delivery_records,
        )
    )


class CharlesDavisPDFIngestor(BaseIngestor):
    """Ingests legacy Charles Davis ball-by-ball PDFs with review-queue fallback."""

    source_name = "charles_davis_pdf"
    source_priority = SourcePriority.CHARLES_DAVIS_PDF

    def __init__(self, pdf_source: str | Path) -> None:
        self.pdf_source = Path(pdf_source)

    def iter_bundles(
        self,
        *,
        resolver: EntityResolver,
        limit: int | None = None,
    ) -> Iterator[MatchBundle]:
        if self.pdf_source.is_file():
            pdf_files = [self.pdf_source]
        elif self.pdf_source.is_dir():
            pdf_files = sorted(self.pdf_source.rglob("*.pdf"))
        else:
            raise FileNotFoundError(f"Charles Davis PDF path not found: {self.pdf_source}")

        yielded = 0
        for pdf_file in pdf_files:
            if limit is not None and yielded >= limit:
                break
            raw_bytes = pdf_file.read_bytes()
            checksum = hashlib.sha256(raw_bytes).hexdigest()
            lines = extract_pdf_lines(pdf_file)
            outcome = parse_charles_davis_lines(
                lines,
                source_match_id=pdf_file.stem,
                resolver=resolver,
                checksum=checksum,
            )
            if outcome.bundle is None:
                # Emit syntax/parse failure to SQLite review queue via resolver's metadata session
                if resolver.metadata_session is not None:
                    from backend.app.db.metadata_db import enqueue_review_item

                    enqueue_review_item(
                        resolver.metadata_session,
                        source=self.source_name,
                        issue_type="parse_failure",
                        reference_key=f"{self.source_name}:{pdf_file.name}",
                        payload={
                            "file": str(pdf_file),
                            "errors": outcome.parse_errors,
                            "excerpt": outcome.raw_excerpt,
                        },
                        severity="blocking",
                    )
                continue
            yield outcome.bundle
            yielded += 1
