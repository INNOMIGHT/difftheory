from datetime import datetime, timezone, timedelta

from progression_research.team_readiness import (
    pre_match_history_rows, summarize_coverage, summarize_player_features
)


def match(number, stamp=None):
    return (f"EUW1_{number}", stamp or datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(hours=number), {
        "info": {"queueId": 420, "platformId": "EUW1", "participants": [
            {"puuid": f"p{k}", "teamId": 100 if k < 5 else 200} for k in range(10)
        ]}
    })


def test_coverage_uses_only_previous_games():
    rows = pre_match_history_rows([match(1), match(2), match(3)], known_puuids={"p0"}, min_history=2, target_history=3)
    assert len(rows) == 3
    assert [r["focal_past_stored"] for r in rows] == [0, 1, 2]
    assert [r["all_ten_ge_min"] for r in rows] == [0, 0, 1]
    assert [r["all_ten_ge_target"] for r in rows] == [0, 0, 0]


def test_same_timestamp_no_cross_match_leakage():
    stamp = datetime(2026, 1, 1, tzinfo=timezone.utc)
    rows = pre_match_history_rows([match(1, stamp), match(2, stamp)], known_puuids={"p0"})
    assert len(rows) == 2
    assert all(r["focal_past_stored"] == 0 for r in rows)


def test_no_unverified_team_labels_generated():
    r = summarize_coverage([], n_matches=0, n_players=0, min_history=20, target_history=50)
    assert r["team_good_bad_labels_generated"] is False
    assert r["skill_scores_calibrated"] is False


def test_player_summary_only_uses_available_history():
    sample = [{"cs_per_min": 6, "gold_per_min": 400, "kda": 3, "kills": 4,
               "deaths": 2, "assists": 5, "position": "MIDDLE", "win": True} for _ in range(20)]
    assert summarize_player_features(sample, history=50, min_history=21) is None
    result = summarize_player_features(sample, history=50, min_history=20)
    assert result["stored_games_used"] == 20
    assert result["cs_per_min_mean"] == 6
    assert result["dominant_role"] == "MIDDLE"
