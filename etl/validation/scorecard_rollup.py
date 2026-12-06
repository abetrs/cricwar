"""Deterministic derivation of universal scorecard tables from ball-by-ball deliveries."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from etl.base import (
    BOWLER_WICKET_KINDS,
    NON_DISMISSAL_WICKET_KINDS,
    DeliveryRecord,
    InningsBattingRecord,
    InningsBowlingRecord,
    InningsFieldingRecord,
    MatchBundle,
)


def format_overs_text(legal_balls: int, balls_per_over: int = 6) -> str:
    """Format exact legal ball count into standard cricket overs notation (e.g. '4.2')."""
    if balls_per_over <= 0:
        balls_per_over = 6
    complete_overs, remainder = divmod(legal_balls, balls_per_over)
    return f"{complete_overs}.{remainder}" if remainder else str(complete_overs)


@dataclass
class _BatAcc:
    batting_position: int
    runs: int = 0
    balls_faced: int = 0
    fours: int = 0
    sixes: int = 0
    dots: int = 0
    is_dismissed: bool = False
    dismissal_kind: str | None = None
    bowler_id: str | None = None
    fielder_id: str | None = None
    team_score_at_entry: int | None = None
    team_wickets_at_entry: int | None = None


@dataclass
class _BowlAcc:
    bowling_position: int
    balls_bowled: int = 0
    runs_conceded: int = 0
    wickets: int = 0
    wides: int = 0
    noballs: int = 0
    dots: int = 0
    fours_conceded: int = 0
    sixes_conceded: int = 0
    balls_per_over: int = 6


@dataclass
class _FieldAcc:
    catches: int = 0
    catches_wk: int = 0
    stumpings: int = 0
    run_outs_direct: int = 0
    run_outs_assist: int = 0


def rollup_scorecards_from_deliveries(
    bundle: MatchBundle,
) -> tuple[list[InningsBattingRecord], list[InningsBowlingRecord], list[InningsFieldingRecord]]:
    """Roll up innings_batting, innings_bowling, and innings_fielding from deliveries.

    Cricket scoring rules enforced:
    - Super-over deliveries (is_super_over=True) are excluded from career scorecards.
    - Batter balls_faced excludes wides but includes noballs.
    - Bowler balls_bowled excludes both wides and noballs (legal balls only).
    - Bowler runs_conceded includes runs_batter + wides + noballs (excludes byes/legbyes/penalty).
    - Maiden overs require a full over of legal balls by one bowler with 0 bowler-charged runs.
    - 'retired hurt' / 'retired not out' are NOT dismissals; run-outs dismiss the batter
      (even if non-striker without facing a ball) but do NOT credit a bowler wicket.
    """
    match = bundle.match
    source_tag = match.primary_source
    keepers_by_team: set[tuple[str, str]] = {
        (s.team_id, s.player_id) for s in bundle.squads if s.is_wicketkeeper
    }
    squad_by_team: dict[str, list[str]] = defaultdict(list)
    for sq in sorted(bundle.squads, key=lambda s: (s.batting_order_xi or 99, s.player_id)):
        squad_by_team[sq.team_id].append(sq.player_id)

    # Group non-super-over deliveries by innings
    by_innings: dict[int, list[DeliveryRecord]] = defaultdict(list)
    for d in bundle.deliveries:
        if d.is_super_over:
            continue
        by_innings[d.innings_number].append(d)

    batting_rows: list[InningsBattingRecord] = []
    bowling_rows: list[InningsBowlingRecord] = []
    fielding_rows: list[InningsFieldingRecord] = []

    for inn_num in sorted(by_innings):
        deliveries = sorted(
            by_innings[inn_num], key=lambda x: (x.over_number, x.ball_in_over)
        )
        if not deliveries:
            continue

        bat_team = deliveries[0].batting_team_id
        bowl_team = deliveries[0].bowling_team_id
        default_bpo = deliveries[0].balls_per_over or match.balls_per_over_default

        bat_acc: dict[str, _BatAcc] = {}
        bowl_acc: dict[str, _BowlAcc] = {}
        field_acc: dict[str, _FieldAcc] = {}

        # Track per-over stats for maidens: (over_number, bowler_id) -> [legal, bowler_runs, bpo]
        over_bowlers: dict[int, set[str]] = defaultdict(set)
        over_stats: dict[tuple[int, str], list[int]] = {}

        next_bat_pos = 1
        next_bowl_pos = 1
        running_score = 0
        running_wickets = 0

        for d in deliveries:
            score_before = d.team_score_before if d.team_score_before is not None else running_score
            wkts_before = (
                d.team_wickets_before if d.team_wickets_before is not None else running_wickets
            )

            if d.batter_id not in bat_acc:
                bat_acc[d.batter_id] = _BatAcc(
                    batting_position=next_bat_pos,
                    team_score_at_entry=score_before,
                    team_wickets_at_entry=wkts_before,
                )
                next_bat_pos += 1
            batter = bat_acc[d.batter_id]

            if d.non_striker_id and d.non_striker_id not in bat_acc:
                bat_acc[d.non_striker_id] = _BatAcc(
                    batting_position=next_bat_pos,
                    team_score_at_entry=score_before,
                    team_wickets_at_entry=wkts_before,
                )
                next_bat_pos += 1

            batter.runs += d.runs_batter
            if d.is_batter_ball_faced:
                batter.balls_faced += 1
                if d.runs_batter == 0:
                    batter.dots += 1
            if d.is_boundary_four:
                batter.fours += 1
            if d.is_boundary_six:
                batter.sixes += 1

            bpo = d.balls_per_over or default_bpo
            if d.bowler_id not in bowl_acc:
                bowl_acc[d.bowler_id] = _BowlAcc(
                    bowling_position=next_bowl_pos, balls_per_over=bpo
                )
                next_bowl_pos += 1
            bowler = bowl_acc[d.bowler_id]
            bowler_runs = d.runs_batter + d.wides + d.noballs
            bowler.runs_conceded += bowler_runs
            bowler.wides += d.wides
            bowler.noballs += d.noballs
            if d.is_legal_ball:
                bowler.balls_bowled += 1
                if bowler_runs == 0:
                    bowler.dots += 1
            if d.is_boundary_four:
                bowler.fours_conceded += 1
            if d.is_boundary_six:
                bowler.sixes_conceded += 1

            over_bowlers[d.over_number].add(d.bowler_id)
            ov_key = (d.over_number, d.bowler_id)
            if ov_key not in over_stats:
                over_stats[ov_key] = [0, 0, bpo]
            if d.is_legal_ball:
                over_stats[ov_key][0] += 1
            over_stats[ov_key][1] += bowler_runs

            if d.is_wicket:
                kind = (d.wicket_kind or "").strip().lower()
                out_pid = d.player_out_id or d.batter_id
                if out_pid not in bat_acc:
                    bat_acc[out_pid] = _BatAcc(
                        batting_position=next_bat_pos,
                        team_score_at_entry=score_before,
                        team_wickets_at_entry=wkts_before,
                    )
                    next_bat_pos += 1
                out_batter = bat_acc[out_pid]
                is_real_dismissal = kind not in NON_DISMISSAL_WICKET_KINDS
                if is_real_dismissal:
                    out_batter.is_dismissed = True
                    out_batter.dismissal_kind = kind or "unknown"
                    out_batter.fielder_id = d.fielder_1_id
                    if d.is_bowler_wicket or kind in BOWLER_WICKET_KINDS:
                        out_batter.bowler_id = d.bowler_id
                        bowler.wickets += 1
                    running_wickets += 1

                # Fielding credits
                if kind == "caught and bowled":
                    fa = field_acc.setdefault(d.bowler_id, _FieldAcc())
                    fa.catches += 1
                elif kind == "caught" and d.fielder_1_id:
                    fa = field_acc.setdefault(d.fielder_1_id, _FieldAcc())
                    if (bowl_team, d.fielder_1_id) in keepers_by_team:
                        fa.catches_wk += 1
                    else:
                        fa.catches += 1
                elif kind == "stumped" and d.fielder_1_id:
                    fa = field_acc.setdefault(d.fielder_1_id, _FieldAcc())
                    fa.stumpings += 1
                elif kind == "run out":
                    if d.fielder_1_id and d.fielder_2_id:
                        field_acc.setdefault(d.fielder_1_id, _FieldAcc()).run_outs_assist += 1
                        field_acc.setdefault(d.fielder_2_id, _FieldAcc()).run_outs_assist += 1
                    elif d.fielder_1_id:
                        field_acc.setdefault(d.fielder_1_id, _FieldAcc()).run_outs_direct += 1

            running_score += d.runs_total

        # Compute maidens per bowler (single bowler completed full over with 0 bowler-charged runs)
        maidens_by_bowler: dict[str, int] = defaultdict(int)
        for (over_num, bowler_id), (legal_cnt, runs_cnt, bpo) in over_stats.items():
            if len(over_bowlers[over_num]) == 1 and legal_cnt >= bpo and runs_cnt == 0:
                maidens_by_bowler[bowler_id] += 1

        # Emit batting rows (players who appeared at the crease)
        for pid, acc in sorted(bat_acc.items(), key=lambda kv: kv[1].batting_position):
            batting_rows.append(
                InningsBattingRecord(
                    match_id=match.match_id,
                    innings_number=inn_num,
                    team_id=bat_team,
                    opposition_id=bowl_team,
                    player_id=pid,
                    batting_position=acc.batting_position,
                    did_not_bat=False,
                    runs=acc.runs,
                    balls_faced=acc.balls_faced,
                    fours=acc.fours,
                    sixes=acc.sixes,
                    dots=acc.dots,
                    is_dismissed=acc.is_dismissed,
                    dismissal_kind=acc.dismissal_kind,
                    bowler_id=acc.bowler_id,
                    fielder_id=acc.fielder_id,
                    team_score_at_entry=acc.team_score_at_entry,
                    team_wickets_at_entry=acc.team_wickets_at_entry,
                    data_granularity="ball_by_ball",
                    source_tag=source_tag,
                )
            )

        # Emit did_not_bat rows for remaining Playing XI members
        for pid in squad_by_team.get(bat_team, []):
            if pid not in bat_acc:
                batting_rows.append(
                    InningsBattingRecord(
                        match_id=match.match_id,
                        innings_number=inn_num,
                        team_id=bat_team,
                        opposition_id=bowl_team,
                        player_id=pid,
                        batting_position=None,
                        did_not_bat=True,
                        runs=0,
                        balls_faced=0,
                        fours=0,
                        sixes=0,
                        dots=0,
                        is_dismissed=False,
                        data_granularity="ball_by_ball",
                        source_tag=source_tag,
                    )
                )

        # Emit bowling rows
        for pid, acc in sorted(bowl_acc.items(), key=lambda kv: kv[1].bowling_position):
            bowling_rows.append(
                InningsBowlingRecord(
                    match_id=match.match_id,
                    innings_number=inn_num,
                    team_id=bowl_team,
                    opposition_id=bat_team,
                    player_id=pid,
                    bowling_position=acc.bowling_position,
                    did_not_bowl=False,
                    overs_text=format_overs_text(acc.balls_bowled, acc.balls_per_over),
                    balls_bowled=acc.balls_bowled,
                    maidens=maidens_by_bowler[pid],
                    runs_conceded=acc.runs_conceded,
                    wickets=acc.wickets,
                    wides=acc.wides,
                    noballs=acc.noballs,
                    dots=acc.dots,
                    fours_conceded=acc.fours_conceded,
                    sixes_conceded=acc.sixes_conceded,
                    data_granularity="ball_by_ball",
                    source_tag=source_tag,
                )
            )

        # Emit fielding rows
        for pid, fa in sorted(field_acc.items()):
            fielding_rows.append(
                InningsFieldingRecord(
                    match_id=match.match_id,
                    innings_number=inn_num,
                    team_id=bowl_team,
                    opposition_id=bat_team,
                    player_id=pid,
                    catches=fa.catches,
                    catches_wk=fa.catches_wk,
                    stumpings=fa.stumpings,
                    run_outs_direct=fa.run_outs_direct,
                    run_outs_assist=fa.run_outs_assist,
                    data_granularity="ball_by_ball",
                )
            )

    return batting_rows, bowling_rows, fielding_rows
