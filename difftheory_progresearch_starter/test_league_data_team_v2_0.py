import numpy as np
import pandas as pd
import pytest
from league_data_team_v2_0 import context, check_roster, imbalance_table, associations, XCOLS, finite_corr, MODELS

def roster():
    p=pd.DataFrame({'match_key':[1]*10,'slot':range(1,11),'player_key':range(10),'team':[100]*5+[200]*5,'start_ms':[1]*10,'history_available':[True]*9+[False],'performance_logit_component':[1.]*9+[0.],'rating_proxy':[6.]*9+[5.5],'elo':[0.]*10,'historical_win_proxy':[.5]*10,'prior_observed_games':[2]*9+[0],'w20_games':[2]*9+[0]})
    l=pd.DataFrame({'match_key':[1],'start_ms':[1],'end_ms':[2],'blue_win':[1]})
    return p,l

def test_context():
    s=np.arange(10,dtype=float); k=np.ones(10,bool); k[-1]=False
    a,o,ak,ok,d=context(s,k)
    assert a[0]==2.5 and a[9]==6.5 and o[0]==7 and o[9]==2 and d[0]==-5
    assert ak[5]==.75 and ak[9]==1 and ok[0]==.8 and ok[9]==1

def test_context_symmetry():
    s=np.arange(10.); k=np.ones(10,bool)
    assert context(np.r_[s[5:],s[:5]],k)[-1][0]==-context(s,k)[-1][0]

def test_roster_sort():
    p,l=roster(); q,_=check_roster(p.sample(frac=1,random_state=42),l,1)
    assert q.slot.tolist()==list(range(1,11))

@pytest.mark.parametrize('field,value',[('player_key',1),('team',200),('start_ms',3),('performance_logit_component',5)])
def test_bad_roster(field,value):
    p,l=roster(); p.loc[9 if field=='performance_logit_component' else 0,field]=value
    with pytest.raises(ValueError): check_roster(p,l,1)

def test_bins():
    d=np.array([0,.25,-.5,1]); y=np.array([1,1,0,0]); ps={k:np.full(4,.5) for k in MODELS}
    rows=imbalance_table(d,y,ps,np.ones(4,bool)); assert [r['n'] for r in rows]==[1]*4
    assert [r['stronger_side_accuracy_half_ties'] for r in rows]==[.5,1,1,0]

def test_empty_bins():
    r=imbalance_table(np.array([0.]),np.array([1]),{k:np.array([.5]) for k in MODELS},np.array([False])); assert all(x['n']==0 for x in r)

def test_within_associations():
    rng=np.random.default_rng(42); x=rng.normal(size=(100,7)); f=pd.DataFrame(x,columns=XCOLS); f['player_key']=np.repeat(np.arange(10),10); f['target']=x[:,0]+2*x[:,1]-3*x[:,2]+f.player_key*10
    r=associations(f,'target',True); assert r['players']==10 and np.allclose([r['coefficients'][k] for k in XCOLS],[1,2,-3,0,0,0,0])

def test_no_variation():
    f=pd.DataFrame(np.ones((20,7)),columns=XCOLS); f['player_key']=1; f['target']=1; assert associations(f,'target',True)['coefficients'] is None

def test_corr():
    assert finite_corr(np.arange(5.),np.arange(5.))==pytest.approx(1)
