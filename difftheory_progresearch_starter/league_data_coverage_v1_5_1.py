#!/usr/bin/env python3
"""Local follow-up audit: conservative duplicate recovery and partial history coverage.
Uses original v1.5 split cutoffs and checks the original file SHA256 manifest.
No API/network/PostgreSQL calls. No raw player identifiers in aggregate report.
Optional local-only Parquet contains integer player keys and historical coverage.
"""
import argparse
import hashlib
import json
from pathlib import Path

FEATURES = ['championId', 'kills', 'deaths', 'assists', 'goldEarned',
            'totalMinionsKilled', 'neutralMinionsKilled', 'champExperience',
            'totalDamageDealtToChampions', 'visionScore', 'wardsPlaced',
            'wardsKilled', 'timeCCingOthers', 'totalHeal', 'totalDamageShieldedOnTeammates',
            'turretTakedowns', 'dragonTakedowns', 'baronTakedowns', 'killParticipation']
THRESHOLDS = (1, 5, 10, 20, 50, 100)
KEY = 'start_ms,duration_s,version'

def quote(s):
    return "'" + str(s).replace("'", "''") + "'"

def sha256(p):
    h = hashlib.sha256()
    with p.open('rb') as f:
        for b in iter(lambda: f.read(8*1024*1024), b''):
            h.update(b)
    return h.hexdigest()

