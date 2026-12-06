"""v1.3. Read-only, no-API historical-statistics baseline for team research.

Every input statistic belongs to a *completed*, same-platform ranked game
strictly before the evaluated match started. Target win labels are exported
separately; no skill scores, matchup fairness labels or causal percentages.
"""
from __future__ import annotations

import csv
import json
import math
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean, stdev

from sqlalchemy import select

from .db import Match, get_session_factory
from .historical_impact import _iso_datetime, _load_targets, _match_duration_minutes, select_previous_matches
from .team_readiness import _participants

PLAYER_FIELDS = [
    'target_match_id', 'target_start_at', 'participant_id', 'team_id', 'focal', 'puuid',
    'role', 'champion', 'history_selected', 'history_complete', 'duration_valid_games',
    'duration_coverage', 'duration_quality_pass', 'historical_win_rate',
    'recent_5_win_rate', 'older_5_win_rate', 'mean_kda', 'mean_kills', 'mean_deaths',
    'mean_assists', 'mean_cs_per_min', 'mean_gold_per_min', 'mean_xp_per_min',
    'mean_damage_per_min', 'std_gold_per_min', 'role_games', 'role_share',
    'dominant_historical_role', 'same_role_win_rate', 'shrunk_same_role_win_rate',
    'same_role_gold_per_min', 'champion_games', 'champion_share',
]
TEAM_FIELDS = [
    'target_match_id', 'team_id', 'players', 'complete_profiles',
    'mean_historical_win_rate', 'mean_recent_5_win_rate', 'mean_kda',
    'mean_gold_per_min', 'mean_cs_per_min', 'mean_damage_per_min',
    'mean_role_share', 'mean_shrunk_same_role_win_rate',
    'duration_quality_profiles', 'profiles_with_fewer_than_5_role_games',
]
MATCHUP_FIELDS = [
    'target_match_id', 'complete_profiles_100', 'complete_profiles_200',
    'mean_win_rate_100', 'mean_win_rate_200', 'win_rate_gap_100_minus_200',
    'mean_role_share_100', 'mean_role_share_200', 'role_share_gap_100_minus_200',
    'shrunk_role_win_rate_gap_100_minus_200',
]
FOCAL_FIELDS = [
    'target_match_id', 'focal_participant_id', 'focal_team_id', 'focal_role',
    'focal_historical_win_rate', 'focal_role_share', 'teammates', 'opponents',
    'mean_four_teammates_win_rate', 'mean_five_opponents_win_rate',
    'teammate_minus_opponent_win_rate', 'mean_five_own_team_win_rate',
    'mean_four_teammates_role_share', 'mean_five_opponents_role_share',
    'teammates_with_fewer_than_5_role_games',
    'opponents_with_fewer_than_5_role_games', 'all_ten_complete',
]
LABEL_FIELDS = ['target_match_id', 'team_id', 'team_won']


def _csv(path, fields, rows):
    with path.open('w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fields, extrasaction='raise')
        writer.writeheader()
        writer.writerows(rows)


def _role(p):
    return str(p.get('teamPosition') or p.get('individualPosition') or 'UNKNOWN').upper()


def _champ(p):
    return str(p.get('championName') or p.get('championId') or 'UNKNOWN')


def _num(x):
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) else None


def _avg(values):
    vals = list(values)
    return mean(vals) if vals and all(v is not None and math.isfinite(float(v)) for v in vals) else None


def _diff(a, b):
    return a - b if a is not None and b is not None else None


