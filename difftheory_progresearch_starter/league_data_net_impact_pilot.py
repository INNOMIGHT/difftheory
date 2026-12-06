#!/usr/bin/env python3
"""Separate retrospective DiffTheory Net Impact pilot. No Riot requests or DB writes."""
import argparse, csv, hashlib, json, math, statistics, sys
from collections import Counter, defaultdict
from pathlib import Path
from league_data_net_impact_inventory import resolve_url, local_config

CACHE=Path('research/reports/historical_impact_pilot/match_cache/difftheory-1.3.1-impact-exact')
OUT=Path('research/reports/league_data_net_impact_pilot/pilot_report.json')
PILOT=Path('research/reports/historical_impact_pilot/historical_player_impact.csv')
PILOT_SHA='8dad0e47bee4f41d7aae8cf6579c3522d427bab226e8d95aec224c0b7d1a4105'
SOURCE_HASHES={'critical_moment_analyzer.py':'31717783beeafc27ea158902e9a20aa41927eb9dca93cf6f298d10096c46ca99','impact_summary.py':'1f2587b0f971c6b7fa3ce6353a610c7fd92dce06313bb5d0a79d1865bc98d930','positive_moment_analyzer.py':'6ecb15fdd7a3e842f6f67037e6ef0d962974d8a031ae85ef1f1f95681aa8291c'}
SQL="""SELECT match_id,start_at,end_at,payload->'info' AS info FROM public.matches WHERE queue_id=420 ORDER BY start_at,match_id"""

def sha(p): return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def number(x): return isinstance(x,(int,float)) and not isinstance(x,bool) and math.isfinite(x)
def slot(x):
    if isinstance(x,bool): return None
    if isinstance(x,int) or (isinstance(x,str) and x.isascii() and x.isdigit()):
        v=int(x); return v if 1<=v<=10 else None
    return None

def extract_scores(blob, roster):
    """Recognize explicit slot-keyed/slot-labelled rows, never list position.
    Reject conflicting candidates and require all ten finite original scores.
    The caller must first run the project's original cache validator.
    """
    found=defaultdict(set); bad=False
    puuid_slots={p['puuid']:k for k,p in roster.items()}
    def walk(obj, inherited=None):
        nonlocal bad
        if isinstance(obj,list):
            for v in obj: walk(v,inherited)
        elif isinstance(obj,dict):
            ids=[slot(obj[k]) for k in ('participant_id','participantId','slot') if k in obj]
            pid=inherited
            if 'puuid' in obj:
                player_slot=puuid_slots.get(obj['puuid']) if isinstance(obj['puuid'],str) else None
                if player_slot is None or (pid is not None and pid!=player_slot): bad=True; return
                ids.append(player_slot)
            if ids:
                if None in ids or len(set(ids))!=1 or (pid is not None and pid!=ids[0]):
                    bad=True; return
                pid=ids[0]
            if pid is not None and 'net_impact' in obj:
                ni=obj['net_impact']; p=roster[pid]
                if not number(ni): bad=True; return
                for key in ('puuid',):
                    if key in obj and obj[key]!=p['puuid']: bad=True; return
                for key in ('team_id','teamId'):
                    if key in obj and obj[key]!=p['teamId']: bad=True; return
                for a,b in (('positive_impact_total','negative_impact_total'),('positive_impact','negative_impact')):
                    if a in obj and b in obj:
                        if not number(obj[a]) or not number(obj[b]) or not math.isclose(ni,obj[a]-obj[b],abs_tol=1e-8): bad=True; return
                found[pid].add(float(ni))
            # Only infer a slot from a map whose keys are exactly 1..10.
            # Nested event objects may also have participant IDs; don't walk
            # arbitrary events once a participant score has been identified.
            if pid is not None and 'net_impact' in obj: return
            is_roster=len(obj)==10 and {slot(k) for k in obj}==set(range(1,11))
            is_puuid_roster=len(obj)==10 and set(obj)==set(puuid_slots)
            for k,v in obj.items():
                if k in ('events','frames','positive_moments','negative_moments','critical_moments','raw_data'): continue
                if isinstance(v,(dict,list)):
                    walk(v,slot(k) if is_roster else puuid_slots[k] if is_puuid_roster else pid)
    walk(blob)
    if bad or set(found)!=set(range(1,11)) or any(len(v)!=1 for v in found.values()):
        raise ValueError('Unsupported, incomplete or conflicting cache score schema')
    return {k:next(iter(v)) for k,v in found.items()}

