# DiffTheory v1.9 — Additive player rating proxy

This update is development-only. It preserves the existing training/selection cutoffs and excludes calibration and test label rows. No API requests, database connections, or data collection. No Net Impact features are present in LeagueData.

Run from the existing project root, with the v1.7.1 module and v1.5.1/v1.6/v1.7 artifacts intact:

```sh
python -m pytest -q test_league_data_skill_v1_9.py
python league_data_skill_v1_9.py --threads 4
cat research/reports/league_data_skill_v1_9/skill_report.json
```

Only share the aggregate `skill_report.json`. The local-only rating and prediction files contain pseudonymous keys and are for the next stage; keep them on your machine. Never load untrusted joblib artifacts.

## Fixed model design
- Historical 20-game window, 17 conventional gameplay metrics, no current game stats or roles as predictors.
- Fit historical role-mixture adjustments on training profiles only (ridge penalty 1; intercept unpenalized); standardize residuals, clip at ±5, shrink per metric by n/(n+5), set unknown/unsupported metrics to 0. This is approximate adjustment using historical role proportions, not role-specific normalization of the raw historical games.
- Coverage and historical role mixture are explicit nuisance controls, not part of the displayed score. Fit regularized additive logistic models with C=0.1, fixed in advance. Blue/red mean differences are computed on five participants per side.
- Compare coverage+role, coverage+role+smoothed win rate, coverage+role+team Elo, coverage+role+performance, and combined. Team Elo uses zero initial rating, K=32, 400-point logistic scale and only eligible completed development matches; completion at the same instant as a target start does not count. Purged games are excluded from Elo, but may be present in original rolling histories.
- Player score is the sum of performance coefficients in original transformed feature units, excluding nuisance controls and intercept. Map to 1+9*NormalCDF(score / training known-profile score SD). Zero maps to 5.5; no-history scores are explicitly flagged. The display scale is not a percentile or measured skill; the score is not validated.
- Assess selection match log loss, AUC, accuracy, Brier score and compare original predictions. Retrospective player-level criterion: correlation with observed gold, XP, damage, vision, and negative deaths per minute, standardized within actual roles using only training-game reference means and SD. These realized stats are evaluation targets only; they are team-dependent, not independent skill labels. Equal-weight composite is descriptive. Adjacent repeated-player score correlation is also descriptive because histories overlap.

Inputs are fingerprinted via existing manifests; target roster and original selection predictions are aligned by match keys and slots. Results are exploratory because the same selection period has already guided model development. No final test evaluation or causal claim.

Synthetic tests cover strict completion timing, alignment, missingness, training-only transformation, additive decomposition, display mapping, and retrospective criterion. Live Parquet integration is untested in the authoring environment.
