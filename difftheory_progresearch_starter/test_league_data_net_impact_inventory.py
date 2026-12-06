from datetime import datetime, timezone
import pytest
from league_data_net_impact_inventory import (local_config, resolve_url, roster_signature, overlap, db_summary, prepare_rows, positive_int)

def raw(mid='MATCH_1', **kwargs):
    r=dict(match_id=mid, raw_start_ms='1710000000000',raw_duration='1800',raw_version='14.6.1',queue_id=420,roster=[[i,100 if i<=5 else 200,i+10] for i in range(1,11)], start_at=datetime.fromtimestamp(1710000000,timezone.utc),embedded_frames=0)
    r.update(kwargs);return r

def test_local():
    assert local_config('postgresql+psycopg://u:p@localhost:5434/progression_research')['password']=='p'

@pytest.mark.parametrize('url',['postgresql://u:p@remote:5434/progression_research','postgresql://localhost:5432/progression_research','postgresql://localhost:5434/other','postgresql://localhost:5434/progression_research?host=remote'])
def test_refusal(url):
    with pytest.raises(ValueError): local_config(url)

def test_research_env(tmp_path,monkeypatch):
    monkeypatch.delenv('RESEARCH_DATABASE_URL',raising=False)
    monkeypatch.setenv('DATABASE_URL','old')
    (tmp_path/'.env').write_text('RESEARCH_DATABASE_URL=postgresql+psycopg://u:p@localhost:5434/progression_research\n')
    assert resolve_url(tmp_path,'.env').startswith('postgresql+psycopg://')

def test_cache_filenames_only(tmp_path):
    (tmp_path/'MATCH_1.json').write_text('not even JSON')
    (tmp_path/'OTHER.json').touch()
    rows,s=prepare_rows([raw()],tmp_path)
    assert s['json_files']==2 and s['files_matching_db_match_id']==1 and s['files_without_db_match_id']==1
    assert not s['cache_contents_validated'] and rows[0]['cache_present']
    assert db_summary(rows)['420']['with_cache_and_all_ten_roster']==1

def test_roster():
    r=raw();assert roster_signature(r['roster']);r['roster'][0][0]=2;assert roster_signature(r['roster']) is None

def test_linkage(tmp_path):
    (tmp_path/'MATCH_1.json').touch(); rows,_=prepare_rows([raw()],tmp_path)
    r=rows[0]; k=(r['start_ms'],r['game_duration'],r['game_version']); c=[(k,r['roster'])]
    assert overlap(c,rows)['linked_cache_candidates']==1
    assert overlap(c,rows+rows)['ambiguous_metadata_or_roster']==1
    assert overlap(c+c,rows)['unique_roster_matches']==0
    bad=[x[:] for x in r['roster']];bad[0][2]=99
    assert overlap([(k,bad)],rows)['roster_mismatch']==1

def test_missing(tmp_path):
    rows,s=prepare_rows([raw(raw_start_ms=None,raw_duration='1800.5',roster=None)],tmp_path/'absent')
    assert rows[0]['start_ms'] is None and rows[0]['game_duration'] is None
    assert not s['cache_directory_exists'];assert db_summary(rows)['all']['with_exact_linkage_metadata']==0
    assert db_summary([])['all']['matches']==0
    assert positive_int(True) is None
