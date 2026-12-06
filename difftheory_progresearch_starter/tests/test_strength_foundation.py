"""v1.2: reproducible, read-only, pre-match-feature regression tests."""
from __future__ import annotations
import csv
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from progression_research.net_impact import IMPACT_METHOD_VERSION
from progression_research.strength_foundation import (
    create_foundation_dataset, build_strength_foundation, _duration_reason,
)

BASE = datetime(2026, 7, 1, tzinfo=timezone.utc)
ROLES = ['TOP', 'JUNGLE', 'MIDDLE', 'BOTTOM', 'UTILITY']
PS = [f'player-{i}' for i in range(10)]


def detail(mid, *, target=False, index=0, duration=1800, target_win_team=100):
    players = []
    for i, puuid in enumerate(PS):
        role = 'JUNGLE' if i == 0 and index == 1 and not target else ROLES[i % 5]
        team = 100 if i < 5 else 200
        players.append({
            'puuid': puuid, 'participantId': i + 1, 'teamId': team,
            'teamPosition': role, 'win': team == target_win_team,
            'kills': 5, 'deaths': 2, 'assists': 4,
            'totalMinionsKilled': 130, 'neutralMinionsKilled': 10,
            'goldEarned': 16000, 'champExperience': 13000,
            'totalDamageDealtToChampions': 18000,
        })
    return {'metadata': {'matchId': mid}, 'info': {
        'platformId': 'EUW1', 'queueId': 420, 'gameDuration': duration,
        'participants': players,
    }}


def cache(mid, val=6):
    return {'match_id': mid, 'method_version': IMPACT_METHOD_VERSION,
            'participants': [{'participant_id': i + 1, 'net_impact': val + i,
                              'positive_impact_total': val + i + 3,
                              'negative_impact_total': 3} for i in range(10)]}


def fixtures(*, invalid_count=1, target_win_team=100):
    target_start = BASE + timedelta(hours=50)
    records = [('EUW1_target', target_start, target_start + timedelta(minutes=30),
                detail('EUW1_target', target=True, target_win_team=target_win_team))]
    cached = {}
    for i in range(1, 21):
        mid = f'EUW1_hist_{i}'
        payload = detail(mid, index=i, duration=120 if i <= invalid_count else 1800)
        records.append((mid, BASE + timedelta(hours=i), BASE + timedelta(hours=i, minutes=30), payload))
        cached[mid] = cache(mid, 4 if i % 2 else 10)
    # Intentionally tempting: target and future high Net Impact must not enter features.
    cached['EUW1_target'] = cache('EUW1_target', 9999)
    future = detail('EUW1_future', duration=1800)
    records.append(('EUW1_future', target_start + timedelta(hours=1),
                    target_start + timedelta(hours=1, minutes=30), future))
    cached['EUW1_future'] = cache('EUW1_future', 9999)
    rows = [{
        'target_match_id': 'EUW1_target', 'target_start_at': target_start.isoformat(),
        'participant_id': str(i+1), 'team_id': '100' if i < 5 else '200',
        'role': ROLES[i % 5], 'focal': str(int(i == 0)), 'puuid': PS[i],
        'history_selected': '20', 'history_with_impact': '20',
        'history_complete': '1',
    } for i in range(10)]
    return rows, records, cached


def test_duration_reason_and_19_of_20_not_null():
    rows, records, cached = fixtures(invalid_count=1)
    features, issues, contexts, labels, report = create_foundation_dataset(
        profile_rows=rows, match_records=records, cached=cached)
    first = features[0]
    assert first['history_complete'] == 1
    assert first['duration_games_valid'] == 19
    assert first['duration_games_invalid'] == 1
    assert first['duration_quality_pass'] == 1
    assert first['mean_net_impact_per_30min_valid_only'] is not None
    assert first['mean_cs_per_min_valid_only'] == pytest.approx(140/30)
    assert first['role_games'] == 19  # one previous game was Jungle
    assert first['same_role_mean_impact'] is not None
    assert first['opposite_laner_comparisons'] == 20  # opponent with same realized role remains available
    assert len(issues) == 10
    assert issues[0]['reason'] == 'under_5_minutes_or_unexpected_units'
    assert len(contexts) == 1
    assert contexts[0]['teammate_count'] == 4
    assert contexts[0]['opponent_count'] == 5
    assert len(labels) == 2
    assert report['independent_target_matches_for_outcome_evaluation'] == 1
    assert report['model_training_readiness'] == 'NOT_READY'


