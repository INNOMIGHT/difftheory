from league_data_net_impact_preflight import csv_summary, inventory, run

def test_csv_no_values(tmp_path):
    p=tmp_path/'x.csv'; p.write_text('match_id,score\nPRIVATE,3\nOTHER,4\n'); s=csv_summary(p); assert s['rows']==2 and s['columns']==['match_id','score']; assert 'PRIVATE' not in str(s)

def test_inventory(tmp_path):
    (tmp_path/'impact_summary.py').write_text('pass'); (tmp_path/'.venv').mkdir(); (tmp_path/'.venv'/'impact_summary.py').write_text('ignored'); (tmp_path/'timeline_cache').mkdir(); (tmp_path/'timeline_cache'/'private.json').write_text('{}'); s=inventory(tmp_path); assert len(s['sources'])==1; assert s['possible_cache_directories'][0]['immediate_files']==1; assert 'private.json' not in str(s)

def test_missing_inputs(tmp_path):
    r=run(tmp_path); assert all(x['missing'] for x in r['parquet_metadata']); assert r['models_fitted']==0 and r['pilot_csv'] is None
