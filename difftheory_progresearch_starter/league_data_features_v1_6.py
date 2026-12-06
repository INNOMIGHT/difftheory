#!/usr/bin/env python3
"""DiffTheory v1.6: local, chronological feature construction; no model fitting.
Run from research project root. Uses v1.5.1 canonical file and report only.
"""
import argparse
import hashlib
import json
from pathlib import Path
import numpy as np
import pandas as pd

DEFAULT_IN = Path('research/reports/league_data_coverage_v1_5_1')
DEFAULT_OUT = Path('research/reports/league_data_features_v1_6')
ROLES = ('TOP','JUNGLE','MIDDLE','BOTTOM','UTILITY')
WINDOWS = (20,50)
RATE_FIELDS = {
    'kills_pm':'kills','deaths_pm':'deaths','assists_pm':'assists',
    'gold_pm':'goldEarned','xp_pm':'champExperience',
    'damage_pm':'totalDamageDealtToChampions','vision_pm':'visionScore',
    'wards_placed_pm':'wardsPlaced','wards_killed_pm':'wardsKilled',
    'cc_pm':'timeCCingOthers','heal_pm':'totalHeal',
    'shield_pm':'totalDamageShieldedOnTeammates','turrets_pm':'turretTakedowns',
    'dragons_pm':'dragonTakedowns','barons_pm':'baronTakedowns',
}
KEYS = ['match_key','slot']
META = ['match_key','slot','player_key','team','start_ms','end_ms','period','ref','ever_flagged','role','championId']
REQUIRED = sorted(set(META+['won','duration_s','prior_games','prior_frozen','totalMinionsKilled','neutralMinionsKilled','killParticipation']+list(RATE_FIELDS.values())))


def sha256(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda:f.read(8*1024*1024),b''): h.update(chunk)
    return h.hexdigest()


def checked_counts(df, train, test):
    """Reject any chronology/roster problem rather than repairing it silently."""
    if df.empty or df[['match_key','slot','player_key','team','start_ms','end_ms','period','won','prior_games','prior_frozen']].isna().any().any():
        raise ValueError('Empty dataset or missing essential field')
    if (df.end_ms<=df.start_ms).any() or (df.duration_s<=0).any():
        raise ValueError('Invalid duration/end timestamp')
    expected=np.where(df.start_ms<train,'train',np.where(df.start_ms<test,'validation','test'))
    if not np.array_equal(expected,df.period.to_numpy()): raise ValueError('Period differs from fixed cutoffs')
    m=df.sort_values(['match_key','team','slot'],kind='stable',ignore_index=True)
    if len(m)%10: raise ValueError('Nonintegral number of rosters')
    def mat(c): return m[c].to_numpy().reshape(-1,10)
    k=mat('match_key'); s=mat('slot'); t=mat('team'); p=mat('player_key'); w=mat('won').astype(bool)
    if (k!=k[:,[0]]).any() or len(np.unique(k[:,0]))!=len(k): raise ValueError('Invalid match grouping')
    if (np.sort(s,axis=1)!=np.arange(1,11)).any() or (np.diff(np.sort(p,axis=1),axis=1)==0).any(): raise ValueError('Invalid slots/players')
    if (t[:,:5]!=100).any() or (t[:,5:]!=200).any(): raise ValueError('Invalid team sizes')
    if (w[:,:5]!=w[:,[0]]).any() or (w[:,5:]!=w[:,[5]]).any() or (w[:,0]==w[:,5]).any(): raise ValueError('Invalid team labels')
    for c in ('start_ms','end_ms','period','duration_s'):
        a=mat(c)
        if (a!=a[:,[0]]).any(): raise ValueError(f'Inconsistent match {c}')
    labels=pd.DataFrame({'match_key':k[:,0], 'start_ms':mat('start_ms')[:,0], 'end_ms':mat('end_ms')[:,0], 'period':mat('period')[:,0], 'blue_win':w[:,0]})
    labels['train_fit_eligible']=(labels.period=='train') & (labels.end_ms<train)
    labels['validation_fit_eligible']=(labels.period=='validation') & (labels.end_ms<test)
    return labels


