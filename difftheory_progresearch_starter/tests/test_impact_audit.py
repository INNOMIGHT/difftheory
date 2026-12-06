"""v1.1 diagnostic tests: historical-only features; no Riot requests."""
import copy
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from progression_research.impact_audit import analyze_profiles, audit_historical_impact
from progression_research.net_impact import IMPACT_METHOD_VERSION


START = datetime(2026, 7, 5, tzinfo=timezone.utc)
ROLES = ['TOP', 'JUNGLE', 'MIDDLE', 'BOTTOM', 'UTILITY']
PUUIDS = [f'p{i}' for i in range(10)]


def payload(mid: str, *, duration=1800, target=False, index=0):
    participants = [{
        'puuid': p,
        'participantId': i + 1,
        'teamId': 100 if i < 5 else 200,
        'teamPosition': 'JUNGLE' if i == 0 and index == 1 and not target else ROLES[i % 5],
        'win': index % 2 == 0,
    } for i, p in enumerate(PUUIDS)]
    return {'metadata': {'matchId': mid}, 'info': {
        'queueId': 420, 'platformId': 'EUW1',
        'gameDuration': duration,
        'participants': participants,
    }}


def cache(mid, val):
    return {
        'match_id': mid,
        'method_version': IMPACT_METHOD_VERSION,
        'participants': [{
            'participant_id': i + 1,
            'net_impact': val,
            'positive_impact_total': max(0, val) + 1,
            'negative_impact_total': max(0, -val) + 1,
        } for i in range(10)],
    }


def fixture_data():
    target = payload('EUW1_target', target=True)
    records = [('EUW1_target', START + timedelta(hours=30), START + timedelta(hours=31), target)]
    cached = {}
    for i in range(1, 21):
        mid = f'EUW1_old{i}'
        # The game with missing/invalid duration must be explicitly diagnosed.
        d = 120 if i == 1 else 1800
        records.append((mid, START + timedelta(hours=i), START + timedelta(hours=i, minutes=30),
                        payload(mid, duration=d, index=i)))
        cached[mid] = cache(mid, 5 if i % 2 == 0 else -3)
    # Neither target nor future score may contaminate the pre-match diagnostic.
    cached['EUW1_target'] = cache('EUW1_target', 5000)
    records.append(('EUW1_future', START + timedelta(hours=40), START + timedelta(hours=41),
                    payload('EUW1_future', index=2)))
    cached['EUW1_future'] = cache('EUW1_future', 5000)
    rows = []
    for i in range(10):
        rows.append({
            'target_match_id': 'EUW1_target',
            'target_start_at': (START + timedelta(hours=30)).isoformat(),
            'participant_id': str(i + 1), 'team_id': '100' if i < 5 else '200',
            'puuid': PUUIDS[i], 'role': ROLES[i % 5], 'focal': str(int(i == 0)),
            'history_selected': '20', 'history_with_impact': '20', 'history_complete': '1',
            'mean_net_impact': '1', 'median_net_impact': '1', 'std_net_impact': '4',
            'mean_net_impact_per_30min': '',
            'same_role_games': '19' if i == 0 else '20',
            'dominant_historical_role': ROLES[i % 5],
            'same_role_mean_net_impact': '1',
            'net_impact_recent_minus_older': '0',
        })
    return rows, records, cached


def test_audit_reconstructs_past_only_and_flags_duration():
    rows, records, cached = fixture_data()
    report, profiles, durations = analyze_profiles(rows, match_records=records,
                                                    cache_by_match=cached, history=20)
    assert report['target_match_count'] == 1
    assert report['complete_profiles'] == 10
    assert report['profiles_with_missing_duration_normalization'] == 10
    assert report['historical_player_match_observations_unique'] == 200
    assert report['mean_net_impact_in_historical_wins'] == 5
    assert report['mean_net_impact_in_historical_losses'] == -3
    assert report['duration_issue_participant_instances'] == 10
    assert len(durations) == 10
    assert profiles[0]['earlier_matches_reverified'] == 20
    assert profiles[0]['valid_duration_games'] == 19
    assert profiles[0]['same_role_games_reverified'] == 19
    assert profiles[0]['last_history_win_rate'] == 0.5
    assert report['api_requests'] == 0
    assert report['skill_scores_calibrated'] is False
    assert len(report['descriptive_team_previews']) == 2


def test_audit_refuses_role_count_mismatch():
    rows, records, cached = fixture_data()
    rows[0]['same_role_games'] = '20'
    with pytest.raises(ValueError, match='Role counts mismatch'):
        analyze_profiles(rows, match_records=records, cache_by_match=cached, history=20)


def test_audit_refuses_mismatched_history_window():
    rows, records, cached = fixture_data()
    with pytest.raises(ValueError, match='Historical match count changed'):
        analyze_profiles(rows, match_records=records, cache_by_match=cached, history=19)


def test_audit_ignores_wrong_version_cache():
    rows, records, cached = fixture_data()
    bad = copy.deepcopy(cached['EUW1_old2'])
    bad['method_version'] = 'old'
    cached['EUW1_old2'] = bad
    summary, _, _ = analyze_profiles(rows, match_records=records,
                                     cache_by_match=cached, history=20)
    assert summary['historical_player_match_observations_unique'] == 190
    assert summary['historical_player_match_observations_with_win'] == 90


class FakeResult:
    def __init__(self, records):
        self.records = records
    def all(self):
        return self.records


class FakeSession:
    def __init__(self, records):
        self.records = records
    def __enter__(self):
        return self
    def __exit__(self, *args):
        pass
    def execute(self, query):
        return FakeResult([SimpleNamespace(match_id=mid, start_at=start,
                                           end_at=end, payload=payload)
                           for mid, start, end, payload in self.records])


def test_audit_writes_files_without_riot_calls(tmp_path):
    import csv
    rows, records, cached = fixture_data()
    csv_path = tmp_path / 'historical.csv'
    with csv_path.open('w', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    cache_dir = tmp_path / 'cache'
    cache_dir.joinpath(IMPACT_METHOD_VERSION).mkdir(parents=True)
    for mid, entry in cached.items():
        (cache_dir / IMPACT_METHOD_VERSION / f'{mid}.json').write_text(json.dumps(entry))
    result, path = audit_historical_impact(input_csv=str(csv_path),
                                            output_dir=str(tmp_path / 'reports'),
                                            impact_cache_dir=str(cache_dir),
                                            session_factory=lambda: FakeSession(records))
    assert path.exists()
    assert result['historical_player_match_observations_unique'] == 200
    assert (path.parent / 'participant_feature_audit.csv').is_file()
    assert (path.parent / 'duration_issues.csv').is_file()
    assert (path.parent / 'team_feature_preview.csv').is_file()
