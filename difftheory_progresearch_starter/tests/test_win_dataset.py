from datetime import datetime, timezone, timedelta
from types import SimpleNamespace

from progression_research.win_dataset import (
    WinWindow, wins_in_future, windows_for_player,
)
from progression_research.win_training import (
    feature_groups, player_disjoint_match_guarded_split,
)


def build_rows(n=100):
    rows = []
    for j in range(n):
        features = {
            "win": j % 2 == 0,
            "cs_per_min": float(5 + (j % 5)),
            "gold_per_min": 400.0 + j,
            "kda": 2.0,
            "kills": 5,
            "deaths": 3,
            "assists": 7,
            "position": "MIDDLE",
            "champion": "Ahri",
        }
        rows.append(SimpleNamespace(
            match_id=f"M{j}",
            start_at=datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(hours=j),
            features=features,
        ))
    return rows


def test_future_win_target_boundary():
    rows = [{"win": True} for _ in range(15)] + [{"win": False} for _ in range(15)]
    assert wins_in_future(rows) == 15
    rows[15]["win"] = True
    assert wins_in_future(rows) == 16


def test_windows_exact_counts_and_past_only_features():
    rows = build_rows()
    windows, skipped = windows_for_player(11, rows, stride=10)
    assert len(windows) == 5
    assert not skipped
    assert [w.end_position for w in windows] == [30, 40, 50, 60, 70]
    assert windows[0].future_wins == 15
    past_features = dict(windows[0].features)
    # Changing a future non-win feature must not influence the historical features.
    rows[40].features["cs_per_min"] = 10000000
    more_windows, _ = windows_for_player(11, rows, stride=10)
    assert more_windows[0].features == past_features
    assert more_windows[0].future_wins == windows[0].future_wins


def test_future_missing_win_skips_window():
    rows = build_rows(60)
    del rows[40].features["win"]
    windows, skipped = windows_for_player(11, rows)
    assert not windows
    assert skipped["invalid_future_labels_or_features"] == 1


def test_shared_match_protection_and_player_disjoint():
    # Six players, one full window each, shared seed game across 2 players.
    rows = []
    for pid in range(1, 11):
        all_ids = frozenset({f"{pid}:m{x}" for x in range(60)})
        features = {"past_30_win_rate": 0.5, "cs_per_min_mean": 5.0, "cs_per_min_slope": 0.1}
        if pid in (1, 2):
            all_ids = all_ids | frozenset({"shared_match"})
        rows.append(WinWindow(
            player_id=pid, end_position=30, history_end_utc="t", future_end_utc="u",
            features=features, future_wins=16 if pid % 2 else 14,
            past_match_ids=all_ids, future_match_ids=frozenset(),
        ))
    train, test, meta = player_disjoint_match_guarded_split(rows, seed=42)
    assert {x.player_id for x in train}.isdisjoint({x.player_id for x in test})
    assert set().union(*(x.all_match_ids for x in train)).isdisjoint(
        set().union(*(x.all_match_ids for x in test))
    )
    assert meta["cross_split_shared_match_ids_after_filter"] == 0
    assert feature_groups(rows)["win_history_only"] == ["past_30_win_rate"]
