from progression_research.exploration import summary_of_feature_rows
from progression_research.rank_tracking import should_capture_rank


def test_summarize_repeated_player_windows():
    rows = [
        {"research_player_id": 1, "window_end_position": 30, "history_end_utc": "2026-01-01", "cs_per_min_mean": 5.0},
        {"research_player_id": 1, "window_end_position": 40, "history_end_utc": "2026-01-02", "cs_per_min_mean": 7.0},
        {"research_player_id": 2, "window_end_position": 30, "history_end_utc": "2026-01-03", "cs_per_min_mean": 6.0},
    ]
    report = summary_of_feature_rows(rows)
    assert report["windows"] == 3
    assert report["players"] == 2
    assert report["feature_statistics"]["cs_per_min_mean"]["mean"] == 6


def test_rank_capture_does_not_assert_verification():
    assert not should_capture_rank(last_snapshot_match_id="A", current_match_id="A", has_snapshot=True)
    assert should_capture_rank(last_snapshot_match_id="A", current_match_id="B", has_snapshot=True)
    assert should_capture_rank(last_snapshot_match_id=None, current_match_id="A", has_snapshot=False)
    assert should_capture_rank(last_snapshot_match_id="A", current_match_id="A", has_snapshot=True, force=True)
