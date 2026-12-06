# DiffTheory v1.7.1 — validation-only match outcome modeling

From the research project root, activate `.venv`, extract this ZIP, and run:

```bash
python -m pytest -q test_league_data_models_v1_7.py
python league_data_models_v1_7.py --threads 4
cat research/reports/league_data_models_v1_7/model_report.json
```

Requires NumPy, pandas, PyArrow, scikit-learn >= 1.2, joblib and threadpoolctl. No PostgreSQL, Docker, API key or new dataset needed. If missing packages: `python -m pip install 'scikit-learn>=1.2' pyarrow pandas numpy joblib threadpoolctl`.

Uses only the v1.6 match feature and label files, checks their SHA-256 and manifest, enforces the explicit historical feature allowlist and aligns records by match key. Fixed original time boundaries; training labels must be completed before the training cutoff. The first two-thirds of eligible validation matches (by start timestamp) form model selection; games ending at/after the calibration cutoff are purged from selection. Remaining eligible validation matches are reserved for later calibration. Test outcomes are filtered out at load. Earlier completed game outcomes may appear in rolling historical features, as intended for a sequential forecast. No final test metrics.

Candidates: neutral, training prevalence, and logistic regression / histogram gradient boosting for coverage-only, win-rate-plus-coverage, and full conventional historical features, each at 20 and 50 games. The configuration is fixed before validation evaluation. Selection by minimum validation log loss; nonconverged fits excluded. Calibration and final evaluation are separate future steps. Selection predictions and model artifacts are local only. Do not upload the joblib/Parquet files or load untrusted joblib files. Do not change v1.6 files. All results are predictive proxies, not individual skill or causal attribution.

Outputs: `research/reports/league_data_models_v1_7/model_report.json`, selection predictions, fitted candidate models and hashes. A failed run does not leave a successful report. Repeated successful runs overwrite local outputs. Keep this directory out of Git.

Tests use synthetic data; no access to the actual LeagueData files in the authoring environment. PyArrow integration on the Mac remains to be verified.

## v1.7.1 compatibility correction

Overwrite the three v1.7 files with this update. Existing input/output paths, experiment identifier, feature sets, split boundaries and hyperparameters are unchanged. HistGB now selects features from training rows only: varying numeric features retain native NaNs, single-valued partially missing features become missingness indicators, and fully empty or fully constant features are dropped. The fitted preprocessing and estimator are saved together in the existing joblib artifact; the saved `columns` list remains the original input schema. The JSON report records the implementation version and per-HistGB preprocessing details. Logistic regression is unchanged.

The 9 original tests plus 3 regression tests cover the missing-feature issue, training-only schema, native missingness, strict binning compatibility and serialization. Run all 12 tests before starting the experiment. Actual v1.6 data and the Mac's exact environment were not available in the authoring environment. Do not use calibration or test results for selecting models.
