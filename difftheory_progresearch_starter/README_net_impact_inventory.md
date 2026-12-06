# Net Impact inventory 1.1 — research schema correction

Replaces the original inventory and tests, not research datasets. Uses the actual `public.matches` research table and JSONB `payload.info.participants`, not the production application's `match_participants`, `timeline_events`, or `timeline_frames`. Reads `RESEARCH_DATABASE_URL` from the shell or `.env` before falling back to `DATABASE_URL`. Accepts only localhost:5434/progression_research and checks read-only mode. No Riot calls or database mutations.

Run from the existing project root:

```bash
python -m pytest -q test_league_data_net_impact_inventory.py
python league_data_net_impact_inventory.py
cat research/reports/league_data_net_impact_inventory/inventory_report.json
```

The script reads only match metadata, slot/team/champion triples, and the count of embedded frames at `payload.timeline.info.frames` (if present); no raw participant identity or outcome values are read into Python. It inventories filenames in `research/reports/historical_impact_pilot/match_cache/difftheory-1.3.1-impact-exact` without opening files or assuming scores are valid. Cache presence is not validated timeline completeness. Conservative linkage uses raw Riot start milliseconds, duration seconds, full game version and all ten participant-slot/team/champion triples, queue 420; ambiguous keys rejected. The canonical input is `research/reports/league_data_coverage_v1_5_1/canonical_history_LOCAL_ONLY.parquet` and the existing v1.7 model report supplies the split boundaries. Only eligible training/selection metadata columns are loaded; split counts must agree. No calibration/test outcomes, models or new scores are evaluated. Exact linkage can miss genuine overlap due to differing metadata conventions. If there is no adequate overlap, use a separate Net Impact pilot; do not impute missing scores as zero. Only share aggregate report, not credentials or cache filenames.

10 synthetic tests passed in the authoring environment; live PostgreSQL and actual Parquet integration not tested there. The existing virtual environment should already have psycopg, pandas, pyarrow and python-dotenv. No extra packages are introduced. No migrations necessary.
