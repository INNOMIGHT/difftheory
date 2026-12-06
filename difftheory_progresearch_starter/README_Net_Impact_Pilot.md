# DiffTheory: separate Net Impact retrospective pilot

The 2024 LeagueData development cohort and standalone research database do not overlap. This script therefore evaluates fixed, descriptive prediction rules in the standalone database. It is **not** a confirmatory ML ablation or a validated skill score.

## Run inside the existing research project

Requires the existing v1.1 inventory module (`league_data_net_impact_inventory.py`), research package, local `.env` and existing dependencies (psycopg, python-dotenv, pytest). No new dependencies, migrations or Riot requests. It reads `public.matches` only in a read-only connection restricted to the expected local database. It reads outcomes only for the separate research cohort, not LeagueData files.

```
python -m pytest -q test_league_data_net_impact_pilot.py
python league_data_net_impact_pilot.py
cat research/reports/league_data_net_impact_pilot/pilot_report.json
```

## Protocol

- Verify the three original analyzer source fingerprints. Validate cache files with the existing `_valid_cache` function, then require unambiguous finite scores for all ten participant slots. Slot labels or exact roster PUUID mappings are supported. Never infer identity from list order. Where matching totals are present, check arithmetic. No raw timeline rescoring is possible with this cache alone.
- Use ranked queue 420 matches with valid complete rosters, start/end, platform, durations 300–7200 seconds, consistent outcomes and combat counts. The validation filter is applied before history selection.
- For each target and player, select at most 20 newest valid stored games on the same platform ending strictly before target start, then restrict to games with verified cached scores. Never replace a missing cache with an older game outside the window. Use these identical scored games for all value features.
- Compare team mean smoothed historical win rate (Beta(5,5)), unweighted combat proxy `(2*kills+assists-deaths)*1800/duration_s`, and exact cached Net Impact normalized to 30 minutes. Higher team mean votes for that team. The conventional vote is an equal vote of win rate and combat; combined is an equal vote of conventional and impact votes. Disagreement can abstain. Coverage-count baseline votes for team with greater total score-history count. All ties receive half credit; no log loss or probability claims for hard votes.
- Primary descriptive cohort: all ten players have >=1 scored historical game. Nested sensitivities require >=3,5,10,20. Secondary cohort: at least one known player on each team, averaging known players only. Also report the original pilot targets with 20 scored games per player if the prior CSV fingerprint matches. No data-driven threshold or weight optimization. No model fitting.
- Outputs are aggregate only; no IDs, credentials, raw payloads or individual scores. If no cache schema can be validated, the report states the blocker rather than fabricating scores.

Cached histories are retrospectively selected for the previous pilot; targets may share players and histories, and later availability can influence cohort inclusion. Results cannot establish generalization, independence, causal contributions, or the effect of Net Impact beyond a full conventional ML model. The combat proxy is not the same as event-level base scoring. Original pilot comparisons may differ because this script explicitly excludes invalid matches before selecting histories. The strict/secondary cohorts can be very small. No inferential tests are appropriate here. A future confirmatory experiment requires a larger prospectively specified timeline cohort, not more tuning on these results.

The 11 synthetic tests exercise cache mapping and rejection, chronological boundaries, matched windows, scoring rules and coverage subsets. Live database and actual cache format integration have not been tested in the assistant environment. The existing inventory module is retained unchanged.
