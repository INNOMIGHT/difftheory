# DiffTheory v2.0 — selection-only team context

Requires the existing v1.7.1 and v1.9 Python scripts and their output reports, the v1.6 feature manifest, and the v1.5.1 canonical history. No database or Riot API access. Uses the existing Python dependencies (numpy, pandas, scipy, sklearn, pyarrow, threadpoolctl).

```bash
python -m pytest -q test_league_data_team_v2_0.py
python league_data_team_v2_0.py --threads 4
cat research/reports/league_data_team_v2_0/team_report.json
```

Verifies upstream manifests and saved rating/prediction hashes, reproduces selection log losses, and reads eligible training rows only for the realized-performance role reference. No calibration/test outcome rows are requested. The source manifest may hash whole files without parsing reserved outcomes.

Diagnostics:
* Team gap = blue mean minus red mean of raw additive performance components divided by the training score scale (not 1–10 display scores). Fixed absolute-gap bins [0,.25), [.25,.5), [.5,1), [1,infinity), reported overall, all ten known, and some unknown. Actual higher-rated side win fraction uses half-credit ties. Includes fixed probabilities and baseline metrics by bin; no fairness cutoff is asserted.
* Individual criterion Spearman comparisons for additive score, fixed Elo and historical win proxy on the same known/finite profile samples, using v1.9 realized metrics.
* For each known focal player with a finite realized composite, own score, four-allied mean (excluding focal), five-opponent mean, log own observed history, allied and opponent history availability fractions, and side enter descriptive OLS for win and realized composite. Pooled and within-player centered (at least five eligible appearances) versions. No standard errors or inferential p-values. Rank-deficient designs return null coefficients. Win coefficient is a linear probability association, not an intervention effect. No predictive model is fitted or persisted.
* Fixed 3x3 own/context bands describe observed wins and realized performance. Unknown profiles are zero-component placeholders, not measured average skill. Cells under 200 flagged descriptively. Role of the realized game is used only for criterion normalization; role/patch/time and other confounding remain.

All analyses are post-selection exploratory diagnostics. Additive components have not been independently validated as skill. Matchmaking fairness, causal teammate effects, and official MMR cannot be inferred from these summaries. This report is aggregate only. Existing artifacts are not modified. No further parameter selection from calibration/test is authorized.

Synthetic tests cover alignment, roster rejection, context arithmetic, side symmetry, binning, within-player estimation and rank-deficient designs. Live Parquet integration was not exercised in the creation environment (PyArrow and the actual dataset unavailable).
