"""Repeatable, match-graph-based cohort discovery from cached Riot match payloads.

A pilot convenience sample, NOT a representative or rank-stratified random sample.
"""
from __future__ import annotations

import random
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from .db import Match, Player, PlayerMatch


def discover_from_seed_matches(session, *, seed_player_id: int, max_players: int, random_seed: int):
    if max_players < 1:
        raise ValueError("max_players must be positive")
    seed = session.get(Player, seed_player_id)
    if seed is None:
        raise ValueError(f"Unknown seed player ID {seed_player_id}")

    payloads = session.scalars(
        select(Match.payload)
        .join(PlayerMatch, PlayerMatch.match_id == Match.match_id)
        .where(PlayerMatch.player_id == seed_player_id, Match.queue_id == 420)
    ).all()

    candidates = set()
    for payload in payloads:
        info = payload.get("info", {})
        if info.get("queueId") != 420:
            continue
        # Do not assign an EUW platform to someone from another platform.
        if str(info.get("platformId") or "").upper() != seed.platform:
            continue
        for participant in info.get("participants", []):
            puuid = participant.get("puuid")
            if isinstance(puuid, str) and puuid and puuid != seed.puuid:
                candidates.add(puuid)

    existing_puuids = set(session.scalars(select(Player.puuid)).all())
    available = sorted(candidates - existing_puuids)
    sample = random.Random(random_seed).sample(available, k=min(max_players, len(available)))

    for puuid in sample:
        session.execute(
            insert(Player).values(
                puuid=puuid,
                platform=seed.platform,
                regional_route=seed.regional_route,
                cohort_source="match_graph",
            ).on_conflict_do_nothing(index_elements=[Player.puuid])
        )
    session.flush()
    new_rows = session.execute(
        select(Player.id, Player.puuid)
        .where(Player.puuid.in_(sample))
        .order_by(Player.id)
    ).all() if sample else []
    return {
        "seed_matches": len(payloads),
        "distinct_candidate_puuids": len(candidates),
        "already_registered_candidates": len(candidates & existing_puuids),
        "registered": [(int(player_id), puuid) for player_id, puuid in new_rows],
        "sampling_seed": random_seed,
    }
