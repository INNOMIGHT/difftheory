# DiffTheory v1.8b — selection-only coverage and grouped feature permutation

Run from the existing research root with the original Python environment activated. This adds three files; it does not overwrite the v1.6, v1.7.1 or v1.8a implementations or outputs.

```bash
python -m pytest -q test_league_data_coverage_v1_8b.py
python league_data_coverage_v1_8b.py --threads 4
cat research/reports/league_data_coverage_v1_8b/coverage_report.json
```

Requires the existing v1.7.1 and v1.8a modules and their original local report/model files. No new dependencies, API calls, PostgreSQL access, model fitting, calibration or final test evaluation. The script checks the prior report chain, fingerprints, selection keys and timestamps, and reproduces the stored probabilities from the trusted locally generated joblib models. Do not load untrusted joblib files. Only existing selection outcomes are evaluated. Match-label reads project only timestamp/key metadata and filter to the selection time window. Historical feature and player coverage columns may be read across the full dataset for key alignment; no reserved outcomes are read for this evaluation. No player identifiers are used or exported. Share only the aggregate JSON report, not the underlying Parquet/joblib files.

Player-level coverage is derived from `player_features_LOCAL_ONLY.parquet` with the v1.6 columns `match_key`, `prior_observed_games`, `w20_games`, and `w50_games`. Ten profile rows per selection match are required; this checks row counts rather than identity uniqueness. Cold-start means zero earlier observed matches, not necessarily new to the game. We report cold-count distribution, performance for 0, 1–2, 3–4, 5–10 cold players, minimum player history categories, and nested thresholds for all players having at least 5/20/50 observed games (20/50 use their respective window counts). Empty and small strata are explicitly marked; no independent population inference is made.

Grouped permutation diagnostics use both the original selected HistGB and the best full logistic model without refitting. Historical gameplay value columns are divided by family (win rate, resources, combat, vision, utility, objectives, role history), and all value columns or all coverage columns are also permuted jointly. The same row permutations are used across groups, within UTC day × cold-count bucket. Default 5 repeats (2–30 permitted). Positive log-loss increase indicates reliance by that fitted model under this perturbation. Family values are not additive or causal; permuting may break relationships between counts, missingness and values, even within strata. Repeat standard deviation is Monte Carlo variability, not a confidence interval. Coverage-only column semantics inherit v1.7's definitions; verify against the original feature generator if needed before formal claims. Do not infer player skill or causal team influence from this report.

The 11 synthetic tests passed in the authoring environment. Actual local v1.6 data and the Mac's exact package versions were unavailable; PyArrow was not installed in the authoring environment, so end-to-end Parquet integration has not been executed. Missing or incompatible schema fails explicitly instead of guessing. Do not open calibration or final test outcomes for model selection. Net Impact ablation is a separate experiment to plan before final evaluation.
