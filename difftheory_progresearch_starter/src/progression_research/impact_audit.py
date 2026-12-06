"""Read-only exploratory audit for the historical Net Impact feature experiment.

Uses only cached research PostgreSQL match payloads and versioned v1.0 Net Impact
JSON files. Never requests Riot data, trains models, assigns skill ratings, or
labels matchmaking quality. A single match is the unit of match independence.
"""
from __future__ import annotations

import csv
import json
from collections import defaultdict
from pathlib import Path
from statistics import mean

from sqlalchemy import select

from .db import Match, get_session_factory
from .historical_impact import (
    _iso_datetime, _match_duration_minutes, _payload_participant,
    _valid_cache, select_previous_matches,
)
from .net_impact import IMPACT_METHOD_VERSION
from .team_readiness import _participants


PROFILE_FIELDS = [
    'target_match_id', 'participant_id', 'team_id', 'role', 'focal',
    'history_complete', 'history_selected', 'history_with_impact',
    'mean_net_impact', 'median_net_impact', 'std_net_impact',
    'mean_net_impact_per_30min', 'same_role_games', 'dominant_historical_role',
    'same_role_mean_net_impact', 'net_impact_recent_minus_older',
]


def _number(value):
    if value is None or str(value).strip() == '':
        return None
    return float(value)


def _write_csv(path: Path, columns: list[str], rows: list[dict]):
    with path.open('w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def analyze_profiles(
    profile_rows: list[dict],
    *, match_records: list[tuple],
    cache_by_match: dict[str, dict],
    history: int,
) -> tuple[dict, list[dict], list[dict]]:
    """Return (summary, participant-audit, invalid-duration source rows).

    Strict temporal selection is independently reconstructed using v1.0's
    matching logic. Historical outcome comparisons are descriptive only.
    """
    if history < 1:
        raise ValueError('history must be positive')
    by_id = {mid: payload for mid, _start, _end, payload in match_records}
    profile_audit = []
    bad_durations = []
    unique_historical_participants = {}
    grouped = defaultdict(list)
    for row in profile_rows:
        mid = row['target_match_id']
        target_payload = by_id.get(mid)
        if not target_payload:
            raise ValueError(f'Missing target match payload: {mid}')
        start = _iso_datetime(row['target_start_at'])
        platform = str(target_payload.get('info', {}).get('platformId') or '').upper()
        puuid = row['puuid']
        target_part = _payload_participant(target_payload, puuid)
        if target_part is None:
            raise ValueError(f'Participant not found in target match: {mid}, {row["participant_id"]}')
        if int(row['participant_id']) != int(target_part['participantId']):
            raise ValueError(f'Participant ID mismatch for target {mid}')
        earlier = select_previous_matches(match_records, puuid=puuid, target_start_at=start,
                                          history=history, platform=platform)
        duration_valid = 0
        duration_unavailable = 0
        wins = []
        role_count = 0
        for old_mid, payload in earlier:
            old_p = _payload_participant(payload, puuid)
            d = _match_duration_minutes(payload)
            if d is None:
                duration_unavailable += 1
                bad_durations.append({
                    'target_match_id': mid,
                    'historical_match_id': old_mid,
                    'participant_id': row['participant_id'],
                    'raw_duration': (payload.get('info') or {}).get('gameDuration'),
                    'reason': 'missing_or_outside_5_to_120_minute_validation',
                })
            else:
                duration_valid += 1
            wins.append(int(bool(old_p['win']))) if isinstance(old_p.get('win'), bool) else None
            role = str(old_p.get('teamPosition') or old_p.get('individualPosition') or 'UNKNOWN').upper()
            role_count += int(role == str(row['role']).upper())
            blob = cache_by_match.get(old_mid)
            if blob is not None and _valid_cache(blob, old_mid):
                history_pid = old_p['participantId']
                result = next((x for x in blob['participants'] if x['participant_id'] == history_pid), None)
                if result is not None and isinstance(old_p.get('win'), bool):
                    unique_historical_participants[(old_mid, puuid)] = {
                        'match_id': old_mid,
                        'win': old_p['win'],
                        'net_impact': float(result['net_impact']),
                    }
        if int(row['history_selected']) != len(earlier):
            raise ValueError(f'Historical match count changed for {mid} participant {row["participant_id"]}. '
                             'Regenerate the v1.0 CSV with the same history value before auditing.')
        # Reading target win is deliberately avoided: everything reported is historical.
        rec = {k: row.get(k) for k in PROFILE_FIELDS}
        rec.update({
            'earlier_matches_reverified': len(earlier),
            'valid_duration_games': duration_valid,
            'invalid_duration_games': duration_unavailable,
            'last_history_win_rate': round(mean(wins), 6) if len(wins) == len(earlier) and wins else None,
            'same_role_games_reverified': role_count,
            'same_role_share': round(role_count / len(earlier), 6) if earlier else None,
        })
        if row.get('history_complete') == '1' and int(row.get('same_role_games') or 0) != role_count:
            raise ValueError(f'Role counts mismatch for {mid} participant {row["participant_id"]}')
        profile_audit.append(rec)
        grouped[(mid, row['team_id'])].append(rec)

    match_team_preview = []
    for (mid, team_id), entries in sorted(grouped.items()):
        nets = [_number(r['mean_net_impact']) for r in entries]
        winrates = [r['last_history_win_rate'] for r in entries]
        match_team_preview.append({
            'target_match_id': mid, 'team_id': team_id,
            'player_count': len(entries),
            'completed_profiles': sum(str(r['history_complete']) == '1' for r in entries),
            'descriptive_average_historical_net_impact': round(mean(nets), 5) if all(n is not None for n in nets) else None,
            'descriptive_average_historical_win_rate': round(mean(winrates), 6) if all(w is not None for w in winrates) else None,
        })

    obs = list(unique_historical_participants.values())
    observed_wins = [x['net_impact'] for x in obs if x['win']]
    observed_losses = [x['net_impact'] for x in obs if not x['win']]
    summary = {
        'experiment': 'EXPLORATORY_HISTORICAL_IMPACT_FEATURE_AUDIT_NOT_SKILL_ESTIMATION',
        'method_version': IMPACT_METHOD_VERSION,
        'target_matches': sorted({r['target_match_id'] for r in profile_rows}),
        'target_match_count': len({r['target_match_id'] for r in profile_rows}),
        'participant_profiles': len(profile_rows),
        'complete_profiles': sum(r['history_complete'] == '1' for r in profile_rows),
        'profiles_with_missing_duration_normalization': sum(
            r['history_complete'] == '1' and _number(r.get('mean_net_impact_per_30min')) is None
            for r in profile_rows
        ),
        'profiles_with_fewer_than_5_same_role_games': sum(
            r['history_complete'] == '1' and int(r.get('same_role_games') or 0) < 5
            for r in profile_rows
        ),
        'historical_player_match_observations_unique': len(obs),
        'historical_player_match_observations_with_win': len(observed_wins),
        'historical_player_match_observations_with_loss': len(observed_losses),
        'mean_net_impact_in_historical_wins': round(mean(observed_wins), 5) if observed_wins else None,
        'mean_net_impact_in_historical_losses': round(mean(observed_losses), 5) if observed_losses else None,
        'descriptive_team_previews': match_team_preview,
        'duration_issue_participant_instances': len(bad_durations),
        'api_requests': 0,
        'skill_scores_calibrated': False,
        'team_quality_labels_generated': False,
        'historical_completeness_verified': False,
        'interpretation': [
            'Pre-match history only; target-match outcomes and timelines were not used.',
            'Net Impact is a contextual post-match heuristic, not a validated individual skill scale.',
            'Historical win/loss impact differences describe same-game outcome association, not future prediction.',
            'Repeated players and shared historical matches make participant rows nonindependent.',
            'Two target matches are insufficient to fit or validate a meaningful player-strength model.',
            'Duration-issue instances may include repeated appearances of the same historical match.',
            'Role comparisons require rank-, role-, patch-, and ideally champion-aware reference baselines.',
        ],
    }
    return summary, profile_audit, bad_durations


