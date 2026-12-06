"""Bounded, resumable, timestamp-safe backfill for team-context research.

Only previous Solo/Duo match details are cached. No scores, rank-up labels, or
claims of random matchmaking are generated here.
"""
from __future__ import annotations

import csv
import json
import random
import os
import tempfile
import time
from bisect import bisect_left
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from .db import Match, Player, PlayerMatch, get_session_factory
from .features import millis_to_datetime
from .riot import PLATFORM_TO_REGION, RiotClient
from .team_readiness import _participants

VERSION = 1


def _save_json(path: Path, data: dict) -> None:
    """Save a checkpoint atomically, retrying transient Windows file locks.

    If the destination remains locked, keep the fully written temporary JSON
    file as a recovery artifact instead of deleting it or corrupting the last
    good checkpoint. A fresh temp name also avoids stale .tmp collisions.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{path.stem}.", suffix=".pending.json", dir=path.parent
    )
    temporary = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(data, file, indent=2, default=str)
            file.flush()
            os.fsync(file.fileno())
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise

    for attempt in range(10):
        try:
            temporary.replace(path)
            return
        except PermissionError as exc:
            if attempt == 9:
                raise PermissionError(
                    f"Windows cannot replace {path}. Close any editor, "
                    f"preview, antivirus scan, or process holding the file. "
                    f"The last good checkpoint was not deleted. A new "
                    f"recovery copy is at {temporary}; preserve it."
                ) from exc
            time.sleep(0.3)
        except BaseException:
            # Do not erase a recovery copy after other unexpected I/O errors.
            raise


def _valid_anchor(record: tuple, registered: dict[str, int]) -> dict | None:
    match_id, start_at, payload = record
    participants = _participants(payload)
    if not participants or start_at is None:
        return None
    platform = str((payload.get("info") or {}).get("platformId") or "").upper()
    if platform not in PLATFORM_TO_REGION or not match_id.startswith(f"{platform}_"):
        return None
    candidates = sorted((registered[p["puuid"]], p["puuid"])
                        for p in participants if p["puuid"] in registered)
    if not candidates:
        return None
    focal_id, focal_puuid = candidates[0]
    return {
        "match_id": match_id,
        "start_at": start_at.isoformat(),
        "platform": platform,
        "region": PLATFORM_TO_REGION[platform],
        "focal_research_player_id": focal_id,
        "focal_puuid": focal_puuid,
        "participants": [
            {"puuid": p["puuid"], "team_id": p["teamId"]}
            for p in participants
        ],
    }


def choose_anchor_matches(
    records: list[tuple],
    registered: dict[str, int],
    *,
    sample_matches: int,
    seed: int,
    focal_player_id: int | None = None,
) -> list[dict]:
    """Sample distinct valid anchors; deterministic for a fixed candidate set."""
    if sample_matches < 1:
        raise ValueError("sample_matches must be >= 1")
    candidates = {}
    for record in records:
        anchor = _valid_anchor(record, registered)
        if anchor is None:
            continue
        if focal_player_id is not None and not any(
            registered.get(p["puuid"]) == focal_player_id
            for p in anchor["participants"]
        ):
            continue
        if focal_player_id is not None:
            focal = next(p["puuid"] for p in anchor["participants"]
                         if registered.get(p["puuid"]) == focal_player_id)
            anchor["focal_puuid"] = focal
            anchor["focal_research_player_id"] = focal_player_id
        candidates[anchor["match_id"]] = anchor
    ordered = [candidates[mid] for mid in sorted(candidates)]
    sampled = random.Random(seed).sample(ordered, k=min(sample_matches, len(ordered)))
    return sorted(sampled, key=lambda a: (a["start_at"], a["match_id"]))


def cutoff_epoch_seconds(start_at: str) -> int:
    """Exclusive anchor boundary, conservative to the nearest whole second."""
    parsed = datetime.fromisoformat(start_at)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("Anchor timestamp must be timezone-aware")
    return int(parsed.timestamp()) - 1


def _configuration(args) -> dict:
    if args.history < 1 or args.history > 500:
        raise ValueError("--history must be between 1 and 500")
    if args.sample_matches < 1 or args.max_api_requests < 1 or args.min_history < 1:
        raise ValueError("sample, min-history and max-api-requests must be positive")
    if args.min_history > args.history:
        raise ValueError("min-history cannot exceed --history")
    return {
        "sample_matches": args.sample_matches,
        "history": args.history,
        "min_history": args.min_history,
        "seed": args.seed,
        "focal_player_id": args.focal_player_id,
    }


def load_or_create_checkpoint(session, *, path: Path, config: dict, reset: bool) -> dict:
    if path.exists() and not reset:
        state = json.loads(path.read_text(encoding="utf-8"))
        if state.get("version") != VERSION or state.get("config") != config:
            raise ValueError(
                "Existing backfill checkpoint uses different settings. "
                "Use the same flags, a different --output-dir, "
                "or explicitly --reset-selection."
            )
        return state
    registered = {r.puuid: int(r.id) for r in session.execute(select(Player)).scalars()}
    rows = session.execute(
        select(Match.match_id, Match.start_at, Match.payload)
        .join(PlayerMatch, PlayerMatch.match_id == Match.match_id)
        .where(Match.queue_id == 420, Match.start_at.is_not(None))
        .order_by(Match.match_id)
    ).all()
    anchors = choose_anchor_matches(
        [(r.match_id, r.start_at, r.payload) for r in rows],
        registered,
        sample_matches=config["sample_matches"],
        seed=config["seed"],
        focal_player_id=config["focal_player_id"],
    )
    if not anchors:
        raise ValueError("No eligible match anchors with registered focal players")
    state = {"version": VERSION, "config": config, "anchors": anchors, "lists": {}}
    _save_json(path, state)
    return state


def plan_pairs(state: dict) -> list[tuple[dict, dict, str]]:
    pairs = []
    for anchor in state["anchors"]:
        for participant in anchor["participants"]:
            key = f'{anchor["match_id"]}::{participant["puuid"]}'
            pairs.append((anchor, participant, key))
    return pairs


def validate_earlier_match(payload: dict, *, match_id: str, platform: str, cutoff: datetime) -> tuple[bool, str, datetime | None, datetime | None]:
    info = payload.get("info") or {}
    if info.get("queueId") != 420:
        return False, "wrong_queue", None, None
    if str(info.get("platformId") or "").upper() != platform:
        return False, "wrong_platform", None, None
    if not _participants(payload):
        return False, "invalid_participants", None, None
    metadata_id = (payload.get("metadata") or {}).get("matchId")
    if metadata_id != match_id:
        return False, "match_id_mismatch", None, None
    start = millis_to_datetime(info.get("gameStartTimestamp") or info.get("gameCreation"))
    end = millis_to_datetime(info.get("gameEndTimestamp"))
    if start is None or end is None or not (start < cutoff and end <= cutoff and end >= start):
        return False, "invalid_or_late_timestamp", start, end
    return True, "ok", start, end


def build_history_index(matches: list[tuple[str, datetime, dict]]) -> dict[str, list[datetime]]:
    """Timestamp-sorted preceding-match indexes for every PUUID in cache."""
    times: dict[str, list[datetime]] = defaultdict(list)
    for mid, start, payload in matches:
        if start is None:
            continue
        for p in _participants(payload):
            times[p["puuid"]].append(start)
    return {k: sorted(values) for k, values in times.items()}


def summarize_anchor_coverage(state: dict, index: dict[str, list[datetime]], *, min_history: int, target_history: int) -> tuple[list[dict], dict]:
    rows = []
    for anchor in state["anchors"]:
        cutoff = datetime.fromisoformat(anchor["start_at"])
        participants = anchor["participants"]
        focal = anchor["focal_puuid"]
        focal_team = next(p["team_id"] for p in participants if p["puuid"] == focal)
        counts = {p["puuid"]: bisect_left(index.get(p["puuid"], []), cutoff) for p in participants}
        teammates = [counts[p["puuid"]] for p in participants if p["team_id"] == focal_team and p["puuid"] != focal]
        opponents = [counts[p["puuid"]] for p in participants if p["team_id"] != focal_team]
        rows.append({
            "match_id": anchor["match_id"],
            "start_at": anchor["start_at"],
            "focal_research_player_id": anchor["focal_research_player_id"],
            "focal_past_stored": counts[focal],
            "teammate_min_past_stored": min(teammates),
            "opponent_min_past_stored": min(opponents),
            "all_teammates_ge_min": int(all(n >= min_history for n in teammates)),
            "all_ten_ge_min": int(all(n >= min_history for n in counts.values())),
            "all_ten_ge_target": int(all(n >= target_history for n in counts.values())),
        })
    summary = {
        "anchors_selected": len(rows),
        "focal_with_all_four_teammates_ge_min": sum(r["all_teammates_ge_min"] for r in rows),
        "focal_with_all_ten_ge_min": sum(r["all_ten_ge_min"] for r in rows),
        "focal_with_all_ten_ge_target": sum(r["all_ten_ge_target"] for r in rows),
    }
    return rows, summary


def _write_coverage_report(factory, state: dict, *, out: Path, requests_used: int, list_calls: int, match_calls: int, matches_added: int, failed: str | None) -> dict:
    with factory() as session:
        games = session.execute(select(Match.match_id, Match.start_at, Match.payload).where(Match.queue_id == 420)).all()
        index = build_history_index([(g.match_id, g.start_at, g.payload) for g in games])
    config = state["config"]
    rows, coverage = summarize_anchor_coverage(state, index, min_history=config["min_history"], target_history=config["history"])
    path = out / "selected_match_coverage.csv"
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]) if rows else ["match_id"])
        writer.writeheader()
        writer.writerows(rows)
    pairs = plan_pairs(state)
    completed = sum(bool(state["lists"].get(key, {}).get("complete")) for _, _, key in pairs)
    report = {
        "experiment": "PREMATCH_TEAM_HISTORY_BACKFILL__NOT_SKILL_SCORING",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "config": config,
        "total_participant_anchor_pairs": len(pairs),
        "match_lists_completed": completed,
        "match_lists_remaining": len(pairs) - completed,
        "api_operations_used_this_run": requests_used,
        "match_list_calls_this_run": list_calls,
        "match_detail_calls_this_run": match_calls,
        "new_match_payloads_stored_this_run": matches_added,
        "excluded_match_ids_in_checkpoint": sum(len(v.get("excluded", {})) for v in state["lists"].values()),
        "coverage": coverage,
        "last_error": failed,
        "cached_match_history_completeness_verified": False,
        "skill_scores_calibrated": False,
        "good_bad_team_labels_generated": False,
        "note": "Coverage uses matches strictly BEFORE each anchor; availability alone is not a validated skill or team-quality score. API operation count may not include internal retry HTTP calls.",
    }
    _save_json(out / "backfill_report.json", report)
    return report


def backfill_team_history(
    *,
    sample_matches: int = 25,
    history: int = 20,
    min_history: int = 20,
    seed: int = 42,
    focal_player_id: int | None = None,
    max_api_requests: int = 100,
    output_dir: str = "research/reports/team_backfill",
    dry_run: bool = False,
    reset_selection: bool = False,
    client_factory=RiotClient,
) -> tuple[dict, Path]:
    from types import SimpleNamespace
    args = SimpleNamespace(sample_matches=sample_matches, history=history,
                           min_history=min_history, seed=seed,
                           focal_player_id=focal_player_id, max_api_requests=max_api_requests)
    config = _configuration(args)
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    checkpoint_path = out / "backfill_checkpoint.json"
    factory = get_session_factory()
    with factory() as session:
        state = load_or_create_checkpoint(session, path=checkpoint_path, config=config, reset=reset_selection)
        cached_ids = set(session.scalars(select(Match.match_id)).all())
    if dry_run:
        return _write_coverage_report(factory, state, out=out, requests_used=0,
                                      list_calls=0, match_calls=0, matches_added=0, failed=None), (out / "backfill_report.json").resolve()

    used = lists_called = matches_called = matches_added = 0
    error = None
    api = client_factory()
    try:
        for pair_index, (anchor, participant, key) in enumerate(plan_pairs(state), start=1):
            cutoff = datetime.fromisoformat(anchor["start_at"])
            end_time = cutoff_epoch_seconds(anchor["start_at"])
            entry = state["lists"].setdefault(key, {
                "ids": [], "next_start": 0, "complete": False, "excluded": {},
            })
            if not entry["complete"]:
                print(f"Participant {pair_index}/{len(state['anchors']) * 10}: "
                      f"{anchor['match_id']} list at cutoff", flush=True)
            # Retrieve match IDs strictly earlier than this anchor. Cache the
            # API list; reruns never need to request it again after completion.
            while not entry["complete"]:
                if used >= max_api_requests:
                    break
                needed = history - len(entry["ids"])
                if needed <= 0:
                    entry["complete"] = True
                    break
                count = min(100, needed)
                used += 1
                lists_called += 1
                try:
                    page = api.ranked_match_ids(
                        anchor["region"], participant["puuid"],
                        start=entry["next_start"], count=count,
                        end_time=end_time,
                    )
                except Exception as exc:
                    error = f"match-list request failed: {type(exc).__name__}: {exc}"
                    break
                if not isinstance(page, list):
                    error = "match-list API returned non-list response"
                    break
                entry["next_start"] += len(page)
                for mid in page:
                    if isinstance(mid, str) and mid not in entry["ids"] and mid != anchor["match_id"]:
                        entry["ids"].append(mid)
                entry["complete"] = len(page) < count or len(entry["ids"]) >= history
                _save_json(checkpoint_path, state)
                # Duplicate IDs in a page could otherwise cause repeated pagination.
                if not page:
                    entry["complete"] = True
            _save_json(checkpoint_path, state)
            if error or used >= max_api_requests and not entry["complete"]:
                break
            for mid in entry["ids"]:
                if mid in cached_ids or mid in entry["excluded"]:
                    continue
                if used >= max_api_requests:
                    break
                used += 1
                matches_called += 1
                try:
                    payload = api.match(anchor["region"], mid)
                except Exception as exc:
                    error = f"match-detail request failed: {type(exc).__name__}: {exc}"
                    break
                valid, reason, start, end = validate_earlier_match(
                    payload, match_id=mid, platform=anchor["platform"], cutoff=cutoff
                )
                if not valid:
                    entry["excluded"][mid] = reason
                    _save_json(checkpoint_path, state)
                    continue
                info = payload["info"]
                with factory.begin() as session:
                    result = session.execute(insert(Match).values(
                        match_id=mid, queue_id=420, start_at=start, end_at=end,
                        game_version=info.get("gameVersion"), payload=payload,
                    ).on_conflict_do_nothing(index_elements=[Match.match_id]))
                cached_ids.add(mid)
                if result.rowcount:
                    matches_added += 1
                    if matches_added % 10 == 0:
                        print(f"  Cached {matches_added} new earlier matches this run "
                              f"({used}/{max_api_requests} API operations)", flush=True)
                _save_json(checkpoint_path, state)
            if error or used >= max_api_requests:
                break
    finally:
        api.close()
    report = _write_coverage_report(factory, state, out=out, requests_used=used,
                                    list_calls=lists_called, match_calls=matches_called,
                                    matches_added=matches_added, failed=error)
    return report, (out / "backfill_report.json").resolve()
