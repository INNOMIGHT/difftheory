import numpy as np
import pandas as pd
import pytest
from scipy.special import expit,logit
from league_data_calibration_v2_1 import *

def test_fit_improves_and_is_monotone():
    p=np.linspace(.1,.9,1000); rng=np.random.default_rng(42); y=rng.binomial(1,expit(.4+.6*logit(p))); q=fit_calibrator(p,y); a=apply_calibrator(p,q)
    assert metrics(y,a)['log_loss']<=metrics(y,p)['log_loss']+1e-10
    assert (np.diff(a)>=0).all()
def test_reverse_slope_constrained():
    p=np.linspace(.1,.9,100); y=(p<.5).astype(int); q=fit_calibrator(p,y); assert q['slope']<1e-8
@pytest.mark.parametrize('p,y', [([.2,.2],[0,1]),([.1,.9],[1,1]),([.1,1.1],[0,1]),([.1,.9],[0,2]),([.1,.9],[0])])
def test_invalid(p,y):
    with pytest.raises(ValueError):fit_calibrator(p,y)
def test_reliability_endpoints():
    r=reliability([0,1,1],[0,.5,1]); assert sum(b['n'] for b in r['bins'])==3; assert r['ece']==pytest.approx(1/6)
def test_split():
    s,c=split_filters({'fixed_split_cutoffs':{'train_cutoff_ms':1,'test_cutoff_ms':5},'calibration_cutoff_ms':3}); assert ('start_ms','>=',3) in c and ('end_ms','<',5) in c and ('end_ms','<',3) in s
    assert ('period','==','validation') in c
def test_replay():
    l=pd.DataFrame({'match_key':[1,2],'blue_win':[0,1]}); saved=l.assign(coverage_role_performance=[.4,.6]); replay(saved,l,{ADD:np.array([.4,.6])})
    with pytest.raises(ValueError):replay(saved,l,{ADD:np.array([.3,.6])})
def test_missing_join():
    with pytest.raises(ValueError):align(pd.DataFrame({'match_key':[1,2]}),pd.DataFrame({'match_key':[1],'x':[1]}),['match_key'])
def test_duplicate_join():
    with pytest.raises(ValueError):align(pd.DataFrame({'match_key':[1]}),pd.DataFrame({'match_key':[1,1]}),['match_key'])
