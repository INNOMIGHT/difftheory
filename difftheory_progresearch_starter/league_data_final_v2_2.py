#!/usr/bin/env python3
"""Frozen final chronological evaluation. No predictive fitting or threshold tuning."""
import argparse, json
from pathlib import Path
import numpy as np
import pandas as pd
import joblib, sklearn
from threadpoolctl import threadpool_limits
import league_data_calibration_v2_1 as cal
import league_data_skill_v1_9 as skill
import league_data_team_v2_0 as team
from league_data_models_v1_7 import checked_manifest, sha256, metrics, columns, FEATURE_FILE, LABEL_FILE
from league_data_diagnostics_v1_8 import compare

OUT=Path('research/reports/league_data_final_v2_2')
ADD,HIST,COV=cal.ADD,cal.HIST,cal.COV
AC,HC=ADD+'_calibrated',HIST+'_calibrated'
PAIRS=((ADD,'neutral'),(ADD,'coverage_role'),(ADD,HIST),(AC,HC),(AC,ADD),(HC,HIST))
HASHES={'model_report':'66ba510de945791bf6259cb66ef834b1cf87d70d722070de2735e231d19d1800','skill_report':'2b2063894a577c2e92199c2b19f218210caede9a3a882596dd5be801ff0c313e','team_report':'e937e5e5f17a3e96747910b1ebc524a89d02fcc2bf1a04bdaf5a770da02f561a','feature_report':'cb6afffaf1ed86f888778722cb4b14cf94e58c0c0d5f228d7ea5431d91a32aec','canonical_report':'f0fc52789a1aa0f8b648fbd00c279b1c999ffc6922a0b71ba715a9fd2e73c343'}
FROZEN={ADD:(.007448619946375248,.9512316478024812),HIST:(.02834804459862888,1.1955965566406292)}

def verify_protocol(r):
    if r['experiment']!='V2_1_RESERVED_CALIBRATION_NOT_FINAL_TEST' or r['source_hashes']!=HASHES or r['final_test_protocol']!=cal.PROTOCOL or r['test_outcomes_read'] or r['test_metrics_computed'] or not r['selection_replay_verified'] or r['base_models_refitted']!=0 or r['calibrators_fitted']!=2 or r['calibration_matches']!=14618 or r['test_matches_reserved']!=44208: raise ValueError('Frozen calibration protocol mismatch')
    if r['fixed_split_cutoffs']!={'train_cutoff_ms':1711820903471,'test_cutoff_ms':1712321827426} or r['calibration_cutoff_ms']!=1712156566844: raise ValueError('Frozen cutoffs changed')
    if set(r['calibrators'])!=set(FROZEN): raise ValueError('Calibrator set changed')
    for k,(a,b) in FROZEN.items():
        q=r['calibrators'][k]
        if q!={'intercept':a,'slope':b,'clip_epsilon':cal.EPS}: raise ValueError('Frozen coefficients changed: '+k)

def test_filter(r): return [('period','==','test'),('start_ms','>=',r['fixed_split_cutoffs']['test_cutoff_ms'])]

def read_labels(f, filters, count):
    l=pd.read_parquet(f/LABEL_FILE,columns=['match_key','start_ms','end_ms','blue_win','period'],filters=filters,engine='pyarrow')
    if len(l)!=count or l.isna().any().any() or l.match_key.duplicated().any() or not l.blue_win.isin([0,1]).all() or not (l.end_ms>l.start_ms).all(): raise ValueError('Invalid label cohort')
    for k,op,v in filters:
        if not {'==':lambda:l[k]==v,'<':lambda:l[k]<v,'>=':lambda:l[k]>=v}[op]().all(): raise ValueError('Filter violation')
    return l.sort_values('match_key').reset_index(drop=True)

def augment(p,r,n,prevalence):
    p=dict(p); p['neutral']=np.full(n,.5); p['train_prevalence']=np.full(n,prevalence)
    for k,q in r['calibrators'].items(): p[k+'_calibrated']=cal.apply_calibrator(p[k],q)
    return p

def cold_table(y,preds,known):
    n=(~np.asarray(known,bool).reshape(-1,10)).sum(1); out=[]
    for a,b in [(0,0),(1,2),(3,4),(5,10)]:
        m=(n>=a)&(n<=b); out.append({'cold_players':[a,b],'n':int(m.sum()),'metrics':{k:metrics(y[m],v[m]) for k,v in preds.items()} if m.any() else {}})
    return out

