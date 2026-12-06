"""Auxiliary experiment: predict wins in the following 30 *stored* ranked games.

This is NOT a rank-progression dataset. Historical rank labels do not exist.
Uninterrupted ranked-game history is NOT verified by the stored rows alone.
"""
from __future__ import annotations

import csv
import json
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select

from .db import Match, Player, PlayerMatch, get_session_factory
from .longitudinal import (
    OBSERVATION_GAMES,
    FUTURE_GAMES,
    build_longitudinal_features,
    candidate_window_end_positions,
)
from .quality import has_valid_past_features


@dataclass(frozen=True)
class WinWindow:
    player_id: int
    end_position: int
    history_end_utc: str
    future_end_utc: str
    features: dict[str, float | int]
    future_wins: int
    past_match_ids: frozenset[str]
    future_match_ids: frozenset[str]

    @property
    def all_match_ids(self) -> frozenset[str]:
        return self.past_match_ids | self.future_match_ids

    @property
    def target(self) -> int:
        return int(self.future_wins >= 16)

    def as_csv_row(self) -> dict:
        return {
            "research_player_id": self.player_id,
            "window_end_position": self.end_position,
            "history_end_utc": self.history_end_utc,
            "future_end_utc": self.future_end_utc,
            "future_wins": self.future_wins,
            "future_win_rate": self.future_wins / FUTURE_GAMES,
            "target_future_majority_wins": self.target,
            **self.features,
        }


def wins_in_future(future: list[dict]) -> int:
    """The only future field used for labeling is win (bool)."""
    if len(future) != FUTURE_GAMES:
        raise ValueError(f"Expected exactly {FUTURE_GAMES} future matches")
    outcomes = [row.get("win") for row in future]
    if any(not isinstance(win, bool) for win in outcomes):
        raise ValueError("Future win/loss is missing or not boolean")
    return sum(outcomes)


def windows_for_player(player_id: int, rows: list, stride: int = 10) -> tuple[list[WinWindow], Counter]:
    """Rows with .match_id/.start_at/.features, already sorted oldest-first.

    Both windows are composed from stored ranked games; completeness is unverified.
    Future metrics other than win must never enter model features.
    """
    result: list[WinWindow] = []
    skipped: Counter = Counter()
    for end in candidate_window_end_positions(len(rows), stride):
        past = rows[end - OBSERVATION_GAMES:end]
        future = rows[end:end + FUTURE_GAMES]
        combined = past + future
        if len(combined) != OBSERVATION_GAMES + FUTURE_GAMES:
            skipped["insufficient_window"] += 1
            continue
        if any(r.start_at is None for r in combined):
            skipped["missing_match_timestamps"] += 1
            continue
        if any(combined[k].start_at >= combined[k + 1].start_at
               for k in range(len(combined) - 1)):
            skipped["duplicate_or_unsorted_timestamps"] += 1
            continue
        ids = [r.match_id for r in combined]
        if len(set(ids)) != len(ids):
            skipped["duplicate_match_ids"] += 1
            continue
        if any(not has_valid_past_features(r.features) for r in past):
            skipped["invalid_past_features"] += 1
            continue
        try:
            future_win_count = wins_in_future([r.features for r in future])
            past_features = build_longitudinal_features([r.features for r in past])
        except (ValueError, TypeError):
            skipped["invalid_future_labels_or_features"] += 1
            continue
        result.append(WinWindow(
            player_id=int(player_id),
            end_position=end,
            history_end_utc=past[-1].start_at.isoformat(),
            future_end_utc=future[-1].start_at.isoformat(),
            features=past_features,
            future_wins=future_win_count,
            past_match_ids=frozenset(r.match_id for r in past),
            future_match_ids=frozenset(r.match_id for r in future),
        ))
    return result, skipped


def build_future_win_dataset(*, stride: int = 10, player_id: int | None = None) -> tuple[list[WinWindow], dict]:
    if stride < 1:
        raise ValueError("stride must be at least one")
    windows: list[WinWindow] = []
    skipped: Counter = Counter()
    factory = get_session_factory()
    with factory() as session:
        query = select(Player.id).order_by(Player.id)
        if player_id is not None:
            query = query.where(Player.id == player_id)
        ids = list(session.scalars(query))
        for pid in ids:
            rows = session.execute(
                select(Match.match_id, Match.start_at, PlayerMatch.features)
                .join(PlayerMatch, PlayerMatch.match_id == Match.match_id)
                .where(PlayerMatch.player_id == pid, Match.queue_id == 420)
                .order_by(Match.start_at, Match.match_id)
            ).all()
            if len(rows) < OBSERVATION_GAMES + FUTURE_GAMES:
                skipped["players_with_fewer_than_60_stored_matches"] += 1
                continue
            player_windows, player_skips = windows_for_player(int(pid), rows, stride=stride)
            windows.extend(player_windows)
            skipped.update(player_skips)
    report = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "experiment": "AUXILIARY_FUTURE_WIN_MAJORITY__NOT_RANK_PROGRESSION",
        "label": "win_at_least_16_of_next_30_STORED_ranked_games",
        "observation_window": OBSERVATION_GAMES,
        "future_window": FUTURE_GAMES,
        "stride": stride,
        "unique_players": len({w.player_id for w in windows}),
        "candidate_labeled_windows": len(windows),
        "positive_windows": sum(w.target for w in windows),
        "negative_windows": sum(1 - w.target for w in windows),
        "skipped": dict(skipped),
        "rank_progression_labels": 0,
        "ranked_match_history_completeness_verified": False,
        "warning": (
            "Labels describe the next 30 STORED games, not necessarily the next "
            "30 actual games. No historical rank label is inferred. Overlapping "
            "windows and shared matches are not independent observations."
        ),
    }
    return windows, report


def export_future_win_dataset(windows: list[WinWindow], report: dict, output_dir: str) -> tuple[Path, Path]:
    root = Path(output_dir)
    root.mkdir(parents=True, exist_ok=True)
    csv_path = root / "future_win_windows.csv"
    report_path = root / "future_win_dataset_manifest.json"
    if windows:
        with csv_path.open("w", newline="", encoding="utf-8") as fp:
            writer = csv.DictWriter(fp, fieldnames=list(windows[0].as_csv_row()))
            writer.writeheader()
            writer.writerows(w.as_csv_row() for w in windows)
    else:
        csv_path.write_text("", encoding="utf-8")
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return csv_path.resolve(), report_path.resolve()
