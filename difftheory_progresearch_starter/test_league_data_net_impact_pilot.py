from datetime import datetime, timedelta, timezone
import pytest
from league_data_net_impact_pilot import extract_scores, prepare_match, histories, profile, prediction_row, summarize, analyze, direction

BASE=datetime(2026,1,1,tzinfo=timezone.utc)
def fixture(mid, hour, duration=1800, platform='EUW1', blue=True):
    start=BASE+timedelta(hours=hour)
    return dict(match_id=mid,start_at=start,end_at=start+timedelta(seconds=duration),info={'platformId':platform,'gameDuration':duration,'participants':[{'participantId':i,'teamId':100 if i<=5 else 200,'puuid':f'p{i}','win':blue if i<=5 else not blue,'kills':i,'deaths':1,'assists':2} for i in range(1,11)]})
def match(mid,hour,**kwargs): return prepare_match(fixture(mid,hour,**kwargs))
def scores(): return {i:float(i) for i in range(1,11)}

def test_explicit_slot_list_and_nested_summary():
    m=match('a',0)
    blob={'participants':[{'participant_id':i,'impact_summary':{'net_impact':i,'positive_impact_total':i+1,'negative_impact_total':1}} for i in range(1,11)]}
    assert extract_scores(blob,m['roster'])==scores()
def test_explicit_numeric_map():
    assert extract_scores({'players':{str(i):{'net_impact':i} for i in range(1,11)}},match('a',0)['roster'])==scores()
def test_explicit_identity_map():
    assert extract_scores({'players':{f'p{i}':{'net_impact':i} for i in range(1,11)}},match('a',0)['roster'])==scores()
def test_reject_unlabelled_rows():
    with pytest.raises(ValueError): extract_scores({'players':[{'net_impact':i} for i in range(1,11)]},match('a',0)['roster'])
def test_reject_conflict_or_bad_arithmetic():
    m=match('a',0); b={'players':[{'participant_id':i,'net_impact':i} for i in range(1,11)]}
    b['players'].append({'participant_id':1,'net_impact':99})
    with pytest.raises(ValueError): extract_scores(b,m['roster'])
    b['players'].pop(); b['players'][0].update(positive_impact_total=1,negative_impact_total=2)
    with pytest.raises(ValueError): extract_scores(b,m['roster'])
def test_reject_wrong_identity_and_incomplete_cache():
    m=match('a',0); b={'players':[{'participant_id':i,'puuid':f'p{i}','net_impact':i} for i in range(1,11)]}
    b['players'][0]['puuid']='p2'
    with pytest.raises(ValueError): extract_scores(b,m['roster'])
    b['players'].pop(0)
    with pytest.raises(ValueError): extract_scores(b,m['roster'])
def test_invalid_roster():
    r=fixture('a',0); r['info']['participants'][1]['puuid']='p1'
    assert prepare_match(r) is None
    r=fixture('a',0); r['info']['participants'][0]['win']=False
    assert prepare_match(r) is None
def test_strict_end_and_same_platform():
    old=match('old',0); boundary=match('boundary',.5); target=match('target',1); future=match('future',2); other=match('other',0,platform='NA1')
    ms={m['mid']:m for m in (old,boundary,target,future,other)}; sc={k:scores() for k in ms}
    p=profile(target,target['roster'][1],histories(ms),ms,sc)
    assert p['n']==1 and p['impact']==1 and p['combat']==3 and p['win']==6/11
    # Changing current or future score cannot alter historical input.
    sc['target'][1]=999; sc['future'][1]=-999
    assert profile(target,target['roster'][1],histories(ms),ms,sc)==p
def test_no_cherry_pick_older_scored_game():
    ms={str(i):match(str(i),i) for i in range(22)}
    target=ms['21']; sc={'0':scores(),'1':scores()}
    p=profile(target,target['roster'][1],histories(ms),ms,sc)
    assert p['selected']==20 and p['n']==1

def test_same_games_and_ties():
    old=match('a',0); missing=match('b',1,blue=False); target=match('c',2)
    ms={m['mid']:m for m in (old,missing,target)}; idx=histories(ms); sc={'a':scores()}
    ps={i:profile(target,p,idx,ms,sc) for i,p in target['roster'].items()}
    assert all(p['selected']==2 and p['n']==1 for p in ps.values())
    r=prediction_row(target,ps); assert r['pred']['net_impact']==0 and r['pred']['historical_win']==1 and r['pred']['unweighted_combat']==0
    summary=summarize([r]); assert summary['metrics']['neutral']['accuracy_ties_half']==.5
    assert summary['metrics']['net_impact']['wrong']==1

def test_analysis_subsets():
    ms={'a':match('a',0),'b':match('b',1),'c':match('c',2)}
    a=analyze(ms,{'a':scores(),'b':scores()},{'b','c'})
    assert a['valid_ranked_targets']==3 and a['primary_all_ten_at_least_one']['matches']==2
    assert a['sensitivity_all_ten']['3']['matches']==0
    assert a['pilot_targets_found']==2 and a['original_pilot_complete_twenty']['matches']==0
