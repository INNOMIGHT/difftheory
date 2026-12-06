"""v1.4: fixed exploratory rating models, no network or database writes.
Run python -m progression_research.deadline_experiment from project root.
"""
from __future__ import annotations
import argparse, csv, itertools, json, math
from collections import defaultdict
from pathlib import Path
from statistics import mean
from datetime import datetime

ROLES={'TOP','JUNGLE','MIDDLE','BOTTOM','UTILITY'}
GROUPS=('individual','teammates','opponents')

def sigmoid(x):
    return 1/(1+math.exp(-max(-35,min(35,x))))

def logit(p):
    return math.log(p/(1-p))

def score(x):
    return 1+9*sigmoid(x)

def loss(y,p):
    p=max(1e-12,min(1-1e-12,p))
    return -math.log(p if y else 1-p)

def read_csv(path):
    with path.open(newline='',encoding='utf-8-sig') as f:return list(csv.DictReader(f))

def write_csv(path,rows):
    if not rows:return
    with path.open('w',newline='',encoding='utf-8') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)

def metrics(rows):
    if not rows:return {'n':0}
    y=[r[0] for r in rows]; p=[r[1] for r in rows]
    a=[int((b>.5)==bool(a)) for a,b in rows if abs(b-.5)>1e-12]
    pos=[b for a,b in rows if a];neg=[b for a,b in rows if not a]
    auc=None
    if pos and neg:
        from bisect import bisect_left,bisect_right
        neg=sorted(neg);auc=sum((bisect_left(neg,b)+bisect_right(neg,b))/2 for b in pos)/(len(pos)*len(neg))
    return {'n':len(rows),'correct_non_tied':sum(a),'non_tied':len(a),'ties':len(rows)-len(a),
            'accuracy_non_tied':mean(a) if a else None,'log_loss':mean(loss(a,b) for a,b in rows),
            'brier':mean((a-b)**2 for a,b in rows),'roc_auc':auc}

def partition(rows, focal):
    team=focal['team_id']; allies=[r for r in rows if r['team_id']==team and r is not focal]; enemies=[r for r in rows if r['team_id']!=team]
    if len(allies)!=4 or len(enemies)!=5:raise ValueError('Invalid team count')
    return allies,enemies

def classify(delta,threshold):
    if delta is None:return 'uncertain'
    return 'favourable' if delta>threshold+1e-12 else 'unfavourable' if delta< -threshold-1e-12 else 'neutral'

def role_gap(allies,enemies,focal_role,key):
    if focal_role not in ROLES or {r['role'] for r in allies}!=ROLES-{focal_role} or {r['role'] for r in enemies}!=ROLES:return None
    return mean(r[key] for r in allies)-mean(r[key] for r in enemies if r['role']!=focal_role)

def attribution(rows):
    # Exact Shapley over group masking, fixed model, neutral zero logit.
    if not rows:return None
    perms=list(itertools.permutations(range(3))); phi=[0.]*3
    full=[]
    for y,g in rows:
        full.append((y,sigmoid(sum(g))))
        for perm in perms:
            z=0.
            for j in perm:
                phi[j]+=(loss(y,sigmoid(z))-loss(y,sigmoid(z+g[j])))/len(perms)/len(rows);z+=g[j]
    gain=math.log(2)-metrics(full)['log_loss']
    return {'neutral_log_loss':math.log(2),'full_log_loss':metrics(full)['log_loss'],
            'net_log_loss_improvement':gain,'signed_group_improvement':dict(zip(GROUPS,phi)),
            'percent_of_improvement':dict(zip(GROUPS,[100*x/gain for x in phi])) if gain>1e-12 and min(phi)>=0 else None,
            'note':'Fixed-model masking attribution on focal observations. Not causal; group sizes differ; percentages withheld for nonpositive total or negative components.'}

def load_inputs(root):
    groups=defaultdict(list); labels=defaultdict(dict)
    for r in read_csv(root/'prematch_player_features.csv'):
        m=r['target_match_id'];n=int(r['history_selected']); p=float(r['historical_win_rate'])
        if r['history_complete']!='1' or n<=0 or not 0<=p<=1:raise ValueError(f'Incomplete profile: {m}')
        r.update(team_id=int(r['team_id']),focal=int(r['focal']),participant_id=int(r['participant_id']))
        # Beta(5,5) smoothing. Score is a proxy, not a probability of skill.
        r['win_latent']=logit((n*p+5)/(n+10));r['win_score']=score(r['win_latent']);groups[m].append(r)
    for r in read_csv(root/'target_team_labels_SEPARATE.csv'):
        m=r['target_match_id'];t=int(r['team_id']);y=int(r['team_won'])
        if t in labels[m] or y not in (0,1):raise ValueError('Bad labels')
        labels[m][t]=y
    for m,rs in groups.items():
        if len(rs)!=10 or len({r['puuid'] for r in rs})!=10 or len({r['participant_id'] for r in rs})!=10 or sum(r['focal'] for r in rs)!=1 or {t:sum(r['team_id']==t for r in rs) for t in (100,200)}!={100:5,200:5} or set(labels[m])!={100,200} or sum(labels[m].values())!=1:raise ValueError(f'Invalid input: {m}')
        if len({r['target_start_at'] for r in rs})!=1:raise ValueError(f'Timestamp mismatch {m}')
    if set(groups)!=set(labels):raise ValueError('Feature/label target mismatch')
    return groups,labels

