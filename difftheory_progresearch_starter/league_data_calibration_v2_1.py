#!/usr/bin/env python3
"""Fit fixed monotone sigmoid calibrators on reserved calibration only. No test evaluation."""
import argparse, json
from pathlib import Path
import numpy as np
import pandas as pd
import joblib, sklearn
from scipy.optimize import minimize
from scipy.special import expit, logit
from threadpoolctl import threadpool_limits
from league_data_models_v1_7 import checked_manifest, sha256, metrics, columns, FEATURE_FILE, LABEL_FILE
import league_data_skill_v1_9 as skill

OUT=Path('research/reports/league_data_calibration_v2_1')
TEAM=Path('research/reports/league_data_team_v2_0')
EPS=1e-6
ADD='coverage_role_performance'
HIST='full_w50_histgb'
COV='coverage_w50_histgb'
CALIBRATED=(ADD,HIST)
PROTOCOL={
 'primary_model':ADD, 'nonlinear_comparator':HIST,
 'primary_endpoint':'test log loss',
 'fixed_comparisons':['raw additive vs neutral','raw additive vs coverage_role','raw additive vs raw HistGB','calibrated additive vs calibrated HistGB','each calibrated vs its raw counterpart'],
 'secondary_endpoints':['Brier','ROC AUC','half-credit tie accuracy','fixed 0.05 reliability bins','fixed cold-start buckets','fixed v2.0 imbalance bins and context cells','same-sample realized criteria and pooled/within-player associations as v2.0'],
 'uncertainty':'paired 1/3/6-hour block bootstrap sensitivity, not independence-valid confidence intervals; no tuning on test',
 'history_policy':'rolling earlier completed observations, including earlier held-out games; no base-model refit; do not use future results',
 'calibration_policy':'fit both fixed monotone logit-sigmoid maps on calibration; report both raw and calibrated regardless of calibration fit metrics',
 'scope':'not a causal or fairness validation; Net Impact separate pilot'
}

def logits(p):
    p=np.asarray(p,float)
    if p.ndim!=1 or not np.isfinite(p).all() or ((p<0)|(p>1)).any(): raise ValueError('Invalid probability vector')
    return logit(np.clip(p,EPS,1-EPS))

def fit_calibrator(p,y):
    x=logits(p); y=np.asarray(y,float)
    if y.shape!=x.shape or not np.isin(y,[0,1]).all() or len(np.unique(y))!=2 or np.std(x)<1e-10: raise ValueError('Calibration needs varying predictions and both classes')
    def objective(q):
        t=q[0]+q[1]*x; e=expit(t)-y
        return float(np.mean(np.logaddexp(0,t)-y*t)),np.array([e.mean(),np.mean(e*x)])
    fit=minimize(objective,[0.,1.],jac=True,bounds=[(None,None),(0.,None)],method='L-BFGS-B',options={'ftol':1e-14,'gtol':1e-10,'maxiter':1000})
    if not fit.success or not np.isfinite(fit.x).all(): raise ValueError('Calibration optimization failed: '+str(fit.message))
    return {'intercept':float(fit.x[0]),'slope':float(fit.x[1]),'clip_epsilon':EPS}

def apply_calibrator(p,q):
    if q['clip_epsilon']!=EPS or not np.isfinite([q['intercept'],q['slope']]).all() or q['slope']<0: raise ValueError('Invalid calibrator')
    return expit(q['intercept']+q['slope']*logits(p))

def reliability(y,p):
    p=np.asarray(p,float); y=np.asarray(y); logits(p)
    if y.shape!=p.shape or not len(y) or not np.isin(y,[0,1]).all(): raise ValueError('Invalid reliability outcomes')
    edges=np.linspace(0,1,21); ids=np.minimum(np.searchsorted(edges,p,side='right')-1,19); rows=[]
    for i in range(20):
        take=ids==i
        if take.any(): rows.append({'lower':float(edges[i]),'upper':float(edges[i+1]),'n':int(take.sum()),'mean_prediction':float(p[take].mean()),'observed_win_rate':float(y[take].mean())})
    return {'bins':rows,'ece':sum(r['n']*abs(r['mean_prediction']-r['observed_win_rate']) for r in rows)/len(y)}

def require_hash(path,expected):
    if sha256(path)!=expected: raise ValueError('Fingerprint mismatch: '+str(path))
    return path

def split_filters(m):
    lo=int(m['fixed_split_cutoffs']['train_cutoff_ms']); hi=int(m['calibration_cutoff_ms']); stop=int(m['fixed_split_cutoffs']['test_cutoff_ms'])
    if not lo<hi<stop: raise ValueError('Invalid chronological boundaries')
    return [('period','==','validation'),('start_ms','>=',lo),('start_ms','<',hi),('end_ms','<',hi)], [('period','==','validation'),('start_ms','>=',hi),('start_ms','<',stop),('end_ms','<',stop)]

