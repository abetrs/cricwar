"""Kaplan-Meier right-censored survival estimator for not-out batting innings.

Handles high not-out rates among lower-order finishers (#6-#8) by computing the
conditional expected final score E[R | R >= r0] for every not-out score r0,
grouped by (format, gender, position_bucket).
"""

from __future__ import annotations

from collections import defaultdict

import duckdb
import numpy as np


def position_bucket(batting_position: int) -> str:
    """Bucket exact batting position 1..11 into 4 stable survival strata."""
    if batting_position <= 2:
        return "openers"
    if batting_position <= 5:
        return "top_middle"
    if batting_position <= 8:
        return "lower_middle"
    return "tail"


def fit_km_conditional_expectation(
    scores: np.ndarray | list[int],
    dismissed: np.ndarray | list[bool],
    *,
    max_additional_cap: float = 120.0,
) -> dict[int, float]:
    """Fit right-censored Kaplan-Meier survival curve S(r) = P(R > r) and return E[R | R >= r0].

    Parameters
    ----------
    scores: 1D integer array of innings runs (>= 0)
    dismissed: 1D boolean array (True = observed dismissal, False = right-censored not out)
    max_additional_cap: Upper cap on expected additional runs when tail S(r0) is tiny.
    """
    scores_arr = np.asarray(scores, dtype=np.int64)
    dismissed_arr = np.asarray(dismissed, dtype=bool)
    if len(scores_arr) == 0:
        return {}

    max_score = int(np.max(scores_arr))
    # Count at-risk, dismissals, and total endings at each integer run 0..max_score
    total_at_r = np.bincount(scores_arr, minlength=max_score + 1)
    events_at_r = np.bincount(scores_arr[dismissed_arr], minlength=max_score + 1)

    # Number at risk just before score r: everyone who reached at least r
    at_risk = np.cumsum(total_at_r[::-1])[::-1].astype(np.float64)

    # Product-limit survival S(r) = P(R > r)
    with np.errstate(divide="ignore", invalid="ignore"):
        hazard = np.where(at_risk > 0, events_at_r / at_risk, 0.0)
    surv = np.cumprod(1.0 - hazard)

    # Expected additional runs given R >= r0: sum_{u=r0}^{max_score} S(u) / S_prev(r0)
    # where S_prev(r0) = 1.0 if r0 == 0 else S(r0 - 1)
    tail_area = np.cumsum(surv[::-1])[::-1]

    result: dict[int, float] = {}
    for r0 in range(max_score + 1):
        s_prev = 1.0 if r0 == 0 else float(surv[r0 - 1])
        exp_add = 0.0 if s_prev <= 1e-6 else min(float(tail_area[r0] / s_prev), max_additional_cap)
        result[r0] = round(float(r0) + exp_add, 2)
    return result


def build_km_lookup_rows(conn: duckdb.DuckDBPyConnection) -> list[tuple[str, str, str, int, float]]:
    """Fit KM survival expectations across all (format, gender, pos_bucket) strata in DuckDB."""
    rows = conn.execute(
        """
        SELECT m.format, m.gender, b.batting_position, b.runs, b.is_dismissed
        FROM innings_batting b
        JOIN matches m ON b.match_id = m.match_id
        WHERE NOT b.did_not_bat
          AND b.batting_position BETWEEN 1 AND 11
          AND b.runs >= 0
        """
    ).fetchall()

    grouped: dict[tuple[str, str, str], tuple[list[int], list[bool]]] = defaultdict(
        lambda: ([], [])
    )
    for fmt, gender, pos, runs, is_dis in rows:
        key = (str(fmt), str(gender), position_bucket(int(pos)))
        grouped[key][0].append(int(runs))
        grouped[key][1].append(bool(is_dis))

    out: list[tuple[str, str, str, int, float]] = []
    for (fmt, gender, bucket), (sc_list, dis_list) in grouped.items():
        cap = 110.0 if fmt in {"TEST", "FC"} else (65.0 if fmt in {"ODI", "LIST_A"} else 40.0)
        curve = fit_km_conditional_expectation(
            np.asarray(sc_list, dtype=np.int64),
            np.asarray(dis_list, dtype=bool),
            max_additional_cap=cap,
        )
        for r0, exp_r in curve.items():
            out.append((fmt, gender, bucket, r0, exp_r))
    return out