def ordered_history(df, train):
    df=df.sort_values(['player_key','start_ms','match_key'],kind='stable',ignore_index=True)
    n=len(df); i=np.arange(n,dtype=np.int64)
    p=df.player_key.to_numpy(); start=df.start_ms.to_numpy(); end=df.end_ms.to_numpy()
    first=np.r_[True,p[1:]!=p[:-1]]
    if ((~first[1:]) & (end[:-1]>=start[1:])).any(): raise ValueError('Overlapping/same-time games in player history')
    group_start=np.maximum.accumulate(np.where(first,i,0)); prior=i-group_start
    if not np.array_equal(prior,df.prior_games.to_numpy()): raise ValueError('Recomputed earlier-game counts differ from audit')
    # Earlier games are sorted and nonoverlapping; completion before cutoff is strict.
    prefix=np.r_[0,np.cumsum(end<train,dtype=np.int64)]
    frozen=prefix[i]-prefix[group_start]
    if not np.array_equal(frozen,df.prior_frozen.to_numpy()): raise ValueError('Recomputed frozen counts differ from audit')
    return df,i,group_start,prior


def window_stats(values, i, lo):
    """All windows end at i-1. No contribution from row i or any later row."""
    x=np.asarray(values,dtype=np.float64); ok=np.isfinite(x)
    sums=np.r_[0.,np.cumsum(np.where(ok,x,0.),dtype=np.float64)]
    counts=np.r_[0,np.cumsum(ok,dtype=np.int64)]
    n=counts[i]-counts[lo]; total=sums[i]-sums[lo]
    mean=np.divide(total,n,out=np.full(len(i),np.nan),where=n>0)
    return mean.astype(np.float32),n.astype(np.uint8),total


def nonnegative(x):
    x=np.asarray(x,dtype=np.float64)
    return np.where(np.isfinite(x)&(x>=0),x,np.nan)


def build_features(df, train, windows=WINDOWS):
    df,i,group_start,prior=ordered_history(df,train)
    out={'match_key':df.match_key.to_numpy(), 'slot':df.slot.to_numpy(), 'prior_observed_games':prior.astype(np.int32)}
    mins=df.duration_s.to_numpy(dtype=np.float64)/60
    valid_duration=np.isfinite(mins)&(mins>0)
    def rate(c): return np.divide(nonnegative(df[c]),mins,out=np.full(len(df),np.nan),where=valid_duration)
    def source(name):
        if name=='win': return df.won.to_numpy(dtype=np.float64)
        if name=='cs_pm': return rate('totalMinionsKilled')+rate('neutralMinionsKilled')
        if name=='kill_participation':
            a=nonnegative(df.killParticipation); return np.where(a<=1,a,np.nan)
        if name.startswith('role_'):
            r=df.role.to_numpy(); return np.where(np.isin(r,ROLES),(r==name[5:]).astype(float),np.nan)
        return rate(RATE_FIELDS[name])
    names=['win','cs_pm','kill_participation']+list(RATE_FIELDS)+['role_'+r for r in ROLES]
    for w in windows:
        lo=np.maximum(group_start,i-w); used=i-lo
        out[f'w{w}_games']=used.astype(np.uint8)
        for name in names:
            mean,count,total=window_stats(source(name),i,lo)
            out[f'w{w}_{name}_mean']=mean
            out[f'w{w}_{name}_n']=count
            if name=='win': out[f'w{w}_win_beta55']=((total+5)/(count.astype(np.float64)+10)).astype(np.float32)
        print(f'  Built previous-{w}-game features',flush=True)
    return pd.DataFrame(out,copy=False),df[META].copy()


def make_match_features(features,meta):
    # Both frames have the same row order; never aggregate using current outcomes,
    # role, champion, cohort flags or identifiers. Only the historical allowlist.
    if not features[KEYS].equals(meta[KEYS]): raise ValueError('Player feature and metadata alignment failed')
    order=np.lexsort((meta.slot.to_numpy(),meta.team.to_numpy(),meta.match_key.to_numpy()))
    m=meta.match_key.to_numpy()[order].reshape(-1,10)
    if (m!=m[:,[0]]).any(): raise ValueError('Roster alignment failed')
    out={'match_key':m[:,0]}
    for name in features.columns:
        if name in KEYS: continue
        a=features[name].to_numpy(dtype=np.float64)[order].reshape(-1,2,5)
        ok=np.isfinite(a); n=ok.sum(axis=2)
        means=np.divide(np.where(ok,a,0.).sum(axis=2),n,out=np.full(n.shape,np.nan),where=n>0)
        out['diff_'+name]=(means[:,0]-means[:,1]).astype(np.float32)
        # Explicitly expose asymmetry in information availability, not current performance.
        if name.endswith('_mean'):
            out['diff_known_'+name]=(n[:,0]-n[:,1]).astype(np.int8)
    return pd.DataFrame(out,copy=False)


def write_parquet(df,path):
    tmp=path.with_suffix('.tmp.parquet')
    df.to_parquet(tmp,index=False,engine='pyarrow',compression='zstd')
    tmp.replace(path)
    return {'name':path.name,'rows':len(df),'columns':len(df.columns),'size_bytes':path.stat().st_size,'sha256':sha256(path)}