def audit_historical_impact(
    *, input_csv: str = 'research/reports/historical_impact_pilot/historical_player_impact.csv',
    history: int = 20,
    output_dir: str = 'research/reports/impact_feature_audit',
    impact_cache_dir: str = 'research/reports/historical_impact_pilot/match_cache',
    session_factory=None,
) -> tuple[dict, Path]:
    input_path = Path(input_csv)
    if not input_path.is_file():
        raise ValueError(f'Input CSV not found: {input_path}')
    with input_path.open(encoding='utf-8-sig', newline='') as f:
        rows = list(csv.DictReader(f))
    if not rows:
        raise ValueError('Historical profile CSV is empty; finish the v1.0 extraction')
    required = set(PROFILE_FIELDS + ['target_start_at', 'puuid'])
    missing = required - set(rows[0])
    if missing:
        raise ValueError(f'Missing CSV columns: {sorted(missing)}')
    factory = session_factory or get_session_factory()
    with factory() as session:
        all_rows = session.execute(
            select(Match.match_id, Match.start_at, Match.end_at, Match.payload)
            .where(Match.queue_id == 420)
        ).all()
    records = [(r.match_id, r.start_at, r.end_at, r.payload) for r in all_rows]
    cache_path = Path(impact_cache_dir) / IMPACT_METHOD_VERSION
    cached = {}
    for file in cache_path.glob('*.json'):
        try:
            blob = json.loads(file.read_text(encoding='utf-8'))
            if _valid_cache(blob, file.stem):
                cached[file.stem] = blob
        except (OSError, ValueError, TypeError):
            continue
    summary, details, duration_rows = analyze_profiles(
        rows, match_records=records, cache_by_match=cached, history=history
    )
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    _write_csv(out / 'participant_feature_audit.csv', list(details[0].keys()), details)
    _write_csv(out / 'duration_issues.csv',
               ['target_match_id', 'historical_match_id', 'participant_id', 'raw_duration', 'reason'],
               duration_rows)
    _write_csv(out / 'team_feature_preview.csv',
               ['target_match_id', 'team_id', 'player_count', 'completed_profiles',
                'descriptive_average_historical_net_impact', 'descriptive_average_historical_win_rate'],
               summary['descriptive_team_previews'])
    output_path = out / 'impact_feature_audit.json'
    output_path.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding='utf-8')
    return summary, output_path.resolve()