def prepare_match(row):
    info=row['info']; start=row['start_at']; end=row['end_at']
    if not isinstance(info,dict) or start is None or end is None or end<=start: return None
    platform=info.get('platformId'); duration=info.get('gameDuration')
    if not isinstance(platform,str) or not platform or not number(duration) or not 300<=duration<=7200: return None
    participants=info.get('participants')
    if not isinstance(participants,list) or len(participants)!=10: return None
    roster={}
    for p in participants:
        if not isinstance(p,dict): return None
        pid=slot(p.get('participantId'))
        if pid is None or pid in roster or p.get('teamId') not in (100,200) or not isinstance(p.get('puuid'),str) or not p['puuid']: return None
        if not isinstance(p.get('win'),bool): return None
        if any(not number(p.get(k)) or p[k]<0 for k in ('kills','deaths','assists')): return None
        roster[pid]=p
    if Counter(p['teamId'] for p in roster.values())!={100:5,200:5} or len({p['puuid'] for p in roster.values()})!=10: return None
    blue={p['win'] for p in roster.values() if p['teamId']==100}; red={p['win'] for p in roster.values() if p['teamId']==200}
    if len(blue)!=1 or len(red)!=1 or blue==red: return None
    return dict(mid=row['match_id'],start=start,end=end,platform=platform.upper(),duration=duration,roster=roster,y=int(next(iter(blue))))

def histories(matches):
    index=defaultdict(list)
    for m in matches.values():
        for pid,p in m['roster'].items(): index[(m['platform'],p['puuid'])].append((m['end'],m['start'],m['mid'],pid))
    return {k:sorted(v) for k,v in index.items()}

def profile(target,p,index,matches,scores):
    # Match selection by most recent start, strictly completed before target.
    eligible=[x for x in index[(target['platform'],p['puuid'])] if x[0]<target['start']]
    recent=sorted(eligible,key=lambda x:(x[1],x[2]),reverse=True)[:20]
    observed=[]
    for _,_,mid,pid in recent:
        if mid not in scores: continue
        m=matches[mid]; q=m['roster'][pid]; scale=1800/m['duration']
        observed.append((float(q['win']),scale*(2*q['kills']+q['assists']-q['deaths']),scale*scores[mid][pid]))
    n=len(observed)
    if not n: return {'n':0,'selected':len(recent),'win':None,'combat':None,'impact':None}
    return {'n':n,'selected':len(recent),'win':(5+sum(x[0] for x in observed))/(10+n),'combat':statistics.mean(x[1] for x in observed),'impact':statistics.mean(x[2] for x in observed)}

def direction(x): return 0.5 if abs(x)<1e-12 else float(x>0)
def prediction_row(target,profiles):
    blue=[profiles[k] for k,p in target['roster'].items() if p['teamId']==100]; red=[profiles[k] for k,p in target['roster'].items() if p['teamId']==200]
    known_b=[p for p in blue if p['n']]; known_r=[p for p in red if p['n']]
    out={'y':target['y'],'min_n':min(p['n'] for p in profiles.values()),'known_blue':len(known_b),'known_red':len(known_r),'n_scores':sum(p['n'] for p in profiles.values()),'all_twenty':all(p['n']==20 for p in profiles.values())}
    if not known_b or not known_r: return out
    diffs={k:statistics.mean(p[k] for p in known_b)-statistics.mean(p[k] for p in known_r) for k in ('win','combat','impact')}
    # Equal vote: conventional win and combat votes averaged; combined adds
    # the Net Impact vote with equal weight to the conventional vote.
    w,c,i=map(direction,(diffs['win'],diffs['combat'],diffs['impact']))
    conv=direction((w+c)/2-.5); combined=direction((conv+i)/2-.5)
    out['pred']={'neutral':.5,'coverage_count':direction(sum(p['n'] for p in blue)-sum(p['n'] for p in red)),'historical_win':w,'unweighted_combat':c,'conventional_vote':conv,'net_impact':i,'combined_vote':combined}
    return out

def summarize(rows):
    n=len(rows)
    if not n: return {'matches':0,'metrics':{},'warning':'Empty subgroup'}
    y=[r['y'] for r in rows]; metrics={}
    for name in rows[0]['pred']:
        preds=[r['pred'][name] for r in rows]; ties=sum(p==.5 for p in preds); correct=sum(p!=.5 and p==v for p,v in zip(preds,y)); wrong=n-ties-correct
        metrics[name]={'correct':correct,'wrong':wrong,'ties':ties,'accuracy_ties_half':(correct+.5*ties)/n}
    return {'matches':n,'observed_blue_win_rate':sum(y)/n,'mean_known_players':statistics.mean(r['known_blue']+r['known_red'] for r in rows),'mean_cached_player_games':statistics.mean(r['n_scores'] for r in rows),'metrics':metrics,'warning':'Descriptive retrospective rules; not fitted or independent. No inferential claim.'}

def pilot_ids(path):
    if not path.is_file() and path==PILOT:
        candidates=[p for p in Path('research/reports').rglob('historical_player_impact.csv') if p.is_file() and sha(p)==PILOT_SHA]
        if len(candidates)==1: path=candidates[0]
    if not path.is_file(): return None,'Pilot CSV not found'
    if sha(path)!=PILOT_SHA: return None,'Pilot CSV fingerprint differs; excluded'
    with path.open(newline='',encoding='utf-8-sig') as f:
        rows=list(csv.DictReader(f))
    counts=Counter(r['target_match_id'] for r in rows)
    if len(rows)!=190 or len(counts)!=19 or set(counts.values())!={10}: return None,'Unexpected pilot structure; excluded'
    return set(counts),None