def test_low_duration_coverage_is_null_and_not_zero():
    rows, records, cached = fixtures(invalid_count=5)
    feats, issues, *_ = create_foundation_dataset(profile_rows=rows, match_records=records,
                                                   cached=cached)
    assert feats[0]['duration_games_valid'] == 15
    assert feats[0]['duration_quality_pass'] == 0
    assert feats[0]['mean_net_impact_per_30min_valid_only'] is None
    assert feats[0]['mean_cs_per_min_valid_only'] is None
    assert feats[0]['mean_net_impact'] is not None


def test_unavailable_impact_prevents_complete_features():
    rows, records, cached = fixtures()
    del cached['EUW1_hist_1']
    for row in rows:
        row['history_with_impact'] = '19'
        row['history_complete'] = '0'
    feats, *_ = create_foundation_dataset(profile_rows=rows, match_records=records, cached=cached)
    assert all(r['history_complete'] == 0 for r in feats)
    assert all(r['mean_net_impact'] is None for r in feats)


def test_target_outcomes_are_only_in_separate_labels():
    rows, records, cached = fixtures(target_win_team=100)
    feats1, _, _, labels1, _ = create_foundation_dataset(profile_rows=rows, match_records=records, cached=cached)
    target = records[0]
    records[0] = (target[0], target[1], target[2], detail('EUW1_target', target=True, target_win_team=200))
    feats2, _, _, labels2, _ = create_foundation_dataset(profile_rows=rows, match_records=records, cached=cached)
    assert feats1 == feats2
    assert labels1 != labels2
    assert all('win' not in r and 'target_win' not in r for r in feats1)
    assert all(abs(r['mean_net_impact']) < 100 for r in feats1)


def test_reject_changed_history_or_wrong_time():
    rows, records, cached = fixtures()
    bad_rows = [r.copy() for r in rows]
    bad_rows[0]['history_selected'] = '19'
    with pytest.raises(ValueError, match='selection changed'):
        create_foundation_dataset(profile_rows=bad_rows, match_records=records, cached=cached)
    bad_rows = [r.copy() for r in rows]
    bad_rows[0]['target_start_at'] = BASE.isoformat()
    with pytest.raises(ValueError, match='start timestamp'):
        create_foundation_dataset(profile_rows=bad_rows, match_records=records, cached=cached)


def test_validation_and_duration_reasons():
    rows, records, cached = fixtures()
    with pytest.raises(ValueError):
        create_foundation_dataset(profile_rows=rows, match_records=records, cached=cached,
                                  min_duration_fraction=0)
    with pytest.raises(ValueError):
        create_foundation_dataset(profile_rows=rows, match_records=records, cached=cached,
                                  role_prior_games=-1)
    assert _duration_reason(detail('m', duration=9000)) == 'over_120_minutes_or_unexpected_units'
    assert _duration_reason(detail('m', duration=None)) == 'missing_or_non_numeric'


class FakeResult:
    def __init__(self, rows): self.rows = rows
    def all(self): return self.rows


class FakeSession:
    def __init__(self, records): self.records = records
    def __enter__(self): return self
    def __exit__(self, *args): return None
    def execute(self, _query):
        return FakeResult([SimpleNamespace(match_id=mid, start_at=start, end_at=end,
                                           payload=payload) for mid,start,end,payload in self.records])


def test_end_to_end_writes_separate_outputs_and_does_not_change_cache(tmp_path):
    rows, records, cached = fixtures()
    input_csv = tmp_path/'input.csv'
    with input_csv.open('w', encoding='utf-8', newline='') as fp:
        w = csv.DictWriter(fp, fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
    cache_dir = tmp_path/'cache'/IMPACT_METHOD_VERSION
    cache_dir.mkdir(parents=True)
    for mid, blob in cached.items():
        (cache_dir/f'{mid}.json').write_text(json.dumps(blob))
    cache_before = (cache_dir/'EUW1_hist_1.json').read_bytes()
    report, output = build_strength_foundation(
        input_csv=str(input_csv), impact_cache_dir=str(tmp_path/'cache'),
        output_dir=str(tmp_path/'output'), session_factory=lambda: FakeSession(records))
    assert output.is_file()
    assert report['api_requests'] == 0 and report['database_writes'] == 0
    assert len(list(csv.DictReader((output.parent/'prematch_player_features.csv').open()))) == 10
    assert len(list(csv.DictReader((output.parent/'target_team_labels_SEPARATE.csv').open()))) == 2
    assert len(list(csv.DictReader((output.parent/'focal_team_context_preview.csv').open()))) == 1
    assert (cache_dir/'EUW1_hist_1.json').read_bytes() == cache_before
