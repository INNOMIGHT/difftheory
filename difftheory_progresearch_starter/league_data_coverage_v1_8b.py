#!/usr/bin/env python3
"""Selection-only cold-start and grouped permutation diagnostics. No model fitting."""
import argparse
import json
from pathlib import Path
import numpy as np
import pandas as pd
import joblib
import sklearn
from league_data_models_v1_7 import checked_manifest, metrics, predict, sha256
from league_data_diagnostics_v1_8 import per_match_loss

FEATURE_DIR=Path('research/reports/league_data_features_v1_6')
MODEL_DIR=Path('research/reports/league_data_models_v1_7')
DIAG_DIR=Path('research/reports/league_data_diagnostics_v1_8')
OUT_DIR=Path('research/reports/league_data_coverage_v1_8b')
PLAYER_FILE='player_features_LOCAL_ONLY.parquet'
PLAYER_COLS=['match_key','prior_observed_games','w20_games','w50_games']
FAMILIES={
    'historical_win_rate': ('win',),
    'resource_acquisition': ('cs_pm','gold_pm','xp_pm'),
    'combat_participation': ('kill_participation','kills_pm','deaths_pm','assists_pm','damage_pm'),
    'vision': ('vision_pm','wards_placed_pm','wards_killed_pm'),
    'utility': ('cc_pm','heal_pm','shield_pm'),
    'objectives': ('turrets_pm','dragons_pm','barons_pm'),
    'role_history': ('role_TOP','role_JUNGLE','role_MIDDLE','role_BOTTOM','role_UTILITY'),
}

def verify_file(path, manifest):
    info=next((x for x in manifest['files'] if x['name']==path.name),None)
    if info is None or path.stat().st_size!=info['size_bytes'] or sha256(path)!=info['sha256']:
        raise ValueError('Manifest fingerprint mismatch: '+str(path))


def align(left,right):
    if left.match_key.isna().any() or right.match_key.isna().any(): raise ValueError('Null match key')
    merged=left.merge(right,on='match_key',how='left',validate='one_to_one',indicator=True,sort=False)
    if not merged['_merge'].eq('both').all(): raise ValueError('Missing selection rows')
    return merged.drop(columns='_merge')


def player_coverage(players,keys):
    if not set(PLAYER_COLS).issubset(players.columns): raise ValueError('Missing player coverage columns')
    if players.match_key.isna().any(): raise ValueError('Null player key')
    p=players.loc[players.match_key.isin(keys),PLAYER_COLS].copy()
    values=p[PLAYER_COLS[1:]].to_numpy(dtype=float)
    if not np.isfinite(values).all() or (values<0).any() or (values!=np.floor(values)).any(): raise ValueError('Invalid player history counts')
    if (p.w20_games>20).any() or (p.w50_games>50).any() or (p.w20_games>p.w50_games).any() or (p.w50_games>p.prior_observed_games).any(): raise ValueError('Inconsistent historical windows')
    p['cold']=p.prior_observed_games.eq(0).astype(int)
    p['lt5']=p.prior_observed_games.lt(5).astype(int)
    p['lt20']=p.prior_observed_games.lt(20).astype(int)
    g=p.groupby('match_key',sort=False).agg(player_rows=('cold','size'),cold_players=('cold','sum'),players_lt5=('lt5','sum'),players_lt20=('lt20','sum'),min_prior=('prior_observed_games','min'),mean_prior=('prior_observed_games','mean'),min_w20=('w20_games','min'),min_w50=('w50_games','min')).reset_index()
    g=align(pd.DataFrame({'match_key':keys}),g)
    if not g.player_rows.eq(10).all(): raise ValueError('Expected ten player profiles per selection match')
    return g


def subgroup_report(p,model_names,selected,coverage):
    n=len(p); result={}
    groups={
        'cold_start_count': [('0',p.cold_players.eq(0)),('1-2',p.cold_players.between(1,2)),('3-4',p.cold_players.between(3,4)),('5-10',p.cold_players.between(5,10))],
        'minimum_player_history': [('0',p.min_prior.eq(0)),('1-4',p.min_prior.between(1,4)),('5-19',p.min_prior.between(5,19)),('20+',p.min_prior.ge(20))],
        'well_covered': [('all_players_at_least_5',p.min_prior.ge(5)),('all_players_at_least_20',p.min_w20.ge(20)),('all_players_at_least_50',p.min_w50.ge(50))],
    }
    for name,entries in groups.items():
        rows=[]
        for label,mask in entries:
            s=p.loc[mask]; row={'group':label,'n':len(s),'fraction_of_selection':len(s)/n,'mean_cold_players':float(s.cold_players.mean()) if len(s) else None,'metrics':None,'selected_gain_over_coverage':None,'selected_gain_over_neutral':None}
            if len(s):
                row['metrics']={m:metrics(s.blue_win,s[m]) for m in model_names}
                row['selected_gain_over_coverage']=row['metrics'][coverage]['log_loss']-row['metrics'][selected]['log_loss']
                row['selected_gain_over_neutral']=row['metrics']['neutral']['log_loss']-row['metrics'][selected]['log_loss']
            if len(s)<200: row['warning']='Small subgroup; no robust inference.'
            rows.append(row)
        result[name]=rows
    return result


