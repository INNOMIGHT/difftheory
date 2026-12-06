"""Pre-match team-history availability and provisional player feature summaries.

All estimates use *stored* ranked games. Match-history completeness remains UNVERIFIED.
No post-match feature from the match being evaluated enters its pre-match history.
This does NOT produce validated player skill, team labels, or causal contributions.
"""
from __future__ import annotations

import csv
import json
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean, stdev

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from .db import Match, Player, PlayerMatch, get_session_factory
from .features import extract_player_features
from .riot import PLATFORM_TO_REGION


def _participants(payload: dict) -> list[dict]:
    info = payload.get("info") or {}
    if info.get("queueId") != 420:
        return []
    rows = info.get("participants") or []
    if len(rows) != 10:
        return []
    ids = [p.get("puuid") for p in rows]
    if any(not isinstance(pid, str) or not pid for pid in ids) or len(set(ids)) != 10:
        return []
    if Counter(p.get("teamId") for p in rows) != {100: 5, 200: 5}:
        return []
    return rows


def pre_match_history_rows(
    matches: list[tuple[str, datetime, dict]],
    *,
    known_puuids: set[str] | None = None,
    min_history: int = 20,
    target_history: int = 50,
) -> list[dict]:
    """Build as-of-match coverage with no outcome leakage.

    Only distinct stored games earlier than the current timestamp are counted.
    Matches tied on timestamp are assessed before any are added to history.
    """
    if min_history < 1 or target_history < min_history:
        raise ValueError("history thresholds must satisfy 1 <= min <= target")
    seen: dict[str, set[str]] = defaultdict(set)
    results = []
    ordered = sorted((r for r in matches if r[1] is not None), key=lambda x: (x[1], x[0]))
    cursor = 0
    while cursor < len(ordered):
        group_end = cursor + 1
        while group_end < len(ordered) and ordered[group_end][1] == ordered[cursor][1]:
            group_end += 1
        group = ordered[cursor:group_end]
        updates = []
        for mid, at, payload in group:
            participants = _participants(payload)
            if not participants:
                continue
            team_groups = defaultdict(list)
            for p in participants:
                team_groups[p["teamId"]].append(p["puuid"])
            for p in participants:
                focal = p["puuid"]
                if known_puuids is not None and focal not in known_puuids:
                    continue
                peers = [x for x in team_groups[p["teamId"]] if x != focal]
                opponents = team_groups[200 if p["teamId"] == 100 else 100]
                n_self = len(seen[focal])
                n_team = [len(seen[x]) for x in peers]
                n_opp = [len(seen[x]) for x in opponents]
                results.append({
                    "match_id": mid,
                    "start_at": at.isoformat(),
                    "focal_puuid": focal,
                    "focal_past_stored": n_self,
                    "teammates_min_past_stored": min(n_team),
                    "opponents_min_past_stored": min(n_opp),
                    "all_teammates_ge_min": int(all(n >= min_history for n in n_team)),
                    "all_opponents_ge_min": int(all(n >= min_history for n in n_opp)),
                    "all_ten_ge_min": int(n_self >= min_history and all(n >= min_history for n in n_team+n_opp)),
                    "all_ten_ge_target": int(n_self >= target_history and all(n >= target_history for n in n_team+n_opp)),
                })
            updates.append((mid, [p["puuid"] for p in participants]))
        # Only now make the current group's games available to later games.
        for mid, ids in updates:
            for puuid in ids:
                seen[puuid].add(mid)
        cursor = group_end
    return results


def summarize_coverage(rows: list[dict], *, n_matches: int, n_players: int, min_history: int, target_history: int) -> dict:
    return {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "experiment": "PREMATCH_TEAM_HISTORY_AVAILABILITY__NOT_SKILL_SCORING",
        "unique_stored_matches_examined": n_matches,
        "registered_cohort_players": n_players,
        "focal_match_observations": len(rows),
        "min_history": min_history,
        "target_history": target_history,
        "focal_with_min_history": sum(r["focal_past_stored"] >= min_history for r in rows),
        "focal_with_all_four_teammates_min": sum(r["all_teammates_ge_min"] for r in rows),
        "focal_with_all_ten_min": sum(r["all_ten_ge_min"] for r in rows),
        "focal_with_all_ten_target": sum(r["all_ten_ge_target"] for r in rows),
        "historical_completeness_verified": False,
        "skill_scores_calibrated": False,
        "team_good_bad_labels_generated": False,
        "warning": "Stored game history is sparse and may be incomplete. 'Good team' cannot be defined from these coverage counts.",
    }