def team_results(p,l,raw,known,scale,preds,z,elo,wins):
    y=l.blue_win.to_numpy(int); own=raw/scale
    ally,opp,ak,ok,d=team.context(own,known); full=known.reshape(-1,10).all(1)
    # v2.0 helper uses original v1.7 name for its probability column.
    pp=dict(preds); pp['v1_7_full_w50_histgb']=pp.pop(HIST)
    tables={k:team.imbalance_table(d,y,pp,m) for k,m in [('all_test_matches',np.ones(len(y),bool)),('all_ten_have_history',full),('at_least_one_unknown',~full)]}
    criteria={k:skill.proxy_correlations(v,z,known) for k,v in [('performance_logit_component',raw),('elo',elo),('historical_win_proxy',wins)]}
    comp=z.mean(1); valid=known&np.isfinite(comp)
    outcome=np.where(p.team.to_numpy()==100,np.repeat(y,10),1-np.repeat(y,10))
    frame=pd.DataFrame({'player_key':p.player_key,'own_score':own,'ally_mean_score':ally,'opponent_mean_score':opp,'own_log_history':np.log1p(p.prior_observed_games.to_numpy(float)),'ally_known_fraction':ak,'opponent_known_fraction':ok,'blue_side':(p.team.to_numpy()==100).astype(float),'realized_composite':comp,'win':outcome}).loc[valid].reset_index(drop=True)
    assoc={k:{'pooled':team.associations(frame,k),'within_player_min_5':team.associations(frame,k,True)} for k in ['win','realized_composite']}
    cells=[]
    for ol,oh in [(-np.inf,-.5),(-.5,.5),(.5,np.inf)]:
        for cl,ch in [(-np.inf,-.25),(-.25,.25),(.25,np.inf)]:
            ctx=frame.ally_mean_score-frame.opponent_mean_score; q=frame[(frame.own_score>=ol)&(frame.own_score<oh)&(ctx>=cl)&(ctx<ch)]
            cells.append({'own_range':[ol if np.isfinite(ol) else None,oh if np.isfinite(oh) else None],'context_range':[cl if np.isfinite(cl) else None,ch if np.isfinite(ch) else None],'n':len(q),**{name:float(q[col].mean()) if len(q) else None for name,col in [('mean_win','win'),('mean_realized_composite','realized_composite'),('mean_ally_known_fraction','ally_known_fraction'),('mean_opponent_known_fraction','opponent_known_fraction')]},'small_group_warning':len(q)<200})
    return {'test_known_profiles':int(known.sum()),'test_cold_player_observations':int((p.prior_observed_games==0).sum()),'criterion_eligible_profiles':int(valid.sum()),'all_ten_have_history_matches':int(full.sum()),'imbalance_bins':tables,'individual_criterion_benchmarks':criteria,'team_context_associations':assoc,'own_context_cells':cells}

