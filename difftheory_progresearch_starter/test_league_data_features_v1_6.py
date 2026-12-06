import numpy as np
import pandas as pd
import pytest
from league_data_features_v1_6 import (REQUIRED, RATE_FIELDS, ROLES, checked_counts, build_features, make_match_features, ordered_history, window_stats)
TRAIN=2500000
TEST=4500000

def fixture():
    rows=[]
    for k,start in enumerate([0,1000000,2000000,3000000,4000000,5000000],1):
        for slot in range(1,11):
            team=100 if slot<=5 else 200
            # One previously unseen player replaces slot 1 in last match.
            player=11 if k==6 and slot==1 else slot
            prior=0 if player==11 else k-1
            frozen=0 if player==11 else min(k-1,2) # third game ends after train cutoff
            row=dict(match_key=k,slot=slot,player_key=player,team=team,start_ms=start,end_ms=start+601000,
                period='train' if start<TRAIN else 'validation' if start<TEST else 'test',ref=slot==1,ever_flagged=slot==1,
                role=ROLES[(slot-1)%5],championId=slot,won=(team==100)==(k%2==1),duration_s=600,prior_games=prior,prior_frozen=frozen,
                totalMinionsKilled=10*k,neutralMinionsKilled=5,killParticipation=.5)
            row.update({c:10*k+slot for c in RATE_FIELDS.values()})
            rows.append(row)
    return pd.DataFrame(rows).sample(frac=1,random_state=5).reset_index(drop=True)

def lookup(f,k,slot): return f.loc[(f.match_key==k)&(f.slot==slot)].iloc[0]

def test_rolling_and_cold_start():
    x=fixture(); f,m=build_features(x,TRAIN,windows=(2,4))
    r=lookup(f,4,1)
    assert r.w2_games==2
    assert r.w2_kills_pm_mean==pytest.approx((21+31)/20)
    assert r.w2_win_mean==.5
    assert r.w4_win_mean==pytest.approx(2/3)
    cold=lookup(f,6,1)
    assert cold.prior_observed_games==0 and np.isnan(cold.w2_win_mean) and cold.w2_win_beta55==.5
    assert cold.w2_kills_pm_n==0

def test_current_and_future_not_used():
    x=fixture(); f,_=build_features(x,TRAIN,windows=(2,4))
    x.loc[x.match_key>=4,'kills']=99999
    x.loc[x.match_key>=4,'won']=~x.loc[x.match_key>=4,'won']
    x.loc[x.match_key>=4,'role']='TOP'
    x.loc[x.match_key>=4,'championId']=999
    x.loc[x.match_key>=4,'ref']=False
    g,_=build_features(x,TRAIN,windows=(2,4))
    pd.testing.assert_frame_equal(f[f.match_key<=4],g[g.match_key<=4])

def test_overlap_rejected():
    x=fixture();x.loc[x.match_key==1,'end_ms']=1000000
    with pytest.raises(ValueError,match='Overlapping'): ordered_history(x,TRAIN)

def test_audit_count_mismatch_rejected():
    x=fixture();x.loc[x.match_key==1,'prior_games']=1
    with pytest.raises(ValueError,match='earlier-game'): ordered_history(x,TRAIN)

def test_boundary_labels():
    y=checked_counts(fixture(),TRAIN,TEST)
    assert len(y)==6 and y.train_fit_eligible.sum()==2 and y.validation_fit_eligible.sum()==1
    assert y.blue_win.tolist()==[True,False,True,False,True,False]

def test_bad_roster_rejected():
    x=fixture();x.loc[(x.match_key==1)&(x.slot==1),'team']=200
    with pytest.raises(ValueError,match='team sizes'): checked_counts(x,TRAIN,TEST)

def test_missing_stat_and_team_aggregation():
    x=fixture();x.loc[(x.match_key==2)&(x.slot==1),'kills']=np.nan
    f,m=build_features(x,TRAIN,windows=(2,4)); r=lookup(f,3,1)
    assert r.w2_kills_pm_n==1 and r.w2_kills_pm_mean==pytest.approx(1.1)
    out=make_match_features(f,m)
    assert len(out)==6
    assert not any(s in out.columns for s in ['won','ref','role','championId','player_key'])
    r=out.loc[out.match_key==1].iloc[0]
    assert np.isnan(r.diff_w2_win_mean) and r.diff_w2_win_beta55==0
    r=out.loc[out.match_key==2].iloc[0]
    assert r.diff_w2_win_mean==1
    assert r.diff_w2_win_beta55==pytest.approx(1/11)

def test_strict_cutoff_and_missing_count():
    mean,n,total=window_stats([1,np.nan,3],np.arange(3),np.zeros(3,dtype=int))
    assert np.isnan(mean[0]) and n.tolist()==[0,1,1] and total.tolist()==[0,1,1]
