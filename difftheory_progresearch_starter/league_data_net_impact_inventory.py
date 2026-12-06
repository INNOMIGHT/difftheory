#!/usr/bin/env python3
"""Read-only research database and Net Impact cache linkage inventory. No outcomes or IDs exported."""
import argparse
import json
import hashlib
import os
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit, unquote

CANONICAL = Path('research/reports/league_data_coverage_v1_5_1/canonical_history_LOCAL_ONLY.parquet')
MODEL_REPORT = Path('research/reports/league_data_models_v1_7/model_report.json')
OUT = Path('research/reports/league_data_net_impact_inventory/inventory_report.json')

VERSION = '1.1'
CACHE = Path('research/reports/historical_impact_pilot/match_cache/difftheory-1.3.1-impact-exact')
# Read only the metadata needed for linkage. Do not select payload, outcomes,
# PUUIDs, or raw timelines. Support direct Riot Match-V5 payloads only.
SQL = """SELECT m.match_id, m.queue_id, m.game_version AS stored_version,
 m.payload->'info'->>'gameStartTimestamp' AS raw_start_ms,
 m.payload->'info'->>'gameDuration' AS raw_duration,
 m.payload->'info'->>'gameVersion' AS raw_version,
 m.start_at,
 (SELECT jsonb_agg(jsonb_build_array(p->'participantId',p->'teamId',p->'championId'))
  FROM jsonb_array_elements(CASE WHEN jsonb_typeof(m.payload->'info'->'participants')='array'
       THEN m.payload->'info'->'participants' ELSE '[]'::jsonb END) p) AS roster,
 CASE WHEN jsonb_typeof(m.payload->'timeline'->'info'->'frames')='array'
      THEN jsonb_array_length(m.payload->'timeline'->'info'->'frames') ELSE 0 END AS embedded_frames
 FROM public.matches m"""

def resolve_url(root, env_file):
    # Prefer the research application's existing configuration.
    from dotenv import dotenv_values
    vals = dotenv_values(root/env_file) if (root/env_file).is_file() else {}
    url = (os.getenv('RESEARCH_DATABASE_URL') or vals.get('RESEARCH_DATABASE_URL')
           or os.getenv('DATABASE_URL') or vals.get('DATABASE_URL'))
    if not url:
        raise ValueError('Set RESEARCH_DATABASE_URL in the local .env or environment.')
    return url

def positive_int(value):
    if isinstance(value,bool): return None
    try:
        v=int(value)
        if v <= 0 or str(v)!=str(value): return None
        return v
    except (ValueError, TypeError, OverflowError): return None

def prepare_rows(raw, cache_dir):
    # File names only; do not read scores, raw timelines, or target labels.
    cache_ids={p.stem for p in cache_dir.glob('*.json') if p.is_file()} if cache_dir.is_dir() else set()
    rows=[]
    for r in raw:
        rows.append(dict(start_ms=positive_int(r['raw_start_ms']),
                         game_duration=positive_int(r['raw_duration']),
                         game_version=r['raw_version'] or None,
                         queue_id=r['queue_id'], roster=r['roster'],
                         stored_start_ms=int(r['start_at'].timestamp()*1000) if r['start_at'] is not None else None,
                         embedded_frames=r['embedded_frames'],
                         cache_present=r['match_id'] in cache_ids))
    summary={'cache_directory_exists':cache_dir.is_dir(),'json_files':len(cache_ids),
             'files_matching_db_match_id':sum(r['cache_present'] for r in rows),
             'files_without_db_match_id':len(cache_ids-{r['match_id'] for r in raw}),
             'cache_contents_validated':False}
    return rows,summary

def local_config(url):
    if not url: raise ValueError('Missing local research database URL')
    u=urlsplit(url)
    if u.scheme not in ('postgres','postgresql','postgresql+psycopg','postgresql+psycopg2') or u.hostname not in ('localhost','127.0.0.1','::1') or u.port != 5434 or u.path != '/progression_research' or u.query or u.fragment:
        raise ValueError('Refusing nonlocal or unexpected database URL. Use localhost:5434/progression_research with no URL options.')
    config=dict(host='127.0.0.1',hostaddr='127.0.0.1',port=5434,dbname='progression_research')
    if u.username: config['user']=unquote(u.username)
    if u.password: config['password']=unquote(u.password)
    return config

