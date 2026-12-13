"""Deciding whether a join between two clean tables is safe, from counts the database computes."""
from __future__ import annotations

SAFE_MATCH_RATE = 0.95


def join_kind(left_unique: bool, right_unique: bool) -> str:
    if left_unique and right_unique:
        return "one_to_one"
    if right_unique:
        return "many_to_one"
    if left_unique:
        return "one_to_many"
    return "many_to_many"


def join_decision(match_rate: float, double_counts: bool) -> str:
    """A join that can count a left row twice is never safe, however well it matches."""
    return "safe" if not double_counts and match_rate >= SAFE_MATCH_RATE else "unsafe"
