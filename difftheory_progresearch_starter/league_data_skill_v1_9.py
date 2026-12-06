#!/usr/bin/env python3
"""Development-only additive player rating proxy. No API, database, calibration or test outcomes."""
import argparse, json, warnings
from pathlib import Path
import numpy as np
import pandas as pd
from scipy.special import expit, ndtr
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler
from sklearn.exceptions import ConvergenceWarning
from threadpoolctl import threadpool_limits
import joblib, sklearn
from league_data_models_v1_7 import checked_manifest, sha256, metrics, LABEL_FILE

FEATURE_DIR=Path('research/reports/league_data_features_v1_6')
MODEL_DIR=Path('research/reports/league_data_models_v1_7')
CANON_DIR=Path('research/reports/league_data_coverage_v1_5_1')
OUT_DIR=Path('research/reports/league_data_skill_v1_9')
STATS=('cs_pm','gold_pm','xp_pm','kill_participation','kills_pm','deaths_pm','assists_pm','damage_pm','vision_pm','wards_placed_pm','wards_killed_pm','cc_pm','heal_pm','shield_pm','turrets_pm','dragons_pm','barons_pm')
ROLES=('TOP','JUNGLE','MIDDLE','BOTTOM','UTILITY')
MEANS=[f'w20_{s}_mean' for s in STATS]
COUNTS=[f'w20_{s}_n' for s in STATS]
ROLE_COLS=[f'w20_role_{s}_mean' for s in ROLES]
ROLE_COUNTS=[f'w20_role_{s}_n' for s in ROLES]
KEY=['match_key','slot']

def verify(path, info):
    if path.name!=info['name'] or path.stat().st_size!=info['size_bytes'] or sha256(path)!=info['sha256']:
        raise ValueError('Fingerprint mismatch: '+str(path))

def role_design(p):
    x=p[ROLE_COLS].to_numpy(float)
    if np.isinf(x).any(): raise ValueError('Infinite role feature')
    return np.column_stack([np.ones(len(p)),np.nan_to_num(x,nan=0.),np.isfinite(x).all(axis=1).astype(float)])

def transform(p, params=None):
    """Fit role-mixture residualization on training profiles only; 5-game shrinkage."""
    fitting=params is None
    if fitting: params=[]
    d=role_design(p); x=p[MEANS].to_numpy(float); n=p[COUNTS].to_numpy(float)
    if np.isinf(x).any() or not np.isfinite(n).all() or (n<0).any() or (n>20).any() or not np.equal(n,np.floor(n)).all(): raise ValueError('Invalid history values')
    if (np.isfinite(x)!=(n>0)).any(): raise ValueError('History value/count mismatch')
    z=np.zeros_like(x)
    for j in range(x.shape[1]):
        ok=n[:,j]>0
        if fitting:
            if not ok.any(): b=np.zeros(d.shape[1]); scale=1.
            else:
                a=d[ok]; v=x[ok,j]
                # Fixed ridge penalty stabilizes redundant role fractions.
                reg=np.eye(a.shape[1])*1.; reg[0,0]=0
                b=np.linalg.solve(a.T@a+reg,a.T@v)
                scale=float(np.std(v-a@b))
            supported=bool(ok.any() and scale>1e-8)
            params.append({'coef':b.tolist(),'scale':scale if supported else 1.,'supported':supported})
        q=params[j]
        if q['supported']:
            z[ok,j]=np.clip((x[ok,j]-d[ok]@np.asarray(q['coef']))/q['scale'],-5,5)*n[ok,j]/(n[ok,j]+5)
    return z,params