def run(a):
    f,m,s,c,t=a.feature_dir,a.model_dir,a.skill_dir,a.canonical_dir,a.team_dir
    dest=a.output_dir/'final_report.json'
    if dest.exists(): raise ValueError('Final report already exists; preserve it. No repeat test-based tuning.')
    cp=a.calibration_dir/'calibration_report.json'; r=json.loads(cp.read_text()); verify_protocol(r)
    paths={'model_report':m/'model_report.json','skill_report':s/'skill_report.json','team_report':t/'team_report.json','feature_report':f/'feature_report.json','canonical_report':c/'coverage_v1_5_1.json'}
    for k,v in paths.items(): cal.require_hash(v,HASHES[k])
    mr,sr,cr=[json.loads(paths[k].read_text()) for k in ['model_report','skill_report','canonical_report']]; fm,_=checked_manifest(f)
    if mr['fixed_split_cutoffs']!=r['fixed_split_cutoffs'] or fm['fixed_split_cutoffs']!=r['fixed_split_cutoffs'] or cr['fixed_split_cutoffs']!=r['fixed_split_cutoffs'] or mr['calibration_cutoff_ms']!=r['calibration_cutoff_ms'] or mr['test_matches_reserved']!=44208: raise ValueError('Boundary mismatch')
    pfpath=f/'player_features_LOCAL_ONLY.parquet'; canon=c/'canonical_history_LOCAL_ONLY.parquet'
    skill.verify(pfpath,next(i for i in fm['files'] if i['name']==pfpath.name)); cal.require_hash(pfpath,sr['source_player_features_sha256']); skill.verify(canon,cr['local_parquet']); cal.require_hash(canon,sr['source_canonical_sha256'])
    def artifact(name): return cal.require_hash(s/name,next(i['sha256'] for i in sr['files'] if i['name']==name))
    art=joblib.load(artifact('rating_models_LOCAL_ONLY.joblib'))
    if art['sklearn_version']!=sklearn.__version__ or tuple(art['stats'])!=skill.STATS or not np.isclose(art['score_scale'],sr['score_scale'],rtol=0,atol=1e-12) or not np.allclose(art['weights'],[sr['weights'][k] for k in skill.STATS],rtol=0,atol=1e-12): raise ValueError('Frozen rating artifact mismatch')
    models={}
    for name,cols in [(HIST,columns(50)[2]),(COV,columns(50)[0])]:
        info=mr['models'][name]; q=joblib.load(cal.require_hash(m/info['model_file'],info['sha256']))
        if q['name']!=name or q['columns']!=cols or info['features']!=cols or q['sklearn_version']!=sklearn.__version__: raise ValueError('Frozen model artifact mismatch')
        models[name]=q
    player_cols=skill.KEY+skill.MEANS+skill.COUNTS+skill.ROLE_COLS+skill.ROLE_COUNTS+['w20_games','w20_win_n','prior_observed_games','w20_win_beta55']
    pf=pd.read_parquet(pfpath,columns=player_cols,engine='pyarrow'); mf=pd.read_parquet(f/FEATURE_FILE,columns=['match_key']+list(dict.fromkeys(columns(50)[2]+columns(50)[0])),engine='pyarrow')
    sf,cf=cal.split_filters(mr); lo=mr['fixed_split_cutoffs']['train_cutoff_ms']; tf=[('period','==','train'),('start_ms','<',lo),('end_ms','<',lo)]; hf=test_filter(r)
    def roster(filters): return pd.read_parquet(canon,columns=skill.KEY+['team','player_key','start_ms','end_ms'],filters=filters,engine='pyarrow')
    def get(l,filters): return cal.frozen_predictions(l,roster(filters),pf,mf,art,models)
    print('Replaying selection and calibration before opening final test.',flush=True)
    sl=read_labels(f,sf,mr['selection_matches']); sp,_,_,_,sl=get(sl,sf); cal.replay(pd.read_parquet(artifact('selection_predictions_LOCAL_ONLY.parquet'),engine='pyarrow'),sl,sp)
    cl=read_labels(f,cf,mr['calibration_matches_reserved']); pp,_,_,_,cl=get(cl,cf); pp=augment(pp,r,len(cl),mr['train_blue_win_rate'])
    for k,v in pp.items():
        if not np.isclose(metrics(cl.blue_win,v)['log_loss'],r['calibration_fit_sample_metrics'][k]['log_loss'],rtol=0,atol=1e-10): raise ValueError('Calibration replay mismatch: '+k)
    tl=read_labels(f,tf,mr['train_matches']); print('Replay passed. Opening final test once under frozen protocol.',flush=True)
    hl=read_labels(f,hf,r['test_matches_reserved']); preds,raw,known,p,hl=get(hl,hf); del pf,mf
    preds=augment(preds,r,len(hl),mr['train_blue_win_rate']); y=hl.blue_win.to_numpy(int)
    # Elo uses eligible train, selection, calibration and prior completed test games only.
    all_l=pd.concat([tl,sl,cl,hl],ignore_index=True).sort_values('match_key').reset_index(drop=True)
    if all_l.match_key.duplicated().any(): raise ValueError('Cross-split duplicate')
    rr=pd.concat([roster(q) for q in (tf,sf,cf,hf)],ignore_index=True); rr=rr.merge(all_l[['match_key','start_ms','end_ms']],on=['match_key','start_ms','end_ms'],validate='many_to_one'); rr,all_l=skill.arrays(rr,all_l)
    e=skill.elo_features(rr,all_l); et=rr[skill.KEY].copy(); et['elo']=e
    e_sel=cal.align(pd.read_parquet(artifact('selection_player_ratings_LOCAL_ONLY.parquet'),columns=skill.KEY+['elo'],engine='pyarrow').rename(columns={'elo':'saved_elo'}),et,skill.KEY)
    if not np.allclose(e_sel.saved_elo,e_sel.elo,rtol=0,atol=1e-9): raise ValueError('Elo selection replay mismatch')
    elo=cal.align(p[skill.KEY],et,skill.KEY).elo.to_numpy(float); del rr,all_l,et,e,e_sel
    wins=p.w20_win_beta55.to_numpy(float); wins=np.where(np.isfinite(wins),wins,.5)
    print('Computing fixed held-out metrics and role-relative criteria.',flush=True)
    cols=skill.KEY+['role','duration_s']+list(skill.REALIZED.values())
    tr=pd.read_parquet(canon,columns=cols,filters=tf,engine='pyarrow')
    if len(tr)!=10*len(tl) or tr[skill.KEY].duplicated().any() or set(tr.match_key)!=set(tl.match_key) or not (tr.groupby('match_key').size()==10).all(): raise ValueError('Training criterion roster mismatch')
    he=pd.read_parquet(canon,columns=cols+['team','player_key','start_ms','end_ms'],filters=hf,engine='pyarrow'); he=he.merge(hl[['match_key','start_ms','end_ms']],on=['match_key','start_ms','end_ms'],validate='many_to_one')
    if len(he)!=len(p): raise ValueError('Test criterion roster mismatch')
    he=cal.align(p[skill.KEY+['team','player_key']],he,skill.KEY+['team','player_key']); actual=pd.concat([tr,he[cols]],ignore_index=True); z=skill.realized_proxy(actual,np.arange(len(actual))<len(tr))[len(tr):]; del actual,tr,he
    result={'experiment':'V2_2_FROZEN_HELD_OUT_EVALUATION_NOT_CAUSAL_FAIRNESS','source_calibration_report_sha256':sha256(cp),'source_hashes':HASHES,'final_test_protocol':cal.PROTOCOL,'test_matches':len(y),'selection_replay_verified':True,'calibration_replay_verified':True,'elo_selection_replay_verified':True,'models':{k:metrics(y,v) for k,v in preds.items()},'paired_comparisons':{x+'_vs_'+b:compare(y,preds[x],preds[b],hl.start_ms.to_numpy(),5000) for x,b in PAIRS},'reliability':{k:cal.reliability(y,v) for k,v in preds.items()},'cold_start_buckets':cold_table(y,preds,p.prior_observed_games.to_numpy()>0),'team_context':team_results(p,hl,raw,known,float(art['score_scale']),preds,z,elo,wins),'predictive_models_refitted':0,'calibrators_refitted':0,'descriptive_regressions_attempted':4,'api_calls':0,'postgres_writes':0,'test_metrics_computed':True,'validated_skill_scores':False,'causal_team_influence_established':False,'matchmaking_fairness_validated':False,'limitations':['Chronological held-out evaluation, not independent players or random sample. Rolling history includes earlier completed held-out matches.','Block bootstrap intervals are dependence sensitivity only; no multiplicity adjustment or equivalence test.','Elo advances through eligible calibration and earlier completed test games with fixed update rules, no fitted parameters. Purged matches excluded.','Role-relative realized criteria are not skill ground truth. Team context and within-player regressions are descriptive, not causal. Unknown player scores are neutral placeholders.','Net Impact is separate retrospective pilot; no joint evaluation. No further tuning using these test results.']}
    a.output_dir.mkdir(parents=True,exist_ok=True); tmp=dest.with_suffix('.tmp'); tmp.write_text(json.dumps(result,indent=2,allow_nan=False)+'\n'); tmp.replace(dest); print('Report: '+str(dest),flush=True); return result

def main():
    p=argparse.ArgumentParser(description=__doc__)
    for n,d in [('feature',skill.FEATURE_DIR),('model',skill.MODEL_DIR),('skill',skill.OUT_DIR),('canonical',skill.CANON_DIR),('team',cal.TEAM),('calibration',cal.OUT),('output',OUT)]: p.add_argument('--'+n+'-dir',type=Path,default=d)
    p.add_argument('--threads',type=int,default=4); a=p.parse_args()
    if a.threads<1:p.error('--threads must be positive')
    with threadpool_limits(limits=a.threads):run(a)
if __name__=='__main__':main()
