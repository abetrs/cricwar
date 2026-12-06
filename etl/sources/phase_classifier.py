"""Shared format-aware phase of play classifier for ball-by-ball deliveries."""

from __future__ import annotations


def classify_phase(fmt: str, over_number: int, *, is_super_over: bool = False) -> str:
    """Classify a 0-indexed over_number into a canonical phase of play.

    - Super Over: 'super_over'
    - T20I / FRANCHISE_T20 / OTHER_T20:
        overs 0..5 -> 'powerplay', 6..14 -> 'middle', 15+ -> 'death'
    - ODI / LIST_A:
        overs 0..9 -> 'powerplay', 10..39 -> 'middle', 40+ -> 'death'
    - TEST / FC:
        overs 0..19 -> 'new_ball', 20..79 -> 'old_ball', 80+ -> 'post_80'
    """
    if is_super_over:
        return "super_over"

    upper = fmt.upper()
    if upper in {"T20I", "FRANCHISE_T20", "OTHER_T20"}:
        if over_number <= 5:
            return "powerplay"
        if over_number <= 14:
            return "middle"
        return "death"

    if upper in {"ODI", "LIST_A"}:
        if over_number <= 9:
            return "powerplay"
        if over_number <= 39:
            return "middle"
        return "death"

    # TEST / FC
    if over_number <= 19:
        return "new_ball"
    if over_number <= 79:
        return "old_ball"
    return "post_80"
