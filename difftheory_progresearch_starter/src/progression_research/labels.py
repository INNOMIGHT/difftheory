"""Strict divisional progression labels; no inferred historical ranks."""
from __future__ import annotations

DIVISIONAL_TIERS = ("IRON", "BRONZE", "SILVER", "GOLD", "PLATINUM", "EMERALD", "DIAMOND")
DIVISIONS = {"IV": 0, "III": 1, "II": 2, "I": 3}


def ordinal_rank(tier: str, division: str) -> int:
    tier = tier.upper()
    division = division.upper()
    if tier not in DIVISIONAL_TIERS or division not in DIVISIONS:
        raise ValueError(f"Non-divisional or invalid rank: {tier} {division}")
    return 4 * DIVISIONAL_TIERS.index(tier) + DIVISIONS[division]


def progression_label(start_rank: tuple[str, str], end_rank: tuple[str]) -> int:
    """Only call when rank endpoints are independently verified and comparable."""
    return int(ordinal_rank(*end_rank) - ordinal_rank(*start_rank) >= 1)