def roster_signature(roster):
    if roster is None or len(roster)!=10: return None
    try:
        rows=tuple(sorted(tuple(int(x) for x in row) for row in roster))
    except (TypeError, ValueError): return None
    if any(len(r)!=3 for r in rows) or {r[0] for r in rows}!=set(range(1,11)) or Counter(r[1] for r in rows)!={100:5,200:5} or any(r[2]<=0 for r in rows): return None
    return rows

def key(row):
    if any(row.get(c) is None for c in ('start_ms','game_duration','game_version')): return None
    return (int(row['start_ms']),int(row['game_duration']),str(row['game_version']))

def date(ms):
    return datetime.fromtimestamp(ms/1000,timezone.utc).isoformat() if ms is not None else None

def db_summary(rows):
    out={}
    groups=defaultdict(list)
    for r in rows: groups[str(r['queue_id'])].append(r)
    for name,group in [('all',rows),*sorted(groups.items())]:
        times=[r['stored_start_ms'] for r in group if r['stored_start_ms'] is not None]
        cached=[r for r in group if r['cache_present']]
        ct=[r['stored_start_ms'] for r in cached if r['stored_start_ms'] is not None]
        out[name]={'matches':len(group),'earliest_utc':date(min(times)) if times else None,
                   'latest_utc':date(max(times)) if times else None,
                   'with_all_ten_roster':sum(roster_signature(r['roster']) is not None for r in group),
                   'with_exact_linkage_metadata':sum(key(r) is not None for r in group),
                   'with_embedded_timeline_frames':sum(r['embedded_frames']>0 for r in group),
                   'with_cache_filename':len(cached),
                   'with_cache_and_all_ten_roster':sum(roster_signature(r['roster']) is not None for r in cached),
                   'cache_earliest_utc':date(min(ct)) if ct else None,'cache_latest_utc':date(max(ct)) if ct else None,
                   'raw_start_differs_from_stored':sum(r['start_ms'] is not None and r['stored_start_ms'] is not None and r['start_ms']!=r['stored_start_ms'] for r in group)}
    return out

def overlap(canonical, db):
    # Exact full version/start/duration plus slot-team-champion roster; ambiguous keys rejected.
    # This is conservative candidate linkage, never official identity verification.
    local=defaultdict(list)
    for r in db:
        k=key(r)
        if k is not None: local[k].append(r)
    counts=Counter(canonical_matches=len(canonical),exact_metadata_matches=0,unique_roster_matches=0,ambiguous_metadata_or_roster=0,roster_mismatch=0,linked_cache_candidates=0,linked_embedded_frame_candidates=0,non_ranked_queue_candidates=0)
    seen=Counter(k for k, _ in canonical)
    for k, roster in canonical:
        candidates=local.get(k,[])
        if not candidates: continue
        counts['exact_metadata_matches']+=1
        if seen[k]!=1 or len(candidates)!=1:
            counts['ambiguous_metadata_or_roster']+=1;continue
        r=candidates[0]
        if r['queue_id']!=420:
            counts['non_ranked_queue_candidates']+=1;continue
        s=roster_signature(roster)
        if s is None or s!=roster_signature(r['roster']):
            counts['roster_mismatch']+=1;continue
        counts['unique_roster_matches']+=1
        counts['linked_cache_candidates']+=int(r['cache_present'])
        counts['linked_embedded_frame_candidates']+=int(r['embedded_frames']>0)
    return dict(counts)

