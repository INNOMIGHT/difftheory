#!/usr/bin/env python3
"""Selection-only team-context diagnostics. No causal effects or fairness validation."""
import argparse, json
from pathlib import Path
import numpy as np
import pandas as pd
from threadpoolctl import threadpool_limits
from league_data_models_v1_7 import sha256, metrics, checked_manifest, LABEL_FILE
from league_data_skill_v1_9 import realized_proxy, REALIZED, proxy_correlations, verify

FEATURE=Path('research/reports/league_data_features_v1_6')
CANON=Path('research/reports/league_data_coverage_v1_5_1')
MODEL=Path('research/reports/league_data_models_v1_7')
SKILL=Path('research/reports/league_data_skill_v1_9')
OUT=Path('research/reports/league_data_team_v2_0')
KEY=['match_key','slot']
MODELS=['neutral','train_prevalence','coverage_role','coverage_role_performance','v1_7_full_w50_histgb']

def check_roster(p, labels, scale):
    p=p.sort_values(['match_key','team','slot']).reset_index(drop=True)
    l=labels.sort_values('match_key').reset_index(drop=True)
    if l.empty or l.match_key.duplicated().any() or l.isna().any().any() or not l.blue_win.isin([0,1]).all(): raise ValueError('Invalid selection labels')
    if len(p)!=10*len(l) or p[KEY].duplicated().any() or p[['match_key','slot','player_key','team','start_ms','history_available']].isna().any().any(): raise ValueError('Invalid roster')
    if not np.array_equal(p.match_key.to_numpy().reshape(-1,10),np.repeat(l.match_key.to_numpy()[:,None],10,axis=1)) or not np.array_equal(p.team.to_numpy().reshape(-1,10),np.tile([100]*5+[200]*5,(len(l),1))): raise ValueError('Roster mismatch')
    if (p.groupby('match_key').player_key.nunique()!=10).any() or not np.array_equal(p.start_ms.to_numpy(),np.repeat(l.start_ms.to_numpy(),10)): raise ValueError('Identity or timestamp mismatch')
    for k in ['performance_logit_component','rating_proxy','elo','historical_win_proxy','prior_observed_games','w20_games']:
        if not np.isfinite(p[k].to_numpy(float)).all(): raise ValueError('Invalid '+k)
    if not p.history_available.isin([True,False]).all() or (p.prior_observed_games<0).any() or (p.w20_games<0).any() or (p.w20_games>20).any(): raise ValueError('Invalid coverage')
    if not np.isfinite(scale) or scale<=0: raise ValueError('Invalid training score scale')
    if not np.allclose(p.loc[~p.history_available.astype(bool),'performance_logit_component'],0,atol=1e-12): raise ValueError('Unknown players must have neutral component')
    return p,l

def context(scores, known):
    s=np.asarray(scores,float).reshape(-1,2,5); k=np.asarray(known,bool).reshape(s.shape)
    allies=(s.sum(axis=2,keepdims=True)-s)/4
    opponents=np.broadcast_to(s[:,::-1,:].mean(axis=2,keepdims=True),s.shape)
    ak=(k.sum(axis=2,keepdims=True)-k)/4
    ok=np.broadcast_to(k[:,::-1,:].mean(axis=2,keepdims=True),s.shape)
    return allies.ravel(),opponents.ravel(),ak.ravel(),ok.ravel(),s[:,0].mean(axis=1)-s[:,1].mean(axis=1)

def imbalance_table(d,y,preds,mask):
    result=[]
    for lo,hi in [(0,.25),(.25,.5),(.5,1),(1,np.inf)]:
        idx=mask&(np.abs(d)>=lo)&(np.abs(d)<hi)
        if not idx.any(): result.append({'lower':lo,'upper':hi if np.isfinite(hi) else None,'n':0}); continue
        a=d[idx]; b=y[idx]; tie=a==0; strong=np.where(a>0,b,1-b)
        out={'lower':lo,'upper':hi if np.isfinite(hi) else None,'n':int(idx.sum()),'mean_absolute_gap':float(np.abs(a).mean()),'blue_win_rate':float(b.mean()),'stronger_side_accuracy_half_ties':float(np.where(tie,.5,strong).mean()),'zero_gap_matches':int(tie.sum()),'metrics':{name:metrics(b,v[idx]) for name,v in preds.items()}}
        for name in ['coverage_role_performance','v1_7_full_w50_histgb']:
            q=preds[name][idx]; out[name+'_mean_probability_for_higher_rated_side']=float(np.where(tie,.5,np.where(a>0,q,1-q)).mean())
        out['small_group_warning']=bool(idx.sum()<200); result.append(out)
    return result

