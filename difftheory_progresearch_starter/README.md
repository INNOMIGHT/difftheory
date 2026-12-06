# DiffTheory Progression Research — independent starter

This is a standalone research codebase, **not** a component of the DiffTheory application. It uses a separate PostgreSQL database and optional read-only reuse of documented DiffTheory analysis algorithms later.

## Research design

- Queue: ranked Solo/Duo, Riot queue 420.
- Observation: previous 30 ranked matches.
- Horizon: next 30 ranked matches.
- Label: net improvement of at least one ranked division, with genuinely verified rank at BOTH match endpoints.
- Non-divisional ranks and incomparable seasons/splits excluded from the primary binary target.

## Setup (Windows PowerShell)

```powershell
cd difftheory_progresearch_starter
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
Copy-Item .env.example .env
# Edit .env to add YOUR API key. Never commit it.
docker compose up -d
progression init-db
progression status
```

Alternatively, create a PostgreSQL database yourself and adjust `RESEARCH_DATABASE_URL` without Docker.

## Example small-scale collection

```powershell
progression add-player --game-name "YourRiotName" --tag-line "YourTag" --platform EUW1
progression collect-history --player-id 1 --count 100
progression capture-rank --player-id 1
progression status
pytest -q
```

Use the player ID printed by `add-player`, not blindly `1`. Use a Riot ID and platform appropriate for the player.

### What collection does

- Saves ranked match IDs plus full API match payloads and initial player features.
- Saves rank observation with tier, division, LP, wins/losses and last visible ranked match ID.
- Deliberately sets `boundary_verified=False` for EVERY rank observation.
- Reuses stored match payloads within this research DB to avoid repeated match API calls.
- Honors HTTP 429 Retry-After (where present), retries transient errors and spaces API calls.

### What collection does NOT prove

The historical Match-V5 response does not contain the player's historical ranked division at that match. An API rank observation represents the rank when the League API was queried; polling daily or comparing a current rank to an old match cannot recover an exact historical endpoint rank. This starter does **not** fabricate labels or automatically assert rank boundary verification. We need a separately validated protocol to anchor rank snapshots to exact match endpoints, and handle delayed rank updates, season resets and intervening games.

### Planned later modules

- Multi-player balanced cohort selection with documented sampling.
- Approved/verified historical rank boundary matching and generation of 30->30 windows.
- Detailed DiffTheory phase and timeline features (with frozen definitions and version hashes).
- Player-disjoint and forward-in-time evaluation splits; baselines; SHAP; ablations.
- Privacy-safe exports, data licensing review and reproducibility manifests.

### Key/data precautions

- Do not check in `.env`, raw PUUIDs, or raw Riot API match payloads.
- Data usage, rate limits, retention, and public release must comply with Riot developer policies; an API key is not a blanket permission to redistribute user-level gameplay data.
- A development API key typically expires every 24 hours. Large collection may require properly registered access.