def load_canonical(path, cut, train):
    import pandas as pd
    df=pd.read_parquet(path,columns=['match_key','start_ms','end_ms','duration_s','version','slot','team','championId'],filters=[('start_ms','<',cut),('end_ms','<',cut)],engine='pyarrow')
    # Keep only original eligible train and selection periods; purge train boundary crossers.
    df=df.loc[~((df.start_ms<train)&(df.end_ms>=train))].sort_values(['match_key','slot'])
    if df.empty or not (df.groupby('match_key').size()==10).all() or df.duplicated(['match_key','slot']).any(): raise ValueError('Canonical development roster invariant failed')
    return df

def run(root, rows, cache):
    report=json.loads((root/MODEL_REPORT).read_text()); cut=int(report['calibration_cutoff_ms']); train=int(report['fixed_split_cutoffs']['train_cutoff_ms'])
    df=load_canonical(root/CANONICAL,cut,train)
    head=df.iloc[::10]
    if int((head.start_ms<train).sum())!=report['train_matches'] or int((head.start_ms>=train).sum())!=report['selection_matches']: raise ValueError('Canonical development counts differ from model report')
    # Only group candidate timestamps that occur in DB; no outcomes are loaded.
    db_times={r['start_ms'] for r in rows if r['start_ms'] is not None}
    candidate=df.loc[df.start_ms.isin(db_times)]
    by_period={'train':[],'selection':[]}
    for _, g in candidate.groupby('match_key',sort=False):
        a=g.iloc[0]; k=(int(a.start_ms),int(a.duration_s),str(a.version))
        by_period['train' if a.start_ms<train else 'selection'].append((k,g[['slot','team','championId']].to_numpy().tolist()))
    counts={}
    for p, items in by_period.items():
        counts[p]=overlap(items,rows);counts[p]['canonical_matches']=int((head.start_ms<train).sum() if p=='train' else (head.start_ms>=train).sum())
    return {'experiment':'NET_IMPACT_DB_INVENTORY_NOT_ABLATION','implementation_version':VERSION,'source_model_report_sha256':hashlib.sha256((root/MODEL_REPORT).read_bytes()).hexdigest(),'cache_inventory':cache,'database':db_summary(rows),'canonical_development':{'earliest_utc':date(int(head.start_ms.min())),'latest_utc':date(int(head.start_ms.max())),'linkage':counts},'api_calls':0,'postgres_writes':0,'models_fitted':0,'outcomes_loaded':False,'limitations':['Exact raw metadata and slot/team/champion agreement in queue 420 is candidate linkage, not official match identity. No fuzzy matches accepted; timestamp/version convention differences may hide overlap.','Cache presence is filename-only, not validation of algorithm version, scores or content. Embedded timeline frames are counted only at payload.timeline.info.frames; absence there does not prove absence elsewhere.','Only training and model-selection canonical rows are queried, with no outcome columns. DB inventory reads match metadata across all local dates, not outcome values. No cache contents read.','No Net Impact scores or model metrics calculated.']}

def main():
    import psycopg
    from psycopg.rows import dict_row
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--root',type=Path,default=Path('.'));p.add_argument('--env-file',type=Path,default=Path('.env'));args=p.parse_args()
    root=args.root.resolve(); url=resolve_url(root,args.env_file)
    config=local_config(url)
    # Explicit local endpoint and read-only connection. Never print credentials or row identifiers.
    with psycopg.connect(**config,connect_timeout=8,options='-c default_transaction_read_only=on -c statement_timeout=180000',row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute('SHOW transaction_read_only')
            if cur.fetchone()['transaction_read_only']!='on': raise RuntimeError('Read-only guard failed')
            cur.execute('SELECT current_database() AS db')
            if cur.fetchone()['db']!='progression_research': raise RuntimeError('Database guard failed')
            print('Reading local research match metadata...',flush=True);cur.execute(SQL);raw=cur.fetchall()
        conn.rollback()
    print('Inventorying existing Net Impact cache filenames...',flush=True)
    rows,cache=prepare_rows(raw,root/CACHE)
    print('Checking canonical development cohort overlap...',flush=True)
    result=run(root,rows,cache);out=root/OUT;out.parent.mkdir(parents=True,exist_ok=True);out.write_text(json.dumps(result,indent=2)+'\n');print(out.relative_to(root))

if __name__=='__main__': main()
