"""v1.3 regression tests: temporal safeguards, no APIs, separate labels, missingness."""
import csv
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from progression_research.conventional_baseline import (
    make_baseline, build_conventional_baseline, check_rules,
)

NOW = datetime(2026, 7, 1, tzinfo=timezone.utc)
ROLES = ['TOP', 'JUNGLE', 'MIDDLE', 'BOTTOM', 'UTILITY']


def payload(mid, *, winner=100, duration=1800, role_switch=False, platform='EUW1'):
    ps=[]
    for i in range(10):
        ps.append({'puuid': f'puuid-{i}', 'participantId': i+1, 'teamId': 100 if i<5 else 200,
                   'teamPosition': 'JUNGLE' if i==0 and role_switch else ROLES[i%5],
                   'championName': 'Alpha', 'win': (i<5) == (winner==100),
                   'kills': 6, 'deaths': 2, 'assists': 4,
                   'goldEarned': 12000, 'champExperience': 14000,
                   'totalMinionsKilled': 110, 'neutralMinionsKilled': 10,
                   'totalDamageDealtToChampions': 9000})
    return {'metadata':{'matchId':mid},'info':{'platformId':platform,'queueId':420,
            'gameDuration':duration,'participants':ps}}


def fixture(*, outcome=100, n=20, invalid=0, future=False):
    start=NOW+timedelta(hours=60)
    mid='EUW1_target'
    records=[(mid,start,start+timedelta(minutes=30),payload(mid,winner=outcome))]
    for i in range(n):
        old=f'EUW1_hist_{i}'
        records.append((old,NOW+timedelta(hours=i),NOW+timedelta(hours=i,minutes=30),
                        payload(old,winner=100 if i%2 else 200,
                                duration=60 if i<invalid else 1800,
                                role_switch=i==0)))
    if future:
        records.extend([
            ('EUW1_future',start+timedelta(hours=1),start+timedelta(hours=1,minutes=30),payload('EUW1_future',winner=100)),
            ('EUW1_no_end',NOW+timedelta(hours=40),None,payload('EUW1_no_end')),
            ('NA1_other',NOW+timedelta(hours=41),NOW+timedelta(hours=41,minutes=30),payload('NA1_other',platform='NA1')),
        ])
    anchor={'match_id':mid,'start_at':start.isoformat(),'platform':'EUW1','focal_puuid':'puuid-0',
            'participants':[{'puuid':f'puuid-{i}', 'team_id':100 if i<5 else 200} for i in range(10)]}
    return [anchor],records


def test_20_historical_matches_only_and_10_player_team_sizes():
    anchors, records=fixture(future=True)
    players,teams,focals,matchups,labels,report=make_baseline(anchors=anchors,records=records)
    assert len(players)==10 and len(teams)==2 and len(focals)==1 and len(matchups)==1 and len(labels)==2
    assert report['unique_historical_matches_used']==20
    assert report['fully_covered_target_matches']==1
    p=players[0]
    assert p['history_complete']==1
    assert p['historical_win_rate']==.5
    assert p['mean_kda']==5.0
    assert p['mean_gold_per_min']==400
    assert p['role_games']==19
    assert p['champion_games']==20
    assert 'team_won' not in p
    assert 'mean_net_impact' not in p
    assert focals[0]['teammates']==4 and focals[0]['opponents']==5
    assert report['api_calls']==0 and report['db_writes']==0


def test_target_outcome_changes_labels_only():
    a,records=fixture(outcome=100,future=True)
    x=make_baseline(anchors=a,records=records)
    mid,start,end,_=records[0]
    records[0]=(mid,start,end,payload(mid,winner=200))
    y=make_baseline(anchors=a,records=records)
    assert x[:4]==y[:4]
    assert x[4]!=y[4]


