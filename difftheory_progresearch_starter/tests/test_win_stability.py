"""Small deterministic tests; no network or research database."""
from __future__ import annotations

import json

import numpy as np

from progression_research.win_dataset import WinWindow
from progression_research.win_stability import _describe, run_win_stability


def test_descriptive_summary():
    assert _describe([])['median'] is None
    result = _describe([0.1, 0.2, 0.4])
    assert result['n'] == 3
    assert abs(result['median'] - 0.2) < 1e-12


def test_repeated_group_evaluation_outputs_files(tmp_path):
    windows = []
    for player_id in range(1, 13):
        for window_idx in range(2):
            win_count = 18 if ((player_id + window_idx) % 2) else 12
            features = {
                'past_30_win_rate': 0.35 + 0.04 * (player_id % 5),
                'cs_per_min_mean': 4.0 + player_id * 0.12,
                'cs_per_min_median': 4.1 + player_id * 0.10,
                'cs_per_min_std': 0.5 + 0.01 * window_idx,
                'cs_per_min_slope': (-0.02 if player_id % 2 else 0.04) + 0.005 * window_idx,
                'cs_per_min_recent_minus_older': -0.3 if player_id % 2 else 0.4,
            }
            windows.append(WinWindow(
                player_id=player_id, end_position=30 + 10 * window_idx,
                history_end_utc='2026-10-01', future_end_utc='2026-10-20',
                features=features, future_wins=win_count,
                past_match_ids=frozenset({f'{player_id}:past:{window_idx}'}),
                future_match_ids=frozenset({f'{player_id}:future:{window_idx}'}),
            ))
    report, path = run_win_stability(windows, n_splits=3, output_dir=str(tmp_path))
    assert path.exists()
    assert (tmp_path / 'per_split_metrics.csv').exists()
    assert json.loads(path.read_text())['requested_splits'] == 3
    assert report['completed_splits'] >= 1
    assert report['model_summary']['logistic_longitudinal']['roc_auc']['n'] >= 1
    assert report['paired_comparison']['longitudinal_auc_greater_than_static_splits'] >= 0
    assert 'NOT_RANK_PROGRESSION' in report['experiment']
