"""Data-validation & reconciliation assertions for MatchBundles before DuckDB commit."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from etl.base import NON_DISMISSAL_WICKET_KINDS, MatchBundle


@dataclass(slots=True)
class ReconciliationResult:
    """Validation outcome for a MatchBundle."""

    is_valid: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class MatchReconciler:
    """Validates internal consistency of deliveries, innings, and scorecard totals."""

    def validate(self, bundle: MatchBundle) -> ReconciliationResult:
        errors: list[str] = []
        warnings: list[str] = []

        match = bundle.match
        if match.team_1_id == match.team_2_id:
            errors.append(f"team_1_id and team_2_id are identical ({match.team_1_id})")

        innings_by_num = {inn.innings_number: inn for inn in bundle.innings}
        if len(innings_by_num) != len(bundle.innings):
            errors.append("Duplicate innings_number detected in bundle.innings")

        if match.data_granularity == "ball_by_ball":
            self._validate_ball_by_ball(bundle, innings_by_num, errors, warnings)
        else:
            self._validate_scorecard_only(bundle, innings_by_num, errors, warnings)

        return ReconciliationResult(is_valid=len(errors) == 0, errors=errors, warnings=warnings)

    def _validate_ball_by_ball(
        self,
        bundle: MatchBundle,
        innings_by_num: dict,
        errors: list[str],
        warnings: list[str],
    ) -> None:
        if not bundle.deliveries and bundle.match.result_type not in {"abandoned", "no_result"}:
            errors.append("ball_by_ball match has zero deliveries")
            return

        runs_by_inn: dict[int, int] = defaultdict(int)
        wkts_by_inn: dict[int, int] = defaultdict(int)
        seen_keys: set[tuple[int, int, int]] = set()

        for d in bundle.deliveries:
            key = (d.innings_number, d.over_number, d.ball_in_over)
            if key in seen_keys:
                errors.append(
                    f"Duplicate delivery sequence innings={d.innings_number} "
                    f"over={d.over_number} ball={d.ball_in_over}"
                )
            seen_keys.add(key)

            extras_sum = d.wides + d.noballs + d.byes + d.legbyes + d.penalty
            if d.runs_extras != extras_sum:
                errors.append(
                    f"Delivery {key}: runs_extras ({d.runs_extras}) != component sum ({extras_sum})"
                )
            if d.runs_total != d.runs_batter + d.runs_extras:
                errors.append(
                    f"Delivery {key}: runs_total ({d.runs_total}) != "
                    f"runs_batter ({d.runs_batter}) + runs_extras ({d.runs_extras})"
                )

            runs_by_inn[d.innings_number] += d.runs_total
            if d.is_wicket:
                kind = (d.wicket_kind or "").strip().lower()
                if kind not in NON_DISMISSAL_WICKET_KINDS:
                    wkts_by_inn[d.innings_number] += 1

        for inn_num, inn in innings_by_num.items():
            if inn.forfeited:
                continue
            del_runs = runs_by_inn.get(inn_num, 0)
            del_wkts = wkts_by_inn.get(inn_num, 0)
            if del_runs != inn.total_runs:
                errors.append(
                    f"Innings {inn_num} runs mismatch: deliveries={del_runs} vs "
                    f"innings.total_runs={inn.total_runs}"
                )
            if del_wkts != inn.total_wickets:
                errors.append(
                    f"Innings {inn_num} wickets mismatch: deliveries={del_wkts} vs "
                    f"innings.total_wickets={inn.total_wickets}"
                )

        # Cross-check scorecard batting sums against non-super-over innings totals
        bat_runs_by_inn: dict[int, int] = defaultdict(int)
        for b in bundle.batting:
            bat_runs_by_inn[b.innings_number] += b.runs
        for inn_num, inn in innings_by_num.items():
            if inn.is_super_over or inn.forfeited:
                continue
            if inn_num in bat_runs_by_inn and bat_runs_by_inn[inn_num] > inn.total_runs:
                errors.append(
                    f"Innings {inn_num} batting runs ({bat_runs_by_inn[inn_num]}) exceed "
                    f"innings total ({inn.total_runs})"
                )

        if not bundle.squads:
            warnings.append("No match_squads rows supplied; captain/keeper/debut filters limited.")

    def _validate_scorecard_only(
        self,
        bundle: MatchBundle,
        innings_by_num: dict,
        errors: list[str],
        warnings: list[str],
    ) -> None:
        if bundle.deliveries:
            errors.append("scorecard_only match must not contain delivery rows")

        bat_runs: dict[int, int] = defaultdict(int)
        for b in bundle.batting:
            if b.innings_number not in innings_by_num:
                errors.append(f"Batting row references missing innings {b.innings_number}")
            bat_runs[b.innings_number] += b.runs

        bowl_wkts: dict[int, int] = defaultdict(int)
        for bw in bundle.bowling:
            if bw.innings_number not in innings_by_num:
                errors.append(f"Bowling row references missing innings {bw.innings_number}")
            bowl_wkts[bw.innings_number] += bw.wickets

        for inn_num, inn in innings_by_num.items():
            if bat_runs[inn_num] > inn.total_runs:
                errors.append(
                    f"Innings {inn_num} scorecard batting sum ({bat_runs[inn_num]}) > "
                    f"total_runs ({inn.total_runs})"
                )
            if bowl_wkts[inn_num] > inn.total_wickets:
                errors.append(
                    f"Innings {inn_num} scorecard bowler wickets ({bowl_wkts[inn_num]}) > "
                    f"total_wickets ({inn.total_wickets})"
                )
        if not bundle.innings and bundle.match.result_type not in {"abandoned", "no_result"}:
            warnings.append("scorecard_only match has no innings rows")
