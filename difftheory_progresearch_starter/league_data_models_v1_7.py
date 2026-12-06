#!/usr/bin/env python3
"""Validation-only model development for DiffTheory v1.7. No API or DB access."""
import argparse, hashlib, json, platform, warnings
from pathlib import Path
import numpy as np
import pandas as pd
import sklearn
from sklearn.pipeline import make_pipeline
from sklearn.impute import SimpleImputer, MissingIndicator
from sklearn.compose import ColumnTransformer
from sklearn.preprocessing import StandardScaler
from sklearn.linear_model import LogisticRegression
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import log_loss, brier_score_loss, roc_auc_score, accuracy_score, balanced_accuracy_score
from sklearn.exceptions import ConvergenceWarning
from threadpoolctl import threadpool_limits
import joblib

DEFAULT_IN=Path('research/reports/league_data_features_v1_6')
DEFAULT_OUT=Path('research/reports/league_data_models_v1_7')
SEED=42
STATS=('win','cs_pm','kill_participation','kills_pm','deaths_pm','assists_pm','gold_pm','xp_pm','damage_pm','vision_pm','wards_placed_pm','wards_killed_pm','cc_pm','heal_pm','shield_pm','turrets_pm','dragons_pm','barons_pm','role_TOP','role_JUNGLE','role_MIDDLE','role_BOTTOM','role_UTILITY')
LABEL_COLS=['match_key','start_ms','end_ms','period','blue_win','train_fit_eligible','validation_fit_eligible']
FEATURE_FILE='match_features_LOCAL_ONLY.parquet'
LABEL_FILE='match_labels_SEPARATE_LOCAL_ONLY.parquet'

def sha256(p):
    with Path(p).open('rb') as f:
        h=hashlib.sha256()
        for b in iter(lambda:f.read(8*1024*1024),b''): h.update(b)
    return h.hexdigest()

def columns(w):
    p=f'diff_w{w}_'; k=f'diff_known_w{w}_'
    coverage=['diff_prior_observed_games',p+'games']+[x for s in STATS for x in (p+s+'_n',k+s+'_mean')]
    wins=['diff_prior_observed_games',p+'games',p+'win_beta55',p+'win_mean',p+'win_n',k+'win_mean']
    full=['diff_prior_observed_games',p+'games',p+'win_beta55']+[x for s in STATS for x in (p+s+'_mean',k+s+'_mean',p+s+'_n')]
    return coverage,wins,full

def specs():
    result=[]
    for w in (20,50):
        cov,win,full=columns(w)
        for label,cols in [('coverage',cov),('win_rate',win),('full',full)]:
            for kind in ('logistic','histgb'):
                result.append((f'{label}_w{w}_{kind}',kind,cols))
    return result

