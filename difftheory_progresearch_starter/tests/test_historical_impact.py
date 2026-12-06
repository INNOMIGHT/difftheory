from __future__ import annotations

import csv
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from progression_research.historical_impact import (
    _load_targets, _valid_cache, select_previous_matches,
    summarize_impact_history, collect_historical_impact,
)
from progression_research.net_impact import IMPACT_METHOD_VERSION


def at(n: int):
    return datetime(2026, 7, 1, tzinfo=timezone.utc) + timedelta(hours=n)


def detail(mid, puuids, duration=1800):
    participants = []
    for ix, puuid in enumerate(puuids, start=1):
        participants.append({
            "puuid": puuid, "participantId": ix,
            "teamId": 100 if ix <= 5 else 200,
            "teamPosition": ["TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY"][(ix - 1) % 5],
        })
    return {"metadata": {"matchId": mid}, "info": {
        "queueId": 420, "platformId": "EUW1", "gameDuration": duration,
        "participants": participants,
    }}


def impact(mid, puuids, value=5):
    return {
        "match_id": mid, "method_version": IMPACT_METHOD_VERSION,
        "participants": [
            {"participant_id": ix, "net_impact": value,
             "positive_impact_total": value + 2, "negative_impact_total": 2}
            for ix, _ in enumerate(puuids, 1)
        ],
    }


def test_previous_matches_prevents_future_target_and_unfinished_leakage():
    puuids = [f"p{i}" for i in range(10)]
    records = [
        ("EUW1_early", at(1), at(2), detail("EUW1_early", puuids)),
        ("EUW1_overlap", at(8), at(11), detail("EUW1_overlap", puuids)),
        ("EUW1_target", at(10), at(11), detail("EUW1_target", puuids)),
        ("EUW1_future", at(12), at(13), detail("EUW1_future", puuids)),
        ("EUW1_no_end", at(3), None, detail("EUW1_no_end", puuids)),
        ("KR_wrongplatform", at(2), at(3), {**detail("KR_wrongplatform", puuids), "info": {**detail("KR_wrongplatform", puuids)["info"], "platformId": "KR"}}),
    ]
    selected = select_previous_matches(records, puuid="p0", target_start_at=at(10),
                                        history=20, platform="EUW1")
    assert [mid for mid, _ in selected] == ["EUW1_early"]


def test_previous_matches_order_and_limit():
    puuids = [f"p{i}" for i in range(10)]
    records = [(f"EUW1_{i}", at(i), at(i + 0.5), detail(f"EUW1_{i}", puuids)) for i in range(1, 8)]
    selected = select_previous_matches(records, puuid="p0", target_start_at=at(10),
                                       history=3, platform="EUW1")
    assert [x[0] for x in selected] == ["EUW1_7", "EUW1_6", "EUW1_5"]


def test_cache_rejects_wrong_version_and_partial_participants():
    ps = [f"p{i}" for i in range(10)]
    blob = impact("EUW1_1", ps)
    assert _valid_cache(blob, "EUW1_1")
    assert not _valid_cache(blob, "EUW1_2")
    blob["method_version"] = "obsolete"
    assert not _valid_cache(blob, "EUW1_1")
    blob["method_version"] = IMPACT_METHOD_VERSION
    blob["participants"].pop()
    assert not _valid_cache(blob, "EUW1_1")


def test_missing_impact_yields_null_features_not_zero():
    ps = [f"p{i}" for i in range(10)]
    selected = [(f"EUW1_{i}", detail(f"EUW1_{i}", ps)) for i in range(20)]
    cached = {mid: impact(mid, ps, 5) for mid, _ in selected[:19]}
    result = summarize_impact_history(selected, puuid="p0", role="TOP", cached=cached, min_history=20)
    assert result["history_with_impact"] == 19
    assert result["history_complete"] == 0
    assert result["mean_net_impact"] is None


def test_complete_impact_summary_and_trend():
    ps = [f"p{i}" for i in range(10)]
    selected = [(f"EUW1_{i}", detail(f"EUW1_{i}", ps)) for i in range(20)]
    cached = {mid: impact(mid, ps, 10 if i < 10 else 0) for i, (mid, _) in enumerate(selected)}
    r = summarize_impact_history(selected, puuid="p0", role="TOP", cached=cached, min_history=20)
    assert r["history_complete"] == 1
    assert r["mean_net_impact"] == 5
    assert r["net_impact_recent_minus_older"] == 10
    assert r["mean_net_impact_per_30min"] == 5
    assert r["same_role_games"] == 20