def parse_records(records):
    valid=[]; seen=set()
    for mid,start,end,payload in records:
        if mid in seen:raise ValueError('Duplicate database match ID')
        seen.add(mid)
        info=payload.get('info') or {}; dur=info.get('gameDuration'); platform=str(info.get('platformId') or '').upper()
        if not start or not end or start.tzinfo is None or end.tzinfo is None or end<=start or not platform or not isinstance(dur,(int,float)) or not 300<=dur<=7200:continue
        ps=info.get('participants') or []; a=[p for p in ps if p.get('teamId')==100]; b=[p for p in ps if p.get('teamId')==200]
        if len(ps)!=10 or len(a)!=5 or len(b)!=5 or len({p.get('puuid') for p in ps})!=10 or any(not p.get('puuid') for p in ps):continue
        wa={p.get('win') for p in a};wb={p.get('win') for p in b}
        if wa not in ({True},{False}) or wb not in ({True},{False}) or wa==wb:continue
        if any(not isinstance(p.get('win'),bool) for p in ps):continue
        valid.append((mid,start,end,tuple((platform,p['puuid']) for p in a),tuple((platform,p['puuid']) for p in b),int(next(iter(wa)))))
    return valid

def chronological(records,groups):
    """Online team logistic rating with outcome updates strictly after match end.
    All 19 anchor outcomes excluded from updates. Final 20% non-anchor games
    also evaluated on a fixed model trained before cutoff; no test updates in
    frozen branch. Online anchor branch uses earlier non-anchor outcomes.
    """
    games=parse_records(records); anchors=set(groups)
    non=sorted([g for g in games if g[0] not in anchors],key=lambda g:(g[1],g[0]))
    cutoff=non[int(.8*len(non))][1] if len(non)>=5 else None
    state=defaultdict(float);counts=defaultdict(int);freeze=defaultdict(float);fc=defaultdict(int)
    events=[];pending={};snap={};test=[];test5=[];test20=[];training=0
    for g in games:
        events.extend([(g[1],0,g[0],g),(g[2],1,g[0],g)]) # start first on ties
    for when,kind,mid,g in sorted(events,key=lambda e:e[:3]):
        _,start,end,a,b,y=g
        if kind==0:
            z=sum(state[k] for k in a)/5-sum(state[k] for k in b)/5
            p=sigmoid(z);pending[mid]=p
            if mid in anchors:
                snap[mid]={k[1]:(state[k],counts[k]) for k in a+b}
            elif cutoff is not None and start>=cutoff:
                fp=sigmoid((sum(freeze[k] for k in a)-sum(freeze[k] for k in b))/5)
                item=(y,fp);test.append(item)
                if min(fc[k] for k in a+b)>=5:test5.append(item)
                if min(fc[k] for k in a+b)>=20:test20.append(item)
        elif mid not in anchors:
            delta=.2*(y-pending.pop(mid)) # step 1 times derivative of team mean
            for k,s in [(k,1) for k in a]+[(k,-1) for k in b]:
                state[k]+=s*delta;counts[k]+=1
                if cutoff is not None and end<cutoff:freeze[k]+=s*delta;fc[k]+=1
            if cutoff is not None and end<cutoff:training+=1
        else:pending.pop(mid,None)
    # Ensure anchors refer to identical participant sets before use.
    for m in list(snap):
        if set(snap[m])!={r['puuid'] for r in groups[m]}:del snap[m]
    return snap,{'valid_cached_games':len(games),'excluded_anchor_games':sum(g[0] in anchors for g in games),
      'training_games_completed_before_cutoff':training,'cutoff':cutoff.isoformat() if cutoff else None,
      'frozen_temporal_test':metrics(test),'frozen_neutral_test':metrics([(y,.5) for y,_ in test]),
      'frozen_test_all_ten_have_5_prior_training_games':metrics(test5),
      'frozen_test_all_ten_have_20_prior_training_games':metrics(test20),
      'warning':'Cached matches are selected retrospectively around a small cohort, histories incomplete, shared players and games; temporal test is not population-representative or player-disjoint. Rating uses all observed prior games, unlike fixed 20-game proxy.'}

