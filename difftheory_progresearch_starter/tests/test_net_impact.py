from __future__ import annotations

import copy
import pytest

from progression_research.net_impact import compute_match_net_impact


def fixture_payloads():
    match = {
        "metadata": {"matchId": "EUW1_12345"},
        "info": {
            "queueId": 420,
            "participants": [
                {"participantId": n, "teamId": 100 if n <= 5 else 200,
                 "puuid": f"p{n}", "championName": f"Champion{n}", "teamPosition": "MIDDLE"}
                for n in range(1, 11)
            ],
        },
    }
    frames = []
    for ts in (0, 60_000, 120_000, 180_000):
        events = []
        if ts == 120_000:
            events = [
                {"type": "CHAMPION_KILL", "timestamp": 65_000,
                 "killerId": 1, "victimId": 6,
                 "assistingParticipantIds": [2]},
                {"type": "ELITE_MONSTER_KILL", "timestamp": 90_000,
                 "killerTeamId": 100, "monsterType": "DRAGON", "monsterSubType": "FIRE_DRAGON"},
            ]
        frames.append({
            "timestamp": ts,
            "participantFrames": {
                str(n): {"participantId": n, "totalGold": 1000,
                         "level": 2, "xp": 110, "minionsKilled": 10,
                         "jungleMinionsKilled": 0,
                         "position": {"x": 300*n, "y": 400}}
                for n in range(1, 11)
            },
            "events": events,
        })
    timeline = {"metadata": {"matchId": "EUW1_12345"}, "info": {"frames": frames}}
    return match, timeline


def test_exact_original_impact_components():
    match, timeline = fixture_payloads()
    result = compute_match_net_impact(match, timeline)
    assert len(result["participants"]) == 10
    player1, player2 = result["participants"][0:2]
    victim = result["participants"][5]
    assert player1["positive_moment_count"] == 1
    assert player1["positive_impact_total"] == 4  # kill + objective
    assert player2["positive_impact_total"] == 3  # assist + objective
    assert victim["negative_moment_count"] == 1
    assert victim["negative_impact_total"] >= 1
    assert player1["net_impact"] == 4
    assert victim["net_impact"] < 0


def test_rejects_mismatched_match_and_timeline():
    match, timeline = fixture_payloads()
    timeline["metadata"]["matchId"] = "EUW1_65432"
    with pytest.raises(ValueError, match="mismatch"):
        compute_match_net_impact(match, timeline)


def test_rejects_missing_timeline_frames():
    match, timeline = fixture_payloads()
    timeline["info"]["frames"] = []
    with pytest.raises(ValueError, match="no frames"):
        compute_match_net_impact(match, timeline)


def test_rejects_other_queues():
    match, timeline = fixture_payloads()
    match["info"]["queueId"] = 440
    with pytest.raises(ValueError, match="420"):
        compute_match_net_impact(match, timeline)