def arrays(p, labels):
    """Return aligned match-by-player arrays; exactly five per team required."""
    p=p.sort_values(['match_key','team','slot']).reset_index(drop=True)
    keys=labels.sort_values('match_key').match_key.to_numpy()
    if len(p)!=10*len(keys) or p[KEY].duplicated().any() or not np.array_equal(p.match_key.to_numpy().reshape(-1,10),np.repeat(keys[:,None],10,axis=1)): raise ValueError('Roster key mismatch')
    if not np.array_equal(p.team.to_numpy().reshape(-1,10),np.tile([100]*5+[200]*5,(len(keys),1))): raise ValueError('Not five players per team')
    if p.player_key.isna().any() or (p.groupby('match_key').player_key.nunique()!=10).any(): raise ValueError('Invalid player identities')
    return p,labels.sort_values('match_key').reset_index(drop=True)

def diff(x):
    x=np.asarray(x); x=x.reshape((-1,10)+x.shape[1:]); return x[:,:5].mean(axis=1)-x[:,5:].mean(axis=1)

def controls(p):
    n=p[COUNTS+ROLE_COUNTS+['w20_games','w20_win_n','prior_observed_games']].to_numpy(float)
    if not np.isfinite(n).all() or (n<0).any(): raise ValueError('Invalid controls')
    # Role mixture is not part of the proposed individual performance score.
    return np.column_stack([np.log1p(n),n>0,role_design(p)[:,1:]])

def elo_features(p, labels, k=32.):
    """Team Elo: predict at start, update only at strictly earlier completion."""
    import heapq
    ids=p.player_key.to_numpy().reshape(-1,10); starts=labels.start_ms.to_numpy(); ends=labels.end_ms.to_numpy(); y=labels.blue_win.to_numpy()
    ratings={}; queue=[]; out=np.zeros_like(ids,dtype=float)
    for j in np.argsort(starts,kind='stable'):
        while queue and queue[0][0]<starts[j]:
            _,i,delta=heapq.heappop(queue)
            for a in ids[i,:5]: ratings[a]=ratings.get(a,0.)+delta
            for a in ids[i,5:]: ratings[a]=ratings.get(a,0.)-delta
        r=np.array([ratings.get(a,0.) for a in ids[j]])
        out[j]=r
        prob=expit(np.log(10)*(r[:5].mean()-r[5:].mean())/400)
        heapq.heappush(queue,(ends[j],int(j),k*(y[j]-prob)))
    return out.reshape(-1)

def fit(x,y,threads):
    scale=StandardScaler().fit(x); xx=scale.transform(x)
    model=LogisticRegression(C=.1,max_iter=1000,random_state=42)
    with warnings.catch_warnings(),threadpool_limits(limits=threads):
        warnings.simplefilter('error',ConvergenceWarning); model.fit(xx,y)
    return scale,model

def predict(pair,x):
    s,m=pair; return m.predict_proba(s.transform(x))[:,1]

def score_from_model(pair,z,ncontrols):
    s,m=pair; weights=m.coef_[0,ncontrols:]/s.scale_[ncontrols:]
    return z@weights,weights

def display_score(raw,scale):
    return 1+9*ndtr(raw/max(scale,1e-8))

REALIZED={'gold_pm':'goldEarned','xp_pm':'champExperience','damage_pm':'totalDamageDealtToChampions','vision_pm':'visionScore','survival_pm':'deaths'}

def realized_proxy(rows, train):
    """Role-relative realized metrics, training reference only. Not a ground truth of skill."""
    dur=pd.to_numeric(rows.duration_s,errors='coerce').to_numpy(float)/60
    valid_dur=np.isfinite(dur)&(dur>=5)&(dur<=120)
    role=rows.role.astype(str).str.upper().to_numpy()
    z=np.full((len(rows),len(REALIZED)),np.nan)
    for j,(name,col) in enumerate(REALIZED.items()):
        v=pd.to_numeric(rows[col],errors='coerce').to_numpy(float)
        ok=valid_dur&np.isfinite(v)&(v>=0)
        rate=np.divide(v,dur,out=np.full(len(v),np.nan),where=ok)
        if name=='survival_pm': rate=-rate
        for rr in ROLES:
            take=ok&(role==rr); ref=rate[take&train]
            if len(ref)<100 or np.std(ref)<1e-8: continue
            z[take,j]=np.clip((rate[take]-ref.mean())/ref.std(),-5,5)
    return z

