"""Research-only bridge from Riot Match-V5 data to original DiffTheory impact analyzers.

Input: complete Match-V5 match detail + *matching* Match-V5 timeline.
Output: same per-player heuristic impact_summary that DiffTheory computes.
No claims of intrinsic skill or causal individual contribution.
Never use the target match's result or impact summary as a pre-match predictor.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from .difftheory_impact.positive_moment_analyzer import PositiveMomentAnalyzer
from .difftheory_impact.critical_moment_analyzer import CriticalMomentAnalyzer
from .difftheory_impact.impact_summary import ImpactSummary

IMPACT_METHOD_VERSION = "difftheory-1.3.1-impact-exact"  # source snapshot: app.zip


def _positive_int(value: object, label: str) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Missing/invalid {label}") from exc
    if number < 1:
        raise ValueError(f"Expected positive {label}")
    return number


def _match_id(payload: dict) -> str:
    return str((payload.get("metadata") or {}).get("matchId") or "")


def _to_participants(match_data: dict):
    rows = (match_data.get("info") or {}).get("participants") or []
    if len(rows) != 10:
        raise ValueError(f"Expected 10 match participants, got {len(rows)}")
    objects = []
    for row in rows:
        pid = _positive_int(row.get("participantId"), "participantId")
        team_id = int(row.get("teamId") or 0)
        if team_id not in (100, 200):
            raise ValueError(f"Invalid participant teamId: {team_id}")
        objects.append(SimpleNamespace(
            participant_id=pid,
            team_id=team_id,
            puuid=row.get("puuid"),
            role=row.get("teamPosition") or row.get("individualPosition"),
            champion=row.get("championName"),
        ))
    if {p.participant_id for p in objects} != set(range(1, 11)):
        raise ValueError("Participant IDs must be unique 1..10")
    return objects


def _to_timeline(timeline: dict):
    frames = (timeline.get("info") or {}).get("frames") or []
    if not frames:
        raise ValueError("Timeline has no frames; cannot compute exact DiffTheory impact")
    all_frames = []
    events = []
    for source_frame in frames:
        timestamp = int(source_frame.get("timestamp") or 0)
        pf = source_frame.get("participantFrames") or {}
        for key, frame in pf.items():
            pid = _positive_int(frame.get("participantId") or key, "timeline participantId")
            pos = frame.get("position") or {}
            all_frames.append(SimpleNamespace(
                participant_id=pid,
                timestamp_ms=timestamp,
                total_gold=frame.get("totalGold"),
                xp=frame.get("xp"),
                level=frame.get("level"),
                minions_killed=frame.get("minionsKilled"),
                jungle_minions_killed=frame.get("jungleMinionsKilled"),
                position_x=pos.get("x"),
                position_y=pos.get("y"),
            ))
        for raw in source_frame.get("events") or []:
            event_type = raw.get("type") or ""
            events.append(SimpleNamespace(
                timestamp_ms=int(raw.get("timestamp") or timestamp),
                event_type=event_type,
                killer_id=raw.get("killerId"),
                victim_id=raw.get("victimId"),
                team_id=raw.get("killerTeamId") or raw.get("teamId"),
                raw_data=raw,
            ))
    if not all_frames:
        raise ValueError("Timeline has no participant frame data")
    return all_frames, events


def compute_match_net_impact(match_data: dict, timeline: dict) -> dict:
    """Run original DiffTheory analyzers on all ten participants, without DB writes."""
    mid = _match_id(match_data)
    timeline_id = _match_id(timeline)
    if not mid or mid != timeline_id:
        raise ValueError(f"Match/timeline ID mismatch: {mid!r} != {timeline_id!r}")
    if (match_data.get("info") or {}).get("queueId") != 420:
        raise ValueError("Research pilot restricted to ranked Solo/Duo queue 420")

    participants = _to_participants(match_data)
    frames, events = _to_timeline(timeline)
    positive_analyzer = PositiveMomentAnalyzer()
    critical_analyzer = CriticalMomentAnalyzer()
    summary_builder = ImpactSummary()

    results = []
    for player in participants:
        positives = positive_analyzer.analyze(player=player, events=events)
        negatives = critical_analyzer.analyze(
            player=player, participants=participants, frames=frames, events=events
        )
        summary = summary_builder.build(
            critical_moments=negatives["critical_moments"],
            positive_moments=positives["positive_moments"],
        )
        results.append({
            "participant_id": player.participant_id,
            "team_id": player.team_id,
            "role": player.role,
            "champion": player.champion,
            **summary,
        })

    return {
        "match_id": mid,
        "method_version": IMPACT_METHOD_VERSION,
        "metric_type": "descriptive_per_match_heuristic_not_skill_rating",
        "participants": results,
    }


def preview_net_impact(
    *, match_id: str, timeline_path: str | None = None,
    output_dir: str = "research/reports/net_impact",
) -> tuple[dict, Path]:
    """Preview original heuristic for a stored match; request timeline only if needed."""
    from sqlalchemy import select
    from .db import Match, get_session_factory
    from .riot import RiotClient, PLATFORM_TO_REGION

    factory = get_session_factory()
    with factory() as session:
        match = session.execute(select(Match).where(Match.match_id == match_id)).scalar_one_or_none()
        if match is None:
            raise ValueError(f"Match not found in research DB: {match_id}")
        detail = match.payload

    if timeline_path is not None:
        timeline = json.loads(Path(timeline_path).read_text(encoding="utf-8"))
    else:
        platform = str((detail.get("info") or {}).get("platformId") or "").upper()
        region = PLATFORM_TO_REGION.get(platform)
        if not region:
            raise ValueError(f"Unsupported platform: {platform}")
        client = RiotClient()
        try:
            timeline = client.timeline(region, match_id)
        finally:
            client.close()

    result = compute_match_net_impact(detail, timeline)
    target = Path(output_dir)
    target.mkdir(parents=True, exist_ok=True)
    safe_name = "".join(c for c in match_id if c.isalnum() or c in ("_", "-"))
    path = target / f"{safe_name}_impact.json"
    path.write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result, path