def value_groups(cols,w):
    prefix=f'diff_w{w}_'
    families={}
    for name,stats in FAMILIES.items():
        fs=[prefix+s+'_mean' for s in stats]
        if name=='historical_win_rate': fs.append(prefix+'win_beta55')
        if not set(fs).issubset(cols): raise ValueError('Missing expected value feature: '+name)
        families[name]=fs
    performance=[c for cs in families.values() for c in cs]
    if len(performance)!=len(set(performance)): raise ValueError('Duplicate family feature')
    remaining=[c for c in cols if c not in performance]
    # Each known_* mean is the mean of a knownness indicator in v1.6,
    # as specified by the original coverage-only allowlist.
    if any(c!='diff_prior_observed_games' and c!=prefix+'games' and not c.endswith('_n') and not c.startswith(f'diff_known_w{w}_') for c in remaining):
        raise ValueError('Unexpected coverage schema')
    return {**families,'all_value_features':performance,'coverage_features':remaining}


def permutation_indices(strata,rng):
    result=np.arange(len(strata))
    # strata is an array of integer labels, not precomputed indices.
    for group in np.unique(strata):
        ix=np.flatnonzero(strata==group); result[ix]=rng.permutation(ix)
    return result


def permutation_diagnostics(estimator,X,y,base_p,groups,strata,repeats,threads,seed=42):
    base=per_match_loss(y,base_p).mean(); rng=np.random.default_rng(seed)
    # Same row permutations across feature groups for comparability.
    permutations=[permutation_indices(strata,rng) for _ in range(repeats)]
    rows=[]
    for name,cols in groups.items():
        losses=[]
        for idx in permutations:
            altered=X.copy(); altered.loc[:,cols]=X.iloc[idx][cols].to_numpy()
            losses.append(float(per_match_loss(y,predict(estimator,altered,threads)).mean()-base))
        rows.append({'group':name,'features':cols,'mean_log_loss_increase':float(np.mean(losses)),'repeat_sd':float(np.std(losses,ddof=1)) if repeats>1 else None,'repeat_values':losses})
    return sorted(rows,key=lambda r:r['mean_log_loss_increase'],reverse=True)


