# Net Impact ablation readiness check
This is a preflight, not a model experiment. Run from the existing research project with the existing virtual environment. It inventories the original analyzer source filenames and SHA-256 fingerprints, reports the schemas and counts of known Parquet inputs from metadata, and summarizes the earlier pilot CSV header and row count. It does not query PostgreSQL, call Riot, read match-label Parquet, export player identifiers, fit models or calculate skill. Cache directories are heuristic and immediate file counts do not establish timeline coverage. The only write is the new report.

```sh
python -m pytest -q test_league_data_net_impact_preflight.py
python league_data_net_impact_preflight.py
cat research/reports/league_data_net_impact_preflight/net_impact_preflight.json
```
Share the report and the original analyzer code (including required helper modules), and the v1.6 feature script. Do not share .env, credentials, player identifiers, or raw data. If the analyzer is in a separate repo, package only the relevant source from that repo; this inventory scans only the research project.
