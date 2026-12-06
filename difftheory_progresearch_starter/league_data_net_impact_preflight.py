#!/usr/bin/env python3
"""Read-only local inventory for original Net Impact ablation. No labels or IDs exported."""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path

FEATURE_DIR=Path('research/reports/league_data_features_v1_6')
CANONICAL=Path('research/reports/league_data_coverage_v1_5_1/canonical_history_LOCAL_ONLY.parquet')
PILOT=Path('research/reports/historical_impact_pilot/historical_player_impact.csv')
SOURCE_NAMES={'impact_summary.py','positive_moment_analyzer.py','critical_moment_analyzer.py','league_data_features_v1_6.py'}
SKIP={'.git','.venv','venv','node_modules','__pycache__','.pytest_cache','.mypy_cache','dist','build'}

def digest(p):
    h=hashlib.sha256()
    with p.open('rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''): h.update(b)
    return h.hexdigest()

def csv_summary(path):
    with path.open('r',encoding='utf-8-sig',newline='') as f:
        r=csv.reader(f); columns=next(r,[]); count=sum(1 for row in r if row)
    return {'columns':columns,'rows':count,'sha256':digest(path)}

def inventory(root):
    sources=[]; candidates=[]; cache_dirs=[]
    for base,dirs,files in os.walk(root,followlinks=False):
        dirs[:]=sorted(d for d in dirs if d not in SKIP and not d.startswith('.') and not (Path(base)/d).is_symlink())
        b=Path(base)
        for d in dirs:
            if 'timeline' in d.lower() or 'impact_cache' in d.lower():
                # Count immediate files only; never report names that might contain player IDs.
                p=b/d
                cache_dirs.append({'directory_kind':'timeline' if 'timeline' in d.lower() else 'impact_cache','immediate_files':sum(x.is_file() for x in p.iterdir())})
        for name in sorted(files):
            p=b/name
            if p.is_symlink(): continue
            if name in SOURCE_NAMES:
                sources.append({'name':name,'path':str(p.relative_to(root)),'sha256':digest(p)})
            if name=='historical_player_impact.csv' or (name.endswith('.parquet') and ('impact' in name.lower() or 'timeline' in name.lower())):
                candidates.append({'name':name,'size_bytes':p.stat().st_size})
    return {'sources':sources,'candidate_data_files':candidates,'possible_cache_directories':cache_dirs}

def parquet_metadata(path):
    import pyarrow.parquet as pq
    p=pq.ParquetFile(path)
    return {'name':path.name,'rows':p.metadata.num_rows,'columns':p.schema_arrow.names,'size_bytes':path.stat().st_size}

def run(root):
    result={'experiment':'NET_IMPACT_PREFLIGHT_NOT_ABLATION','inventory':inventory(root),'parquet_metadata':[], 'pilot_csv':None,'api_calls':0,'database_connections':0,'models_fitted':0,'calibration_or_test_outcomes_read':False,'limitations':['Schema and file inventory only; no evidence of timeline completeness or cohort overlap yet.','Database timeline inventory not inspected.','No Net Impact scores calculated.']}
    for rel in (CANONICAL,FEATURE_DIR/'player_features_LOCAL_ONLY.parquet',FEATURE_DIR/'match_features_LOCAL_ONLY.parquet'):
        path=root/rel
        if path.is_file():
            result['parquet_metadata'].append(parquet_metadata(path))
        else: result['parquet_metadata'].append({'name':path.name,'missing':True})
    if (root/PILOT).is_file(): result['pilot_csv']=csv_summary(root/PILOT)
    return result

def main():
    parser=argparse.ArgumentParser(description=__doc__); parser.add_argument('--root',type=Path,default=Path('.')); args=parser.parse_args()
    root=args.root.resolve(); result=run(root)
    out=root/'research/reports/league_data_net_impact_preflight/net_impact_preflight.json';out.parent.mkdir(parents=True,exist_ok=True);out.write_text(json.dumps(result,indent=2)+'\n');print(out.relative_to(root))
if __name__=='__main__':main()
