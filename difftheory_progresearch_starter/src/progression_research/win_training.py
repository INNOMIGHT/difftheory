"""Pilot future-win baselines with player-disjoint, shared-match-guarded test set.

No rank prediction or causal inference. No tuning on test data.
"""
from __future__ import annotations

import csv
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.dummy import DummyClassifier
from sklearn.ensemble import HistGradientBoostingClassifier, RandomForestClassifier
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    accuracy_score,
    average_precision_score,
    balanced_accuracy_score,
    brier_score_loss,
    f1_score,
    precision_score,
    recall_score,
    roc_auc_score,
)
from sklearn.model_selection import GroupShuffleSplit
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
import joblib

from .win_dataset import WinWindow


META_COLUMNS = {
    "research_player_id", "window_end_position", "history_end_utc", "future_end_utc",
    "future_wins", "future_win_rate", "target_future_majority_wins",
}


def feature_groups(windows: list[WinWindow]) -> dict[str, list[str]]:
    if not windows:
        raise ValueError("No windows found")
    columns = sorted(windows[0].features)
    if any(sorted(w.features) != columns for w in windows):
        raise ValueError("Not all windows share the same feature set")
    static_suffixes = ("_mean", "_median")
    static_other = {"past_30_win_rate", "dominant_role_fraction", "observed_role_count", "unique_champions"}
    static = [c for c in columns if c.endswith(static_suffixes) or c in static_other]
    return {
        "win_history_only": ["past_30_win_rate"],
        "static_gameplay": static,
        "longitudinal_gameplay": columns,
    }


def player_disjoint_match_guarded_split(
    windows: list[WinWindow], *, seed: int = 42, test_fraction: float = 0.25
) -> tuple[list[WinWindow], list[WinWindow], dict]:
    """Pick disjoint players then drop TRAIN windows sharing any TEST match ID.

    Shared train/test match IDs include games in either past or outcome windows.
    This guard can cost many observations with a match-graph-sampled cohort.
    """
    ids = sorted({w.player_id for w in windows})
    if len(ids) < 5:
        raise ValueError("At least 5 distinct players are required for the pilot holdout")
    groups = np.asarray([w.player_id for w in windows], dtype=int)
    train_idx, test_idx = next(GroupShuffleSplit(
        n_splits=1, test_size=test_fraction, random_state=seed
    ).split(np.zeros((len(windows), 1)), groups=groups))
    initial_train = [windows[int(i)] for i in train_idx]
    test = [windows[int(i)] for i in test_idx]
    test_match_ids = set().union(*(w.all_match_ids for w in test))
    train = [w for w in initial_train if not (w.all_match_ids & test_match_ids)]
    dropped = len(initial_train) - len(train)
    if not train:
        raise ValueError(
            "All training windows intersect the test match IDs. "
            "Collect independently sampled players or more match histories."
        )
    assert not ({w.player_id for w in train} & {w.player_id for w in test})
    assert not (set().union(*(w.all_match_ids for w in train)) & test_match_ids)
    report = {
        "strategy": "GroupShuffleSplit(player_id) + remove shared-match training windows",
        "test_fraction_players_requested": test_fraction,
        "seed": seed,
        "train_players": len({w.player_id for w in train}),
        "test_players": len({w.player_id for w in test}),
        "train_windows": len(train),
        "test_windows": len(test),
        "train_windows_removed_due_to_cross_split_shared_match_ids": dropped,
        "cross_split_shared_match_ids_after_filter": 0,
        "warning": "Same-split windows overlap, so samples are not independent; pilot scores are not publication-quality confidence intervals.",
    }
    return train, test, report


def evaluate_probabilities(y_true, p):
    y = np.asarray(y_true, dtype=int)
    prob = np.asarray(p, dtype=float)
    pred = (prob >= 0.5).astype(int)
    scores = {
        "test_windows": int(len(y)),
        "test_positives": int(sum(y)),
        "accuracy": float(accuracy_score(y, pred)),
        "balanced_accuracy": float(balanced_accuracy_score(y, pred)),
        "f1": float(f1_score(y, pred, zero_division=0)),
        "precision": float(precision_score(y, pred, zero_division=0)),
        "recall": float(recall_score(y, pred, zero_division=0)),
        "brier_score": float(brier_score_loss(y, prob)),
        "roc_auc": None,
        "pr_auc": None,
    }
    if len(set(y)) > 1:
        scores["roc_auc"] = float(roc_auc_score(y, prob))
        scores["pr_auc"] = float(average_precision_score(y, prob))
    return scores