def test_missing_history_not_imputed_as_zero():
    a,records=fixture(n=19)
    p,teams,_,matchups,_,report=make_baseline(anchors=a,records=records)
    assert report['complete_player_profiles']==0
    assert p[0]['historical_win_rate'] is None
    assert p[0]['role_games'] is None
    assert teams[0]['mean_historical_win_rate'] is None
    assert matchups[0]['win_rate_gap_100_minus_200'] is None


def test_duration_quality_only_filters_normalized_measures():
    a,records=fixture(invalid=4)
    p,*_=make_baseline(anchors=a,records=records)
    assert p[0]['duration_quality_pass']==1
    assert p[0]['duration_valid_games']==16
    assert p[0]['mean_gold_per_min']==400
    a,records=fixture(invalid=5)
    p,*_=make_baseline(anchors=a,records=records)
    assert p[0]['duration_quality_pass']==0
    assert p[0]['mean_gold_per_min'] is None
    assert p[0]['historical_win_rate']==.5


def test_reject_anchor_mismatch():
    a,records=fixture()
    with pytest.raises(ValueError, match='timestamp mismatch'):
        make_baseline(anchors=[{**a[0],'start_at':NOW.isoformat()}],records=records)
    with pytest.raises(ValueError, match='platform mismatch'):
        make_baseline(anchors=[{**a[0],'platform':'NA1'}],records=records)
    with pytest.raises(ValueError, match='focal player'):
        make_baseline(anchors=[{**a[0],'focal_puuid':'not-here'}],records=records)


class FakeResult:
    def __init__(self,records):self.records=records
    def all(self):return self.records
class FakeSession:
    def __init__(self, records):self.records=records
    def __enter__(self):return self
    def __exit__(self,*args):pass
    def execute(self, stmt):
        return FakeResult([SimpleNamespace(match_id=m,start_at=s,end_at=e,payload=p) for m,s,e,p in self.records])


def test_end_to_end_reads_backfill_and_writes_separate_outputs(tmp_path):
    anchors,records=fixture()
    backfill=tmp_path/'backfill';backfill.mkdir()
    (backfill/'backfill_checkpoint.json').write_text(json.dumps({'config':{'history':20},'anchors':anchors}))
    (backfill/'selected_match_coverage.csv').write_text('match_id,all_ten_ge_min\nEUW1_target,1\n')
    report,path=build_conventional_baseline(backfill_dir=str(backfill),output_dir=str(tmp_path/'report'),
        session_factory=lambda:FakeSession(records))
    assert report['complete_player_profiles']==10
    assert len(list(csv.DictReader((path.parent/'prematch_player_features.csv').open())))==10
    assert len(list(csv.DictReader((path.parent/'prematch_team_features.csv').open())))==2
    assert len(list(csv.DictReader((path.parent/'focal_teammate_context.csv').open())))==1
    assert len(list(csv.DictReader((path.parent/'target_team_labels_SEPARATE.csv').open())))==2
    res, rule_path=check_rules(feature_dir=str(path.parent))
    assert rule_path.exists()
    assert res['rules']['past_win_rate']['ties']==1
    assert res['rules']['past_win_rate']['non_tied_evaluable']==0


def test_rule_check_one_label_per_match_and_abstains_on_ties(tmp_path):
    (tmp_path/'prematch_matchup_gaps.csv').write_text(
        'target_match_id,win_rate_gap_100_minus_200,shrunk_role_win_rate_gap_100_minus_200\n'
        'A,0.2,-0.1\nB,-0.3,0\n')
    (tmp_path/'target_team_labels_SEPARATE.csv').write_text(
        'target_match_id,team_id,team_won\nA,100,1\nA,200,0\nB,100,1\nB,200,0\n')
    res,_=check_rules(feature_dir=str(tmp_path))
    assert res['rules']['past_win_rate']['correct']==1
    assert res['rules']['past_win_rate']['non_tied_evaluable']==2
    assert res['rules']['role_shrunken_past_win_rate']['ties']==1