def load_labels(f,m,which):
    filters=split_filters(m)[which]; l=pd.read_parquet(f/LABEL_FILE,columns=['match_key','start_ms','end_ms','blue_win','period'],filters=filters,engine='pyarrow')
    expected=m['selection_matches' if which==0 else 'calibration_matches_reserved']
    if len(l)!=expected or l.isna().any().any() or l.match_key.duplicated().any() or not l.blue_win.isin([0,1]).all() or l.blue_win.nunique()!=2 or not (l.end_ms>l.start_ms).all(): raise ValueError('Invalid split rows')
    for col,op,v in filters:
        if not {'==':lambda:l[col]==v,'>=':lambda:l[col]>=v,'<':lambda:l[col]<v}[op]().all(): raise ValueError('Split boundary violated')
    return l.sort_values('match_key').reset_index(drop=True)

def align(left,right,key):
    if right[key].isna().any().any() or right.duplicated(key).any(): raise ValueError('Invalid feature keys')
    out=left.merge(right,on=key,how='left',validate='one_to_one',indicator=True)
    if not out['_merge'].eq('both').all(): raise ValueError('Missing feature keys')
    return out.drop(columns='_merge')

def frozen_predictions(l,roster,pf,mf,art,models):
    r=roster.merge(l[['match_key','start_ms','end_ms']],on=['match_key','start_ms','end_ms'],how='inner',validate='many_to_one').drop(columns=['start_ms','end_ms'])
    p=align(r,pf,skill.KEY); p,l=skill.arrays(p,l)
    z,_=skill.transform(p,art['params']); c=skill.diff(skill.controls(p)); perf=skill.diff(z)
    if c.shape[1]!=art['ncontrols']: raise ValueError('Control count changed')
    preds={ADD:skill.predict(art['fitted'][ADD],np.column_stack([c,perf])), 'coverage_role':skill.predict(art['fitted']['coverage_role'],c)}
    raw,w=skill.score_from_model(art['fitted'][ADD],z,c.shape[1]); known=p[skill.COUNTS].to_numpy().sum(axis=1)>0
    if not np.allclose(w,art['weights'],rtol=0,atol=1e-12): raise ValueError('Rating weight mismatch')
    predframe=align(l[['match_key']],mf,['match_key'])
    for name,a in models.items(): preds[name]=a['estimator'].predict_proba(predframe[a['columns']])[:,1]
    return preds,raw,known,p,l

def replay(saved,l,preds):
    q=align(l[['match_key','blue_win']],saved,['match_key','blue_win'])
    for name,p in preds.items():
        k='v1_7_'+name if name in (HIST,COV) else name
        if not np.allclose(q[k].to_numpy(float),p,atol=1e-10,rtol=0): raise ValueError('Frozen prediction replay failed: '+name)

