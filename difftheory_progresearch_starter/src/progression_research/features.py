from __future__ import annotations

from datetime import datetime, timezone


def millis_to_datetime(value):
    if value is None:
        return None
    return datetime.fromtimestamp(int(value) / 1000, timezone.utc)


def extract_player_features(match_payload: dict, puuid: str) -> dict:
    """Starter metrics only. Replace/extend with audited DiffTheory feature definitions."""
    info = match_payload["info"]
    participants = [p for p in info.get("participants", []) if p.get("puuid") == puuid]
    if len(participants) != 1:
        raise ValueError("Player not found exactly once in match participants")
    p = participants[0]
    duration_seconds = float(info.get("gameDuration") or 0)
    if duration_seconds <= 0:
        raise ValueError("Invalid match duration")
    minutes = duration_seconds / 60
    kills, deaths, assists = (int(p.get(x) or 0) for x in ("kills", "deaths", "assists"))
    cs = int(p.get("totalMinionsKilled") or 0) + int(p.get("neutralMinionsKilled") or 0)
    return {
        "feature_version": "starter-0.1",
        "cs_per_min": cs / minutes,
        "gold_per_min": float(p.get("goldEarned") or 0) / minutes,
        "kda": (kills + assists) / max(deaths, 1),
        "kills": kills,
        "deaths": deaths,
        "assists": assists,
        "win": bool(p.get("win")),
        "position": p.get("teamPosition") or p.get("individualPosition"),
        "champion": p.get("championName"),
    }
