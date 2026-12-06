"""Repeated *descriptive* out-of-player validation for auxiliary future-win labels.

Uses disjoint players and removes training windows sharing match IDs with tests.
These repetitions are not independent observations or a statistical confidence interval.
No hyperparameter selection or final-paper rank progression result is produced.
"""
from __future__ import annotations

import csv
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from statistics import median

import numpy as np
import pandas as pd
from sklearn.dummy import DummyClassifier
from sklearn.ensemble import HistGradientBoostingClassifier, RandomForestClassifier
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from .win_training import (
    feature_groups,
    player_disjoint_match_guarded_split,
    evaluate_probabilities,
)
from .win_dataset import WinWindow


MODEL_NAMES = (
    'dummy_prior',
    'logistic_win_history',
    'logistic_static',
    'logistic_longitudinal',
    'random_forest_longitudinal',
    'hist_gradient_boosting_longitudinal',
)


def model_specifications(groups: dict[str, list[str]], seed: int) -> dict:
    return {
        'dummy_prior': (DummyClassifier(strategy='prior'), groups['win_history_only']),
        'logistic_win_history': (
            make_pipeline(SimpleImputer(strategy='median'), StandardScaler(),
                          LogisticRegression(max_iter=2000, class_weight='balanced', random_state=seed)),
            groups['win_history_only'],
        ),
        'logistic_static': (
            make_pipeline(SimpleImputer(strategy='median'), StandardScaler(),
                          LogisticRegression(max_iter=2000, class_weight='balanced', random_state=seed)),
            groups['static_gameplay'],
        ),
        'logistic_longitudinal': (
            make_pipeline(SimpleImputer(strategy='median'), StandardScaler(),
                          LogisticRegression(max_iter=2000, class_weight='balanced', random_state=seed)),
            groups['longitudinal_gameplay'],
        ),
        'random_forest_longitudinal': (
            make_pipeline(SimpleImputer(strategy='median'),
                          RandomForestClassifier(n_estimators=200, min_samples_leaf=2,
                              class_weight='balanced_subsample', random_state=seed, n_jobs=-1)),
            groups['longitudinal_gameplay'],
        ),
        'hist_gradient_boosting_longitudinal': (
            make_pipeline(SimpleImputer(strategy='median'),
                          HistGradientBoostingClassifier(max_iter=100, l2_regularization=1.0,
                                                         random_state=seed)),
            groups['longitudinal_gameplay'],
        ),
    }


def _describe(values: list[float]) -> dict[str, float | int | None]:
    if not values:
        return {'n': 0, 'median': None, 'min': None, 'max': None, 'p10': None, 'p90': None}
    arr = np.array(values, dtype=float)
    return {
        'n': len(values),
        'median': float(np.median(arr)),
        'min': float(np.min(arr)),
        'max': float(np.max(arr)),
        'p10': float(np.percentile(arr, 10)),
        'p90': float(np.percentile(arr, 90)),
    }


