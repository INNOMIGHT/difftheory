"""Non-causal, unverified history inspection to guide prospective data collection."""
from __future__ import annotations

from sqlalchemy import func, select

from .db import Match, Player, PlayerMatch, RankObservation


def eligible_refresh_ids(session, *, limit: int, minimum_matches: int = 60) -> list[int]:
    if limit < 1 or minimum_matches < 1:
        raise ValueError("limit and minimum_matches must be positive")
    query = (
        select(Player.id)
        .join(PlayerMatch, PlayerMatch.player_id == Player.id)
        .group_by(Player.id)
        .having(func.count(PlayerMatch.match_id) >= minimum_matches)
        .order_by(Player.id)
        .limit(limit)
    )
    return [int(i) for i in session.scalars(query)]


def latest_stored_match_id(session, player_id: int) -> str | None:
    return session.scalar(
        select(Match.match_id)
        .join(PlayerMatch, PlayerMatch.match_id == Match.match_id)
        .where(PlayerMatch.player_id == player_id, Match.queue_id == 420)
        .order_by(Match.start_at.desc(), Match.match_id.desc())
        .limit(1)
    )


def latest_rank_observation(session, player_id: int) -> RankObservation | None:
    return session.scalar(
        select(RankObservation)
        .where(RankObservation.player_id == player_id)
        .order_by(RankObservation.observed_at.desc(), RankObservation.id.desc())
        .limit(1)
    )


def should_capture_rank(*, last_snapshot_match_id: str | None, current_match_id: str | None, has_snapshot: bool, force: bool = False) -> bool:
    """A changed latest match suggests a useful NEW snapshot; never verifies a boundary."""
    return force or not has_snapshot or (current_match_id is not None and current_match_id != last_snapshot_match_id)


def rank_history_rows(session, player_id: int) -> list[dict]:
    observations = session.scalars(
        select(RankObservation)
        .where(RankObservation.player_id == player_id)
        .order_by(RankObservation.observed_at, RankObservation.id)
    ).all()
    return [{
        "observed_at": obj.observed_at.isoformat(),
        "tier": obj.tier,
        "division": obj.division,
        "lp": obj.league_points,
        "wins": obj.ranked_wins,
        "losses": obj.ranked_losses,
        "latest_visible_match_id": obj.latest_ranked_match_id,
        "boundary_verified": bool(obj.boundary_verified),
    } for obj in observations]
