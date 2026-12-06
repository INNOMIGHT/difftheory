# v0.5 — Auxiliary future-win ML pilot (NOT rank-progression prediction)

The original scientific question remains: predict net rank-up from past gameplay.
Historical rank/division at earlier match boundaries is still unavailable. This
update DOES NOT generate historical rank labels. It runs an **auxiliary** target
available from the stored match payloads: win at least 16 of the next 30 stored
ranked matches, using only prior 30-match gameplay features.

## Install update (PowerShell, project root)

Copy `src/progression_research/cli.py`, `win_dataset.py`, `win_training.py`,
`tests/test_win_dataset.py` and `pyproject.toml` from this ZIP, preserving their
relative directories. Keep `.env`, `compose.yaml` and database untouched.

```powershell
python -m pip install -e ".[ml-core,dev]"
python -m pytest -q
progression --help
progression build-win-dataset --stride 10
progression train-win-baselines --stride 10 --seed 42
```

## Outputs

- `research/data/future_win_windows.csv`: local candidate windows with past-only
  features, actual next-30-STORED-game win count, win rate and binary label.
- `research/data/future_win_dataset_manifest.json`: counts and limitations.
- `research/reports/win_baselines/evaluation.json`: train/test player counts,
  match-sharing removal counts, train/test class distributions, and metrics.
- `research/reports/win_baselines/test_predictions.csv`: per-window test predictions.
- `research/reports/win_baselines/*.joblib`: local saved sklearn estimators.

The command trains a majority/prior baseline, Logistic Regression with prior win
rate alone, Logistic Regression with static gameplay, Logistic Regression with
longitudinal trends, Random Forest and histogram Gradient Boosting. The data
split is by **player ID**, with training windows sharing any Match ID with test
windows removed. Preprocessing is fitted using train only. No model selection,
hyperparameter tuning or probability calibration is performed on the test data.

## Caveats

- The next 30 **stored** ranked matches are not formally verified to be the
  next 30 **actual** Solo/Duo matches. Missing match IDs could change the label.
- The 21-player cohort is a match-graph convenience sample, with dependent,
  overlapping windows and a very small player-disjoint test set. Scores are
  engineering checks, **not** publication-ready estimates.
- This task predicts future match wins, **NOT rank-up, intrinsic skill, or team luck**.
- No rank snapshot is relabeled, edited or inferred. No production data touched.
- Numeric player IDs in reports are local pseudonyms; keep raw exports private
  and comply with Riot's applicable data and redistribution policies.
- Saved `joblib` files must not be loaded from untrusted sources.

## When to publish statistical claims

After enlarging and stratifying cohort, verifying match-list completeness,
creating more independent windows, and obtaining repeated rank/division
observations to label the **actual** progression task. Repeated-player bootstrap
confidence intervals, multiple split seeds, and patch/sampling checks should
be added before scientific evaluation.
