"""Read-only quality and readiness audit for the independent progression study.

This is NOT a dataset or label builder. Past-feature windows remain candidates
until continuity and historical rank boundaries have been verified.
"""
from __future__ import annotations

import json
import math
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select

from .db import Match, Player, PlayerMatch, RankObservation, get_session_factory
from .longitudinal import METRICS, candidate_window_end_positions


def has_valid_past_features(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    if not isinstance(value.get("win"), bool):
        return False
    for key in METRICS:
        val = value.get(key)
        if val is None or isinstance(val, bool):
            return False
        try:
            number = float(val)
        except (TypeError, ValueError, OverflowError):
            return False
        if not math.isfinite(number):
            return False
    return True


def inspect_match_rows(rows: list, stride: int = 10) -> dict:
    """Rows must be chronological: (match_id, start_at, end_at, features).

    Note: Checking timestamps doesn't prove that no ranked matches are missing.
    """
    if stride < 1:
        raise ValueError("stride must be positive")
    count = len(rows)
    invalid_feature_count = 0
    missing_start_count = 0
    missing_end_count = 0
    invalid_time_order_count = 0
    feature_versions = Counter()
    for row in rows:
        if row.start_at is None:
            missing_start_count += 1
        if row.end_at is None:
            missing_end_count += 1
        if (row.start_at is not None and row.end_at is not None
                and row.end_at < row.start_at):
            invalid_time_order_count += 1
        if not has_valid_past_features(row.features):
            invalid_feature_count += 1
        version = row.features.get("feature_version") if isinstance(row.features, dict) else None
        feature_versions[str(version or "MISSING")] += 1

    previewable = 0
    for end_pos in candidate_window_end_positions(count, stride):
        past = rows[end_pos - 30:end_pos]
        future = rows[end_pos:end_pos + 30]
        # Future gameplay feature values are never accessed here.
        if (all(r.start_at is not None and has_valid_past_features(r.features) for r in past)
                and all(r.start_at is not None for r in future)):
            previewable += 1
    timestamps = [row.start_at for row in rows if row.start_at is not None]
    result = {
        "stored_ranked_matches": count,
        "has_60_stored_matches": count >= 60,
        "missing_match_start": missing_start_count,
        "missing_match_end": missing_end_count,
        "invalid_match_time_order": invalid_time_order_count,
        "invalid_past_feature_rows": invalid_feature_count,
        "feature_versions": dict(sorted(feature_versions.items())),
        "candidate_30_30_windows_by_count": len(candidate_window_end_positions(count, stride)),
        "previewable_feature_windows": previewable,
        "earliest_stored_game_start": min(timestamps).isoformat() if timestamps else None,
        "latest_stored_game_start": max(timestamps).isoformat() if timestamps else None,
        "ranked_history_complete_verified": False,
        "warning": "Stored-match order is not proof of consecutive ranked-match history.",
    }
    return result


def build_report(*, player_id: int | None = None, stride: int = 10) -> dict:
    factory = get_session_factory()
    with factory() as session:
        query = select(Player.id).order_by(Player.id)
        if player_id is not None:
            query = query.where(Player.id == player_id)
        ids = list(session.scalars(query))
        if player_id is not None and not ids:
            raise ValueError(f"No research player with ID {player_id}")
        players = []
        for pid in ids:
            rows = session.execute(
                select(Match.match_id, Match.start_at, Match.end_at, PlayerMatch.features)
                .join(PlayerMatch, PlayerMatch.match_id == Match.match_id)
                .where(PlayerMatch.player_id == pid, Match.queue_id == 420)
                .order_by(Match.start_at, Match.match_id)
            ).all()
            observations = list(session.scalars(
                select(RankObservation)
                .where(RankObservation.player_id == pid)
                .order_by(RankObservation.observed_at)
            ))
            assessment = inspect_match_rows(rows, stride)
            assessment.update({
                "research_player_id": int(pid),
                "rank_observations": len(observations),
                "explicitly_verified_rank_boundaries": sum(bool(o.boundary_verified) for o in observations),
                "first_rank_observed_at": observations[0].observed_at.isoformat() if observations else None,
                "last_rank_observed_at": observations[-1].observed_at.isoformat() if observations else None,
                "validated_progression_labels": 0,
            })
            players.append(assessment)

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "audit_version": "0.3",
        "observation_matches": 30,
        "future_matches": 30,
        "stride": stride,
        "scope_player_id": player_id,
        "summary": {
            "players_audited": len(players),
            "players_with_60_plus_stored_matches": sum(p["has_60_stored_matches"] for p in players),
            "candidate_windows_by_count": sum(p["candidate_30_30_windows_by_count"] for p in players),
            "previewable_feature_windows": sum(p["previewable_feature_windows"] for p in players),
            "rank_observations": sum(p["rank_observations"] for p in players),
            "explicitly_verified_rank_boundaries": sum(p["explicitly_verified_rank_boundaries"] for p in players),
            "validated_progression_labels": 0,
            "warning": "No progression-label verification/generation implemented yet; zero is an implementation status, not a scientific estimate.",
        },
        "players": players,
    }


def write_report(report: dict, output: str) -> Path:
    path = Path(output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return path.resolve()