def run(args):
    audit=json.loads((args.input_dir/'coverage_v1_5_1.json').read_text())
    source=args.input_dir/audit['local_parquet']['name']
    print('1/5 Verifying canonical file',flush=True)
    if source.stat().st_size!=audit['local_parquet']['size_bytes'] or sha256(source)!=audit['local_parquet']['sha256']: raise ValueError('Canonical fingerprint differs from v1.5.1')
    cut=audit['fixed_split_cutoffs']; train=int(cut['train_cutoff_ms']); test=int(cut['test_cutoff_ms'])
    if train>=test: raise ValueError('Invalid cutoffs')
    args.output_dir.mkdir(parents=True,exist_ok=True)
    # Do not leave a stale successful manifest if a rerun fails.
    report_path=args.output_dir/'feature_report.json'
    if report_path.exists(): report_path.unlink()
    df=pd.read_parquet(source,columns=REQUIRED,engine='pyarrow')
    if len(df)!=audit['retained']['rows']: raise ValueError('Row count differs from audit')
    print('2/5 Validating rosters, labels and fixed splits',flush=True)
    labels=checked_counts(df,train,test)
    expected={x['period']:x['matches'] for x in audit['coverage_by_period']}
    if labels.groupby('period').size().to_dict()!=expected: raise ValueError('Match period totals differ from audit')
    print('3/5 Constructing strictly earlier observed histories',flush=True)
    features,meta=build_features(df,train); del df
    print('4/5 Aggregating one blue-minus-red feature row per match',flush=True)
    match_features=make_match_features(features,meta)
    if not np.array_equal(match_features.match_key.to_numpy(),labels.match_key.to_numpy()): raise ValueError('Match features/labels mismatch')
    print('5/5 Writing local-only features and separate metadata/labels',flush=True)
    files=[]
    for frame,name in [(features,'player_features_LOCAL_ONLY.parquet'),(meta,'player_metadata_LOCAL_ONLY.parquet'),(match_features,'match_features_LOCAL_ONLY.parquet'),(labels,'match_labels_SEPARATE_LOCAL_ONLY.parquet')]:
        files.append(write_parquet(frame,args.output_dir/name))
    split=[]
    for period,group in labels.groupby('period',sort=False):
        split.append({'period':period,'matches':len(group),'blue_win_rate':float(group.blue_win.mean()) if period=='train' else None,
                      'train_fit_eligible':int(group.train_fit_eligible.sum()),'validation_fit_eligible':int(group.validation_fit_eligible.sum())})
    report={'experiment':'V1_6_ROLLING_HISTORY_FEATURES_NO_MODEL_FIT','input_sha256':audit['local_parquet']['sha256'],
        'fixed_split_cutoffs':cut,'rows':len(features),'matches':len(labels),'windows':list(WINDOWS),'split_counts':split,
        'cold_start_player_rows':int((features.prior_observed_games==0).sum()),
        'player_feature_columns':[x for x in features if x not in KEYS], 'match_feature_columns':[x for x in match_features if x!='match_key'],
        'files':files,'api_calls':0,'postgres_writes':0,'model_fitted':False,
        'limitations':['Rolling histories use observed earlier completed games, not necessarily consecutive actual games.',
        'Completion is estimated by v1.5.1; strict nonoverlap and audited counts rechecked.',
        'Current role and champion and retrospective cohort flags are metadata only, excluded from model features.',
        'Historical roles are observed in earlier games; raw rates are not yet role-normalized.',
        'Missing statistics are NaN with valid-history counts; no learned preprocessing yet.',
        'Beta(5,5) win-rate prior is a fixed exploratory baseline, not a validated skill estimate.',
        'Frozen counts checked but frozen features, model calibration and test evaluation not yet implemented.',
        'Validation/test labels stored separately for later evaluation; no metrics calculated here.',
        'Candidate match identities are reconstructed; selection bias and correlated observations remain.']}
    tmp=report_path.with_suffix('.tmp.json'); tmp.write_text(json.dumps(report,indent=2)+'\n'); tmp.replace(report_path)
    print(json.dumps({k:v for k,v in report.items() if k not in ('player_feature_columns','match_feature_columns')},indent=2))
    print('Report:',report_path.resolve()); return report


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--input-dir',type=Path,default=DEFAULT_IN);p.add_argument('--output-dir',type=Path,default=DEFAULT_OUT)
    run(p.parse_args())

if __name__=='__main__': main()