def run_win_stability(
    windows: list[WinWindow], *, n_splits: int = 20, seed_start: int = 42,
    output_dir: str = 'research/reports/win_stability',
) -> tuple[dict, Path]:
    """Re-run fixed models on several deterministic player-disjoint holdouts.

    Never reuse test windows for training or fitting transformations. Do not
    interpret spread across these correlated splits as a confidence interval.
    """
    if n_splits < 1 or n_splits > 200:
        raise ValueError('n_splits must be between 1 and 200')
    groups = feature_groups(windows)
    attempted: list[dict] = []
    results: list[dict] = []
    for seed in range(seed_start, seed_start + n_splits):
        try:
            train, test, split = player_disjoint_match_guarded_split(windows, seed=seed)
        except ValueError as exc:
            attempted.append({'seed': seed, 'status': 'skipped', 'reason': str(exc)})
            continue
        y_train = np.array([w.target for w in train], dtype=int)
        y_test = np.array([w.target for w in test], dtype=int)
        if len(set(y_train)) != 2 or len(set(y_test)) != 2:
            attempted.append({
                'seed': seed, 'status': 'skipped',
                'reason': f'need both labels in train and test; train={dict(Counter(y_train))}, test={dict(Counter(y_test))}',
            })
            continue
        x_train = pd.DataFrame([w.features for w in train])
        x_test = pd.DataFrame([w.features for w in test])
        split_scores: dict[str, dict] = {}
        for name, (model, columns) in model_specifications(groups, seed).items():
            try:
                model.fit(x_train[columns], y_train)
                probabilities = model.predict_proba(x_test[columns])[:, list(model.classes_).index(1)]
                split_scores[name] = evaluate_probabilities(y_test, probabilities)
            except (ValueError, TypeError) as exc:
                # Keep the split for diagnostics, but exclude it from *paired* comparisons.
                split_scores[name] = {'error': str(exc)}
        if any('error' in result for result in split_scores.values()):
            attempted.append({'seed': seed, 'status': 'skipped', 'reason': 'model training failure',
                              'models': split_scores})
            continue
        attempted.append({'seed': seed, 'status': 'evaluated'})
        results.append({'seed': seed, 'split': split, 'models': split_scores})

    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    rows = []
    for result in results:
        for model_name in MODEL_NAMES:
            metric = result['models'][model_name]
            rows.append({
                'seed': result['seed'],
                'model': model_name,
                'train_players': result['split']['train_players'],
                'test_players': result['split']['test_players'],
                'train_windows': result['split']['train_windows'],
                'test_windows': result['split']['test_windows'],
                'test_positive_windows': metric['test_positives'],
                'removed_shared_match_windows': result['split']['train_windows_removed_due_to_cross_split_shared_match_ids'],
                'roc_auc': metric['roc_auc'],
                'balanced_accuracy': metric['balanced_accuracy'],
                'f1': metric['f1'],
                'brier_score': metric['brier_score'],
            })
    csv_path = out / 'per_split_metrics.csv'
    columns = [
        'seed', 'model', 'train_players', 'test_players', 'train_windows', 'test_windows',
        'test_positive_windows', 'removed_shared_match_windows',
        'roc_auc', 'balanced_accuracy', 'f1', 'brier_score',
    ]
    with csv_path.open('w', encoding='utf-8', newline='') as fp:
        writer = csv.DictWriter(fp, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)

    summary = {}
    for name in MODEL_NAMES:
        evaluations = [result['models'][name] for result in results]
        summary[name] = {
            'roc_auc': _describe([v['roc_auc'] for v in evaluations]),
            'balanced_accuracy': _describe([v['balanced_accuracy'] for v in evaluations]),
            'f1': _describe([v['f1'] for v in evaluations]),
            'brier_score': _describe([v['brier_score'] for v in evaluations]),
        }
    diffs = [
        result['models']['logistic_longitudinal']['roc_auc'] - result['models']['logistic_static']['roc_auc']
        for result in results
    ]
    comparisons = {
        'longitudinal_minus_static_logistic_auc': _describe(diffs),
        'longitudinal_auc_greater_than_static_splits': sum(v > 0 for v in diffs),
        'longitudinal_auc_equal_to_static_splits': sum(v == 0 for v in diffs),
        'longitudinal_auc_less_than_static_splits': sum(v < 0 for v in diffs),
    }
    report = {
        'generated_at_utc': datetime.now(timezone.utc).isoformat(),
        'experiment': 'AUXILIARY_FUTURE_WIN_MAJORITY__NOT_RANK_PROGRESSION',
        'requested_splits': n_splits,
        'completed_splits': len(results),
        'seed_start': seed_start,
        'attempts': attempted,
        'model_summary': summary,
        'paired_comparison': comparisons,
        'limitations': [
            'This is a descriptive stability check over correlated random splits, NOT a confidence interval, significance test or nested CV.',
            'Same-player 30/30 windows overlap heavily within a split.',
            'Ranked match history may be incomplete; labels use next 30 STORED ranked matches, NOT verified consecutive matches.',
            'The match-graph sampled cohort is biased and small. No rank or skill progression labels are used.',
            'Models and hyperparameters were fixed before computing these summaries; do not tune on this evaluation.',
        ],
    }
    report_path = out / 'stability.json'
    report_path.write_text(json.dumps(report, indent=2), encoding='utf-8')
    return report, report_path.resolve()