def analyze(matches,scores,pilot):
    index=histories(matches); rows=[]; pilot_rows=[]
    for target in matches.values():
        profiles={pid:profile(target,p,index,matches,scores) for pid,p in target['roster'].items()}
        r=prediction_row(target,profiles); rows.append(r)
        if pilot is not None and target['mid'] in pilot: pilot_rows.append(r)
    eligible=[r for r in rows if 'pred' in r]
    return {'valid_ranked_targets':len(rows),'targets_with_any_cached_history':sum(r['n_scores']>0 for r in rows),'minimum_cached_games_per_player_distribution':dict(sorted(Counter(r['min_n'] for r in rows).items())), 'primary_all_ten_at_least_one':summarize([r for r in eligible if r['min_n']>=1]),'sensitivity_all_ten':{str(k):summarize([r for r in eligible if r['min_n']>=k]) for k in (3,5,10,20)},'secondary_at_least_one_known_per_team':summarize(eligible),'pilot_targets_found':len(pilot_rows) if pilot is not None else None,'original_pilot_complete_twenty':summarize([r for r in pilot_rows if r['all_twenty']]) if pilot is not None else None}

def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--cache-dir',type=Path,default=CACHE); p.add_argument('--pilot-csv',type=Path,default=PILOT); p.add_argument('--output',type=Path,default=OUT); a=p.parse_args()
    if not a.cache_dir.is_dir(): raise SystemExit('Expected versioned cache directory is missing')
    for name,expected in SOURCE_HASHES.items():
        f=Path('src/progression_research/difftheory_impact')/name
        if not f.is_file() or sha(f)!=expected: raise SystemExit('Original algorithm fingerprint mismatch: '+name)
    sys.path.insert(0,str(Path('src').resolve()))
    from progression_research.historical_impact import _valid_cache
    import psycopg
    from psycopg.rows import dict_row
    config=local_config(resolve_url(Path('.'),Path('.env')))
    print('Reading standalone ranked match records (read-only)...',flush=True)
    with psycopg.connect(**config,connect_timeout=8,options='-c default_transaction_read_only=on -c statement_timeout=180000',row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(SQL); raw=cur.fetchall()
    matches={}
    for r in raw:
        m=prepare_match(r)
        if m is not None:
            if m['mid'] in matches: raise SystemExit('Duplicate DB match ID')
            matches[m['mid']]=m
    print('Validating original cached impact scores...',flush=True)
    counts=Counter(); scores={}
    for f in sorted(a.cache_dir.glob('*.json')):
        counts['files']+=1
        if f.stem not in matches: counts['missing_valid_roster']+=1; continue
        try:
            blob=json.loads(f.read_text(encoding='utf-8'))
            if not _valid_cache(blob,f.stem): counts['original_validation_failed']+=1; continue
            counts['passed_original_validator']+=1
            scores[f.stem]=extract_scores(blob,matches[f.stem]['roster'])
            counts['all_ten_scores_valid']+=1
        except (ValueError,TypeError,KeyError,AttributeError,IndexError,OSError): counts['unreadable_or_unsupported_scores']+=1
    pilot,warning=pilot_ids(a.pilot_csv)
    print('Evaluating fixed rules on matched historical records...',flush=True)
    results=analyze(matches,scores,pilot) if scores else None
    report={'experiment':'SEPARATE_NET_IMPACT_RETROSPECTIVE_PILOT_NOT_CONFIRMATORY_ABLATION','cache_version':'difftheory-1.3.1-impact-exact','cache_validation':dict(counts),'database_matches_read':len(raw),'invalid_or_ineligible_matches':len(raw)-len(matches),'pilot_csv_warning':warning,'results':results,'api_calls':0,'postgres_writes':0,'models_fitted':0,'league_data_calibration_or_test_read':False,'limitations':['Separate 2024-2026 retrospective database, not LeagueData. Cached histories were selected for earlier pilot targets and may encode future availability.','Histories use up to 20 most recent valid stored same-platform games strictly completed before the target; cached subset only, identical for conventional and impact values.','Fixed hard classification rules with half-credit ties; no probabilities or trained skill model. Equal-vote combination can abstain.','Partial coverage secondary subset averages only known players. Coverage and team composition may confound comparisons.','No independence, causal attribution, or statistical inference; original target pilot already inspected. Cache validation cannot reverify original timelines.','If scores are rejected by adapter, no scores are reconstructed or imputed.']}
    if results is None: report['blocker']='No cache scores passed both original validation and explicit all-ten slot mapping. Inspect local cache schema before any score analysis.'
    a.output.parent.mkdir(parents=True,exist_ok=True); tmp=a.output.with_suffix('.tmp.json'); tmp.write_text(json.dumps(report,indent=2,allow_nan=False)+'\n'); tmp.replace(a.output)
    print('Report:',a.output,flush=True)
if __name__=='__main__': main()