def split_development(labels,cut):
    """Select first 2/3 of eligible validation by start time; reserve last third.
    Purge matches crossing selection/calibration boundary. No test rows accepted.
    """
    if list(labels.columns)!=LABEL_COLS: raise ValueError('Unexpected label columns')
    if labels.isna().any().any() or labels.match_key.duplicated().any(): raise ValueError('Null/duplicate label key or field')
    if not labels.period.isin(['train','validation']).all(): raise ValueError('Nondevelopment label row encountered')
    if not labels.blue_win.isin([0,1,False,True]).all(): raise ValueError('Invalid binary labels')
    if (labels.end_ms<=labels.start_ms).any(): raise ValueError('Invalid times')
    a,b=int(cut['train_cutoff_ms']),int(cut['test_cutoff_ms'])
    if a>=b: raise ValueError('Invalid original cutoffs')
    t=labels.start_ms<a; v=(labels.start_ms>=a)&(labels.start_ms<b)
    if not (t==(labels.period=='train')).all() or not (v==(labels.period=='validation')).all(): raise ValueError('Period mismatch')
    tr=t&(labels.end_ms<a); va=v&(labels.end_ms<b)
    if not (tr==labels.train_fit_eligible).all() or not (va==labels.validation_fit_eligible).all(): raise ValueError('Fit eligibility mismatch')
    vt=np.sort(labels.loc[va,'start_ms'].to_numpy())
    if len(vt)<3: raise ValueError('Too few validation matches')
    c=int(vt[(2*len(vt))//3]); sel=va&(labels.start_ms<c)&(labels.end_ms<c); cal=va&(labels.start_ms>=c)
    if not tr.any() or not sel.any() or not cal.any(): raise ValueError('Empty development split')
    for mask in (tr,sel):
        if labels.loc[mask,'blue_win'].nunique()!=2: raise ValueError('Training/selection needs both classes')
    return tr,sel,cal,c,int((va&~sel&~cal).sum())

def metrics(y,p):
    y=np.asarray(y,dtype=int); p=np.asarray(p,dtype=float)
    if not len(y) or not np.isfinite(p).all() or ((p<0)|(p>1)).any(): raise ValueError('Invalid predictions')
    correct=(p>.5)==y; non=p!=.5
    return {'n':len(y),'log_loss':float(log_loss(y,p,labels=[0,1])), 'brier':float(brier_score_loss(y,p)),
            'roc_auc':float(roc_auc_score(y,p)) if len(np.unique(y))==2 else None,
            'accuracy_ties_half':float((correct[non].sum()+.5*(~non).sum())/len(y)),
            'ties':int((~non).sum()),'mean_probability':float(p.mean()),'observed_blue_win_rate':float(y.mean())}

def fit_model(kind,X,y,threads=4):
    if kind=='logistic':
        model=make_pipeline(SimpleImputer(strategy='constant',fill_value=0,add_indicator=True,keep_empty_features=True),StandardScaler(),LogisticRegression(C=.1,max_iter=1000,solver='lbfgs',random_state=SEED))
    elif kind=='histgb':
        # v1.7.1: derive the schema exclusively from the fitting data.
        # Some sklearn versions fail to bin features with fewer than two
        # distinct nonmissing values. Keep native NaNs for varying features;
        # preserve the informative missingness of single-valued features.
        unique=X.nunique(dropna=True)
        varying=unique.index[unique>=2].tolist()
        missing_only=unique.index[(unique==1)&X.isna().any(axis=0)].tolist()
        transformers=[]
        if varying: transformers.append(('varying','passthrough',varying))
        if missing_only:
            transformers.append(('missingness',MissingIndicator(features='all'),missing_only))
        if not transformers: raise ValueError('No informative HistGB features in training data')
        preprocessor=ColumnTransformer(transformers,remainder='drop',sparse_threshold=0)
        model=make_pipeline(preprocessor,HistGradientBoostingClassifier(max_iter=150,learning_rate=.05,max_leaf_nodes=15,min_samples_leaf=100,l2_regularization=5.,early_stopping=False,random_state=SEED))
    else:
        raise ValueError('Unknown model kind: '+str(kind))
    with threadpool_limits(limits=threads), warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always',ConvergenceWarning)
        model.fit(X,y)
    warning_messages=[str(w.message) for w in caught]
    converged=not any(issubclass(w.category,ConvergenceWarning) for w in caught)
    return model,converged,warning_messages

def predict(model,X,threads):
    with threadpool_limits(limits=threads): return model.predict_proba(X)[:,1]

def checked_manifest(indir):
    m=json.loads((indir/'feature_report.json').read_text())
    if m['experiment']!='V1_6_ROLLING_HISTORY_FEATURES_NO_MODEL_FIT' or m['model_fitted'] is not False: raise ValueError('Not a v1.6 feature manifest')
    allowed=set(columns(20)[2]+columns(50)[2]); actual=m['match_feature_columns']
    if set(actual)!=allowed or len(actual)!=len(allowed): raise ValueError('Feature manifest differs from explicit historical allowlist')
    fs={x['name']:x for x in m['files']}
    for name in (FEATURE_FILE,LABEL_FILE):
        p=indir/name; f=fs[name]
        if p.stat().st_size!=f['size_bytes'] or sha256(p)!=f['sha256']: raise ValueError('Fingerprint mismatch: '+name)
    return m,actual

def run(args):
    m,allowed=checked_manifest(args.input_dir); args.output_dir.mkdir(parents=True,exist_ok=True)
    report_path=args.output_dir/'model_report.json'
    if report_path.exists(): report_path.unlink()
    print('Verified v1.6 input fingerprints. Loading development labels only.',flush=True)
    labels=pd.read_parquet(args.input_dir/LABEL_FILE,columns=LABEL_COLS,filters=[('period','in',['train','validation'])],engine='pyarrow')
    expected={r['period']:r['matches'] for r in m['split_counts'] if r['period']!='test'}
    if labels.groupby('period').size().to_dict()!=expected: raise ValueError('Development counts differ from manifest')
    tr,sel,cal,cut,purged=split_development(labels,m['fixed_split_cutoffs'])
    for name,mask in [('train',tr),('validation',sel|cal)]:
        count=next(r[f'{name}_fit_eligible'] for r in m['split_counts'] if r['period']==name)
        if int(mask.sum())!=(count if name=='train' else count-purged): raise ValueError('Eligibility counts differ from manifest')
    # Read predictor values only for use in training/selection. Calibration/test outcomes never fitted or evaluated here.
    train=labels.loc[tr,['match_key','blue_win']].copy(); selection=labels.loc[sel,['match_key','blue_win']].copy()
    del labels
    feat=pd.read_parquet(args.input_dir/FEATURE_FILE,columns=['match_key']+allowed,engine='pyarrow')
    if len(feat)!=m['matches'] or feat.match_key.isna().any() or feat.match_key.duplicated().any(): raise ValueError('Invalid feature keys')
    if set(feat.columns)!={'match_key',*allowed}: raise ValueError('Unexpected feature columns')
    def align(df):
        f=df.merge(feat,on='match_key',how='left',validate='one_to_one',indicator=True)
        if (f['_merge']!='both').any(): raise ValueError('Missing match features')
        return f.drop(columns='_merge')
    train=align(train); selection=align(selection); del feat
    y=train.pop('blue_win').to_numpy(dtype=int); z=selection.pop('blue_win').to_numpy(dtype=int)
    train.pop('match_key'); keys=selection.pop('match_key')
    for frame in (train,selection):
        if np.isinf(frame.to_numpy(dtype=float)).any(): raise ValueError('Infinite feature')
    print(f'Train: {len(y):,}; model selection: {len(z):,}; reserved calibration: {int(cal.sum()):,}; purged: {purged:,}',flush=True)
    prevalence=float(y.mean()); predictions=pd.DataFrame({'match_key':keys,'blue_win':z})
    results={}
    for name,p in [('neutral',.5),('train_prevalence',prevalence)]:
        predictions[name]=p; results[name]={'kind':'constant','selection':metrics(z,predictions[name]),'constant':p,'eligible_for_selection':True}
    for name,kind,cols in specs():
        print('Fitting '+name,flush=True)
        model,ok,ws=fit_model(kind,train[cols],y,args.threads)
        p=predict(model,selection[cols],args.threads)
        predictions[name]=p
        model_path=args.output_dir/(name+'_LOCAL_ONLY.joblib')
        joblib.dump({'estimator':model,'columns':cols,'name':name,'sklearn_version':sklearn.__version__},model_path,compress=3)
        results[name]={'kind':kind,'features':cols,'selection':metrics(z,p),'converged':ok,'warnings':ws,'eligible_for_selection':ok,'model_file':model_path.name,'sha256':sha256(model_path)}
        if kind=='histgb':
            prep=model.named_steps['columntransformer']
            retained={name_:list(cols_) for name_,_,cols_ in prep.transformers_ if name_!='remainder'}
            used=set(retained.get('varying',[])+retained.get('missingness',[]))
            results[name]['histgb_preprocessing']={'native_numeric_features':retained.get('varying',[]),'missingness_only_features':retained.get('missingness',[]),'dropped_training_constant_or_empty_features':[c for c in cols if c not in used]}
        print('  validation log loss:',round(results[name]['selection']['log_loss'],7),flush=True)
    ranked=sorted((k for k in results if results[k]['eligible_for_selection']),key=lambda k:(results[k]['selection']['log_loss'],k))
    winner=ranked[0]; base=results['neutral']['selection']['log_loss']
    best_cov=min((k for k in ranked if k.startswith('coverage_')),key=lambda k:results[k]['selection']['log_loss'],default=None)
    best_full=min((k for k in ranked if k.startswith('full_')),key=lambda k:results[k]['selection']['log_loss'],default=None)
    pred_path=args.output_dir/'selection_predictions_LOCAL_ONLY.parquet'; predictions.to_parquet(pred_path,index=False,engine='pyarrow',compression='zstd')
    report={'experiment':'V1_7_MATCH_OUTCOME_MODEL_SELECTION_NOT_SKILL','implementation_version':'1.7.1','source_feature_report_sha256':sha256(args.input_dir/'feature_report.json'),'fixed_split_cutoffs':m['fixed_split_cutoffs'],'calibration_cutoff_ms':cut,
            'train_matches':len(y),'selection_matches':len(z),'calibration_matches_reserved':int(cal.sum()),'validation_crossing_calibration_cutoff_purged':purged,'test_matches_reserved':next(r['matches'] for r in m['split_counts'] if r['period']=='test'),
            'train_blue_win_rate':prevalence,'models':results,'ranked_by_selection_log_loss':ranked,'selected_model':winner,'best_coverage_only_model':best_cov,'best_full_model':best_full,
            'selected_improvement_over_neutral':base-results[winner]['selection']['log_loss'],'best_full_improvement_over_coverage':(results[best_cov]['selection']['log_loss']-results[best_full]['selection']['log_loss']) if best_cov and best_full else None,
            'prediction_file':{'name':pred_path.name,'sha256':sha256(pred_path)},'seed':SEED,'versions':{'python':platform.python_version(),'numpy':np.__version__,'pandas':pd.__version__,'sklearn':sklearn.__version__},'api_calls':0,'postgres_writes':0,'test_outcomes_loaded':False,'test_metrics_computed':False,'calibration_metrics_computed':False,'validated_skill_scores':False,
            'limitations':['Model selection metrics are not final held-out performance. Validation selection uses first two-thirds by time; later eligible validation reserved for calibration. Calibration labels are not used for fitting or metrics.','Rolling features include earlier observed validation/test match outcomes where available; not frozen-history forecasts.','Coverage features can encode sampling process; even performance-only missingness may encode selection.','Candidate match IDs reconstructed; cohort selected retrospectively, incomplete histories, correlated matches.','Match-level outcome model cannot directly identify individual latent skill or causal influence.','No uncertainty intervals or Net Impact ablation yet.']}
    tmp=report_path.with_suffix('.tmp.json'); tmp.write_text(json.dumps(report,indent=2,allow_nan=False)+'\n'); tmp.replace(report_path)
    print('\nVALIDATION MODEL SELECTION (NOT FINAL TEST)')
    for k in ranked:
        r=results[k]['selection']; print(f'{k:25} loss={r["log_loss"]:.7f} AUC={r["roc_auc"]:.5f} Brier={r["brier"]:.7f}')
    print('Selected:',winner,'\nReport:',report_path.resolve()); return report

def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--input-dir',type=Path,default=DEFAULT_IN); p.add_argument('--output-dir',type=Path,default=DEFAULT_OUT); p.add_argument('--threads',type=int,default=4); args=p.parse_args()
    if args.threads<1: p.error('--threads must be positive')
    run(args)
if __name__=='__main__': main()