def extract_player(*, target, history_matches, history, min_duration_fraction=.8, role_prior_games=10.):
    """History-only statistics. Never examine target 'win', KDA, gold, etc."""
    if history < 1 or not 0 < min_duration_fraction <= 1 or role_prior_games < 0:
        raise ValueError('Invalid history, duration threshold, or role prior')
    target_role, target_champ = _role(target), _champ(target)
    puuid = target['puuid']
    data = []
    for mid, payload in history_matches:  # selected newest-to-oldest
        p = next((p for p in _participants(payload) if p.get('puuid') == puuid), None)
        if p is None:
            continue
        m = _match_duration_minutes(payload)
        kills, deaths, assists = (_num(p.get(f)) for f in ('kills', 'deaths', 'assists'))
        cs, neutral = (_num(p.get(f)) for f in ('totalMinionsKilled', 'neutralMinionsKilled'))
        g, xp, dmg = (_num(p.get(f)) for f in ('goldEarned', 'champExperience', 'totalDamageDealtToChampions'))
        win = p.get('win')
        data.append({
            'role': _role(p), 'champion': _champ(p),
            'win': int(win) if isinstance(win, bool) else None,
            'minutes': m, 'kills': kills, 'deaths': deaths, 'assists': assists,
            'kda': (kills + assists) / max(1, deaths) if None not in (kills, deaths, assists) else None,
            'cs_pm': (cs + neutral)/m if m and cs is not None and neutral is not None else None,
            'gold_pm': g/m if m and g is not None else None,
            'xp_pm': xp/m if m and xp is not None else None,
            'damage_pm': dmg/m if m and dmg is not None else None,
        })
    n, valid = len(data), sum(d['minutes'] is not None for d in data)
    f = dict.fromkeys(PLAYER_FIELDS[13:], None)
    f.update({
        'history_selected': n, 'history_complete': int(n == history and len(history_matches) == history),
        'duration_valid_games': valid, 'duration_coverage': valid/n if n else None,
        'duration_quality_pass': int(n == history and valid/n >= min_duration_fraction) if n else 0,
    })
    if not f['history_complete']:
        return f  # Never impute zero-performance for a missing player history.
    wins = [d['win'] for d in data]
    half = min(5, n // 2)
    f['historical_win_rate'] = _avg(wins)
    f['recent_5_win_rate'] = _avg(wins[:half]) if half else None
    f['older_5_win_rate'] = _avg(wins[-half:]) if half else None
    for key, field in (('kda','mean_kda'), ('kills','mean_kills'),
                       ('deaths','mean_deaths'), ('assists','mean_assists')):
        f[field] = _avg(d[key] for d in data)
    rs = [d for d in data if d['role'] == target_role]
    f['role_games'] = len(rs)
    f['role_share'] = len(rs)/n
    f['dominant_historical_role'] = Counter(d['role'] for d in data).most_common(1)[0][0]
    f['same_role_win_rate'] = _avg(d['win'] for d in rs)
    if f['same_role_win_rate'] is not None and f['historical_win_rate'] is not None:
        w = len(rs) / (len(rs) + role_prior_games)
        f['shrunk_same_role_win_rate'] = w*f['same_role_win_rate'] + (1-w)*f['historical_win_rate']
    f['champion_games'] = sum(d['champion'] == target_champ for d in data)
    f['champion_share'] = f['champion_games']/n
    if f['duration_quality_pass']:
        for key, field in (('cs_pm','mean_cs_per_min'), ('gold_pm','mean_gold_per_min'),
                           ('xp_pm','mean_xp_per_min'), ('damage_pm','mean_damage_per_min')):
            f[field] = _avg(d[key] for d in data if d['minutes'] is not None)
        golds = [d['gold_pm'] for d in data if d['minutes'] is not None]
        f['std_gold_per_min'] = stdev(golds) if len(golds) > 1 and all(g is not None for g in golds) else None
        f['same_role_gold_per_min'] = _avg(d['gold_pm'] for d in rs if d['minutes'] is not None)
    return f


def _target_labels(mid, participants):
    result = []
    for team_id in (100, 200):
        outcomes = {p.get('win') for p in participants if p['teamId'] == team_id}
        if len(outcomes) != 1:
            return []
        win = next(iter(outcomes))
        if not isinstance(win, bool):
            return []
        result.append({'target_match_id':mid, 'team_id': team_id, 'team_won': int(win)})
    return result if sum(r['team_won'] for r in result) == 1 else []


def make_baseline(*, anchors, records, history=20, min_duration_fraction=.8, role_prior_games=10.):
    """Return (players, teams, focal-contexts, matchup-gaps, separate-labels, report)."""
    if history < 1 or not 0 < min_duration_fraction <= 1 or role_prior_games < 0:
        raise ValueError('Invalid baseline parameters')
    by_id = {mid:(start, payload) for mid,start,end,payload in records}
    players, teams, focals, matchups, labels = [], [], [], [], []
    used_histories, seen_targets = set(), set()
    for a in anchors:
        mid = a['match_id']
        if mid in seen_targets:
            raise ValueError(f'Duplicate target {mid}')
        seen_targets.add(mid)
        if mid not in by_id:
            raise ValueError(f'Target {mid} not in research database')
        at, payload = by_id[mid]
        if at != _iso_datetime(a['start_at']):
            raise ValueError(f'Target timestamp mismatch: {mid}')
        if str(payload['info'].get('platformId') or '').upper() != str(a['platform']).upper():
            raise ValueError(f'Target platform mismatch: {mid}')
        pp = _participants(payload)
        if len(pp) != 10 or {p['puuid'] for p in pp} != {p['puuid'] for p in a['participants']}:
            raise ValueError(f'Target participants mismatch: {mid}')
        per_team = defaultdict(list)
        for p in sorted(pp, key=lambda x:x['participantId']):
            historical = select_previous_matches(records, puuid=p['puuid'],
                target_start_at=at, history=history, platform=str(a['platform']).upper())
            used_histories.update(hid for hid,_ in historical)
            f = extract_player(target=p, history_matches=historical, history=history,
                min_duration_fraction=min_duration_fraction, role_prior_games=role_prior_games)
            row = {'target_match_id':mid, 'target_start_at':at.isoformat(),
                   'participant_id':p['participantId'], 'team_id':p['teamId'],
                   'focal':int(p['puuid'] == a['focal_puuid']), 'puuid':p['puuid'],
                   'role':_role(p), 'champion':_champ(p), **f}
            players.append(row)
            per_team[p['teamId']].append(row)
        if len(per_team[100]) != 5 or len(per_team[200]) != 5:
            raise ValueError(f'Invalid team sizes: {mid}')
        for tid in (100,200):
            rs=per_team[tid]
            teams.append({'target_match_id':mid, 'team_id':tid, 'players':5,
                'complete_profiles':sum(x['history_complete'] for x in rs),
                'mean_historical_win_rate':_avg(x['historical_win_rate'] for x in rs),
                'mean_recent_5_win_rate':_avg(x['recent_5_win_rate'] for x in rs),
                'mean_kda':_avg(x['mean_kda'] for x in rs),
                'mean_gold_per_min':_avg(x['mean_gold_per_min'] for x in rs),
                'mean_cs_per_min':_avg(x['mean_cs_per_min'] for x in rs),
                'mean_damage_per_min':_avg(x['mean_damage_per_min'] for x in rs),
                'mean_role_share':_avg(x['role_share'] for x in rs),
                'mean_shrunk_same_role_win_rate':_avg(x['shrunk_same_role_win_rate'] for x in rs),
                'duration_quality_profiles':sum(x['duration_quality_pass'] for x in rs),
                'profiles_with_fewer_than_5_role_games':sum(x['role_games'] is not None and x['role_games']<5 for x in rs),
            })
        r100, r200 = per_team[100], per_team[200]
        w100, w200 = (_avg(r['historical_win_rate'] for r in group) for group in (r100,r200))
        role100, role200 = (_avg(r['role_share'] for r in group) for group in (r100,r200))
        shrink100, shrink200 = (_avg(r['shrunk_same_role_win_rate'] for r in group) for group in (r100,r200))
        matchups.append({'target_match_id':mid,
            'complete_profiles_100':sum(r['history_complete'] for r in r100),
            'complete_profiles_200':sum(r['history_complete'] for r in r200),
            'mean_win_rate_100':w100, 'mean_win_rate_200':w200,
            'win_rate_gap_100_minus_200':_diff(w100,w200),
            'mean_role_share_100':role100, 'mean_role_share_200':role200,
            'role_share_gap_100_minus_200':_diff(role100,role200),
            'shrunk_role_win_rate_gap_100_minus_200':_diff(shrink100,shrink200)})
        selected=[r for r in r100+r200 if r['focal']]
        if len(selected)!=1:
            raise ValueError(f'Expected exactly one focal player in {mid}')
        focal=selected[0]
        buddies=[r for r in per_team[focal['team_id']] if r is not focal]
        enemies=per_team[200 if focal['team_id']==100 else 100]
        tw, ow = _avg(r['historical_win_rate'] for r in buddies), _avg(r['historical_win_rate'] for r in enemies)
        focals.append({'target_match_id':mid,'focal_participant_id':focal['participant_id'],
            'focal_team_id':focal['team_id'],'focal_role':focal['role'],
            'focal_historical_win_rate':focal['historical_win_rate'], 'focal_role_share':focal['role_share'],
            'teammates':len(buddies), 'opponents':len(enemies),
            'mean_four_teammates_win_rate':tw, 'mean_five_opponents_win_rate':ow,
            'teammate_minus_opponent_win_rate':_diff(tw,ow),
            'mean_five_own_team_win_rate':_avg(r['historical_win_rate'] for r in per_team[focal['team_id']]),
            'mean_four_teammates_role_share':_avg(r['role_share'] for r in buddies),
            'mean_five_opponents_role_share':_avg(r['role_share'] for r in enemies),
            'teammates_with_fewer_than_5_role_games':sum(r['role_games'] is not None and r['role_games']<5 for r in buddies),
            'opponents_with_fewer_than_5_role_games':sum(r['role_games'] is not None and r['role_games']<5 for r in enemies),
            'all_ten_complete':int(all(r['history_complete'] for r in r100+r200))})
        labels.extend(_target_labels(mid, pp))  # LABELS ONLY, after historical features
    report = {'experiment':'V1_3_CONVENTIONAL_PREMATCH_BASELINE_NOT_SKILL',
        'unique_target_matches':len(anchors), 'player_profiles':len(players),
        'complete_player_profiles':sum(r['history_complete'] for r in players),
        'fully_covered_target_matches':sum(r['complete_profiles_100']==5 and r['complete_profiles_200']==5 for r in matchups),
        'unique_historical_matches_used':len(used_histories),
        'low_role_experience_profiles':sum(r['role_games'] is not None and r['role_games']<5 for r in players),
        'duration_quality_pass_profiles':sum(r['duration_quality_pass'] for r in players),
        'focal_contexts':len(focals), 'separate_team_label_rows':len(labels),
        'history':history, 'role_prior_pseudo_games':role_prior_games,
        'duration_coverage_threshold':min_duration_fraction,
        'api_calls':0, 'db_writes':0, 'skill_scores':0, 'good_bad_team_labels':0,
        'historical_completeness_verified':False, 'independent_outcome_samples':False,
        'training_readiness':'NOT_READY' if len(anchors)<100 else 'REQUIRES_GROUPED_TEMPORAL_HOLDOUT',
        'limitations':['Stored histories may omit earlier matches.',
                       'Many matches and players share histories and outcomes are not independent.',
                       'History-based descriptive win rate is not calibrated individual skill.',
                       'Role/champion differences are descriptive, not rank/opponent-adjusted.',
                       'No valid skill/team causal percentage or fair matchmaking conclusion is yet possible.']}
    return players,teams,focals,matchups,labels,report


def build_conventional_baseline(*, backfill_dir='research/reports/team_backfill_25', history=20,
                                output_dir='research/reports/conventional_baseline', match_id=None,
                                min_duration_fraction=.8, role_prior_games=10., session_factory=None):
    anchors=_load_targets(Path(backfill_dir),selected_match_id=match_id,minimum=history)
    factory=session_factory or get_session_factory()
    with factory() as session:
        r=session.execute(select(Match.match_id,Match.start_at,Match.end_at,Match.payload).where(Match.queue_id==420)).all()
    records=[(x.match_id,x.start_at,x.end_at,x.payload) for x in r]
    players,teams,focals,matchups,labels,report=make_baseline(
        anchors=anchors,records=records,history=history,
        min_duration_fraction=min_duration_fraction,role_prior_games=role_prior_games)
    out=Path(output_dir);out.mkdir(parents=True,exist_ok=True)
    for name,cols,rows in [
        ('prematch_player_features.csv',PLAYER_FIELDS,players),
        ('prematch_team_features.csv',TEAM_FIELDS,teams),
        ('focal_teammate_context.csv',FOCAL_FIELDS,focals),
        ('prematch_matchup_gaps.csv',MATCHUP_FIELDS,matchups),
        ('target_team_labels_SEPARATE.csv',LABEL_FIELDS,labels),
    ]:
        _csv(out/name,cols,rows)
    path=out/'baseline_report.json';path.write_text(json.dumps(report,indent=2),encoding='utf-8')
    return report,path.resolve()


def check_rules(*,feature_dir='research/reports/conventional_baseline'):
    """Non-trained, IN-SAMPLE descriptive direction check; no validation claims."""
    out=Path(feature_dir)
    def read(name):
        with (out/name).open(newline='',encoding='utf-8-sig') as f:return list(csv.DictReader(f))
    gaps=read('prematch_matchup_gaps.csv');labels=read('target_team_labels_SEPARATE.csv')
    label_map=defaultdict(dict)
    for r in labels:
        m,tid=r['target_match_id'],int(r['team_id'])
        if tid in label_map[m]: raise ValueError('Duplicate team label')
        label_map[m][tid]=int(r['team_won'])
    if len(gaps)!=len({r['target_match_id'] for r in gaps}):raise ValueError('Duplicate matchup')
    results={}
    for name,key in [('past_win_rate','win_rate_gap_100_minus_200'),
                     ('role_shrunken_past_win_rate','shrunk_role_win_rate_gap_100_minus_200')]:
        correct=evaluable=ties=missing=0
        for row in gaps:
            label=label_map.get(row['target_match_id'],{})
            if set(label)!={100,200} or sum(label.values())!=1:
                missing+=1;continue
            raw=row.get(key)
            if not raw:
                missing+=1;continue
            val=float(raw)
            if not math.isfinite(val):missing+=1;continue
            if abs(val)<=1e-12:ties+=1;continue
            evaluable+=1
            correct+=int(label[100 if val>0 else 200]==1)
        results[name]={'correct':correct,'non_tied_evaluable':evaluable,'ties':ties,
                       'missing':missing,'descriptive_hit_rate':correct/evaluable if evaluable else None}
    report={'experiment':'V1_3_SIGN_RULE_DESCRIPTIVE_NOT_HOLDOUT','target_matches':len(gaps),
            'rules':results,'trained_parameters':0,
            'interpretation':'In-sample exploratory check only. Overlapping people/history, small biased sample. Not calibrated or causal.'}
    path=out/'descriptive_rule_check.json';path.write_text(json.dumps(report,indent=2),encoding='utf-8')
    return report,path.resolve()
