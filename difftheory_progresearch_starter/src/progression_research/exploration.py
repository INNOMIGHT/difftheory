"""Read-only exploratory statistics over past-only 30-game feature windows.

These are NOT progression examples and have NO labels.
"""
from __future__ import annotations

import csv
import json
import math
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean, median, stdev

from sqlalchemy import select

from .db import Match, Player, PlayerMatch, get_session_factory
from .longitudinal import build_longitudinal_features, candidate_window_end_positions
from .quality import has_valid_past_features


def summary_of_feature_rows(rows: list[dict]) -> dict:
    """Aggregate per-window numeric values, without treating overlapping rows as independent."""
    if not rows:
        return {"windows": 0, "players": 0, "feature_statistics": {}}
    keys = sorted(k for k in rows[0] if k not in {"research_player_id", "window_end_position", "history_end_utc"})
    result = {}
    for k in keys:
        values = [float(row[k]) for row in rows if row.get(k) is not None]
        if not values or any(not math.isfinite(x) for x in values):
            continue
        result[k] = {
            "count": len(values),
            "mean": mean(values),
            "median": median(values),
            "min": min(values),
            "max": max(values),
            "std": stdev(values) if len(values) > 1 else None,
        }
    return {
        "windows": len(rows),
        "players": len({r["research_player_id"] for r in rows}),
        "feature_statistics": result,
    }


def build_exploration(*, stride: int = 10, player_id: int | None = None) -> tuple[list[dict], dict]:
    if stride < 1:
        raise ValueError("stride must be at least 1")
    factory = get_session_factory()
    results: list[dict] = []
    skipped = Counter()
    with factory() as session:
        q = select(Player.id).order_by(Player.id)
        if player_id is not None:
            q = q.where(Player.id == player_id)
        ids = list(session.scalars(q))
        for pid in ids:
            matches = session.execute(
                select(Match.match_id, Match.start_at, PlayerMatch.features)
                .join(PlayerMatch, PlayerMatch.match_id == Match.match_id)
                .where(PlayerMatch.player_id == pid, Match.queue_id == 420)
                .order_by(Match.start_at, Match.match_id)
            ).all()
            if len(matches) < 60:
                skipped["players_with_fewer_than_60_matches"] += 1
                continue
            for end in candidate_window_end_positions(len(matches), stride):
                past = matches[end - 30:end]
                future = matches[end:end + 30]
                # Future rows are used to check their existence ONLY.
                if len(future) != 30 or any(r.start_at is None for r in future):
                    skipped["windows_missing_future_timestamps"] += 1
                    continue
                if any(r.start_at is None or not has_valid_past_features(r.features) for r in past):
                    skipped["windows_missing_past_features"] += 1
                    continue
                features = build_longitudinal_features([r.features for r in past])
                results.append({
                    "research_player_id": int(pid),
                    "window_end_position": end,
                    "history_end_utc": past[-1].start_at.isoformat(),
                    **features,
                })
    report = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "purpose": "UNLABELED longitudinal feature exploration ONLY",
        "stride": stride,
        "observation_matches": 30,
        "future_matches_used_as_features": False,
        "verified_progression_labels": 0,
        "warning": "Overlapping windows and repeated windows for the same player are dependent; do not treat as independent study participants. Match-history completeness remains unverified.",
        "skipped": dict(skipped),
        **summary_of_feature_rows(results),
    }
    return results, report


def export_exploration(rows: list[dict], report: dict, output_dir: str) -> tuple[Path, Path]:
    root = Path(output_dir)
    root.mkdir(parents=True, exist_ok=True)
    csv_path = root / "longitudinal_feature_preview.csv"
    json_path = root / "longitudinal_feature_summary.json"
    if rows:
        with csv_path.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
    else:
        csv_path.write_text("", encoding="utf-8")
    json_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return csv_path.resolve(), json_path.resolve()
