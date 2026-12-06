import numpy as np
import pandas as pd
import pytest
from league_data_skill_v1_9 import (MEANS,COUNTS,ROLE_COLS,ROLE_COUNTS,transform,arrays,diff,elo_features,display_score,fit,predict,score_from_model,controls)

def profiles(n=20):
    rng=np.random.default_rng(42)
    p=pd.DataFrame(rng.normal(size=(n,len(MEANS))),columns=MEANS)
    p[COUNTS]=10
    p[ROLE_COLS]=.2
    p[ROLE_COUNTS]=10
    p['w20_games']=10;p['w20_win_n']=10;p['prior_observed_games']=10
    return p

def roster():
    p=pd.DataFrame({'match_key':np.repeat([1,2,3],10),'slot':np.tile(range(1,11),3),'team':np.tile([100]*5+[200]*5,3),'player_key':np.tile(range(10),3)})
    lab=pd.DataFrame({'match_key':[1,2,3],'start_ms':[0,10,21],'end_ms':[10,20,31],'blue_win':[1,0,1]})
    return p,lab

def test_train_only_transform():
    a=profiles(); b=a.copy(); b[MEANS]=10000
    z,q=transform(a); w,q2=transform(b,q)
    assert q==q2 and np.allclose(w,5*10/15)
    assert np.allclose(z.mean(axis=0),0,atol=1e-9)

def test_missing_neutral():
    p=profiles(); p.loc[0,MEANS]=np.nan;p.loc[0,COUNTS]=0
    z,_=transform(p)
    assert (z[0]==0).all() and display_score(0,1)==5.5

def test_count_mismatch_rejected():
    p=profiles();p.loc[0,MEANS[0]]=np.nan
    with pytest.raises(ValueError):transform(p)

def test_empty_feature_neutral_even_if_later_known():
    p=profiles();p[MEANS[0]]=np.nan;p[COUNTS[0]]=0
    _,q=transform(p);z,_=transform(profiles(),q)
    assert (z[:,0]==0).all()

def test_alignment_and_difference():
    p,l=roster();a,b=arrays(p.sample(frac=1,random_state=2),l.iloc[::-1]);assert b.match_key.tolist()==[1,2,3]
    assert np.allclose(diff(a.team.to_numpy()),-100)

def test_reject_incomplete_roster():
    p,l=roster()
    with pytest.raises(ValueError):arrays(p.iloc[:-1],l)

def test_reject_duplicate_player():
    p,l=roster();p.loc[1,'player_key']=p.loc[0,'player_key']
    with pytest.raises(ValueError):arrays(p,l)

def test_elo_strict_completion_and_symmetry():
    p,l=roster();r=elo_features(p,l).reshape(3,10)
    assert np.allclose(r[:2],0) # second starts exactly at first completion
    assert np.allclose(r[2],0) # equal opposite outcomes on identical initial ratings
    l.loc[1,'blue_win']=1;r=elo_features(p,l).reshape(3,10)
    assert np.allclose(r[2,:5],32) and np.allclose(r[2,5:],-32)

def test_additive_component():
    rng=np.random.default_rng(1);z=rng.normal(size=(1000,3));c=rng.normal(size=(100,2));x=np.column_stack([c,diff(z)]);y=(x[:,2]>0).astype(int)
    pair=fit(x,y,1); raw,w=score_from_model(pair,z,2)
    s,m=pair; assert np.allclose(diff(raw),x[:,2:]@(m.coef_[0,2:]/s.scale_[2:]))
    assert predict(pair,x).shape==(100,)

def test_display_monotonic():
    r=display_score(np.array([-100,-1,0,1,100]),1)
    assert r[0]>=1 and r[-1]<=10 and r[2]==5.5 and np.all(np.diff(r)>0)

def test_controls_finite():
    p=profiles();p.loc[0,ROLE_COLS]=np.nan
    assert np.isfinite(controls(p)).all()

def test_realized_proxy_training_reference():
    from league_data_skill_v1_9 import realized_proxy,REALIZED,proxy_correlations
    n=202; p=pd.DataFrame({'role':['TOP']*n,'duration_s':[1800]*n})
    for col in REALIZED.values(): p[col]=np.r_[np.arange(200)+1,10000,20000]
    mask=np.arange(n)<200
    z=realized_proxy(p,mask)
    assert np.allclose(z[:200].mean(axis=0),0,atol=1e-10)
    assert np.allclose(z[200:,:4],5) and np.allclose(z[200:,4],-5)
    assert proxy_correlations(np.arange(n),z,np.ones(n,dtype=bool))['gold_pm']['spearman']>.99
