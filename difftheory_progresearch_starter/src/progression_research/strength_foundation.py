"""v1.2: read-only, historical-only feature matrix for future player-strength studies.

This module does NOT fit a skill model, create 1-10 ratings, or classify teams.
Target-match labels live in a separate file and are never read while building
features. The earlier-match selection is exactly that of v1.0, requiring a
verified stored end timestamp strictly before the target starts.
"""
from __future__ import annotations

import csv
import json
import math
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean, median, stdev

from sqlalchemy import select

from .db import Match, get_session_factory
from .historical_impact import (
    _iso_datetime, _match_duration_minutes, _payload_participant, _valid_cache,
    select_previous_matches,
)
from .net_impact import IMPACT_METHOD_VERSION
from .team_readiness import _participants

FEATURE_COLUMNS = [
    'target_match_id', 'target_start_at', 'participant_id', 'team_id', 'role',
    'focal', 'puuid', 'historical_matches_selected', 'historical_impact_scored',
    'history_complete', 'duration_games_valid', 'duration_games_invalid',
    'duration_coverage', 'duration_quality_pass', 'role_games', 'role_share',
    'historical_win_rate', 'mean_net_impact', 'median_net_impact',
    'std_net_impact', 'mean_net_impact_in_historical_wins',
    'mean_net_impact_in_historical_losses', 'mean_net_impact_per_30min_valid_only',
    'mean_net_impact_per_30min_coverage', 'impact_trend_recent_minus_old',
    'same_role_mean_impact', 'shrunk_same_role_mean_impact',
    'opposite_laner_impact_delta_mean', 'opposite_laner_comparisons',
    'mean_kda', 'mean_cs_per_min_valid_only', 'mean_gold_per_min_valid_only',
    'mean_xp_per_min_valid_only', 'mean_damage_per_min_valid_only',
]
NUMERIC_FEATURE_FIELDS = [x for x in FEATURE_COLUMNS if x not in {
    'target_match_id', 'target_start_at', 'participant_id', 'team_id',
    'role', 'focal', 'puuid', 'history_complete', 'duration_quality_pass',
}]
DURATION_COLUMNS = [
    'target_match_id', 'historical_match_id', 'participant_id', 'raw_game_duration',
    'reason', 'counted_in_per_minute_aggregates',
]
CONTEXT_COLUMNS = [
    'target_match_id', 'focal_participant_id', 'focal_team_id',
    'teammate_count', 'opponent_count', 'focal_historical_net_impact',
    'mean_four_teammates_historical_net_impact',
    'mean_five_opponents_historical_net_impact',
    'mean_four_teammates_historical_win_rate',
    'mean_five_opponents_historical_win_rate',
    'net_impact_team_opponent_gap_descriptive',
    'all_ten_profiles_complete',
]
LABEL_COLUMNS = ['target_match_id', 'team_id', 'team_won']


def _write_csv(path: Path, columns: list[str], data: list[dict]) -> None:
    with path.open('w', encoding='utf-8', newline='') as fp:
        writer = csv.DictWriter(fp, fieldnames=columns)
        writer.writeheader()
        writer.writerows(data)


def _role(p: dict) -> str:
    return str(p.get('teamPosition') or p.get('individualPosition') or 'UNKNOWN').upper()


def _mean_if_all(values):
    return mean(values) if values and all(v is not None for v in values) else None


def _duration_reason(payload: dict) -> str:
    info = payload.get('info') or {}
    raw = info.get('gameDuration')
    if isinstance(raw, bool) or not isinstance(raw, (float, int)):
        return 'missing_or_non_numeric'
    if not math.isfinite(raw):
        return 'non_finite'
    if raw / 60 < 5:
        return 'under_5_minutes_or_unexpected_units'
    if raw / 60 > 120:
        return 'over_120_minutes_or_unexpected_units'
    return 'unknown_invalid_duration'


def _impact_for_participant(blob: dict, participant_id: int):
    return next((r for r in blob['participants']
                 if r.get('participant_id') == participant_id), None)


def _safe_per_minute(value, minutes):
    if minutes is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    f = float(value)
    return f / minutes if math.isfinite(f) else None