def finite_corr(a,b):
    ok=np.isfinite(a)&np.isfinite(b)
    if ok.sum()<3: return None
    v=pd.Series(a[ok]).corr(pd.Series(b[ok]),method='spearman')
    return float(v) if np.isfinite(v) else None

XCOLS=['own_score','ally_mean_score','opponent_mean_score','own_log_history','ally_known_fraction','opponent_known_fraction','blue_side']

def associations(frame, target, within=False):
    """Descriptive linear associations only, not a fitted forecasting model."""
    f=frame[['player_key',*XCOLS,target]].dropna().copy()
    if within:
        f=f[f.groupby('player_key')[target].transform('size')>=5].copy()
    n=len(f); players=f.player_key.nunique()
    if n<=len(XCOLS)+1: return {'n':n,'players':int(players),'coefficients':None,'warning':'Insufficient observations'}
    v=f[XCOLS+[target]].astype(float)
    if within: v=v-v.groupby(f.player_key).transform('mean')
    x=v[XCOLS].to_numpy(); y=v[target].to_numpy()
    if not within: x=np.column_stack([np.ones(n),x])
    coef,_,rank,_=np.linalg.lstsq(x,y,rcond=None)
    if rank<x.shape[1]: return {'n':n,'players':int(players),'rank':int(rank),'coefficients':None,'warning':'Rank deficient descriptive design'}
    resid=y-x@coef; denom=np.sum((y-y.mean())**2)
    return {'n':n,'players':int(players),'coefficients':dict(zip(XCOLS,coef[-len(XCOLS):].tolist())),'r_squared_descriptive':float(1-(resid@resid)/denom) if denom>0 else None,'warning':'No inferential standard errors; correlated observations and unmeasured confounding.'}

