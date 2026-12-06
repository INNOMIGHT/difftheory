import pytest
from progression_research.longitudinal import (
    build_longitudinal_features, candidate_window_end_positions
)


def fixture_matches():
    return [dict(
        cs_per_min=float(j), gold_per_min=400.0 + j,
        kda=2.0, kills=3, deaths=5, assists=4,
        win=(j % 2 == 0), position="MIDDLE", champion="Ahri"
    ) for j in range(1, 31)]


def test_100_games_generate_5_full_pairs_with_stride_10():
    assert candidate_window_end_positions(100, 10) == [30, 40, 50, 60, 70]


def test_100_games_generate_71_pairs_with_stride_1():
    assert len(candidate_window_end_positions(100, 1)) == 41  # 100-60+1


def test_60_games_generate_one_pair():
    assert candidate_window_end_positions(60, 10) == [30]


def test_features_from_past_only():
    out = build_longitudinal_features(fixture_matches())
    assert out["cs_per_min_mean"] == 15.5
    assert out["cs_per_min_slope"] == pytest.approx(1.0)
    assert out["cs_per_min_recent_minus_older"] == 20.0
    assert out["past_30_win_rate"] == 0.5
    assert out["dominant_role_fraction"] == 1.0
    assert out["unique_champions"] == 1


def test_29_games_invalid():
    with pytest.raises(ValueError):
        build_longitudinal_features(fixture_matches()[:29])
