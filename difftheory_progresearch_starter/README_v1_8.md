# DiffTheory v1.8a — selection-only diagnostics

Extract into the research project root alongside v1.7.1. No changes to existing source or model outputs. No model refitting, API calls, database access, calibration fitting or final-test evaluation. Uses existing NumPy, pandas and PyArrow.

```bash
python -m pytest -q test_league_data_diagnostics_v1_8.py
python league_data_diagnostics_v1_8.py
```

Output: `research/reports/league_data_diagnostics_v1_8/diagnostics_report.json`. Share this aggregate report only. Keep prediction parquet, labels and models local. The code verifies source manifest, label-file and prediction hashes, matches selection keys/times, and reproduces each model's selection log loss. It reads only selection predictions and timestamp/key metadata, not calibration or test outcomes. Whole-file hashing does read raw bytes for integrity verification.

Diagnostics: selected model versus neutral, prevalence, strongest coverage model, strongest historical win-rate model and strongest full logistic model. Positive paired differences favor the selected model. Non-overlapping UTC 1/3/6 hour blocks are resampled as exploratory sensitivity checks; intervals are withheld for fewer than 10 blocks. These are NOT confirmatory or post-selection-adjusted confidence intervals, and recurring players may induce cross-block dependence. Descriptive reliability bins are selection-only and do not fit a calibrator. UTC-day breakdowns are descriptive. No cold-start stratification because the available match-level coverage differences cannot identify absolute player coverage.

Seven synthetic tests cover losses, invalid input, block bootstrap and reliability. PyArrow end-to-end testing and actual datasets are unavailable in the authoring environment; local execution is required. Do not use final test labels for further model selection. Before calibration/test, confirm feature semantics, the sampling process and whether the planned Net Impact ablation is part of the frozen protocol.