def run(a):
    f,m,s,c,t=a.feature_dir,a.model_dir,a.skill_dir,a.canonical_dir,a.team_dir
    mp=m/'model_report.json'; sp=s/'skill_report.json'; tp=t/'team_report.json'; fp=f/'feature_report.json'; cp=c/'coverage_v1_5_1.json'
    mr,sr,tr,cr=[json.loads(p.read_text()) for p in (mp,sp,tp,cp)]; fm,_=checked_manifest(f)
    if mr['experiment']!='V1_7_MATCH_OUTCOME_MODEL_SELECTION_NOT_SKILL' or mr['implementation_version']!='1.7.1' or mr['test_outcomes_loaded'] or mr['test_metrics_computed'] or mr['calibration_metrics_computed'] or mr['selected_model']!=HIST or mr['best_coverage_only_model']!=COV: raise ValueError('Unexpected v1.7 report')
    if sr['experiment']!='V1_9_ADDITIVE_PLAYER_RATING_PROXY_NOT_VALIDATED_SKILL' or sr['calibration_or_test_outcomes_read'] or tr['experiment']!='V2_0_SELECTION_TEAM_CONTEXT_ASSOCIATIONS_NOT_CAUSAL_FAIRNESS' or tr['calibration_or_test_outcomes_read']: raise ValueError('Unexpected skill/team reports')
    for path,h in [(mp,sr['source_model_report_sha256']),(mp,tr['source_model_report_sha256']),(sp,tr['source_skill_report_sha256']),(fp,mr['source_feature_report_sha256']),(fp,sr['source_feature_report_sha256']),(cp,sr['source_canonical_report_sha256'])]: require_hash(path,h)
    if fm['fixed_split_cutoffs']!=mr['fixed_split_cutoffs'] or cr['fixed_split_cutoffs']!=mr['fixed_split_cutoffs']: raise ValueError('Source cutoffs changed')
    if any(sr[k]!=mr[k] for k in ('train_matches','selection_matches','calibration_matches_reserved','test_matches_reserved')) or tr['selection_matches']!=mr['selection_matches']: raise ValueError('Stage counts changed')
    pfpath=f/'player_features_LOCAL_ONLY.parquet'; canon=c/'canonical_history_LOCAL_ONLY.parquet'
    skill.verify(pfpath,next(i for i in fm['files'] if i['name']==pfpath.name)); require_hash(pfpath,sr['source_player_features_sha256']); skill.verify(canon,cr['local_parquet']); require_hash(canon,sr['source_canonical_sha256'])
    def artifact(name): return require_hash(s/name,next(i['sha256'] for i in sr['files'] if i['name']==name))
    art=joblib.load(artifact('rating_models_LOCAL_ONLY.joblib'))
    if art['sklearn_version']!=sklearn.__version__ or tuple(art['stats'])!=skill.STATS or not np.isclose(art['score_scale'],sr['score_scale'],rtol=0,atol=1e-12) or not np.allclose(art['weights'],[sr['weights'][k] for k in skill.STATS],rtol=0,atol=1e-12): raise ValueError('Rating artifact schema/version mismatch')
    models={}
    for name,cols in [(HIST,columns(50)[2]),(COV,columns(50)[0])]:
        info=mr['models'][name]; p=require_hash(m/info['model_file'],info['sha256']); q=joblib.load(p)
        if q['name']!=name or q['columns']!=cols or info['features']!=cols or q['sklearn_version']!=sklearn.__version__: raise ValueError('Model artifact mismatch')
        models[name]=q
    # No calibration outcomes until after frozen selection replay succeeds.
    player_cols=skill.KEY+skill.MEANS+skill.COUNTS+skill.ROLE_COLS+skill.ROLE_COUNTS+['w20_games','w20_win_n','prior_observed_games']
    print('Reading historical predictors and replaying frozen selection predictions.',flush=True)
    pf=pd.read_parquet(pfpath,columns=player_cols,engine='pyarrow'); mf=pd.read_parquet(f/FEATURE_FILE,columns=['match_key']+list(dict.fromkeys(columns(50)[2]+columns(50)[0])),engine='pyarrow')
    def get(which):
        l=load_labels(f,mr,which); roster=pd.read_parquet(canon,columns=skill.KEY+['team','player_key','start_ms','end_ms'],filters=split_filters(mr)[which],engine='pyarrow')
        return frozen_predictions(l,roster,pf,mf,art,models)
    p,raw,known,rows,l=get(0); saved=pd.read_parquet(artifact('selection_predictions_LOCAL_ONLY.parquet'),engine='pyarrow'); replay(saved,l,p); del p,raw,known,rows,l,saved
    print('Selection replay passed. Fitting two calibration maps on reserved calibration only.',flush=True)
    p,raw,known,rows,l=get(1); y=l.blue_win.to_numpy(int); del raw,known,rows,pf,mf
    p['neutral']=np.full(len(y),.5); p['train_prevalence']=np.full(len(y),mr['train_blue_win_rate'])
    calibrators={k:fit_calibrator(p[k],y) for k in CALIBRATED}
    for k,q in calibrators.items(): p[k+'_calibrated']=apply_calibrator(p[k],q)
    result={'experiment':'V2_1_RESERVED_CALIBRATION_NOT_FINAL_TEST','calibration_matches':len(y),'test_matches_reserved':mr['test_matches_reserved'],'source_hashes':{k:sha256(v) for k,v in [('model_report',mp),('skill_report',sp),('team_report',tp),('feature_report',fp),('canonical_report',cp)]},'fixed_split_cutoffs':mr['fixed_split_cutoffs'],'calibration_cutoff_ms':mr['calibration_cutoff_ms'],'selection_replay_verified':True,'calibrators':calibrators,'calibration_fit_sample_metrics':{k:metrics(y,v) for k,v in p.items()},'calibration_fit_sample_reliability':{k:reliability(y,p[k]) for k in [*CALIBRATED,*[n+'_calibrated' for n in CALIBRATED]]},'final_test_protocol':PROTOCOL,'base_models_refitted':0,'calibrators_fitted':2,'api_calls':0,'postgres_writes':0,'test_outcomes_read':False,'test_metrics_computed':False,'limitations':['Calibration metrics reuse the data used to fit the maps; not independent evaluation.','Monotonic calibration changes probability scale, not player ratings or skill weights.','Feature files contain rolling historical information; only eligible calibration outcomes used for new fitting.','No final test outcomes or causal fairness claims.']}
    a.output_dir.mkdir(parents=True,exist_ok=True); dest=a.output_dir/'calibration_report.json'; tmp=dest.with_suffix('.tmp'); tmp.write_text(json.dumps(result,indent=2,allow_nan=False)+'\n'); tmp.replace(dest); print('Report: '+str(dest),flush=True); return result

def main():
    p=argparse.ArgumentParser(description=__doc__)
    for n,d in [('feature',skill.FEATURE_DIR),('model',skill.MODEL_DIR),('skill',skill.OUT_DIR),('canonical',skill.CANON_DIR),('team',TEAM),('output',OUT)]: p.add_argument('--'+n+'-dir',type=Path,default=d)
    p.add_argument('--threads',type=int,default=4); a=p.parse_args()
    if a.threads<1:p.error('threads must be positive')
    with threadpool_limits(limits=a.threads): run(a)
if __name__=='__main__':main()