def test_load_targets_only_fully_covered(tmp_path):
    anchors = [{"match_id": "EUW1_1"}, {"match_id": "EUW1_2"}]
    (tmp_path / "backfill_checkpoint.json").write_text(json.dumps({"config": {"history": 20}, "anchors": anchors}))
    with (tmp_path / "selected_match_coverage.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["match_id", "all_ten_ge_min"])
        w.writeheader()
        w.writerow({"match_id": "EUW1_1", "all_ten_ge_min": 1})
        w.writerow({"match_id": "EUW1_2", "all_ten_ge_min": 0})
    assert [r["match_id"] for r in _load_targets(tmp_path, selected_match_id=None, minimum=20)] == ["EUW1_1"]
    with pytest.raises(ValueError):
        _load_targets(tmp_path, selected_match_id="EUW1_2", minimum=20)
    with pytest.raises(ValueError):
        _load_targets(tmp_path, selected_match_id=None, minimum=50)


class FakeResult:
    def __init__(self, rows):
        self.rows = rows
    def all(self):
        return self.rows


class FakeSession:
    def __init__(self, records):
        self.records = records
    def __enter__(self):
        return self
    def __exit__(self, *args):
        pass
    def execute(self, query):
        return FakeResult([SimpleNamespace(match_id=a, start_at=b, end_at=c, payload=d)
                           for a,b,c,d in self.records])


class FakeClient:
    requests = []
    def timeline(self, region, match_id):
        self.requests.append(match_id)
        return {"metadata": {"matchId": match_id}, "info": {"frames": [{"timestamp": 1, "participantFrames": {}}]}}
    def close(self):
        pass


def test_dry_run_then_resume_with_versioned_cache(tmp_path, monkeypatch):
    ps = [f"p{i}" for i in range(10)]
    backfill = tmp_path / "backfill"
    backfill.mkdir()
    anchor = {"match_id": "EUW1_target", "start_at": at(30).isoformat(), "focal_puuid": "p0"}
    (backfill / "backfill_checkpoint.json").write_text(json.dumps({"config": {"history": 20}, "anchors": [anchor]}))
    (backfill / "selected_match_coverage.csv").write_text("match_id,all_ten_ge_min\nEUW1_target,1\n")
    records = [("EUW1_target", at(30), at(31), detail("EUW1_target", ps))]
    for i in range(1,21):
        records.append((f"EUW1_{i}", at(i), at(i) + timedelta(minutes=30), detail(f"EUW1_{i}", ps)))
    factory = lambda: FakeSession(records)
    out = tmp_path / "result"
    report, path = collect_historical_impact(backfill_dir=str(backfill), history=20,
                                              min_history=20, max_api_requests=0, dry_run=True,
                                              output_dir=str(out), session_factory=factory)
    assert report["unique_historical_matches_needed"] == 20
    assert report["api_operations_this_run"] == 0
    assert report["player_target_profiles_complete_impact"] == 0

    # Patch only impact calculation, keeping all caching, selection and reporting real.
    monkeypatch.setattr("progression_research.historical_impact.compute_match_net_impact",
                        lambda payload, timeline: impact(payload["metadata"]["matchId"], ps))
    FakeClient.requests = []
    report2, _ = collect_historical_impact(backfill_dir=str(backfill), history=20,
                                           min_history=20, max_api_requests=10,
                                           output_dir=str(out), client_factory=FakeClient,
                                           session_factory=factory)
    assert report2["unique_historical_impact_cached"] == 10
    assert report2["api_operations_this_run"] == 10
    report3, path = collect_historical_impact(backfill_dir=str(backfill), history=20,
                                              min_history=20, max_api_requests=20,
                                              output_dir=str(out), client_factory=FakeClient,
                                              session_factory=factory)
    assert report3["unique_historical_impact_cached"] == 20
    assert report3["unique_historical_impact_remaining"] == 0
    assert report3["player_target_profiles_complete_impact"] == 10
    assert report3["targets_with_all_ten_complete_impact"] == 1
    assert len(FakeClient.requests) == 20
    csv_rows = list(csv.DictReader(path.open(newline="")))
    assert len(csv_rows) == 10
    assert all(float(r["mean_net_impact"]) == 5 for r in csv_rows)