def run(a):
    import duckdb
    original = json.loads(a.prior_audit.read_text())
    files = sorted(a.data_dir.rglob('*.parquet'))
    if not files:
        raise SystemExit('No Parquet files found')
    expected = {x['path']: x for x in original['input_files']}
    actual = {str(p.relative_to(a.data_dir)): p for p in files}
    if set(expected) != set(actual):
        raise SystemExit('Input file set differs from original audit; stop and inspect.')
    print('1/6 Verifying original input manifest', flush=True)
    for name, p in actual.items():
        if p.stat().st_size != expected[name]['size_bytes'] or not expected[name].get('sha256') or sha256(p) != expected[name]['sha256']:
            raise SystemExit(f'Input fingerprint missing or changed: {name}')
    train = int(original['split_cutoffs']['train_cutoff_ms'])
    test = int(original['split_cutoffs']['test_cutoff_ms'])
    if train >= test:
        raise SystemExit('Invalid original cutoffs')
    a.output_dir.mkdir(parents=True, exist_ok=True)
    spill = a.output_dir / 'duckdb_tmp'; spill.mkdir(exist_ok=True)
    con = duckdb.connect()
    def q(s):
        cur = con.execute(s); cols = [x[0] for x in cur.description]
        return [dict(zip(cols,r)) for r in cur.fetchall()]
    def one(s): return q(s)[0]
    def exe(s): con.execute(s)
    try:
        exe(f'SET memory_limit={quote(a.memory)}')
        exe(f'SET threads={int(a.threads)}')
        exe(f'SET temp_directory={quote(spill.resolve())}')
        exe('SET preserve_insertion_order=false')
        paths = '['+','.join(quote(p.resolve()) for p in files)+']'
        cols = ','.join('"'+f+'"' for f in FEATURES)
        exe(f'''CREATE TABLE raw AS SELECT "Unnamed: 0" AS source_idx,
            puuid AS player, gameStartTimestamp AS start_ms, gameDuration AS duration_s,
            gameVersion AS version, participantId AS slot, teamId AS team,
            win AS won, teamPosition AS role, is_in_reference_sample AS ref, {cols}
            FROM read_parquet({paths}, union_by_name=true)''')
        raw = one('SELECT count(*) AS n, count(DISTINCT source_idx) AS indices FROM raw')
        if raw['n'] != original['raw']['rows'] or raw['indices'] != raw['n']:
            raise SystemExit('Row count or source index invariant failed')
        print('2/6 Checking contiguous ten-row copies and exact agreement of modeling fields', flush=True)
        # Every candidate is numbered by source row position, NOT physical Parquet row order.
        # Require each ten-row copy to be contiguous and independently structurally valid.
        exe(f'''CREATE TABLE blocks AS WITH numbered AS (
            SELECT *, (row_number() OVER(PARTITION BY {KEY} ORDER BY source_idx)-1)//10 AS block_no FROM raw
          ), b AS (SELECT {KEY},block_no,count(*) AS n,
            count(DISTINCT player) AS players,count(*) FILTER(WHERE player IS NULL OR trim(player)='') AS missing,
            count(DISTINCT slot) AS slots,min(slot) AS min_slot,max(slot) AS max_slot,
            count(*) FILTER(WHERE team=100) AS blue,count(*) FILTER(WHERE team=200) AS red,
            count(won) AS labels,count(*) FILTER(WHERE won AND team=100) AS blue_wins,
            count(*) FILTER(WHERE won AND team=200) AS red_wins,
            count(DISTINCT role) FILTER(WHERE team=100 AND role IN ('TOP','JUNGLE','MIDDLE','BOTTOM','UTILITY')) AS blue_roles,
            count(DISTINCT role) FILTER(WHERE team=200 AND role IN ('TOP','JUNGLE','MIDDLE','BOTTOM','UTILITY')) AS red_roles,
            max(source_idx)-min(source_idx) AS index_span
          FROM numbered GROUP BY {KEY},block_no)
          SELECT {KEY},block_no,n,coalesce(n=10 AND players=10 AND missing=0 AND slots=10
             AND min_slot=1 AND max_slot=10 AND blue=5 AND red=5 AND labels=10
             AND ((blue_wins=5 AND red_wins=0) OR (blue_wins=0 AND red_wins=5))
             AND blue_roles=5 AND red_roles=5 AND index_span=9,false) AS valid FROM b''')
        # Exact (not hash) equality for the explicitly selected fields. Ignore source index,
        # reference flag and elo (sampling metadata); do not use any unverified columns later.
        exe(f'''CREATE TABLE variants AS SELECT {KEY},slot,player,team,won,role,{cols},
            min(source_idx) AS source_idx,coalesce(bool_or(ref),false) AS ref,
            count(*) AS copies,count(DISTINCT ref)>1 AS ref_disagrees
            FROM raw GROUP BY {KEY},slot,player,team,won,role,{cols}''')
        exe(f'''CREATE TABLE candidate_status AS WITH b AS (
          SELECT {KEY},sum(n)::BIGINT AS n,count(*) AS blocks,bool_and(valid) AS all_blocks_valid
          FROM blocks GROUP BY {KEY}), v AS (
          SELECT {KEY},count(*) AS variants,min(copies) AS min_copies,max(copies) AS max_copies,
            count(*) FILTER(WHERE ref_disagrees) AS conflicting_ref_slots
          FROM variants GROUP BY {KEY})
          SELECT b.*,v.variants,v.conflicting_ref_slots,
            coalesce(start_ms BETWEEN 1577836800000 AND 1893456000000 AND duration_s BETWEEN 1 AND 86400
              AND version IS NOT NULL AND trim(version)<>'' AND all_blocks_valid AND variants=10
              AND min_copies=blocks AND max_copies=blocks,false) AS accepted
          FROM b LEFT JOIN v USING({KEY})''')
        diagnostics = one('''SELECT count(*) AS groups,
            count(*) FILTER(WHERE accepted AND n=10) AS single_copy_accepted,
            count(*) FILTER(WHERE accepted AND n>10) AS repeated_copy_groups_recovered,
            coalesce(sum(n-10) FILTER(WHERE accepted AND n>10),0)::BIGINT AS redundant_rows_removed,
            count(*) FILTER(WHERE NOT accepted) AS rejected_groups,
            count(*) FILTER(WHERE n>10 AND NOT accepted) AS rejected_oversized_groups,
            count(*) FILTER(WHERE n>10 AND all_blocks_valid AND variants<>10) AS conflicting_complete_copy_groups,
            coalesce(sum(conflicting_ref_slots) FILTER(WHERE accepted),0)::BIGINT AS accepted_slots_with_different_ref_flags
            FROM candidate_status''')
        if diagnostics['groups'] != original['candidate_integrity']['candidate_groups']:
            raise SystemExit('Candidate count differs from original audit')
        exe(f'''CREATE TABLE accepted_keys AS SELECT {KEY},n AS source_rows,
            row_number() OVER(ORDER BY {KEY}) AS match_key FROM candidate_status WHERE accepted''')
        # Only fields compared above are retained. No rank/elo or name fields.
        exe(f'''CREATE TABLE roster AS SELECT k.match_key,k.source_rows,v.start_ms,
            v.start_ms+1000*v.duration_s+1000 AS end_ms,v.duration_s,v.version,
            v.slot,v.player,v.team,v.won,v.role,v.ref,v.source_idx,{','.join('v.'+f for f in FEATURES)}
            FROM variants v JOIN accepted_keys k USING({KEY})''')
        exe('DROP TABLE variants'); exe('DROP TABLE raw'); exe('DROP TABLE blocks')
        print('3/6 Removing overlapping histories and defining local integer player keys', flush=True)
        exe('''CREATE TABLE conflicts AS SELECT DISTINCT match_key FROM (
            SELECT match_key,start_ms,end_ms,
            max(end_ms) OVER(PARTITION BY player ORDER BY start_ms,match_key ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS previous_end,
            lead(start_ms) OVER(PARTITION BY player ORDER BY start_ms,match_key) AS next_start FROM roster)
            WHERE previous_end>=start_ms OR next_start<=end_ms''')
        overlap = one('SELECT count(*) AS n FROM conflicts')['n']
        exe('''CREATE TABLE clean AS SELECT r.* EXCLUDE(player),
            dense_rank() OVER(ORDER BY player) AS player_key,
            bool_or(ref) OVER(PARTITION BY player) AS ever_flagged
            FROM roster r ANTI JOIN conflicts c USING(match_key)''')
        exe('DROP TABLE roster')
        integrity = one('''SELECT count(*) AS "rows",count(DISTINCT match_key) AS matches,
            count(DISTINCT player_key) AS players,count(DISTINCT player_key) FILTER(WHERE ever_flagged) AS ever_flagged_players,
            count(*) FILTER(WHERE ref) AS row_flagged_observations,
            count(*) FILTER(WHERE ever_flagged) AS ever_flagged_observations,
            count(DISTINCT match_key) FILTER(WHERE ref) AS matches_with_flagged_row,
            count(DISTINCT match_key) FILTER(WHERE source_rows=10) AS single_copy_matches,
            count(DISTINCT match_key) FILTER(WHERE source_rows>10) AS recovered_matches
            FROM clean''')
        if not integrity['matches'] or integrity['rows'] != 10*integrity['matches']:
            raise SystemExit('Canonical roster invariant failed')
        print('4/6 Measuring rolling and frozen history counts with strict completion ordering', flush=True)
        exe(f'''CREATE TABLE histories AS WITH events AS (
            SELECT player_key,match_key,start_ms AS event_ms,0 AS kind FROM clean
            UNION ALL SELECT player_key,match_key,end_ms AS event_ms,1 AS kind FROM clean
          ), running AS (SELECT *,sum(kind) OVER w AS prior_games,
            sum(CASE WHEN kind=1 AND event_ms<{train} THEN 1 ELSE 0 END) OVER w AS prior_frozen
            FROM events WINDOW w AS (PARTITION BY player_key ORDER BY event_ms,kind,match_key ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW))
          SELECT c.*,r.prior_games,r.prior_frozen,CASE WHEN c.start_ms<{train} THEN 'train'
            WHEN c.start_ms<{test} THEN 'validation' ELSE 'test' END AS period
          FROM running r JOIN clean c USING(player_key,match_key) WHERE r.kind=0''')
        exe('''CREATE TABLE match_coverage AS SELECT match_key,period,min(prior_games) AS min_prior,
            min(prior_frozen) AS min_frozen,count(*) FILTER(WHERE prior_games>=5) AS players_ge5,
            count(*) FILTER(WHERE prior_games>=20) AS players_ge20,
            count(*) FILTER(WHERE prior_frozen>=5) AS players_frozen_ge5
            FROM histories GROUP BY match_key,period''')
        allten = ','.join(f'count(*) FILTER(WHERE min_prior>={n}) AS all_ten_ge_{n}' for n in THRESHOLDS)
        frozen = ','.join(f'count(*) FILTER(WHERE min_frozen>={n}) AS all_ten_frozen_ge_{n}' for n in THRESHOLDS)
        coverage = q(f'''SELECT period,count(*) AS matches,{allten},{frozen},
            count(*) FILTER(WHERE players_ge5>=5) AS at_least_five_players_ge5,
            count(*) FILTER(WHERE players_ge5>=8) AS at_least_eight_players_ge5,
            count(*) FILTER(WHERE players_ge20>=5) AS at_least_five_players_ge20,
            count(*) FILTER(WHERE players_frozen_ge5>=5) AS at_least_five_players_frozen_ge5
            FROM match_coverage GROUP BY period ORDER BY CASE period WHEN 'train' THEN 1 WHEN 'validation' THEN 2 ELSE 3 END''')
        hist_dist = q('''SELECT period,CASE WHEN prior_games=0 THEN '0' WHEN prior_games<5 THEN '1-4'
            WHEN prior_games<10 THEN '5-9' WHEN prior_games<20 THEN '10-19' WHEN prior_games<50 THEN '20-49'
            ELSE '50+' END AS history_bucket,count(*) AS player_match_rows
            FROM histories GROUP BY period,history_bucket ORDER BY period,min(prior_games)''')
        print('5/6 Measuring focal histories and surrounding-player coverage', flush=True)
        # ever_flagged is a retrospective cohort descriptor, never a model feature.
        # Both cohort interpretations reported independently because flags disagree.
        exe('''CREATE TABLE focal AS WITH w AS (SELECT *,
          sum(CASE WHEN prior_games>=5 THEN 1 ELSE 0 END) OVER(PARTITION BY match_key,team) AS team_ge5,
          sum(CASE WHEN prior_games>=5 THEN 1 ELSE 0 END) OVER(PARTITION BY match_key) AS lobby_ge5,
          sum(CASE WHEN prior_games>=20 THEN 1 ELSE 0 END) OVER(PARTITION BY match_key,team) AS team_ge20,
          sum(CASE WHEN prior_games>=20 THEN 1 ELSE 0 END) OVER(PARTITION BY match_key) AS lobby_ge20
          FROM histories)
          SELECT player_key,match_key,period,ref,ever_flagged,prior_games,prior_frozen,
            team_ge5-(prior_games>=5)::INTEGER AS teammates_ge5,lobby_ge5-team_ge5 AS opponents_ge5,
            team_ge20-(prior_games>=20)::INTEGER AS teammates_ge20,lobby_ge20-team_ge20 AS opponents_ge20
          FROM w WHERE ever_flagged''')
        focal = {}
        for name, condition in [('row_flagged','ref'),('ever_flagged','ever_flagged')]:
            focal[name] = {'by_period':q(f'''SELECT period,count(*) AS focal_observations,
                count(DISTINCT match_key) AS distinct_matches,count(DISTINCT player_key) AS focal_players,
                count(*) FILTER(WHERE prior_games>=20) AS focal_ge20,
                count(*) FILTER(WHERE prior_games>=50) AS focal_ge50,
                count(*) FILTER(WHERE prior_frozen>=20) AS focal_frozen_ge20,
                count(*) FILTER(WHERE prior_games>=20 AND teammates_ge5>=2 AND opponents_ge5>=3) AS focal_ge20_two_teammates_three_opponents_ge5,
                count(*) FILTER(WHERE prior_games>=20 AND teammates_ge5=4 AND opponents_ge5=5) AS focal_ge20_all_others_ge5,
                count(*) FILTER(WHERE prior_games>=20 AND teammates_ge20=4 AND opponents_ge20=5) AS all_ten_ge20
                FROM focal WHERE {condition} GROUP BY period ORDER BY CASE period WHEN 'train' THEN 1 WHEN 'validation' THEN 2 ELSE 3 END'''),
                'followup':one(f'''WITH counts AS (SELECT player_key,count(*) AS n FROM focal WHERE {condition} AND prior_games>=20 GROUP BY player_key)
                SELECT count(*) AS players_with_eligible_focal_history,count(*) FILTER(WHERE n>=20) AS with_20_targets,
                  count(*) FILTER(WHERE n>=50) AS with_50_targets,count(*) FILTER(WHERE n>=100) AS with_100_targets FROM counts''')}
        report = {'experiment':'V1_5_1_CONSERVATIVE_COPY_RECOVERY_PARTIAL_COVERAGE',
                  'duckdb_version':duckdb.__version__, 'original_manifest_verified':True,
                  'input_files':original['input_files'],'fixed_split_cutoffs':original['split_cutoffs'],
                  'model_fields_compared_exactly':FEATURES,'duplicate_diagnostics':diagnostics,
                  'overlap_conflict_matches_excluded':overlap,'retained':integrity,
                  'coverage_by_period':coverage,'player_history_distribution':hist_dist,'reference_focal_coverage':focal,
                  'api_calls':0,'postgres_writes':0,
                  'limitations':['Candidate keys are not verified official match IDs.',
                    'Only copies matching every retained gameplay field, slot, player, role and outcome and independently passing contiguous block checks are collapsed; conflicting groups excluded.',
                    'Other unretained fields are not compared and must not be added to this canonical file without re-audit.',
                    'Reference flags are OR-combined for repeated copies; ever-flagged is retrospective sampling metadata, not a predictor or confirmed cohort membership.',
                    'Earlier observed games are not necessarily complete consecutive histories; completion is estimated with one-second margin.',
                    'Focal observations may share matches and players. No skill validity or fairness established.']}
        print('6/6 Writing aggregate report', flush=True)
        if a.write_local_parquet:
            dest = a.output_dir/'canonical_history_LOCAL_ONLY.parquet'; tmp=dest.with_suffix('.tmp.parquet')
            if tmp.exists(): tmp.unlink()
            exe(f'COPY (SELECT * FROM histories) TO {quote(tmp.resolve())} (FORMAT PARQUET, COMPRESSION ZSTD)')
            tmp.replace(dest)
            report['local_parquet'] = {'name':dest.name,'rows':integrity['rows'],'size_bytes':dest.stat().st_size,'sha256':sha256(dest)}
        dest=a.output_dir/'coverage_v1_5_1.json'; tmp=dest.with_suffix('.json.tmp')
        tmp.write_text(json.dumps(report,indent=2,default=str)+'\n'); tmp.replace(dest)
        print(json.dumps(report,indent=2,default=str)); print(f'Report: {dest.resolve()}')
        return report
    finally:
        con.close()

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--data-dir',type=Path,default=Path('research/data/league_data_2024'))
    p.add_argument('--prior-audit',type=Path,default=Path('research/reports/league_data_audit/league_data_audit.json'))
    p.add_argument('--output-dir',type=Path,default=Path('research/reports/league_data_coverage_v1_5_1'))
    p.add_argument('--memory',default='8GB'); p.add_argument('--threads',type=int,default=4)
    p.add_argument('--write-local-parquet',action='store_true')
    a=p.parse_args()
    if a.threads<1: p.error('--threads must be positive')
    run(a)
if __name__=='__main__': main()