def run_win_baselines(
    windows: list[WinWindow], *, output_dir: str, seed: int = 42
) -> tuple[dict, Path]:
    """Run fixed-hyperparameter baselines. Holdout is never used to fit preprocessing."""
    train, test, split_report = player_disjoint_match_guarded_split(windows, seed=seed)
    train_y = np.asarray([w.target for w in train], dtype=int)
    test_y = np.asarray([w.target for w in test], dtype=int)
    groups = feature_groups(windows)
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    report = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "experiment": "AUXILIARY_FUTURE_WIN_MAJORITY__NOT_RANK_PROGRESSION",
        "split": split_report,
        "train_label_counts": dict(Counter(str(int(v)) for v in train_y)),
        "test_label_counts": dict(Counter(str(int(v)) for v in test_y)),
        "feature_groups": groups,
        "models": {},
        "rank_progression_labels": 0,
        "ranked_match_history_completeness_verified": False,
        "warning": (
            "Pilot experiment only; cohort small, match-graph sampling biased, "
            "ranked-history completeness unverified. Labels are wins in next "
            "30 STORED matches, NOT rank-up events."
        ),
    }
    predictions: list[dict] = []

    def score_model(name: str, model, columns: list[str]):
        x_train = pd.DataFrame([w.features for w in train])[columns]
        x_test = pd.DataFrame([w.features for w in test])[columns]
        if name != "dummy_prior" and len(set(train_y)) < 2:
            report["models"][name] = {"skipped": "Training data contains only one outcome class"}
            return
        model.fit(x_train, train_y)
        probabilities = model.predict_proba(x_test)[:, list(model.classes_).index(1)] if 1 in model.classes_ else np.zeros(len(test_y))
        report["models"][name] = evaluate_probabilities(test_y, probabilities)
        report["models"][name]["feature_count"] = len(columns)
        for w, observed, p in zip(test, test_y, probabilities):
            predictions.append({
                "model": name,
                "research_player_id": w.player_id,
                "window_end_position": w.end_position,
                "target_future_majority_wins": int(observed),
                "actual_future_wins": w.future_wins,
                "predicted_probability": float(p),
            })
        joblib.dump(model, out / f"{name}.joblib")

    score_model("dummy_prior", DummyClassifier(strategy="prior"), ["past_30_win_rate"])
    score_model("logistic_win_history", make_pipeline(
        SimpleImputer(strategy="median"), StandardScaler(),
        LogisticRegression(max_iter=2000, class_weight="balanced", random_state=seed),
    ), groups["win_history_only"])
    score_model("logistic_static", make_pipeline(
        SimpleImputer(strategy="median"), StandardScaler(),
        LogisticRegression(max_iter=2000, class_weight="balanced", random_state=seed),
    ), groups["static_gameplay"])
    score_model("logistic_longitudinal", make_pipeline(
        SimpleImputer(strategy="median"), StandardScaler(),
        LogisticRegression(max_iter=2000, class_weight="balanced", random_state=seed),
    ), groups["longitudinal_gameplay"])
    score_model("random_forest_longitudinal", make_pipeline(
        SimpleImputer(strategy="median"),
        RandomForestClassifier(
            n_estimators=200, min_samples_leaf=2, class_weight="balanced_subsample",
            random_state=seed, n_jobs=-1,
        ),
    ), groups["longitudinal_gameplay"])
    score_model("hist_gradient_boosting_longitudinal", make_pipeline(
        SimpleImputer(strategy="median"),
        HistGradientBoostingClassifier(max_iter=100, l2_regularization=1.0, random_state=seed),
    ), groups["longitudinal_gameplay"])

    pred_csv = out / "test_predictions.csv"
    if predictions:
        with pred_csv.open("w", encoding="utf-8", newline="") as fp:
            writer = csv.DictWriter(fp, fieldnames=list(predictions[0]))
            writer.writeheader()
            writer.writerows(predictions)
    report_path = out / "evaluation.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report, report_path.resolve()
