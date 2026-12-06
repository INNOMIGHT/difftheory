import copy
import numpy as np
import pandas as pd
import pytest
import league_data_final_v2_2 as f
import league_data_calibration_v2_1 as c
import league_data_skill_v1_9 as s


def protocol():
    return {'experiment':'V2_1_RESERVED_CALIBRATION_NOT_FINAL_TEST','source_hashes':f.HASHES.copy(),'final_test_protocol':copy.deepcopy(c.PROTOCOL),'test_outcomes_read':False,'test_metrics_computed':False,'selection_replay_verified':True,'base_models_refitted':0,'calibrators_fitted':2,'calibration_matches':14618,'test_matches_reserved':44208,'fixed_split_cutoffs':{'train_cutoff_ms':1711820903471,'test_cutoff_ms':1712321827426},'calibration_cutoff_ms':1712156566844,'calibrators':{k:{'intercept':a,'slope':b,'clip_epsilon':c.EPS} for k,(a,b) in f.FROZEN.items()}}

def test_protocol_accepted(): f.verify_protocol(protocol())

@pytest.mark.parametrize('mutate',[lambda r:r.update(test_outcomes_read=True),lambda r:r['calibrators'][f.ADD].update(slope=1.),lambda r:r['fixed_split_cutoffs'].update(test_cutoff_ms=1),lambda r:r['source_hashes'].update(model_report='changed'),lambda r:r['final_test_protocol'].update(primary_endpoint='accuracy')])
def test_reject_protocol_changes(mutate):
    r=protocol();mutate(r)
    with pytest.raises(ValueError): f.verify_protocol(r)

def test_test_filter(): assert f.test_filter(protocol())==[('period','==','test'),('start_ms','>=',1712321827426)]

def test_augment_no_refit():
    p={f.ADD:np.array([.4,.6]),f.HIST:np.array([.3,.7])}; q=f.augment(p,protocol(),2,.49)
    assert len(q)==6 and np.array_equal(q[f.ADD],p[f.ADD]) and q[f.AC][0]<q[f.AC][1] and np.all(q['neutral']==.5)
    assert np.allclose(q[f.HC],c.apply_calibrator(p[f.HIST],protocol()['calibrators'][f.HIST]))

def test_cold_buckets_exhaustive():
    k=np.ones((4,10),bool)
    for i,n in enumerate([0,2,4,10]):k[i,:n]=False
    rows=f.cold_table(np.array([0,1,0,1]),{'neutral':np.full(4,.5)},k.ravel())
    assert [r['n'] for r in rows]==[1]*4
    assert all(r['metrics']['neutral']['accuracy_ties_half']==.5 for r in rows)

def test_cold_empty_buckets(): assert f.cold_table(np.array([1]),{'neutral':np.array([.5])},np.ones(10,bool))[1]['metrics']=={}

def test_bootstrap_direction():
    y=np.tile([0,1],12); p=np.where(y,.6,.4); b=np.full(len(y),.5); t=np.arange(len(y))*3600000
    q=f.compare(y,p,b,t,500)
    assert q['mean_log_loss_improvement']>0 and q['block_sensitivity'][0]['percentile_95'][0]>0
    assert q['block_sensitivity'][2]['percentile_95'] is None

def test_elo_strict_completion():
    l=pd.DataFrame({'start_ms':[0,10,11],'end_ms':[10,20,21],'blue_win':[1,0,0]})
    p=pd.DataFrame({'player_key':np.tile(np.arange(10),3)})
    e=s.elo_features(p,l).reshape(3,10)
    assert np.all(e[:2]==0) and np.all(e[2,:5]>0) and np.all(e[2,5:]<0)

def test_team_results_smoke():
    rng=np.random.default_rng(42); n=24
    l=pd.DataFrame({'blue_win':np.tile([0,1],n//2)})
    p=pd.DataFrame({'team':np.tile([100]*5+[200]*5,n),'player_key':np.tile(np.arange(10),n),'prior_observed_games':rng.integers(1,20,n*10)})
    raw=rng.normal(size=n*10); known=rng.random(n*10)>.15; raw[~known]=0
    preds={f.ADD:np.full(n,.51),f.HIST:np.full(n,.49)}
    z=rng.normal(size=(n*10,5)); out=f.team_results(p,l,raw,known,1.,preds,z,rng.normal(size=n*10),rng.random(n*10))
    assert sum(x['n'] for x in out['imbalance_bins']['all_test_matches'])==n
    assert sum(x['n'] for x in out['own_context_cells'])==known.sum()
    assert out['criterion_eligible_profiles']==known.sum()
    assert out['team_context_associations']['win']['within_player_min_5']['players']==10
