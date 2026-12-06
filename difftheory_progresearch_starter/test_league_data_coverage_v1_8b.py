import numpy as np
import pandas as pd
import pytest
from league_data_models_v1_7 import columns
from league_data_coverage_v1_8b import player_coverage, subgroup_report, value_groups, permutation_indices, permutation_diagnostics, align


def profiles():
    prior=np.array([0,0,1,3,5,10,20,40,50,60]+[5]*10+[0]*10)
    return pd.DataFrame({'match_key':['a']*10+['b']*10+['unused']*10,'prior_observed_games':prior,'w20_games':np.minimum(prior,20),'w50_games':np.minimum(prior,50)})


def test_coverage_absolute_and_alignment():
    g=player_coverage(profiles(),['b','a'])
    assert g.match_key.tolist()==['b','a']
    assert g.cold_players.tolist()==[0,2]
    assert g.min_prior.tolist()==[5,0]
    assert g.players_lt5.tolist()==[0,4]


@pytest.mark.parametrize('bad',['missing','negative','window','absent'])
def test_invalid_coverage(bad):
    p=profiles(); keys=['a','b']
    if bad=='missing': p=p.iloc[1:]
    if bad=='negative': p.loc[0,'prior_observed_games']=-1
    if bad=='window': p.loc[0,'w50_games']=1
    if bad=='absent': keys=['a','z']
    with pytest.raises(ValueError): player_coverage(p,keys)


@pytest.mark.parametrize('w',[20,50])
def test_feature_partition(w):
    cov,_,full=columns(w); g=value_groups(full,w)
    assert set(g['coverage_features'])==set(cov)
    assert set(g['all_value_features']).isdisjoint(cov)
    assert set(g['all_value_features'])|set(cov)==set(full)


def test_permutation_within_strata():
    strata=np.repeat(np.arange(6),8); ix=permutation_indices(strata,np.random.default_rng(42))
    assert np.array_equal(strata,strata[ix])
    assert sorted(ix)==list(range(len(strata)))
    assert not np.array_equal(ix,np.arange(len(ix)))


def test_subgroup_empty_and_single_class():
    p=player_coverage(profiles(),['a','b'])
    p['blue_win']=[1,0]; p['neutral']=.5; p['cov']=.5; p['full']=[.8,.2]
    g=subgroup_report(p,['neutral','cov','full'],'full','cov')
    assert sum(x['n'] for x in g['cold_start_count'])==2
    assert g['cold_start_count'][2]['metrics'] is None
    assert g['cold_start_count'][0]['metrics']['full']['roc_auc'] is None
    assert g['cold_start_count'][0]['selected_gain_over_coverage']>0


def test_permutation_detects_signal():
    class Estimator:
        def predict_proba(self,X):
            p=np.where(X.a>0,.9,.1); return np.column_stack([1-p,p])
    X=pd.DataFrame({'a':np.tile([-1,1],100),'b':np.arange(200)})
    y=(X.a>0).astype(int).to_numpy(); est=Estimator(); base=est.predict_proba(X)[:,1]
    out=permutation_diagnostics(est,X,y,base,{'signal':['a'],'noise':['b']},np.zeros(len(y),int),3,1)
    assert out[0]['group']=='signal' and out[0]['mean_log_loss_increase']>0.5
    assert out[1]['mean_log_loss_increase']==0
    assert X.a.tolist()==np.tile([-1,1],100).tolist()


def test_alignment_rejects_duplicates():
    with pytest.raises(ValueError): align(pd.DataFrame({'match_key':['a']}),pd.DataFrame({'match_key':['a','a']}))
