from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from progression_research.team_backfill import (
    _configuration, _save_json, choose_anchor_matches, cutoff_epoch_seconds,
    build_history_index, summarize_anchor_coverage, validate_earlier_match,
    plan_pairs, load_or_create_checkpoint,
)
from progression_research.riot import RiotClient


def make_payload(match_id='EUW1_300', *, start_millis=2000000, end_millis=2400000, platform='EUW1', queue=420):
    return {
        'metadata': {'matchId': match_id},
        'info': {
            'queueId': queue,
            'platformId': platform,
            'gameStartTimestamp': start_millis,
            'gameEndTimestamp': end_millis,
            'participants': [
                {'puuid': f'p{x}', 'teamId': 100 if x < 5 else 200}
                for x in range(10)
            ],
        },
    }


def test_anchor_selection_reproducible_and_distinct():
    stamp = datetime(2026, 10, 1, tzinfo=timezone.utc)
    records = [(f'EUW1_{n}', stamp + timedelta(days=n),
                make_payload(f'EUW1_{n}')) for n in range(20)]
    registered = {'p0': 1, 'p8': 2}
    a = choose_anchor_matches(records, registered, sample_matches=3, seed=42)
    b = choose_anchor_matches(records[::-1], registered, sample_matches=3, seed=42)
    assert a == b
    assert len(a) == 3
    assert len({r['match_id'] for r in a}) == 3
    assert a[0]['focal_puuid'] == 'p0'
    assert len(a[0]['participants']) == 10


def test_anchor_focal_filter():
    stamp = datetime(2026, 10, 1, tzinfo=timezone.utc)
    rows = [('EUW1_301', stamp, make_payload('EUW1_301'))]
    assert len(choose_anchor_matches(rows, {'p8': 8}, sample_matches=1, seed=1, focal_player_id=8)) == 1
    assert choose_anchor_matches(rows, {'p8': 8}, sample_matches=1, seed=1, focal_player_id=2) == []


def test_cutoff_strictly_precedes_anchor_timestamp():
    assert cutoff_epoch_seconds('2026-10-01T12:00:00+00:00') == int(datetime(2026, 10, 1, 12, 0, tzinfo=timezone.utc).timestamp()) - 1
    with pytest.raises(ValueError):
        cutoff_epoch_seconds('2026-10-01T12:00:00')


def test_only_earlier_matches_accepted_and_verified():
    boundary = datetime.fromtimestamp(3000, tz=timezone.utc)
    ok, reason, start, end = validate_earlier_match(
        make_payload(), match_id='EUW1_300', platform='EUW1', cutoff=boundary)
    assert ok and reason == 'ok' and end < boundary
    for payload, reason_expected in [
        (make_payload(end_millis=3100000), 'invalid_or_late_timestamp'),
        (make_payload(platform='NA1'), 'wrong_platform'),
        (make_payload(queue=430), 'wrong_queue'),
        (make_payload('EUW1_301'), 'match_id_mismatch'),
    ]:
        ok, reason, *_ = validate_earlier_match(payload, match_id='EUW1_300', platform='EUW1', cutoff=boundary)
        assert not ok and reason == reason_expected


def test_coverage_excludes_anchor_and_later_data():
    stamp = datetime(2026, 10, 1, tzinfo=timezone.utc)
    games = []
    for n in range(5):
        games.append((f'EUW1_{n}', stamp + timedelta(hours=n), make_payload(f'EUW1_{n}')))
    history = build_history_index(games)
    anchor = {
        'match_id': 'EUW1_2', 'start_at': (stamp + timedelta(hours=2)).isoformat(),
        'focal_puuid': 'p0', 'focal_research_player_id': 1,
        'participants': [{'puuid': f'p{i}', 'team_id': 100 if i < 5 else 200} for i in range(10)],
    }
    state = {'anchors': [anchor]}
    rows, summary = summarize_anchor_coverage(state, history, min_history=2, target_history=5)
    assert rows[0]['focal_past_stored'] == 2
    assert summary['focal_with_all_ten_ge_min'] == 1
    assert summary['focal_with_all_ten_ge_target'] == 0
    assert len(plan_pairs(state)) == 10


def test_riot_client_includes_optional_endtime():
    client = object.__new__(RiotClient)
    calls = []
    client.request = lambda region, path, params: calls.append((region, path, params)) or []
    client.ranked_match_ids('europe', 'puuid', start=0, count=20, end_time=1000)
    assert calls[0][2]['endTime'] == 1000
    client.ranked_match_ids('europe', 'puuid', start=10, count=100)
    assert 'endTime' not in calls[1][2]


def test_checkpoint_rejects_mismatched_flags(tmp_path):
    path = tmp_path / 'checkpoint.json'
    state = {'version': 1, 'config': {'history': 20}, 'anchors': [], 'lists': {}}
    _save_json(path, state)
    class NoDatabaseSession:
        pass
    assert load_or_create_checkpoint(NoDatabaseSession(), path=path, config={'history': 20}, reset=False) == state
    with pytest.raises(ValueError, match='different settings'):
        load_or_create_checkpoint(NoDatabaseSession(), path=path, config={'history': 50}, reset=False)


def test_bad_config_rejected():
    from types import SimpleNamespace
    args = SimpleNamespace(history=10, min_history=20, sample_matches=1,
        max_api_requests=10, seed=42, focal_player_id=None)
    with pytest.raises(ValueError):
        _configuration(args)


def test_atomic_checkpoint_retries_windows_lock(tmp_path, monkeypatch):
    import pathlib
    path = tmp_path / "checkpoint.json"
    _save_json(path, {"step": 1})
    original = pathlib.Path.replace
    attempts = {"n": 0}

    def flaky_replace(self, target):
        if pathlib.Path(target) == path and attempts["n"] < 2:
            attempts["n"] += 1
            raise PermissionError("simulated Windows destination lock")
        return original(self, target)

    monkeypatch.setattr(pathlib.Path, "replace", flaky_replace)
    monkeypatch.setattr("progression_research.team_backfill.time.sleep", lambda _: None)
    _save_json(path, {"step": 2})
    assert attempts["n"] == 2
    assert json.loads(path.read_text(encoding="utf-8")) == {"step": 2}


def test_atomic_checkpoint_preserves_recovery_file_on_permanent_lock(tmp_path, monkeypatch):
    import pathlib
    path = tmp_path / "checkpoint.json"
    _save_json(path, {"step": 1})
    original = pathlib.Path.replace

    def always_locked(self, target):
        if pathlib.Path(target) == path:
            raise PermissionError("simulated permanent Windows lock")
        return original(self, target)

    monkeypatch.setattr(pathlib.Path, "replace", always_locked)
    monkeypatch.setattr("progression_research.team_backfill.time.sleep", lambda _: None)
    with pytest.raises(PermissionError, match="recovery copy"):
        _save_json(path, {"step": 2})
    assert json.loads(path.read_text(encoding="utf-8")) == {"step": 1}
    recovery = list(tmp_path.glob(".checkpoint.*.pending.json"))
    assert len(recovery) == 1
    assert json.loads(recovery[0].read_text(encoding="utf-8")) == {"step": 2}
