import numpy as np
import pytest
from league_data_diagnostics_v1_8 import per_match_loss, paired_block_bootstrap, reliability, compare

def test_loss():
    assert np.allclose(per_match_loss([0,1], [.5,.5]), np.log(2))
    assert np.isfinite(per_match_loss([0,1],[0,1])).all()

@pytest.mark.parametrize('p', [[-1,.5],[.5,np.nan]])
def test_invalid(p):
    with pytest.raises(ValueError): per_match_loss([0,1],p)

def test_constant_delta():
    t=np.arange(30)*3600000
    d=paired_block_bootstrap(np.full(30,.1),t,1,100)
    assert np.allclose(d['percentile_95'], [.1,.1])
    assert d['nonempty_blocks']==30

def test_few_blocks():
    assert paired_block_bootstrap([1,2],[0,1],1,100)['percentile_95'] is None

def test_reliability():
    bins=reliability([0,1,1],[0,.5,1]); assert sum(b['n'] for b in bins)==3
    assert bins[-1]['upper']==1

def test_pair_direction():
    d=compare([0,1],[.2,.8],[.5,.5],[0,3600000],100)
    assert d['mean_log_loss_improvement']>0
    assert d['fraction_lower_individual_loss']==1