def _extract_profile(
    *, target: dict, previous: list[tuple[str, dict]], puuid: str,
    cached: dict[str, dict], history: int, min_duration_fraction: float,
    role_prior_games: float,
) -> tuple[dict, list[dict]]:
    """Compute strictly earlier-match features; NEVER access target outcomes."""
    target_role = _role(target)
    out = {
        'historical_matches_selected': len(previous),
        'historical_impact_scored': 0,
        'history_complete': 0,
        'duration_games_valid': 0,
        'duration_games_invalid': 0,
        'duration_coverage': None,
        'duration_quality_pass': 0,
        'role_games': 0,
        'role_share': None,
    }
    for key in FEATURE_COLUMNS[16:]:
        out[key] = None

    measured = []
    issues = []
    for mid, payload in previous:
        p = _payload_participant(payload, puuid)
        blob = cached.get(mid)
        if p is None or blob is None or not _valid_cache(blob, mid):
            continue
        impact = _impact_for_participant(blob, p['participantId'])
        if impact is None:
            continue
        minutes = _match_duration_minutes(payload)
        if minutes is None:
            issues.append({
                'historical_match_id': mid,
                'raw_game_duration': (payload.get('info') or {}).get('gameDuration'),
                'reason': _duration_reason(payload),
                'counted_in_per_minute_aggregates': 0,
            })
        opp = [q for q in _participants(payload)
               if q.get('teamId') != p.get('teamId') and _role(q) == _role(p)]
        opposing_delta = None
        if len(opp) == 1:
            opp_impact = _impact_for_participant(blob, opp[0]['participantId'])
            if opp_impact is not None:
                opposing_delta = float(impact['net_impact']) - float(opp_impact['net_impact'])
        cs = p.get('totalMinionsKilled')
        neutral = p.get('neutralMinionsKilled')
        total_cs = (float(cs) + float(neutral)) if all(
            isinstance(x, (int, float)) and not isinstance(x, bool)
            for x in (cs, neutral)
        ) else None
        kills, deaths, assists = (p.get(k) for k in ('kills', 'deaths', 'assists'))
        kda = ((float(kills) + float(assists)) / max(float(deaths), 1.0)
               if all(isinstance(x, (int, float)) and not isinstance(x, bool)
                      for x in (kills, deaths, assists)) else None)
        measured.append({
            'net': float(impact['net_impact']), 'role': _role(p), 'win': p.get('win'),
            'minutes': minutes, 'opposing_delta': opposing_delta, 'kda': kda,
            'cs_pm': _safe_per_minute(total_cs, minutes),
            'gold_pm': _safe_per_minute(p.get('goldEarned'), minutes),
            'xp_pm': _safe_per_minute(p.get('champExperience'), minutes),
            'damage_pm': _safe_per_minute(p.get('totalDamageDealtToChampions'), minutes),
        })
    out['historical_impact_scored'] = len(measured)
    out['duration_games_valid'] = sum(d['minutes'] is not None for d in measured)
    out['duration_games_invalid'] = sum(d['minutes'] is None for d in measured)
    out['duration_coverage'] = round(out['duration_games_valid'] / len(measured), 6) if measured else None
    out['duration_quality_pass'] = int(
        len(measured) == history and out['duration_coverage'] is not None
        and out['duration_coverage'] >= min_duration_fraction
    )
    if len(previous) != history or len(measured) != history:
        return out, issues  # No features calculated on incomplete windows.

    out['history_complete'] = 1
    vals = [x['net'] for x in measured]  # newest to oldest
    wins = [x['win'] for x in measured]
    target_role_vals = [x['net'] for x in measured if x['role'] == target_role]
    out['role_games'] = len(target_role_vals)
    out['role_share'] = len(target_role_vals) / history
    out['historical_win_rate'] = mean(int(x) for x in wins) if all(isinstance(x, bool) for x in wins) else None
    out['mean_net_impact'] = mean(vals)
    out['median_net_impact'] = median(vals)
    out['std_net_impact'] = stdev(vals) if len(vals) > 1 else 0.0
    win_vals = [x['net'] for x in measured if x['win'] is True]
    loss_vals = [x['net'] for x in measured if x['win'] is False]
    out['mean_net_impact_in_historical_wins'] = mean(win_vals) if win_vals else None
    out['mean_net_impact_in_historical_losses'] = mean(loss_vals) if loss_vals else None
    n_recent = min(5, history // 2)
    out['impact_trend_recent_minus_old'] = mean(vals[:n_recent]) - mean(vals[-n_recent:]) if n_recent else None
    out['same_role_mean_impact'] = mean(target_role_vals) if target_role_vals else None
    # Exploratory Bayesian-style shrinkage toward the same player's all-role
    # mean. Fixed pseudocount is NOT a learned skill prior or role calibration.
    n_role = len(target_role_vals)
    if n_role:
        w = n_role / (n_role + role_prior_games)
        out['shrunk_same_role_mean_impact'] = w * mean(target_role_vals) + (1 - w) * mean(vals)
    deltas = [x['opposing_delta'] for x in measured if x['opposing_delta'] is not None]
    out['opposite_laner_comparisons'] = len(deltas)
    out['opposite_laner_impact_delta_mean'] = mean(deltas) if deltas else None
    kdas = [x['kda'] for x in measured]
    out['mean_kda'] = _mean_if_all(kdas)

    if out['duration_quality_pass']:
        normalized = [x['net'] * 30 / x['minutes'] for x in measured if x['minutes'] is not None]
        out['mean_net_impact_per_30min_valid_only'] = mean(normalized)
        out['mean_net_impact_per_30min_coverage'] = len(normalized) / history
        for metric, key in (
            ('cs_pm', 'mean_cs_per_min_valid_only'),
            ('gold_pm', 'mean_gold_per_min_valid_only'),
            ('xp_pm', 'mean_xp_per_min_valid_only'),
            ('damage_pm', 'mean_damage_per_min_valid_only'),
        ):
            metric_values = [x[metric] for x in measured if x['minutes'] is not None]
            out[key] = _mean_if_all(metric_values)
    return out, issues


def _labels_for_target(target_mid: str, participants: list[dict]) -> list[dict]:
    """Labels are emitted separately and never included in feature rows."""
    rows = []
    for tid in (100, 200):
        wins = {p.get('win') for p in participants if p['teamId'] == tid}
        if len(wins) != 1 or not isinstance(next(iter(wins)), bool):
            return []
        rows.append({'target_match_id': target_mid, 'team_id': tid,
                     'team_won': int(next(iter(wins)))})
    if rows[0]['team_won'] + rows[1]['team_won'] != 1:
        return []
    return rows


def create_foundation_dataset(
    *, profile_rows: list[dict], match_records: list[tuple],
    cached: dict[str, dict], history: int = 20,
    min_duration_fraction: float = .8, role_prior_games: float = 10.,
) -> tuple[list[dict], list[dict], list[dict], list[dict], dict]:
    if not (0 < min_duration_fraction <= 1):
        raise ValueError('Duration coverage threshold must be within (0, 1]')
    if role_prior_games < 0:
        raise ValueError('Role prior games must be non-negative')
    if history < 1:
        raise ValueError('History must be positive')
    by_id = {mid: (start, payload) for mid, start, _end, payload in match_records}
    feature_rows = []
    duration_issues = []
    labels = []
    grouped = defaultdict(list)
    seen_targets = set()
    for row in profile_rows:
        target_mid = row['target_match_id']
        if target_mid not in by_id:
            raise ValueError(f'Unknown target match {target_mid}')
        target_at, target_payload = by_id[target_mid]
        cutoff = _iso_datetime(row['target_start_at'])
        if target_at != cutoff:
            raise ValueError(f'Target start timestamp does not match DB: {target_mid}')
        participants = _participants(target_payload)
        if len(participants) != 10:
            raise ValueError(f'Invalid target participants: {target_mid}')
        p = _payload_participant(target_payload, row['puuid'])
        if p is None or int(row['participant_id']) != p['participantId']:
            raise ValueError(f'Invalid target participant row: {target_mid}')
        if int(row['team_id']) != p['teamId'] or _role(p) != str(row['role']).upper():
            raise ValueError(f'Target role/team mismatch: {target_mid}')
        platform = str((target_payload.get('info') or {}).get('platformId') or '').upper()
        previous = select_previous_matches(match_records, puuid=row['puuid'],
                                           target_start_at=cutoff, history=history,
                                           platform=platform)
        if int(row['history_selected']) != len(previous):
            raise ValueError(f'Cached profile history selection changed: {target_mid} participant {p["participantId"]}')
        if int(row['history_with_impact']) != sum(
            1 for mid, payload in previous
            if (mid in cached and _valid_cache(cached[mid], mid)
                and _impact_for_participant(cached[mid], _payload_participant(payload, row['puuid'])['participantId']) is not None)
        ):
            raise ValueError(f'Historical impact cache differs from v1.0 CSV: {target_mid}')
        features, issues = _extract_profile(
            target=p, previous=previous, puuid=row['puuid'], cached=cached,
            history=history, min_duration_fraction=min_duration_fraction,
            role_prior_games=role_prior_games,
        )
        if int(row['history_complete']) != features['history_complete']:
            raise ValueError(f'History-completeness mismatch: {target_mid}')
        record = {
            'target_match_id': target_mid, 'target_start_at': cutoff.isoformat(),
            'participant_id': p['participantId'], 'team_id': p['teamId'],
            'role': _role(p), 'focal': int(row['focal']), 'puuid': row['puuid'],
            **features,
        }
        feature_rows.append(record)
        grouped[target_mid].append(record)
        for item in issues:
            duration_issues.append({'target_match_id': target_mid, 'participant_id': p['participantId'], **item})
        if target_mid not in seen_targets:
            labels.extend(_labels_for_target(target_mid, participants))
            seen_targets.add(target_mid)

    contexts = []
    for target_mid, records in sorted(grouped.items()):
        if len(records) != 10 or len({r['participant_id'] for r in records}) != 10:
            raise ValueError(f'Target must have ten unique profiles: {target_mid}')
        for focal in (r for r in records if r['focal']):
            teammates = [r for r in records if r['team_id'] == focal['team_id'] and r is not focal]
            opponents = [r for r in records if r['team_id'] != focal['team_id']]
            f_team_impact = _mean_if_all([r['mean_net_impact'] for r in teammates])
            f_opp_impact = _mean_if_all([r['mean_net_impact'] for r in opponents])
            contexts.append({
                'target_match_id': target_mid,
                'focal_participant_id': focal['participant_id'],
                'focal_team_id': focal['team_id'],
                'teammate_count': len(teammates), 'opponent_count': len(opponents),
                'focal_historical_net_impact': focal['mean_net_impact'],
                'mean_four_teammates_historical_net_impact': f_team_impact,
                'mean_five_opponents_historical_net_impact': f_opp_impact,
                'mean_four_teammates_historical_win_rate': _mean_if_all([r['historical_win_rate'] for r in teammates]),
                'mean_five_opponents_historical_win_rate': _mean_if_all([r['historical_win_rate'] for r in opponents]),
                'net_impact_team_opponent_gap_descriptive': (f_team_impact - f_opp_impact
                    if f_team_impact is not None and f_opp_impact is not None else None),
                'all_ten_profiles_complete': int(all(r['history_complete'] for r in records)),
            })
    n_target = len(grouped)
    summary = {
        'experiment': 'V1_2_PREMATCH_FEATURE_FOUNDATION_NOT_A_SKILL_MODEL',
        'impact_method_version': IMPACT_METHOD_VERSION,
        'history': history,
        'duration_threshold': min_duration_fraction,
        'role_prior_pseudo_games': role_prior_games,
        'target_matches': n_target,
        'participant_profiles': len(feature_rows),
        'completed_profiles': sum(r['history_complete'] for r in feature_rows),
        'duration_quality_pass_profiles': sum(r['duration_quality_pass'] for r in feature_rows),
        'invalid_duration_profile_match_instances': len(duration_issues),
        'invalid_duration_unique_match_ids': len({r['historical_match_id'] for r in duration_issues}),
        'roles_with_under_five_prior_games': sum(r['history_complete'] and r['role_games'] < 5 for r in feature_rows),
        'focal_contexts': len(contexts),
        'independent_target_matches_for_outcome_evaluation': n_target,
        'pilot_minimum_independent_target_matches': 100,
        'model_training_readiness': 'NOT_READY' if n_target < 100 else 'REQUIRES_INDEPENDENCE_AND_TEMPORAL_VALIDATION',
        'target_labels_exported_separately': len(labels),
        'api_requests': 0,
        'database_writes': 0,
        'skill_scores_calibrated': False,
        'good_bad_team_labels_generated': False,
        'causal_impact_percentages_estimated': False,
        'historical_completeness_verified': False,
        'interpretation': [
            'No target-match outcome or target-match performance statistic is used in a feature.',
            'Historical match win flags are legitimate historical features, not target leakage.',
            'Duration-adjusted means use valid-duration matches only, with explicit coverage; short games are not silently repaired.',
            'Role-shrunken impact is a prespecified descriptive feature, NOT trained skill or rank normalization.',
            'A role-opponent impact difference uses statistics from two players in earlier matches, NOT the target match.',
            'Outcomes in a separate file are labels only; two team labels from the same match are dependent.',
            'Match histories in database may be incomplete, and backfill targets are not population-representative.',
            'A 100-match pilot gate is a workflow minimum, not proof of scientific adequacy; time/player-disjoint testing is required.',
        ],
    }
    return feature_rows, duration_issues, contexts, labels, summary


def build_strength_foundation(
    *, input_csv: str = 'research/reports/historical_impact_pilot/historical_player_impact.csv',
    history: int = 20,
    impact_cache_dir: str = 'research/reports/historical_impact_pilot/match_cache',
    output_dir: str = 'research/reports/strength_foundation',
    min_duration_fraction: float = .8,
    role_prior_games: float = 10.,
    session_factory=None,
) -> tuple[dict, Path]:
    path = Path(input_csv)
    if not path.is_file():
        raise ValueError(f'v1.0 historical-impact CSV not found: {path}')
    with path.open(encoding='utf-8-sig', newline='') as fp:
        rows = list(csv.DictReader(fp))
    if not rows:
        raise ValueError('v1.0 profile CSV has no rows')
    for col in ['target_match_id', 'target_start_at', 'puuid', 'participant_id',
                'team_id', 'role', 'history_complete', 'history_selected',
                'history_with_impact', 'focal']:
        if col not in rows[0]:
            raise ValueError(f'Missing required v1.0 column: {col}')
    factory = session_factory or get_session_factory()
    with factory() as session:
        db_rows = session.execute(select(Match.match_id, Match.start_at, Match.end_at, Match.payload)
                                  .where(Match.queue_id == 420)).all()
    records = [(r.match_id, r.start_at, r.end_at, r.payload) for r in db_rows]
    cache_dir = Path(impact_cache_dir) / IMPACT_METHOD_VERSION
    cached = {}
    for cache_file in cache_dir.glob('*.json'):
        try:
            blob = json.loads(cache_file.read_text(encoding='utf-8'))
            if _valid_cache(blob, cache_file.stem):
                cached[cache_file.stem] = blob
        except (OSError, ValueError, TypeError):
            pass
    profiles, issues, contexts, labels, summary = create_foundation_dataset(
        profile_rows=rows, match_records=records, cached=cached,
        history=history, min_duration_fraction=min_duration_fraction,
        role_prior_games=role_prior_games,
    )
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    _write_csv(out / 'prematch_player_features.csv', FEATURE_COLUMNS, profiles)
    _write_csv(out / 'duration_diagnostics.csv', DURATION_COLUMNS, issues)
    _write_csv(out / 'focal_team_context_preview.csv', CONTEXT_COLUMNS, contexts)
    _write_csv(out / 'target_team_labels_SEPARATE.csv', LABEL_COLUMNS, labels)
    report_path = out / 'foundation_report.json'
    report_path.write_text(json.dumps(summary, indent=2), encoding='utf-8')
    return summary, report_path.resolve()