def run(a):
    f,c,m,s=a.feature_dir,a.canonical_dir,a.model_dir,a.skill_dir
    sr=s/'skill_report.json'; mr=m/'model_report.json'; fr=f/'feature_report.json'; cr=c/'coverage_v1_5_1.json'
    skill=json.loads(sr.read_text()); model=json.loads(mr.read_text()); canon=json.loads(cr.read_text()); manifest,_=checked_manifest(f)
    if skill['experiment']!='V1_9_ADDITIVE_PLAYER_RATING_PROXY_NOT_VALIDATED_SKILL' or skill['calibration_or_test_outcomes_read'] or skill['validated_skill_scores'] or model['test_outcomes_loaded'] or model['calibration_metrics_computed'] or model['test_metrics_computed']: raise ValueError('Unexpected source stage')
    for p,k in [(mr,'source_model_report_sha256'),(fr,'source_feature_report_sha256'),(cr,'source_canonical_report_sha256')]:
        if sha256(p)!=skill[k]: raise ValueError('Source fingerprint mismatch: '+str(p))
    cp=c/'canonical_history_LOCAL_ONLY.parquet'; verify(cp,canon['local_parquet'])
    if canon['local_parquet']['sha256']!=skill['source_canonical_sha256'] or canon['fixed_split_cutoffs']!=model['fixed_split_cutoffs'] or manifest['fixed_split_cutoffs']!=model['fixed_split_cutoffs']: raise ValueError('Canonical manifest mismatch')
    def artifact(name):
        p=s/name; info=next(x for x in skill['files'] if x['name']==name)
        if sha256(p)!=info['sha256']: raise ValueError('Artifact fingerprint mismatch: '+name)
        return p
    lo=int(model['fixed_split_cutoffs']['train_cutoff_ms']); hi=int(model['calibration_cutoff_ms'])
    if not lo<hi<int(model['fixed_split_cutoffs']['test_cutoff_ms']): raise ValueError('Invalid cutoffs')
    tf=[('period','==','train'),('start_ms','<',lo),('end_ms','<',lo)]
    sf=[('period','==','validation'),('start_ms','>=',lo),('start_ms','<',hi),('end_ms','<',hi)]
    print('Verified source fingerprints; loading selection labels and saved ratings.',flush=True)
    l=pd.read_parquet(f/LABEL_FILE,columns=['match_key','start_ms','end_ms','blue_win'],filters=sf,engine='pyarrow')
    if len(l)!=model['selection_matches'] or len(l)!=skill['selection_matches'] or not ((l.start_ms>=lo)&(l.end_ms<hi)&(l.end_ms>l.start_ms)&(l.start_ms<hi)).all(): raise ValueError('Selection split mismatch')
    p=pd.read_parquet(artifact('selection_player_ratings_LOCAL_ONLY.parquet'),engine='pyarrow'); scale=float(skill['score_scale']); p,l=check_roster(p,l,scale)
    pr=pd.read_parquet(artifact('selection_predictions_LOCAL_ONLY.parquet'),engine='pyarrow')
    if len(pr)!=len(l) or pr.match_key.duplicated().any(): raise ValueError('Prediction roster mismatch')
    pr=l[['match_key','blue_win']].merge(pr,on=['match_key','blue_win'],how='left',validate='one_to_one')
    preds={k:pr[k].to_numpy(float) for k in MODELS}; y=l.blue_win.to_numpy(int)
    for k,v in preds.items():
        if not np.isclose(metrics(y,v)['log_loss'],skill['models'][k]['log_loss'],atol=1e-10,rtol=0): raise ValueError('Prediction metrics mismatch: '+k)
    known=p.history_available.to_numpy(bool); raw=p.performance_logit_component.to_numpy(float); own=raw/scale
    ally,opp,ak,ok,d=context(own,known)
    full=known.reshape(-1,10).all(axis=1)
    print('Computing imbalance and coverage diagnostics.',flush=True)
    tables={'all_selection_matches':imbalance_table(d,y,preds,np.ones(len(y),bool)),'all_ten_have_history':imbalance_table(d,y,preds,full),'at_least_one_unknown':imbalance_table(d,y,preds,~full)}
    print('Computing realized performance references from training only.',flush=True)
    cols=KEY+['role','duration_s']+list(REALIZED.values())
    # Independently verify the exact eligible train and selection keys and roster. No reserved outcomes read.
    tl=pd.read_parquet(f/LABEL_FILE,columns=['match_key'],filters=tf,engine='pyarrow')
    if len(tl)!=skill['train_matches'] or tl.match_key.duplicated().any(): raise ValueError('Training keys mismatch')
    tr=pd.read_parquet(cp,columns=cols,filters=tf,engine='pyarrow')
    if len(tr)!=10*len(tl) or tr[KEY].duplicated().any() or not (tr.groupby('match_key').size()==10).all() or set(tr.match_key)!=set(tl.match_key): raise ValueError('Training reference roster mismatch')
    se=pd.read_parquet(cp,columns=cols+['team','player_key','start_ms'],filters=sf,engine='pyarrow')
    if len(se)!=len(p) or se[KEY].duplicated().any(): raise ValueError('Selection criterion roster mismatch')
    se=p[KEY+['team','player_key','start_ms']].merge(se,on=KEY+['team','player_key','start_ms'],how='left',validate='one_to_one',indicator=True)
    if not se['_merge'].eq('both').all(): raise ValueError('Criterion identity mismatch')
    actual=pd.concat([tr,se[cols]],ignore_index=True); row_train=np.arange(len(actual))<len(tr)
    z=realized_proxy(actual,row_train)[len(tr):]; del actual,tr,se
    criteria={name:proxy_correlations(p[name].to_numpy(float),z,known) for name in ['performance_logit_component','elo','historical_win_proxy']}
    # All three comparisons use the exact same rating-known finite criterion sample.
    composite=z.mean(axis=1); valid=known&np.isfinite(composite)
    outcome=np.where(p.team.to_numpy()==100,np.repeat(y,10),1-np.repeat(y,10))
    frame=pd.DataFrame({'player_key':p.player_key,'own_score':own,'ally_mean_score':ally,'opponent_mean_score':opp,'own_log_history':np.log1p(p.prior_observed_games.to_numpy(float)),'ally_known_fraction':ak,'opponent_known_fraction':ok,'blue_side':(p.team.to_numpy()==100).astype(float),'realized_composite':composite,'win':outcome})
    # Both outcome analyses restrict to identical focal observations.
    frame=frame.loc[valid].reset_index(drop=True)
    assoc={target:{'pooled':associations(frame,target),'within_player_min_5':associations(frame,target,True)} for target in ['win','realized_composite']}
    # Fixed own-rating bands, teammate-opponent difference bands; no fitted cutoffs.
    cells=[]
    for ol,oh in [(-np.inf,-.5),(-.5,.5),(.5,np.inf)]:
        for cl,ch in [(-np.inf,-.25),(-.25,.25),(.25,np.inf)]:
            q=frame[(frame.own_score>=ol)&(frame.own_score<oh)&(frame.ally_mean_score-frame.opponent_mean_score>=cl)&(frame.ally_mean_score-frame.opponent_mean_score<ch)]
            cells.append({'own_range':[ol if np.isfinite(ol) else None,oh if np.isfinite(oh) else None],'context_range':[cl if np.isfinite(cl) else None,ch if np.isfinite(ch) else None],'n':len(q),'mean_win':float(q.win.mean()) if len(q) else None,'mean_realized_composite':float(q.realized_composite.mean()) if len(q) else None,'mean_ally_known_fraction':float(q.ally_known_fraction.mean()) if len(q) else None,'mean_opponent_known_fraction':float(q.opponent_known_fraction.mean()) if len(q) else None,'small_group_warning':len(q)<200})
    result={'experiment':'V2_0_SELECTION_TEAM_CONTEXT_ASSOCIATIONS_NOT_CAUSAL_FAIRNESS','source_skill_report_sha256':sha256(sr),'source_model_report_sha256':sha256(mr),'selection_matches':len(l),'selection_known_profiles':int(known.sum()),'criterion_eligible_profiles':int(valid.sum()),'all_ten_have_history_matches':int(full.sum()),'score_units':'raw additive component divided by training score scale','imbalance_bins':tables,'individual_criterion_benchmarks':criteria,'team_context_associations':assoc,'own_context_cells':cells,'predictive_models_fitted':0,'descriptive_regressions_attempted':4,'api_calls':0,'postgres_writes':0,'calibration_or_test_outcomes_read':False,'causal_team_influence_established':False,'matchmaking_fairness_validated':False,'limitations':['All analyses reuse selection data; not confirmatory.','Team strength uses raw additive scores, not the nonlinear 1–10 display rating. Unknown profiles contribute zero, not measured average skill.','Team context means include unknown neutral placeholders; coverage is explicitly described and adjusted in descriptive regressions.','Pooled and within-player linear associations are descriptive; repeated players and matches, selection, time, roles and unmeasured teammate/opponent strength can confound associations. Within-player centering does not establish causal influence.','Realized role-relative composite is a team-affected performance proxy, not ground truth skill; comparisons use identical known focal samples for each criterion.','Imbalance bins are analyst-defined model-score differences, not verified MMR gaps or fairness thresholds. Observed stronger-side win rates are not independent measures of matchmaking fairness.','No raw identities or match-level outcomes are exported in report.']}
    a.output_dir.mkdir(parents=True,exist_ok=True); dest=a.output_dir/'team_report.json'; tmp=dest.with_suffix('.tmp'); tmp.write_text(json.dumps(result,indent=2,allow_nan=False)+'\n'); tmp.replace(dest); print('Report: '+str(dest),flush=True); return result

def main():
    p=argparse.ArgumentParser(description=__doc__)
    for name,default in [('feature',FEATURE),('canonical',CANON),('model',MODEL),('skill',SKILL),('output',OUT)]: p.add_argument('--'+name+'-dir',type=Path,default=default)
    p.add_argument('--threads',type=int,default=4); a=p.parse_args()
    if a.threads<1:p.error('--threads must be positive')
    with threadpool_limits(limits=a.threads): run(a)
if __name__=='__main__':main()
