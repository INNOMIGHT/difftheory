from collections import namedtuple
from datetime import datetime, timedelta, timezone

from progression_research.quality import has_valid_past_features, inspect_match_rows

Row = namedtuple("Row", ["match_id", "start_at", "end_at", "features"])


def features():
    return dict(feature_version="starter-0.1", win=True, cs_per_min=5.3,
                gold_per_min=350, kda=2.5, kills=4, deaths=2, assists=1)


def rows(count=100):
    date = datetime(2026, 1, 1, tzinfo=timezone.utc)
    return [Row(str(i), date + timedelta(days=i), date + timedelta(days=i, minutes=30), features())
            for i in range(count)]


def test_feature_validation():
    assert has_valid_past_features(features())
    bad = features()
    bad["kda"] = float("nan")
    assert not has_valid_past_features(bad)
    bad = features()
    bad.pop("win")
    assert not has_valid_past_features(bad)


def test_count_and_preview_window():
    result = inspect_match_rows(rows(100), 10)
    assert result["stored_ranked_matches"] == 100
    assert result["candidate_30_30_windows_by_count"] == 5
    assert result["previewable_feature_windows"] == 5
    assert result["ranked_history_complete_verified"] is False


def test_bad_features_affect_past_windows_only():
    data = rows(60)
    data[0] = data[0]._replace(features={"win": True})
    result = inspect_match_rows(data, 10)
    assert result["invalid_past_feature_rows"] == 1
    assert result["candidate_30_30_windows_by_count"] == 1
    assert result["previewable_feature_windows"] == 0


def test_future_features_not_used_for_preview():
    data = rows(60)
    data[50] = data[50]._replace(features={"bad": True})
    result = inspect_match_rows(data, 10)
    assert result["previewable_feature_windows"] == 1


def test_needs_60_games():
    result = inspect_match_rows(rows(59), 10)
    assert not result["has_60_stored_matches"]
    assert result["previewable_feature_windows"] == 0