def run(a):
    model_report=a.model_dir/'model_report.json'; r=json.loads(model_report.read_text())
    diag_path=a.diagnostic_dir/'diagnostics_report.json'; d=json.loads(diag_path.read_text())
    if r['experiment']!='V1_7_MATCH_OUTCOME_MODEL_SELECTION_NOT_SKILL' or r['implementation_version']!='1.7.1' or r['test_metrics_computed'] or r['calibration_metrics_computed'] or r['test_outcomes_loaded']:
        raise ValueError('Unexpected model report state')
    if d['experiment']!='V1_8A_SELECTION_DIAGNOSTICS_NOT_FINAL_EVALUATION' or d['source_model_report_sha256']!=sha256(model_report) or d['test_metrics_computed'] or d['calibration_metrics_computed'] or d['selection_matches']!=r['selection_matches'] or d['selected_model']!=r['selected_model']:
        raise ValueError('Diagnostics report mismatch')
    manifest_path=a.feature_dir/'feature_report.json'
    if sha256(manifest_path)!=r['source_feature_report_sha256']: raise ValueError('Feature manifest mismatch')
    m,allowed=checked_manifest(a.feature_dir)
    if r['fixed_split_cutoffs']!=m['fixed_split_cutoffs']: raise ValueError('Split cutoff mismatch')
    pred_path=a.model_dir/'selection_predictions_LOCAL_ONLY.parquet'
    if r['prediction_file']['name']!=pred_path.name or sha256(pred_path)!=r['prediction_file']['sha256']: raise ValueError('Prediction fingerprint mismatch')
    p=pd.read_parquet(pred_path,engine='pyarrow')
    if len(p)!=r['selection_matches'] or set(p.columns)!={'match_key','blue_win',*r['models']} or p.match_key.isna().any() or p.match_key.duplicated().any(): raise ValueError('Selection prediction schema mismatch')
    for name,v in r['models'].items():
        if not np.isclose(per_match_loss(p.blue_win,p[name]).mean(),v['selection']['log_loss'],atol=1e-10,rtol=0): raise ValueError('Selection loss mismatch: '+name)
    lo=r['fixed_split_cutoffs']['train_cutoff_ms']; hi=r['calibration_cutoff_ms']
    times=pd.read_parquet(a.feature_dir/'match_labels_SEPARATE_LOCAL_ONLY.parquet',columns=['match_key','start_ms','end_ms'],filters=[('period','==','validation'),('start_ms','>=',lo),('start_ms','<',hi),('end_ms','<',hi)],engine='pyarrow')
    if len(times)!=len(p) or not (times.start_ms.ge(lo)&times.start_ms.lt(hi)&times.end_ms.lt(hi)&times.end_ms.gt(times.start_ms)).all(): raise ValueError('Selection times mismatch')
    p=align(p,times); keys=p.match_key.tolist()
    path=a.feature_dir/PLAYER_FILE; verify_file(path,m)
    players=pd.read_parquet(path,columns=PLAYER_COLS,engine='pyarrow')
    if len(players)!=m['matches']*10: raise ValueError('Player file row count mismatch')
    p=align(p,player_coverage(players,keys)); del players
    selected=r['selected_model']; coverage=r['best_coverage_only_model']
    logistic=min((k for k in r['ranked_by_selection_log_loss'] if k.startswith('full_') and k.endswith('_logistic')),key=lambda k:r['models'][k]['selection']['log_loss'])
    win=min((k for k in r['ranked_by_selection_log_loss'] if k.startswith('win_rate_')),key=lambda k:r['models'][k]['selection']['log_loss'])
    names=list(dict.fromkeys(['neutral','train_prevalence',coverage,win,selected,logistic]))
    print('Selection-only coverage diagnostics:',len(p),flush=True)
    subgroups=subgroup_report(p,names,selected,coverage)
    targets=list(dict.fromkeys([selected,logistic])); cols=list(dict.fromkeys(c for k in targets for c in r['models'][k]['features']))
    if not set(cols).issubset(allowed): raise ValueError('Unexpected model predictor schema')
    f=pd.read_parquet(a.feature_dir/'match_features_LOCAL_ONLY.parquet',columns=['match_key']+cols,engine='pyarrow')
    if len(f)!=m['matches']: raise ValueError('Match feature row count mismatch')
    p=align(p,f); del f
    # Within UTC day and coarse cold-start count; preserves stratum membership.
    cold=np.digitize(p.cold_players.to_numpy(),[1,3,5]); day=p.start_ms.to_numpy(dtype=np.int64)//86400000
    strata=pd.factorize(day*4+cold)[0]
    importance={}
    if sklearn.__version__!=r['versions']['sklearn']: raise ValueError('Use the original scikit-learn version for joblib loading')
    for k in targets:
        info=r['models'][k]; path=a.model_dir/info['model_file']
        if path.name!=k+'_LOCAL_ONLY.joblib' or sha256(path)!=info['sha256']: raise ValueError('Model fingerprint mismatch')
        # Only load locally generated trusted artifacts; hashes are not authentication.
        saved=joblib.load(path)
        if saved['name']!=k or saved['columns']!=info['features'] or saved['sklearn_version']!=sklearn.__version__: raise ValueError('Saved model metadata mismatch')
        X=p[saved['columns']]; est=saved['estimator']; base=predict(est,X,a.threads)
        if not np.allclose(base,p[k],atol=1e-10,rtol=0): raise ValueError('Saved predictions not reproduced: '+k)
        w=int(k.split('_')[1][1:]); print('Permutation diagnostics:',k,flush=True)
        importance[k]=permutation_diagnostics(est,X,p.blue_win.to_numpy(),base,value_groups(list(X.columns),w),strata,a.repeats,a.threads)
    out={'experiment':'V1_8B_SELECTION_COVERAGE_AND_PERMUTATION_NOT_SKILL','source_model_report_sha256':sha256(model_report),'source_diagnostics_report_sha256':sha256(diag_path),'selection_matches':len(p),'selected_model':selected,'selection_cold_player_observations':int(p.cold_players.sum()),'selection_cold_player_fraction':float(p.cold_players.sum()/(10*len(p))),'selection_matches_all_players_have_history':int(p.cold_players.eq(0).sum()),'cold_count_distribution':{str(i):int(p.cold_players.eq(i).sum()) for i in range(11)},'subgroups':subgroups,'permutation':{'repeats':a.repeats,'stratification':'UTC day x cold-player count bucket (0,1-2,3-4,5-10)','models':importance},'api_calls':0,'postgres_writes':0,'models_fitted':0,'calibration_metrics_computed':False,'test_metrics_computed':False,'limitations':['All estimates are exploratory selection-only. Cold means no observed history, not new player.','Player coverage uses ten profile rows per match; no player identifiers loaded and no causal/team-specific inference.','Grouped permutation perturbs correlated features and may create implausible combinations with unpermuted features or missingness; not a causal or additive importance decomposition.','Repeat SD reflects permutation variability, not population uncertainty. No Net Impact ablation, individual skill validation or final evaluation.']}
    a.output_dir.mkdir(parents=True,exist_ok=True); dest=a.output_dir/'coverage_report.json'; tmp=dest.with_suffix('.tmp.json'); tmp.write_text(json.dumps(out,indent=2,allow_nan=False)+'\n'); tmp.replace(dest); print('Report:',dest)
    return out


def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--feature-dir',type=Path,default=FEATURE_DIR); p.add_argument('--model-dir',type=Path,default=MODEL_DIR); p.add_argument('--diagnostic-dir',type=Path,default=DIAG_DIR); p.add_argument('--output-dir',type=Path,default=OUT_DIR); p.add_argument('--threads',type=int,default=4); p.add_argument('--repeats',type=int,default=5); a=p.parse_args()
    if a.threads<1 or not 2<=a.repeats<=30: p.error('Positive threads and 2-30 repeats required')
    run(a)
if __name__=='__main__': main()
