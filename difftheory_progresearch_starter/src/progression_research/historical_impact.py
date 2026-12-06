"""Versioned, resumable pre-match historical Net Impact extraction.

READS research PostgreSQL matches and a v0.8 backfill checkpoint. WRITES only
local report/cache files. No learned skill, team fairness, or causal estimands.

Important: a feature at target T is computed ONLY from a participant's ranked
matches ending strictly before T begins. Outcomes/timelines for target T are
never requested by this command.
"""
from __future__ import annotations

import csv
import json
import math
from collections import Counter
from datetime import datetime
from pathlib import Path
from statistics import mean, median, stdev
from typing import Callable

from sqlalchemy import select

from .db import Match, get_session_factory
from .net_impact import IMPACT_METHOD_VERSION, compute_match_net_impact
from .riot import RiotClient, PLATFORM_TO_REGION
from .team_backfill import _save_json
from .team_readiness import _participants


CSV_COLUMNS = [
    "target_match_id", "target_start_at", "focal", "participant_id", "team_id", "role",
    "puuid", "previous_matches_stored", "history_selected", "history_with_impact",
    "history_complete", "mean_net_impact", "median_net_impact", "std_net_impact",
    "mean_net_impact_per_30min", "mean_positive_impact", "mean_negative_impact",
    "net_impact_recent_minus_older", "dominant_historical_role", "same_role_games",
    "same_role_mean_net_impact",
]


def _iso_datetime(text: str) -> datetime:
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("Match timestamps must be timezone-aware")
    return dt


def _payload_participant(payload: dict, puuid: str) -> dict | None:
    return next((p for p in _participants(payload) if p.get("puuid") == puuid), None)


def select_previous_matches(
    records: list[tuple[str, datetime | None, datetime | None, dict]],
    *, puuid: str, target_start_at: datetime, history: int, platform: str,
) -> list[tuple[str, dict]]:
    """Select *last N* complete, earlier, same-platform Solo/Duo matches.

    Does not use start-at-only or approximate timestamps as a proxy for end-at.
    Does not fall back to future games or matches with missing completion time.
    """
    if history < 1:
        raise ValueError("history must be positive")
    if target_start_at.tzinfo is None or target_start_at.utcoffset() is None:
        raise ValueError("target_start_at must be timezone-aware")
    eligible = []
    for mid, start_at, end_at, payload in records:
        if start_at is None or end_at is None:
            continue
        if not (start_at <= end_at < target_start_at):
            continue
        if str((payload.get("info") or {}).get("platformId") or "").upper() != platform:
            continue
        if _payload_participant(payload, puuid) is None:
            continue
        eligible.append((start_at, mid, payload))
    eligible.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [(mid, payload) for _, mid, payload in eligible[:history]]


def _valid_cache(blob: dict, mid: str) -> bool:
    """Refuse stale algorithm versions or partial participant output."""
    if blob.get("match_id") != mid or blob.get("method_version") != IMPACT_METHOD_VERSION:
        return False
    rows = blob.get("participants")
    return (isinstance(rows, list) and len(rows) == 10
            and {r.get("participant_id") for r in rows if isinstance(r, dict)} == set(range(1, 11))
            and all(isinstance(r.get("net_impact"), (int, float)) for r in rows))


def _match_duration_minutes(payload: dict) -> float | None:
    """Use actual completed match duration; reject unphysical input."""
    info = payload.get("info") or {}
    duration = info.get("gameDuration")
    if not isinstance(duration, (int, float)) or isinstance(duration, bool):
        return None
    # Match-V5 gameDuration is seconds in modern match data.
    minutes = float(duration) / 60
    return minutes if math.isfinite(minutes) and 5 <= minutes <= 120 else None