def audit_team_coverage(*, min_history: int = 20, target_history: int = 50, output_dir: str = "research/reports/team_coverage") -> tuple[dict, Path, Path]:
    factory = get_session_factory()
    with factory() as session:
        cohort = set(session.scalars(select(Player.puuid)).all())
        games = session.execute(
            select(Match.match_id, Match.start_at, Match.payload)
            .where(Match.queue_id == 420, Match.start_at.is_not(None))
            .order_by(Match.start_at, Match.match_id)
        ).all()
    rows = pre_match_history_rows([(r.match_id, r.start_at, r.payload) for r in games],
                                  known_puuids=cohort, min_history=min_history, target_history=target_history)
    report = summarize_coverage(rows, n_matches=len(games), n_players=len(cohort),
                                min_history=min_history, target_history=target_history)
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    path_csv = out / "prematch_coverage.csv"
    with path_csv.open("w", newline="", encoding="utf-8") as f:
        fieldnames = list(rows[0]) if rows else [
            "match_id", "start_at", "focal_puuid", "focal_past_stored", "teammates_min_past_stored",
            "opponents_min_past_stored", "all_teammates_ge_min", "all_opponents_ge_min",
            "all_ten_ge_min", "all_ten_ge_target"
        ]
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
    path_json = out / "coverage_summary.json"
    path_json.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report, path_csv.resolve(), path_json.resolve()


def summarize_player_features(rows: list[dict], *, history: int, min_history: int) -> dict | None:
    """Observed feature summary; intentionally no 1-10 *skill* score yet."""
    if history < min_history or min_history < 1:
        raise ValueError("invalid history parameters")
    selected = rows[-history:]
    if len(selected) < min_history:
        return None
    result = {"stored_games_used": len(selected)}
    for metric in ("cs_per_min", "gold_per_min", "kda", "kills", "deaths", "assists"):
        values = [float(r[metric]) for r in selected if r.get(metric) is not None]
        if len(values) < min_history:
            return None
        result[f"{metric}_mean"] = mean(values)
        result[f"{metric}_std"] = stdev(values) if len(values) > 1 else 0.0
        result[f"{metric}_recent_minus_older"] = (
            mean(values[-min(10, len(values)//2):]) - mean(values[:min(10, len(values)//2)])
        )
    roles = Counter(str(r.get("position") or "UNKNOWN").upper() for r in selected)
    result["dominant_role"] = roles.most_common(1)[0][0]
    result["dominant_role_fraction"] = roles.most_common(1)[0][1] / len(selected)
    result["past_win_rate"] = sum(bool(r.get("win")) for r in selected) / len(selected)
    return result


def preview_cohort_skill_features(*, history: int = 50, min_history: int = 20, output_dir: str = "research/reports/team_coverage") -> tuple[int, Path]:
    factory = get_session_factory()
    output = []
    with factory() as session:
        ids = session.scalars(select(Player.id).order_by(Player.id)).all()
        for pid in ids:
            rows = session.execute(
                select(PlayerMatch.features)
                .join(Match, Match.match_id == PlayerMatch.match_id)
                .where(PlayerMatch.player_id == pid, Match.queue_id == 420, Match.start_at.is_not(None))
                .order_by(Match.start_at, Match.match_id)
            ).all()
            summary = summarize_player_features([r.features for r in rows], history=history, min_history=min_history)
            if summary:
                output.append({"research_player_id": int(pid), **summary})
    path = Path(output_dir) / "cohort_player_features.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(output[0]) if output else ["research_player_id", "stored_games_used"])
        writer.writeheader()
        writer.writerows(output)
    return len(output), path.resolve()


def discover_coverage_cohort(*, limit: int = 20, min_appearances: int = 2) -> list[tuple[int, int]]:
    """Prioritize frequently seen real participant PUUIDs, not generated names."""
    if limit < 1 or min_appearances < 1:
        raise ValueError("limit and min_appearances must be positive")
    factory = get_session_factory()
    with factory.begin() as session:
        present = set(session.scalars(select(Player.puuid)).all())
        appearances = Counter()
        platforms = {}
        for payload in session.scalars(select(Match.payload).where(Match.queue_id == 420)):
            participants = _participants(payload)
            platform = str((payload.get("info") or {}).get("platformId") or "").upper()
            if not participants or platform not in PLATFORM_TO_REGION:
                continue
            for p in participants:
                puuid = p["puuid"]
                if puuid not in present:
                    appearances[puuid] += 1
                    platforms[puuid] = platform
        picks = [(puuid, count) for puuid, count in appearances.most_common()
                 if count >= min_appearances][:limit]
        for puuid, count in picks:
            platform = platforms[puuid]
            session.execute(insert(Player).values(
                puuid=puuid, platform=platform, regional_route=PLATFORM_TO_REGION[platform],
                cohort_source="match_graph",
            ).on_conflict_do_nothing(index_elements=[Player.puuid]))
        session.flush()
        if not picks:
            return []
        result = session.execute(select(Player.id, Player.puuid).where(Player.puuid.in_([p for p, _ in picks]))).all()
        counts = dict(picks)
        return sorted([(int(r.id), counts[r.puuid]) for r in result], key=lambda r: (-r[1], r[0]))
