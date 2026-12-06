# DiffTheory v2.1 — reserved probability calibration

Extract in the existing `difftheory_progresearch_starter` project root. Requires the existing v1.7.1, v1.9 and v2.0 outputs and v1.7.1/v1.9 Python modules. Use the same virtual environment and scikit-learn version as v1.9. No API calls or database access. No package upgrades needed if previous experiments succeeded.

```bash
python -m pytest -q test_league_data_calibration_v2_1.py
python league_data_calibration_v2_1.py --threads 4
cat research/reports/league_data_calibration_v2_1/calibration_report.json
```

The script verifies source manifest and model artifact hashes; reproduces previously stored selection predictions (additive, coverage+role, HistGB, coverage-only HistGB) to absolute tolerance 1e-10; then reads only the eligible reserved calibration labels. The model coefficients and role adjustment are not refitted. Fit a predetermined monotonic sigmoid on the logit of each of the two primary models, with nonnegative slope, fixed clipping epsilon 1e-6. Both raw and calibrated variants are retained regardless of their in-sample calibration metrics. The JSON contains coefficients, calibration-fit sample metrics and reliability bins, source fingerprints and the prospective final test protocol. No match IDs or outcomes are exported. Source feature files are hashed in full, and predictor-only files may contain held-out rows; no final-test outcome columns are loaded as data for fitting or evaluation. The calibration stage is not an independent assessment of the calibrated models. Do not change models after seeing the held-out results.

The final test is a rolling-history evaluation, not a frozen-history forecast. It must preserve original chronological boundaries and use earlier completed matches only. The individual rating remains a proxy; no causal claims or true MMR fairness conclusions. Net Impact is a separate exploratory pilot.

Testing: 12 synthetic unit tests passed locally. Real Parquet files, matching sklearn environment, and end-to-end execution were unavailable during packaging. If replay fails, stop and investigate; do not relax the tolerance or refit models to match calibration.