def proxy_correlations(score, z, known):
    out={}
    for j,name in enumerate([*REALIZED,'equal_weight_composite']):
        target=z[:,j] if j<z.shape[1] else np.mean(z,axis=1)
        ok=known&np.isfinite(target)&np.isfinite(score)
        c=pd.Series(score[ok]).corr(pd.Series(target[ok]),method='spearman') if ok.sum()>2 else np.nan
        out[name]={'n':int(ok.sum()),'spearman':float(c) if np.isfinite(c) else None}
    return out

def run(a):
    f,m_dir,c_dir=a.feature_dir,a.model_dir,a.canonical_dir
    report_path=m_dir/'model_report.json'; r=json.loads(report_path.read_text()); m,_=checked_manifest(f)
    if r['experiment']!='V1_7_MATCH_OUTCOME_MODEL_SELECTION_NOT_SKILL' or r['test_metrics_computed'] or r['calibration_metrics_computed'] or r['test_outcomes_loaded']: raise ValueError('Unexpected model report')
    if sha256(f/'feature_report.json')!=r['source_feature_report_sha256'] or r['fixed_split_cutoffs']!=m['fixed_split_cutoffs']: raise ValueError('Manifest mismatch')
    pf=f/'player_features_LOCAL_ONLY.parquet'; verify(pf,next(i for i in m['files'] if i['name']==pf.name))
    cp=c_dir/'canonical_history_LOCAL_ONLY.parquet'; cr=json.loads((c_dir/'coverage_v1_5_1.json').read_text()); verify(cp,cr['local_parquet'])
    if cr['fixed_split_cutoffs']!=r['fixed_split_cutoffs']: raise ValueError('Canonical cutoffs mismatch')
    lo=r['fixed_split_cutoffs']['train_cutoff_ms']; hi=r['calibration_cutoff_ms']
    cols=['match_key','start_ms','end_ms','blue_win']
    filters=[[('period','==','train'),('start_ms','<',lo),('end_ms','<',lo)],[('period','==','validation'),('start_ms','>=',lo),('start_ms','<',hi),('end_ms','<',hi)]]
    print('Verified source hashes; loading eligible development rows only.',flush=True)
    labels=pd.read_parquet(f/LABEL_FILE,columns=cols,filters=filters,engine='pyarrow')
    if labels.isna().any().any() or labels.match_key.duplicated().any() or not labels.blue_win.isin([0,1]).all() or (labels.end_ms<=labels.start_ms).any(): raise ValueError('Invalid labels')
    train=labels.start_ms.lt(lo)
    if int(train.sum())!=r['train_matches'] or int((~train).sum())!=r['selection_matches'] or not (labels.end_ms<np.where(train,lo,hi)).all(): raise ValueError('Split mismatch')
    roster=pd.read_parquet(cp,columns=KEY+['team','player_key','start_ms','end_ms'],filters=filters,engine='pyarrow')
    # Verify times against labels before dropping them.
    roster=roster.merge(labels[cols[:3]],on=cols[:3],how='inner',validate='many_to_one')
    roster=roster.drop(columns=['start_ms','end_ms'])
    player_cols=KEY+MEANS+COUNTS+ROLE_COLS+ROLE_COUNTS+['w20_games','w20_win_n','w20_win_beta55','prior_observed_games']
    p=pd.read_parquet(pf,columns=player_cols,engine='pyarrow') # predictors only, no outcomes
    p=roster.merge(p,on=KEY,how='left',validate='one_to_one',indicator=True); del roster
    if not p['_merge'].eq('both').all(): raise ValueError('Missing profile')
    p,labels=arrays(p.drop(columns='_merge'),labels)
    train=labels.start_ms.lt(lo).to_numpy(); row_train=np.repeat(train,10); y=labels.blue_win.to_numpy(int)
    print('Fitting training-only role-mixture adjustment and rating models.',flush=True)
    ztrain,params=transform(p.loc[row_train]); zsel,_=transform(p.loc[~row_train],params)
    z=np.empty((len(p),len(STATS))); z[row_train]=ztrain; z[~row_train]=zsel; del ztrain,zsel
    c=diff(controls(p)); perf=diff(z); wins=p.w20_win_beta55.to_numpy(float)
    wins=np.where(np.isfinite(wins),wins,.5); w=diff(wins)[:,None]
    elo=elo_features(p,labels); e=diff(elo)[:,None]
    designs={'coverage_role':c,'coverage_role_win':np.column_stack([c,w]),'coverage_role_elo':np.column_stack([c,e]),'coverage_role_performance':np.column_stack([c,perf]),'combined':np.column_stack([c,perf,w,e])}
    preds={'neutral':np.full((~train).sum(),.5),'train_prevalence':np.full((~train).sum(),y[train].mean()),'elo_fixed':expit(np.log(10)*e[~train,0]/400)}; fitted={}
    for name,x in designs.items():
        print('Fitting '+name,flush=True); pair=fit(x[train],y[train],a.threads); fitted[name]=pair; preds[name]=predict(pair,x[~train])
    raw,weights=score_from_model(fitted['coverage_role_performance'],z,c.shape[1]); known=p[COUNTS].to_numpy().sum(axis=1)>0
    scale=float(np.std(raw[row_train&known])); rating=display_score(raw,scale)
    # Realized target-match statistics are read only after the rating is fitted.
    # They are used exclusively as retrospective criteria, never predictors.
    print('Evaluating against future observed role-relative gameplay proxies.',flush=True)
    actual=pd.read_parquet(cp,columns=KEY+['role','duration_s']+list(REALIZED.values()),filters=filters,engine='pyarrow')
    actual=p[KEY].merge(actual,on=KEY,how='left',validate='one_to_one',indicator=True)
    if not actual['_merge'].eq('both').all(): raise ValueError('Missing realized match stats')
    rz=realized_proxy(actual,row_train); del actual
    criteria=proxy_correlations(raw[~row_train],rz[~row_train],known[~row_train]); del rz
    # Preserve the original selection predictions for paired comparisons.
    pp=m_dir/r['prediction_file']['name']; verify(pp,{'name':pp.name,'size_bytes':pp.stat().st_size,'sha256':r['prediction_file']['sha256']})
    prev=pd.read_parquet(pp,engine='pyarrow'); sl=labels.loc[~train,['match_key','blue_win']].reset_index(drop=True)
    prev=sl.merge(prev,on=['match_key','blue_win'],how='left',validate='one_to_one')
    for name in ['full_w50_histgb','full_w20_logistic','coverage_w50_histgb']:
        preds['v1_7_'+name]=prev[name].to_numpy()
    results={name:metrics(y[~train],v) for name,v in preds.items()}
    # Score reliability is descriptive: overlapping history windows inflate persistence.
    a.output_dir.mkdir(parents=True,exist_ok=True)
    local=p.loc[~row_train,KEY+['player_key','team','prior_observed_games','w20_games']].copy(); local['rating_proxy']=rating[~row_train]; local['performance_logit_component']=raw[~row_train]; local['history_available']=known[~row_train]; local['elo']=elo[~row_train]; local['historical_win_proxy']=wins[~row_train]
    local=local.merge(sl[['match_key']].merge(labels[['match_key','start_ms']],on='match_key'),on='match_key',validate='many_to_one'); local=local.sort_values(['player_key','start_ms','match_key'])
    eligible=local[local.history_available]; lag=eligible.groupby('player_key').rating_proxy.shift(); pairs=lag.notna(); corr=eligible.loc[pairs,'rating_proxy'].corr(lag[pairs],method='spearman') if pairs.sum()>2 else np.nan
    lp=a.output_dir/'selection_player_ratings_LOCAL_ONLY.parquet'; local.to_parquet(lp,index=False,compression='zstd',engine='pyarrow')
    pred=sl.copy();
    for k,v in preds.items(): pred[k]=v
    pr=a.output_dir/'selection_predictions_LOCAL_ONLY.parquet'; pred.to_parquet(pr,index=False,compression='zstd',engine='pyarrow')
    model=a.output_dir/'rating_models_LOCAL_ONLY.joblib'; joblib.dump({'params':params,'fitted':fitted,'stats':STATS,'score_scale':scale,'weights':weights,'sklearn_version':sklearn.__version__,'ncontrols':c.shape[1]},model,compress=3)
    report={'experiment':'V1_9_ADDITIVE_PLAYER_RATING_PROXY_NOT_VALIDATED_SKILL','source_model_report_sha256':sha256(report_path),'source_feature_report_sha256':sha256(f/'feature_report.json'),'source_canonical_report_sha256':sha256(c_dir/'coverage_v1_5_1.json'),'source_player_features_sha256':next(i['sha256'] for i in m['files'] if i['name']==pf.name),'source_canonical_sha256':cr['local_parquet']['sha256'],'train_matches':int(train.sum()),'selection_matches':int((~train).sum()),'calibration_matches_reserved':r['calibration_matches_reserved'],'test_matches_reserved':r['test_matches_reserved'],'models':results,'future_realized_role_relative_proxy_correlations':criteria,'weights':dict(zip(STATS,weights.tolist())),'score_scale':scale,'selection_rating_quantiles_known':dict(zip(['p05','p25','p50','p75','p95'],np.quantile(rating[~row_train&known],[.05,.25,.5,.75,.95]).tolist())),'selection_unknown_profiles':int((~known[~row_train]).sum()),'repeat_profile_pairs':int(pairs.sum()),'adjacent_score_spearman_descriptive':float(corr) if np.isfinite(corr) else None,'files':[{'name':q.name,'sha256':sha256(q)} for q in [lp,pr,model]],'models_fitted':len(fitted),'api_calls':0,'postgres_writes':0,'calibration_or_test_outcomes_read':False,'validated_skill_scores':False,'limitations':['Role-mixture adjustment uses historical role fractions, not actual role-specific per-game normalization.','Rating is a performance-derived additive outcome-model component, not independently measured skill or causal individual contribution.','Known profiles shrink toward neutral with n/(n+5); 1–10 is an illustrative normal-CDF display scale, not a rank percentile or calibrated skill probability.','Elo uses eligible completed development matches only; purged matches are excluded, unlike some rolling features. Updates at equal timestamps are not visible at prediction time.','Selection outcomes reused for model comparisons; repeated histories and players correlate observations. Adjacent score correlation is not independent reliability.','Realized target-game role and stats are used only for retrospective criterion correlations, not predictions. These outcomes are themselves affected by team context; no independent rank ground truth, Net Impact or fairness inference.']}
    (a.output_dir/'skill_report.json').write_text(json.dumps(report,indent=2,allow_nan=False)+'\n'); print(json.dumps(report,indent=2,allow_nan=False)); return report

def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--feature-dir',type=Path,default=FEATURE_DIR); p.add_argument('--model-dir',type=Path,default=MODEL_DIR); p.add_argument('--canonical-dir',type=Path,default=CANON_DIR); p.add_argument('--output-dir',type=Path,default=OUT_DIR); p.add_argument('--threads',type=int,default=4); a=p.parse_args();
    if a.threads<1:p.error('threads must be positive')
    with threadpool_limits(limits=a.threads): run(a)
if __name__=='__main__':main()