def summarize_impact_history(
    selected: list[tuple[str, dict]], *, puuid: str, role: str,
    cached: dict[str, dict], min_history: int, history_requested: int | None = None,
) -> dict:
    """Descriptive summaries only when all requested historical games were scored.

    Full-window features require *every* selected historical match to be scored
    to avoid changes in selection from missing timelines. If no complete window,
    outputs coverage and null feature fields; never silently imputes 0.
    """
    data = []
    for mid, payload in selected:  # selected is NEWEST to OLDEST
        outcome = cached.get(mid)
        if outcome is None or not _valid_cache(outcome, mid):
            continue
        p = _payload_participant(payload, puuid)
        if p is None:
            continue
        pid = p.get("participantId")
        row = next((r for r in outcome["participants"] if r["participant_id"] == pid), None)
        if row is None:
            continue
        data.append((row, p, _match_duration_minutes(payload)))

    expected = history_requested if history_requested is not None else min_history
    full_window = (len(selected) >= min_history and len(selected) == expected
                   and len(data) == len(selected))
    result = {
        "previous_matches_stored": len(selected),
        "history_selected": len(selected),
        "history_with_impact": len(data),
        "history_complete": int(full_window),
    }
    features = (
        "mean_net_impact", "median_net_impact", "std_net_impact",
        "mean_net_impact_per_30min", "mean_positive_impact", "mean_negative_impact",
        "net_impact_recent_minus_older", "dominant_historical_role", "same_role_games",
        "same_role_mean_net_impact",
    )
    if not full_window:
        return {**result, **{f: None for f in features}}

    values = [float(r["net_impact"]) for r, _, _ in data]
    normalized = [float(r["net_impact"]) * 30 / d for r, _, d in data if d is not None]
    roles = [str(p.get("teamPosition") or p.get("individualPosition") or "UNKNOWN").upper() for _, p, _ in data]
    common_role = Counter(roles).most_common(1)[0][0]
    selected_role = str(role or "UNKNOWN").upper()
    same_role_values = [v for v, r in zip(values, roles) if r == selected_role]
    n = min(5, len(values) // 2)
    # Newest-first ordering. Compare most recent n against oldest n.
    trend = mean(values[:n]) - mean(values[-n:]) if n > 0 else None
    return {
        **result,
        "mean_net_impact": mean(values),
        "median_net_impact": median(values),
        "std_net_impact": stdev(values) if len(values) > 1 else 0.0,
        "mean_net_impact_per_30min": mean(normalized) if len(normalized) == len(data) else None,
        "mean_positive_impact": mean(float(r["positive_impact_total"]) for r, _, _ in data),
        "mean_negative_impact": mean(float(r["negative_impact_total"]) for r, _, _ in data),
        "net_impact_recent_minus_older": trend,
        "dominant_historical_role": common_role,
        "same_role_games": len(same_role_values),
        "same_role_mean_net_impact": mean(same_role_values) if same_role_values else None,
    }


def _load_targets(backfill_dir: Path, *, selected_match_id: str | None, minimum: int) -> list[dict]:
    cp = backfill_dir / "backfill_checkpoint.json"
    cv = backfill_dir / "selected_match_coverage.csv"
    if not cp.is_file() or not cv.is_file():
        raise ValueError(f"Missing v0.8 checkpoint or coverage report in {backfill_dir}")
    state = json.loads(cp.read_text(encoding="utf-8"))
    with cv.open(newline="", encoding="utf-8-sig") as f:
        coverage = {r["match_id"]: r for r in csv.DictReader(f)}
    if minimum > int(state["config"]["history"]):
        raise ValueError("Requested --history exceeds v0.8 backfill history target; collect more first")
    candidates = []
    for anchor in state["anchors"]:
        mid = anchor["match_id"]
        if selected_match_id and mid != selected_match_id:
            continue
        record = coverage.get(mid)
        if record is None or int(record.get("all_ten_ge_min") or 0) != 1:
            continue
        # The 'all_ten_ge_min' field validates the backfill's min_history,
        # which may be below our command's requested history. This is a
        # preliminary selection; actual exact history is rechecked below.
        candidates.append(anchor)
    if selected_match_id and not candidates:
        raise ValueError("Selected target not found or not fully covered in v0.8 report")
    if not candidates:
        raise ValueError("No fully covered target matches; finish v0.8 backfill first")
    return candidates


def collect_historical_impact(
    *, backfill_dir: str, history: int = 20, min_history: int = 20,
    match_id: str | None = None, max_api_requests: int = 20,
    output_dir: str = "research/reports/historical_impact_pilot",
    dry_run: bool = False, client_factory: Callable[[], RiotClient] = RiotClient,
    session_factory=None,
) -> tuple[dict, Path]:
    """Resume using per-match versioned JSON cache; never changes research DB."""
    if history < 1 or min_history < 1 or min_history > history:
        raise ValueError("Require 1 <= min-history <= history")
    if max_api_requests < 0:
        raise ValueError("--max-api-requests cannot be negative")
    targets = _load_targets(Path(backfill_dir), selected_match_id=match_id, minimum=history)
    out = Path(output_dir)
    cache_dir = out / "match_cache" / IMPACT_METHOD_VERSION
    cache_dir.mkdir(parents=True, exist_ok=True)
    factory = session_factory or get_session_factory()
    with factory() as db:
        records = db.execute(select(Match.match_id, Match.start_at, Match.end_at, Match.payload)
                             .where(Match.queue_id == 420)).all()
    matches = [(r.match_id, r.start_at, r.end_at, r.payload) for r in records]
    by_id = {r[0]: r[3] for r in matches}
    tasks = {}
    plan = []
    counts = Counter()
    for anchor in targets:
        target_mid = anchor["match_id"]
        start = _iso_datetime(anchor["start_at"])
        payload = by_id.get(target_mid)
        if payload is None:
            raise ValueError(f"Target match missing from research DB: {target_mid}")
        platform = str((payload.get("info") or {}).get("platformId") or "").upper()
        region = PLATFORM_TO_REGION.get(platform)
        if not region:
            raise ValueError(f"Unsupported target platform: {platform}")
        participants = _participants(payload)
        for p in participants:
            puuid = p["puuid"]
            previous = select_previous_matches(
                matches, puuid=puuid, target_start_at=start,
                history=history, platform=platform,
            )
            plan.append((anchor, p, previous))
            counts[target_mid] += int(len(previous) >= min_history)
            for old_mid, old_payload in previous:
                tasks[old_mid] = (old_payload, region)
    if not tasks:
        raise ValueError("No earlier match data in stored PostgreSQL records")

    computed = {}
    needed = []
    for mid in sorted(tasks):
        cache_file = cache_dir / f"{mid}.json"
        if cache_file.is_file():
            try:
                result = json.loads(cache_file.read_text(encoding="utf-8"))
                if _valid_cache(result, mid):
                    computed[mid] = result
                    continue
            except (ValueError, OSError, TypeError):
                pass
        needed.append(mid)

    requested = 0
    last_error = None
    failed_matches = []
    if not dry_run and max_api_requests > 0 and needed:
        client = client_factory()
        try:
            for mid in needed[:max_api_requests]:
                historical_detail, route = tasks[mid]
                requested += 1
                try:
                    timeline = client.timeline(route, mid)
                    result = compute_match_net_impact(historical_detail, timeline)
                    if not _valid_cache(result, mid):
                        raise ValueError(f"Impact algorithm returned invalid data for {mid}")
                    _save_json(cache_dir / f"{mid}.json", result)
                    computed[mid] = result
                except Exception as exc:
                    # API failures may be transient (expired development keys),
                    # therefore preserve progress and stop rather than marking
                    # them permanently unavailable or imputing a score.
                    failed_matches.append(mid)
                    last_error = f"{type(exc).__name__}: {exc}"
                    break
        finally:
            client.close()

    rows = []
    for anchor, p, previous in plan:
        scores = summarize_impact_history(
            previous, puuid=p["puuid"],
            role=p.get("teamPosition") or p.get("individualPosition") or "UNKNOWN",
            cached=computed, min_history=min_history, history_requested=history,
        )
        rows.append({
            "target_match_id": anchor["match_id"],
            "target_start_at": anchor["start_at"],
            "focal": int(p["puuid"] == anchor["focal_puuid"]),
            "participant_id": p["participantId"],
            "team_id": p["teamId"],
            "role": p.get("teamPosition") or p.get("individualPosition") or "UNKNOWN",
            "puuid": p["puuid"],
            **scores,
        })

    out.mkdir(parents=True, exist_ok=True)
    csv_path = out / "historical_player_impact.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    report = {
        "experiment": "DESCRIPTIVE_PREMATCH_HISTORICAL_NET_IMPACT_NOT_SKILL_RATING",
        "method_version": IMPACT_METHOD_VERSION,
        "source_backfill_dir": str(backfill_dir),
        "target_matches": [a["match_id"] for a in targets],
        "history_requested_per_player": history,
        "min_history_required": min_history,
        "player_target_profiles": len(rows),
        "player_target_profiles_with_stored_history": sum(counts.values()),
        "player_target_profiles_complete_impact": sum(r["history_complete"] for r in rows),
        "targets_with_all_ten_complete_impact": sum(
            all(r["history_complete"] for r in rows if r["target_match_id"] == a["match_id"])
            for a in targets
        ),
        "unique_historical_matches_needed": len(tasks),
        "unique_historical_impact_cached": len(computed),
        "unique_historical_impact_remaining": len(tasks) - len(computed),
        "api_operations_this_run": requested,
        "failed_match_ids_this_run": failed_matches,
        "last_error": last_error,
        "dry_run": dry_run,
        "historical_completeness_verified": False,
        "skill_scores_calibrated": False,
        "good_bad_team_labels_generated": False,
        "notes": [
            "All previous matches require end_at < target start_at (not just start_at).",
            "Complete features need timeline scores for all selected matches and at least min-history games.",
            "Net Impact is a descriptive contextual heuristic; values are NOT role-normalized skill ratings.",
            "Source dataset was backfilled opportunistically; missing histories may affect representativeness.",
            "HTTP retry operations inside RiotClient may exceed the nominal operation budget.",
        ],
    }
    report_path = out / "historical_impact_report.json"
    _save_json(report_path, report)
    return report, csv_path.resolve()
