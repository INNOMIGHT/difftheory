"""Paper 1 feature-only previews. Future window is NEVER used as model input.

This module deliberately DOES NOT generate progression labels, because historical
rank endpoints must be independently verified.
"""
from __future__ import annotations

from collections import Counter
from statistics import mean, median, stdev
import math

METRICS = ("cs_per_min", "gold_per_min", "kda", "kills", "deaths", "assists")
OBSERVATION_GAMES = 30
FUTURE_GAMES = 30


def _numeric(features: dict, name: str) -> float:
    value = features.get(name)
    if value is None or isinstance(value, bool):
        raise ValueError(f"Missing or invalid feature {name!r}")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"Non-finite feature {name!r}")
    return result


def _slope(values: list[float]) -> float:
    count = len(values)
    positions = list(range(1, count + 1))
    xm = mean(positions)
    ym = mean(values)
    denominator = sum((j - xm) ** 2 for j in positions)
    return sum((j - xm) * (y - ym) for j, y in zip(positions, values)) / denominator


def build_longitudinal_features(match_features: list[dict]) -> dict[str, float | int]:
    """Summarize exactly 30 chronologically ordered match feature dictionaries."""
    if len(match_features) != OBSERVATION_GAMES:
        raise ValueError("Exactly 30 historical match records are required")

    result: dict[str, float | int] = {}
    for metric in METRICS:
        values = [_numeric(row, metric) for row in match_features]
        result[f"{metric}_mean"] = mean(values)
        result[f"{metric}_median"] = median(values)
        result[f"{metric}_std"] = stdev(values)
        result[f"{metric}_slope"] = _slope(values)
        result[f"{metric}_recent_minus_older"] = mean(values[-10:]) - mean(values[:10])

    wins = [row.get("win") for row in match_features]
    if any(not isinstance(w, bool) for w in wins):
        raise ValueError("All 30 games require a known win/loss result")
    result["past_30_win_rate"] = sum(wins) / OBSERVATION_GAMES

    roles = [str(row.get("position") or "UNKNOWN").upper() for row in match_features]
    champions = [str(row.get("champion") or "UNKNOWN") for row in match_features]
    role_counts = Counter(roles)
    result["observed_role_count"] = len(role_counts)
    result["dominant_role_fraction"] = max(role_counts.values()) / OBSERVATION_GAMES
    result["unique_champions"] = len(set(champions))
    return result


def candidate_window_end_positions(total_matches: int, stride: int = 10) -> list[int]:
    """One-based ending positions; each must have 30 earlier and 30 later games."""
    if stride < 1:
        raise ValueError("stride must be positive")
    return list(range(OBSERVATION_GAMES, total_matches - FUTURE_GAMES + 1, stride))