def run(feature_dir,output_dir,offline=False,records=None):
    groups,labels=load_inputs(Path(feature_dir));snap={};db_report=None
    if not offline:
        if records is None:
            from sqlalchemy import select
            from .db import Match,get_session_factory
            with get_session_factory()() as db:
                records=list(db.execute(select(Match.match_id,Match.start_at,Match.end_at,Match.payload).where(Match.queue_id==420)))
        snap,db_report=chronological(records,groups)
    predictions=[]; profiles=[]; summary={}
    for model,key in [('smoothed_win_rate','win_latent'),('online_team_rating','online_latent')]:
        if model=='online_team_rating' and not snap:continue
        evaluations=[]; parts=[]; gaps=[]; raw=[]
        for m,rs in groups.items():
            if model=='online_team_rating':
                if m not in snap:continue
                for r in rs:r[key],r['rating_prior_games']=snap[m][r['puuid']]
            for r in rs:r['display_score']=score(r[key])
            f=next(r for r in rs if r['focal']);a,b=partition(rs,f);y=labels[m][f['team_id']]
            g=(f[key]/5,sum(r[key] for r in a)/5,-sum(r[key] for r in b)/5);p=sigmoid(sum(g));evaluations.append((y,p));parts.append((y,g))
            gap=role_gap(a,b,f['role'],'display_score');gaps.append(gap)
            raw.append((y,mean(float(r['historical_win_rate']) for r in [f]+a)-mean(float(r['historical_win_rate']) for r in b)))
            predictions.append({'model':model,'target_match_id':m,'focal_role':f['role'],'focal_score':score(f[key]),'teammate_mean_score':mean(r['display_score'] for r in a),'opponent_mean_score':mean(r['display_score'] for r in b),'four_role_matched_opponent_gap':gap,'assignment_proxy_threshold_0_5':classify(gap,.5),'focal_win_probability_model':p,'focal_won':y})
            for r in rs:profiles.append({'model':model,'target_match_id':m,'participant_id':r['participant_id'],'role':r['role'],'team_id':r['team_id'],'focal':r['focal'],'provisional_score':r['display_score'],'prior_games':r.get('rating_prior_games') if model=='online_team_rating' else int(r['history_selected'])})
        distributions={}
        for h in [.25,.5,1.0]:
            cnt={k:0 for k in ('favourable','neutral','unfavourable','uncertain')}
            for d in gaps:cnt[classify(d,h)]+=1
            distributions[str(h)]={'counts':cnt,'percent_of_all':{k:100*v/len(gaps) for k,v in cnt.items()} if gaps else {}}
        summary[model]={'focal_evaluation':metrics(evaluations),'neutral_baseline':metrics([(y,.5) for y,_ in evaluations]),'attribution':attribution(parts),'relative_assignment_threshold_sensitivity':distributions}
    out=Path(output_dir);out.mkdir(parents=True,exist_ok=True)
    write_csv(out/'provisional_player_ratings.csv',profiles);write_csv(out/'focal_predictions_and_assignment_proxies.csv',predictions)
    report={'experiment':'V1_4_EXPLORATORY_FIXED_AND_ONLINE_RATING_NOT_VALIDATED_SKILL','target_matches':len(groups),'models':summary,'chronological_cached_match_experiment':db_report,'api_calls':0,'database_writes':0,'limitations':['1–10 transform is an uncalibrated display index, not verified individual ability.','Assignment compares four teammates with four same-role opponents, excluding the focal role; no historical MMR, random-assignment benchmark or real-world generalization.','Thresholds are sensitivity parameters, not discovered fairness boundaries. Assigned roles come from completed-match metadata, so role-based comparisons are retrospective rather than deployable pre-game forecasts.','Attribution is signed predictive log-loss improvement under fixed group masking, not causal.','Net Impact not incorporated because only two target matches have complete impact profiles.','No independence or statistical significance claimed; small selected anchor sample.']}
    (out/'deadline_report.json').write_text(json.dumps(report,indent=2,allow_nan=False),encoding='utf-8')
    return report

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--feature-dir',default='research/reports/conventional_baseline');p.add_argument('--output-dir',default='research/reports/deadline_experiment');p.add_argument('--offline-csv-only',action='store_true');a=p.parse_args()
    r=run(a.feature_dir,a.output_dir,a.offline_csv_only);print(json.dumps(r,indent=2,allow_nan=False))
if __name__=='__main__':main()
