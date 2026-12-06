# DiffTheory v2.2 — frozen chronological test

Extract into the existing `difftheory_progresearch_starter` root. Use the same environment and sklearn version as previous runs. Requires the existing v1.7.1, v1.8a, v1.9, v2.0, v2.1 Python modules and reports/artifacts. The archive includes only new files, to avoid replacing frozen implementation dependencies.

```bash
python -m pytest -q test_league_data_final_v2_2.py
python league_data_final_v2_2.py --threads 4
cat research/reports/league_data_final_v2_2/final_report.json
```

This is the final planned evaluation. The script checks the five source report fingerprints and exact calibration coefficients supplied in the v2.1 report; checks data/model file hashes; replays selection probabilities and calibration log loss before loading test labels. Exactly 44,208 test matches with period=test and start >= the fixed test cutoff are required. Both raw and calibrated variants are reported regardless of relative performance. The six prespecified paired comparisons report baseline loss minus candidate loss (positive favors candidate), 1/3/6-hour UTC block bootstrap sensitivity, 5,000 draws, seed 42, and day summaries. No inferential multiplicity adjustment or equivalence test is performed.

The fixed v1.8b cold-start bins use prior_observed_games == 0; v2.0 context and criterion analyses use rating availability (any valid performance history), as before. Role-relative criterion references are reconstructed exclusively from eligible training rows. The fixed Elo benchmark is replayed through eligible train, selection, calibration and test matches, with updates from strictly earlier completed matches only. Its selection scores are checked against the saved v1.9 artifact. No base model or calibrator is refitted. Four descriptive association regressions are computed on held-out rows; these are not predictive models or causal estimates. No API, DB access, or exported match IDs. The only output is aggregate JSON. The script refuses to overwrite an existing final report. Do not change hyperparameters, criteria, bins or model selection after viewing test results.

Test scope: 13 synthetic tests passed. Live Parquet and matching serialized model integration could not be executed here (PyArrow and actual data absent). If an integrity check fails, investigate the source rather than refit or relax the check. Do not upload local-only Parquet or joblib artifacts. Keep all earlier reports for the manuscript.
