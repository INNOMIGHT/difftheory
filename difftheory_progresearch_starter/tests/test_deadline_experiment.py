from datetime import datetime,timedelta,timezone
import csv,math
from progression_research.deadline_experiment import *

def game(mid, start, end, win=True):
    ps=[{'puuid':str(i),'teamId':100 if i<5 else 200,'win':win if i<5 else not win} for i in range(10)]
    return (mid,start,end,{'info':{'gameDuration':1800,'platformId':'EUW1','participants':ps}})

def test_attribution_adds_up():
    d=attribution([(1,(.2,.4,-.1)),(0,(-.4,.1,-.2))]);assert abs(sum(d['signed_group_improvement'].values())-d['net_log_loss_improvement'])<1e-12
    assert attribution([(0,(1,1,1))])['percent_of_improvement'] is None

def test_temporal_excludes_anchor_and_overlap():
    t=datetime(2026,1,1,tzinfo=timezone.utc); m=lambda x:t+timedelta(minutes=x)
    rs=[game('a',m(0),m(30)),game('overlap',m(31),m(80)),game('target',m(60),m(90)),game('target2',m(91),m(121))]
    groups={k:[{'puuid':str(i)} for i in range(10)] for k in ['target','target2']}
    s,_=chronological(rs,groups)
    assert s['target']['0']==(.1,1)
    assert s['target2']['0'][1]==2
    rs[2]=game('target',m(60),m(90),False)
    assert chronological(rs,groups)[0]==s

def test_role_gap():
    a=[{'role':r,'s':6} for r in ROLES-{'TOP'}];b=[{'role':r,'s':5 if r!='TOP' else 10} for r in ROLES]
    assert role_gap(a,b,'TOP','s')==1
    assert role_gap(a,b[:-1],'TOP','s') is None
    assert classify(.5,.5)=='neutral'

def test_offline_end_to_end(tmp_path):
    roles=['TOP','JUNGLE','MIDDLE','BOTTOM','UTILITY']; rows=[]
    for i in range(10):rows.append({'target_match_id':'X','target_start_at':'2026-01-01T00:00:00+00:00','participant_id':i+1,'puuid':str(i),'team_id':100 if i<5 else 200,'focal':int(i==0),'role':roles[i%5],'history_selected':20,'history_complete':1,'historical_win_rate':.6 if i<5 else .4})
    write_csv(tmp_path/'prematch_player_features.csv',rows);write_csv(tmp_path/'target_team_labels_SEPARATE.csv',[{'target_match_id':'X','team_id':100,'team_won':1},{'target_match_id':'X','team_id':200,'team_won':0}]);report=run(tmp_path,tmp_path/'out',True)
    assert report['models']['smoothed_win_rate']['focal_evaluation']['correct_non_tied']==1
    assert len(read_csv(tmp_path/'out'/'provisional_player_ratings.csv'))==10
    assert report['chronological_cached_match_experiment'] is None

def test_frozen_does_not_update_with_test_outcome():
    t=datetime(2026,1,1,tzinfo=timezone.utc);rs=[game(str(i),t+timedelta(hours=i),t+timedelta(hours=i,minutes=30)) for i in range(10)]
    _,r=chronological(rs,{})
    assert r['training_games_completed_before_cutoff']==8
    assert r['frozen_temporal_test']['n']==2
    assert r['frozen_test_all_ten_have_5_prior_training_games']['n']==2
    assert r['frozen_test_all_ten_have_20_prior_training_games']['n']==0
